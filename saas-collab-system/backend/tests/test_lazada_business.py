from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.db import connection
from django.test import TestCase, override_settings

from apps.lazada_flash import batches, plans, rpa_adapter as adapter, tasks
from apps.lazada_flash.models import LazadaAutomation


class ContractError(Exception):
    pass


@override_settings(LAZADA_FLASH_PREVIEW_ROUTES={"7:1": "v1", "7:2": "v1", "7:3": "v1"})
class BusinessTests(TestCase):
    def setUp(self):
        self.user = SimpleNamespace(pk=9, tenant_id=7)
        self.api = Mock(IntegrationError=ContractError)
        self.shops = {i: SimpleNamespace(pk=i, timezone="Asia/Manila", code=f"LZ{i}PH") for i in range(1, 4)}
        rule = SimpleNamespace(hours=[0, 6], version=3, stock=5, discount_percent=5)
        for module, name, value in [
            (plans, "get_module_status", "enabled"), (plans, "audit", None), (plans, "scoped", self.shops),
            (batches, "scoped", self.shops), (batches, "audit", None), (batches, "rule_for", rule),
            (batches, "authorized", SimpleNamespace(platform_store_id="seller")),
            (adapter, "service", self.api), (batches, "service", self.api), (tasks, "service", self.api),
        ]:
            p = patch.object(module, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.data = dict(request_id=str(uuid4()), stores=[dict(store_id=i) for i in self.shops])

    def test_contract(self):
        for extra in ({"agent": 1}, {"dispatch_mode": "auto"}, {"stores": [{"store_id": 1, "agent": 2}]}):
            self.assertFalse(batches.Trigger(data=self.data | extra).is_valid())
        self.assertTrue(batches.Trigger(data=self.data).is_valid())
        self.assertFalse(plans.PlanInput(data=dict(name="A", stores=self.data["stores"],
            schedule=[dict(time="12:00")], rule_config={"device": 4})).is_valid())

    def test_plan(self):
        req = SimpleNamespace(user=self.user, data=dict(name="A", stores=self.data["stores"],
            schedule=[dict(time="12:00")], enabled=True))
        view = plans.Plans()
        view.post(req)
        plan = plans.Plan.objects.get()
        self.assertEqual(plan.members.count(), 3)
        req.data = dict(enabled=False, version=1)
        view.patch(req, plan.pk)
        with self.assertRaises(plans.Conflict):
            view.patch(req, plan.pk)
        self.assertEqual(plans.next_due([{"time": "12:00"}], datetime(2026, 12, 24, 4, tzinfo=timezone.utc)),
                         datetime(2026, 12, 25, 4, tzinfo=timezone.utc))

    def test_mapping(self):
        LazadaAutomation.objects.create(tenant_id=7, store_id=1, operator_id=9, last_tick="2026-12-24 10:00")
        self.assertEqual([plans.map_legacy(7), plans.map_legacy(7)], [1, 0])
        self.assertFalse(plans.Plan.objects.get().enabled)

    def test_replay(self):
        with patch.object(tasks.prepare, "delay") as delay, self.captureOnCommitCallbacks(execute=True):
            batch = batches.create_batch(self.user, self.data)
            self.assertEqual(batch.tasks.count(), 3)
            delay.assert_not_called()
            self.assertEqual(batches.create_batch(self.user, self.data), batch)
            with self.assertRaises(plans.Conflict):
                batches.create_batch(self.user, self.data | {"stores": self.data["stores"][:1]})
        self.assertEqual(delay.call_count, 3)

    def test_no_empty_dispatch(self):
        batch = batches.create_batch(self.user, self.data)
        with patch.object(tasks, "resolve", side_effect=[tasks.Blocked("NO_SOURCE"), TimeoutError(), tasks.Blocked("NO_SLOT")]):
            for t in batch.tasks.order_by("pk"):
                tasks.prepare(t.pk)
        self.assertEqual(list(batch.tasks.order_by("pk").values_list("state", flat=True)), ["skipped", "failed", "skipped"])
        self.api.submit.assert_not_called()

    def test_counts(self):
        batch = batches.create_batch(self.user, self.data)
        ctx = adapter.context_for(batch)
        for t, count in zip(batch.tasks.order_by("store_id"), (128, 96, 80)):
            t.snapshot["wire"] = dict(rows=[dict(sku_id=str(i), price="95.00", available=6) for i in range(count)])
            t.state, t.rpa_task = "waiting", str(t.pk)
            t.save()
            differences = []
            if t.store_id == 2:
                differences = [dict(sku_id=str(i), field="price", expected="95.00", actual="90.00") for i in range(3)]
                differences.append(dict(sku_id="0", field="available", expected=6, actual=4))
            result = dict(schema_version=1, business_id=str(t.pk), task_id=t.rpa_task, attempt_no=1,
                snapshot_version=1, checked=count, total=count, status="success", differences=differences,
                finished_at=datetime.now(timezone.utc).isoformat())
            for bad in ({"checked": count-1}, {"task_id": "other"}, {"snapshot_version": 2}):
                with self.assertRaises(ContractError):
                    adapter.apply_result(context=ctx, result=result | bad)
            receipt = adapter.apply_result(context=ctx, result=result)
            replay = adapter.apply_result(context=ctx, result=result)
            self.assertEqual(receipt["receipt_id"], replay["receipt_id"])
            with self.assertRaises(ContractError):
                adapter.apply_result(context=ctx, result=result | {"attempt_no": 2})
        self.assertEqual(adapter.summary(list(batch.tasks.all())), dict(status="exception", total=304,
            checked=304, consistent=301, difference_rows=4, difference_skus=3, stores=3, returned=3,
            pending=0, skipped=0, passed=2))
        self.assertEqual(adapter.summary(list(batch.tasks.filter(store_id=1)))["total"], 128)

    def test_prepare_readonly_and_claim(self):
        batch = batches.create_batch(self.user, self.data)
        paths = []

        def read(path, params):
            paths.append(path)
            if path.endswith("/list"):
                rows = [dict(status="FINISH", id=123, period_end_time="2026-01-01")] if params["status"] == "FINISH" else []
                data = dict(total=len(rows), data_list=rows)
            elif path == "/rest/promotion/storeflashsale/get":
                data = dict(id=123, status="FINISH", sku_model_list=[dict(item_id=1, sku_id=2)])
            elif path == "/rest/products/get":
                sku = dict(SkuId=2, Status="active", SellerSku="example", Available=8, special_price="100.00")
                data = dict(total_products=1, products=[dict(item_id=1, status="active", skus=[sku])])
            else:
                raise AssertionError(path)
            return dict(success=True, data=data)

        auth = SimpleNamespace(integration_config=None, platform_store_id="seller")
        self.api.submit.side_effect = lambda context, request: dict(task_id=request["business_id"])
        with patch.object(tasks, "station_ready", return_value=True), \
                patch.object(tasks, "actor", return_value=self.user), patch.object(tasks, "scoped", return_value=self.shops), \
                patch.object(tasks, "authorized", return_value=auth), patch.object(tasks, "LazadaReadonlyClient") as client, \
                patch.object(adapter, "get_module_status", return_value="enabled"):
            client.return_value._request.side_effect = read
            for t in batch.tasks.all():
                tasks.prepare(t.pk)
                tasks.prepare(t.pk)
                t.refresh_from_db()
                self.assertEqual(t.state, "waiting", t.reason)
                wire = adapter.request_for(t)
                self.assertEqual(wire["snapshot"]["rows"][0]["price"], "95.00")
                self.assertEqual(wire["snapshot"]["rows"][0]["sku_quantity"], 5)
                self.assertNotIn("agent", wire)
            self.assertEqual(len(paths), 18)
            self.assertEqual(self.api.submit.call_count, 3)
            args = dict(context=adapter.context_for(batch), business_id=str(t.pk), phase="claim")
            self.assertTrue(adapter.authorize(**args)["allowed"])
            auth.platform_store_id = "different"
            self.assertFalse(adapter.authorize(**args)["allowed"])
            auth.platform_store_id = "seller"
            with patch.object(adapter, "get_module_status", return_value="pilot_readonly"):
                self.assertFalse(adapter.authorize(**args)["allowed"])
            with patch.object(tasks, "route", return_value="drain"):
                self.assertFalse(adapter.authorize(**args)["allowed"])

    def test_review_and_frozen_rules(self):
        batch = batches.create_batch(self.user, self.data)
        batch.tasks.filter(store_id=1).update(state="differences")
        retry = dict(parent_batch_id=batch.pk, store_ids=[1], request_id=str(uuid4()))
        child = batches.create_batch(self.user, retry)
        self.assertEqual(child.parent_batch, batch)
        self.assertEqual(child.tasks.get().store_id, 1)
        with self.assertRaises(batches.NotFound):
            batches.create_batch(self.user, retry | dict(store_ids=[2], request_id=str(uuid4())))
        self.assertEqual(batch.tasks.count(), 3)

    def test_old_scheduler_not_polled_for_managed_store(self):
        from apps.lazada_flash import lazada_execution
        with patch.object(lazada_execution, "reserve_due") as reserve:
            lazada_execution.scheduled_preview(self.user, None, 1, "LZ1PH")
            reserve.assert_not_called()


    def test_scheduled_scan_and_drain(self):
        due = datetime(2026, 1, 1, tzinfo=timezone.utc)
        plan = plans.Plan.objects.create(tenant_id=7, owner_id=9, name="daily", enabled=True,
            schedule=[dict(time="08:00")], next_due_at=due)
        plans.Member.objects.create(plan=plan, store_id=1)
        plans.Member.objects.create(plan=plan, store_id=2)
        scope = Mock()
        scope.filter.return_value.filter.return_value = list(self.shops.values())[:2]
        with patch.object(tasks, "get_user_model") as model, patch.object(tasks.prepare, "delay"), \
                patch.object(batches, "visible_stores", return_value=scope), patch.object(batches, "stores_for") as valid:
            valid.return_value.filter.return_value.values_list.return_value = [1]
            model.return_value.objects.get.return_value = self.user
            tasks.scan()
            tasks.scan()
        batch = adapter.Batch.objects.get()
        self.assertEqual(batch.request_id, f"schedule:7:{plan.pk}:{int(due.timestamp())}")
        self.assertEqual(batch.tasks.get(store_id=2).reason, "SCOPE_CHANGED")
        self.assertEqual(batch.tasks.get(store_id=1).state, "preparing")
        with override_settings(LAZADA_FLASH_PREVIEW_ROUTES={"7:1": "legacy"}):
            self.assertEqual(plans.route(7, 1), "drain")
            batch.tasks.update(state="cancelled")
            self.assertEqual(plans.route(7, 1), "legacy")

    def test_unclaimed_expiry(self):
        batch = batches.create_batch(self.user, self.data)
        batch.tasks.filter(store_id=1).update(state="waiting", rpa_task="abc")
        self.api.get_progress.return_value = [dict(status="cancelled", task_id="abc", wait_reason="DEADLINE_EXCEEDED")]
        tasks.reconcile(batch)
        self.assertEqual(batch.tasks.get(store_id=1).state, "expired")

    def test_disabled_adapter_and_cross_tenant_result(self):
        with patch.object(batches, "service", side_effect=plans.Unavailable):
            with self.assertRaises(plans.Unavailable):
                batches.create_batch(self.user, self.data)
        self.assertFalse(adapter.Batch.objects.exists())
        batch = batches.create_batch(self.user, self.data)
        with self.assertRaises(ContractError):
            adapter.apply_result(context=dict(tenant_id=8, actor_id=9), result=dict(business_id=str(batch.tasks.first().pk)))

    def test_task_links_respect_rpa_scope(self):
        entries = [SimpleNamespace(pk=1, rpa_task="41"), SimpleNamespace(pk=2, rpa_task="42")]
        with patch.object(batches, "is_module_enabled", return_value=True), \
                patch.object(batches, "check_user_permission", return_value=False) as permission, \
                patch.object(batches, "get_permission_data_scopes") as scopes:
            self.assertEqual(batches.task_links(self.user, entries), {})
            scopes.assert_not_called()
            permission.return_value = True
            scopes.return_value = [{"scope_type":"custom", "config":{"rpa_task_ids":[42]}}]
            self.assertEqual(batches.task_links(self.user, entries), {2:"/rpa/tasks/42"})

    def test_partial_read_is_not_success(self):
        batch = batches.create_batch(self.user,self.data)
        task = batch.tasks.first()
        task.snapshot["wire"] = dict(rows=[dict(sku_id="1"),dict(sku_id="2")])
        task.state, task.rpa_task = "waiting", "81"
        task.save()
        result = dict(schema_version=1, business_id=str(task.pk), task_id="81", attempt_no=1,
                      snapshot_version=1, checked=1, total=2, status="failed", error_code="PAGE_CHANGED",
                      finished_at=datetime.now(timezone.utc).isoformat(), differences=[
                          dict(sku_id="1", field="missing", expected=False, actual=True)])
        ctx = adapter.context_for(batch)
        with self.assertRaises(ContractError):
            adapter.apply_result(context=ctx,result=result)
        result["differences"] = []
        adapter.apply_result(context=ctx,result=result)
        task.refresh_from_db()
        self.assertEqual(task.state, "failed")
        self.assertEqual(task.counts["consistent"], 1)
        self.assertFalse(task.differences.exists())

    def test_plan_snapshot_and_recheck(self):
        plan = plans.Plan.objects.create(tenant_id=7,owner_id=9,name="A",rule_config={"stock":6})
        plans.Member.objects.create(plan=plan,store_id=1,rule_override={"discount_percent":8})
        data = dict(plan_id=plan.pk,request_id=str(uuid4()),version=1)
        batch = batches.create_batch(self.user,data)
        plan.rule_config = {"stock":9}
        plan.version = 2
        plan.save()
        self.assertEqual(batches.create_batch(self.user,data),batch)
        with self.assertRaises(plans.Conflict):
            batches.create_batch(self.user,data | dict(request_id=str(uuid4())))
        frozen = batch.tasks.get().snapshot["rule"]
        self.assertEqual((frozen["stock"],frozen["discount_percent"]),(6,8))

    def test_multiple_slots_are_serial_and_failure_blocks_following_slots(self):
        data = dict(request_id=str(uuid4()),stores=[dict(store_id=1,run_count=4)])
        batches.rule_for.return_value.run_count=4
        batch=batches.create_batch(self.user,data)
        self.assertEqual(list(batch.tasks.order_by("ordinal").values_list("state",flat=True)),
                         ["preparing","deferred","deferred","deferred"])
        first=batch.tasks.get(ordinal=1)
        first.state,first.receipt_id="passed","first"
        first.save()
        adapter.refresh(batch.pk)
        self.assertEqual(batch.tasks.get(ordinal=2).state,"preparing")
        batch.tasks.filter(ordinal=2).update(state="failed")
        adapter.refresh(batch.pk)
        self.assertEqual(list(batch.tasks.order_by("ordinal").values_list("state",flat=True)),
                         ["passed","failed","skipped","skipped"])
        row=batches.describe(batch,list(batch.tasks.all()),False)
        self.assertEqual((row["stores"],row["slots"],row["returned"],row["pending"]),(1,4,1,0))


class LegacyRuleDefaultsTests(TestCase):
    def test_legacy_writer_can_omit_run_fields(self):
        with connection.cursor() as cursor:
            if connection.vendor == "sqlite":
                cursor.execute("PRAGMA table_info(lazada_flash_lazadarule)")
                defaults = {row[1]: row[4] for row in cursor.fetchall()}
                self.assertEqual(defaults["run_state"], "'enabled'")
                self.assertEqual(defaults["run_count"], "4")
                return
            cursor.execute("CREATE TEMPORARY TABLE legacy_rule LIKE lazada_flash_lazadarule")
            try:
                cursor.execute(
                    "INSERT INTO legacy_rule (tenant_id, store_id, created_at, updated_at, "
                    "discount_percent, stock, hours, version) VALUES (1, 1, NOW(), NOW(), 5, 5, '[]', 0)"
                )
                cursor.execute("SELECT run_count, run_state FROM legacy_rule")
                self.assertEqual(cursor.fetchone(), (4, "enabled"))
            finally:
                cursor.execute("DROP TEMPORARY TABLE legacy_rule")
