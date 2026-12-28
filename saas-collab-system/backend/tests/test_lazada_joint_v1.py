"""Optional in-process contract tests against the separately owned RPA v1 tree."""
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.lazada_flash import batches, plans, rpa_adapter as adapter, tasks

api = pytest.importorskip("apps.rpa.integration_v1")
from apps.rpa import dispatch
from tests.test_rpa_v2 import V, args, claim, env, report

pytestmark = pytest.mark.django_db
real_adapter = api.adapter


@pytest.fixture
def joint(env, settings, monkeypatch):
    # Reuse the three simulated agents and grants, but exercise both real callbacks.
    monkeypatch.setattr(api, "adapter", real_adapter)
    assert api.adapter() is adapter
    user = SimpleNamespace(pk=env.ctx["actor_id"], tenant_id=env.ctx["tenant_id"])
    shops = {i: SimpleNamespace(pk=i, timezone="Asia/Manila", code=f"TEST{i}") for i in range(101,104)}
    auth = {i: SimpleNamespace(platform_store_id=str(i-1), integration_config=i) for i in shops}
    settings.LAZADA_FLASH_PREVIEW_ROUTES = {f"{user.tenant_id}:{i}": "v1" for i in shops}
    settings.LAZADA_FLASH_SUMMARY_ENABLED = False
    for module in (plans, adapter):
        monkeypatch.setattr(module, "get_module_status", lambda key: "enabled")
    for module in (batches, tasks):
        monkeypatch.setattr(module, "scoped", lambda *a: shops)
        monkeypatch.setattr(module, "authorized", lambda store: auth[store.pk])
    monkeypatch.setattr(tasks, "actor", lambda b: user)
    monkeypatch.setattr(batches, "rule_for", lambda store: SimpleNamespace(
        version=1, hours=[0,6,12,18], discount_percent=5, stock=5))
    monkeypatch.setattr(batches, "audit", Mock())
    monkeypatch.setattr(batches, "visible_stores", lambda *a: SimpleNamespace(values_list=lambda *a,**kw: shops))
    monkeypatch.setattr(tasks.prepare, "delay", Mock())
    monkeypatch.setattr(tasks.send_summary, "delay", Mock())

    class ReadOnly:
        def __init__(self, store, authorization):
            self.n = V["sizes"][store-101]

        def _request(self, path, params):
            if path == "/rest/promotion/storeflashsale/list":
                rows = [dict(id=901,status="FINISH",period_end_time="2025-01-01")] if params["status"]=="FINISH" else []
                data = dict(total=len(rows),data_list=rows)
            elif path == "/rest/promotion/storeflashsale/get":
                data = dict(id=901,status="FINISH",sku_model_list=[
                    dict(item_id=701,sku_id=801+i) for i in range(self.n)])
            else:
                assert path == "/rest/products/get"
                skus = [dict(SkuId=801+i,Status="active",SellerSku=str(i),Available=35,special_price="200.00")
                        for i in range(self.n)]
                data = dict(total_products=1,products=[dict(item_id=701,status="active",skus=skus)])
            return dict(success=True,data=data)

    monkeypatch.setattr(tasks, "LazadaReadonlyClient", ReadOnly)
    def create(count=1):
        data = dict(request_id=str(uuid4()), stores=[dict(store_id=101+i) for i in range(count)])
        batch = batches.create_batch(user, data)
        for task in batch.tasks.order_by("pk"):
            tasks.prepare(task.pk)
            tasks.prepare(task.pk)
            task.refresh_from_db()
            assert task.rpa_task, task.reason
            assert api.submit(context=adapter.context_for(batch),request=adapter.request_for(task))["replayed"]
        return batch
    env.shops = shops
    env.create, env.auth, env.user = create, auth, user
    return env


def test_joint_dispatch(joint):
    batch = joint.create(3)
    a,b,c = joint.agents
    x,y = claim(a),claim(b)
    assert claim(c) is None and claim(a,"busy") is None
    assert [x["request"]["store_id"],y["request"]["store_id"]] == ["101","102"]
    tasks.reconcile(batch)
    assert batch.tasks.filter(state="running").count() == 2
    for agent, job, diff in [(a,x,0),(b,y,3),(a,None,0)]:
        kw = report(agent,job or claim(a,"next"),diff)
        result = kw["result"]
        result["finished_at"] = timezone.now().isoformat()
        if diff:
            result["differences"].append(dict(sku_id="801",field="price",expected="190.00",actual="180.00"))
        receipt = dispatch.finish(**kw)
        assert dispatch.finish(**kw)["replayed"]
        lookup = api.get_receipt(context=adapter.context_for(batch),task_id=result["task_id"])
        assert lookup["receipt_id"] == receipt["receipt_id"]
        result["checked"] = 0
        assert dispatch.finish(**kw)["error"] == "RESULT_CONFLICT"
    summary = adapter.summary(list(batch.tasks.all()))
    assert (summary["checked"],summary["consistent"],summary["difference_skus"],summary["difference_rows"]) == (304,301,3,4)
    assert summary["passed"] == 2 and summary["returned"] == 3
    assert batch.tasks.get(store_id=102).state == "differences"
    tasks.send_summary.delay.assert_not_called()


def test_joint_cancel(joint):
    batch = joint.create(2)
    agent = joint.agents[0]
    run = claim(agent)
    batches.Cancel().post(SimpleNamespace(data={},user=joint.user),batch.pk)
    assert batch.tasks.get(store_id=102).state == "cancelled"
    assert dispatch.heartbeat(**args(agent,run)) == dict(proceed=False,reason="CANCELLED")
    tasks.reconcile(batch)
    assert batch.tasks.get(store_id=101).state == "manual_required"


def test_joint_drift(joint,monkeypatch):
    batch = joint.create()
    joint.auth[101].platform_store_id = "changed"
    assert claim(joint.agents[0]) is None
    joint.auth[101].platform_store_id = "100"
    batch.tasks.update(prepared_at=timezone.now()-timedelta(minutes=6))
    monkeypatch.setattr(tasks,"read_snapshot",lambda *a: ({},[],None))
    assert claim(joint.agents[0],"again") is None
    tasks.reconcile(batch)
    assert batch.tasks.get().reason == "STALE_SNAPSHOT"
    assert batch.tasks.get().state == "expired"
    assert claim(joint.agents[0],"late") is None


def test_windows_receipt_retry(joint,monkeypatch):
    monkeypatch.syspath_prepend(str(Path(api.__file__).parents[3]/"rpa-agent"/"agents"))
    import preview_v2
    batch = joint.create()
    agent = joint.agents[0]
    journal, calls = [], []
    def post(path, **body):
        if path == "heartbeat/":
            return {}
        if path == "tasks/claim/":
            return {"task":claim(agent,body["request_id"])}
        kw = dict(agent=agent,attempt_id=path.split("/")[1],**body)
        if path.endswith("events/"):
            return dispatch.heartbeat(**kw)
        assert path.endswith("finish/")
        receipt = dispatch.finish(**kw)
        if not receipt["replayed"]:
            raise ConnectionError
        return receipt

    def inspect(job, step):
        calls.append(job["task_id"])
        for code in api.STEPS[1:5]:
            step(code)
        return [("701",str(i),"200.00",35,True,"190.00",5) for i in range(128)]

    params = (post,threading.Event(),lambda: journal[-1] if journal else None,journal.append,inspect)
    with pytest.raises(ConnectionError):
        preview_v2.run(*params)
    preview_v2.run(*params)
    assert journal[-1] is None and len(calls)==1
    assert batch.tasks.get().state == "passed"


def test_joint_callback_transaction_rollback(joint, monkeypatch):
    batch = joint.create()
    agent = joint.agents[0]
    kw = report(agent, claim(agent), 1)
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "refresh", Mock(side_effect=RuntimeError("simulated rollback")))
        with pytest.raises(api.IntegrationError, match="DELIVERY_PENDING"):
            dispatch.finish(**kw)
    task = batch.tasks.get()
    assert not task.receipt_id and not task.differences.exists()
    assert dispatch.finish(**kw)["receipt_id"]
    assert task.differences.count() == 1


@pytest.mark.django_db(transaction=True)
def test_joint_concurrent_replay(joint):
    from concurrent.futures import ThreadPoolExecutor
    from django.db import connection, connections
    if connection.vendor != "mysql":
        pytest.skip("requires InnoDB")
    request = dict(request_id=str(uuid4()), stores=[dict(store_id=102)])
    barrier = threading.Barrier(2)

    def run(fn):
        try:
            barrier.wait(timeout=10)
            return fn()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(run, [lambda: batches.create_batch(joint.user, request).pk]*2))
        assert ids[0] == ids[1]
        task = adapter.Batch.objects.get(pk=ids[0]).tasks.get()
        list(pool.map(run, [lambda: tasks.prepare(task.pk)]*2))
        jobs = list(pool.map(run, [lambda agent=a: claim(agent) for a in joint.agents[:2]]))
    assert sum(bool(job) for job in jobs) == 1
    task.refresh_from_db()
    assert task.rpa_task == next(job["task_id"] for job in jobs if job)

@pytest.mark.django_db(transaction=True)
def test_joint_concurrent_schedule(joint, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from django.db import connection, connections
    if connection.vendor != "mysql":
        pytest.skip("requires InnoDB")
    due = timezone.now() - timedelta(minutes=1)
    plan = plans.Plan.objects.create(tenant_id=joint.user.tenant_id, owner_id=joint.user.pk, name="daily",
                                     enabled=True, next_due_at=due, schedule=[{"time":"10:00"}])
    plans.Member.objects.create(plan=plan, store_id=101)
    user_model = Mock()
    user_model.objects.get.return_value = joint.user
    monkeypatch.setattr(tasks, "get_user_model", lambda: user_model)
    scope = Mock()
    scope.filter.return_value.filter.return_value = list(batches.scoped(joint.user, [101]).values())[:1]
    monkeypatch.setattr(batches, "visible_stores", lambda *a: scope)
    valid = Mock()
    valid.filter.return_value.values_list.return_value = [101]
    monkeypatch.setattr(batches, "stores_for", lambda *a: valid)
    barrier = threading.Barrier(2)

    def run():
        try:
            barrier.wait(timeout=10)
            tasks.scan()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        for future in futures:
            future.result()
    batch = adapter.Batch.objects.get(plan=plan)
    assert batch.request_id == f"schedule:{plan.tenant_id}:{plan.pk}:{int(due.timestamp())}"
    assert batch.tasks.count() == 1


@pytest.mark.parametrize("stage,expected", [("resolve", "SCOPE_CHANGED"), ("read_snapshot", "READ_FAILED")])
def test_prepare_distinguishes_scope_and_read_failure(joint, monkeypatch, stage, expected):
    from rest_framework.exceptions import NotFound, ValidationError

    batch = batches.create_batch(joint.user, dict(request_id=str(uuid4()), stores=[dict(store_id=101)]))
    failure = NotFound() if stage == "resolve" else ValidationError("upstream rejected read")
    monkeypatch.setattr(tasks, stage, Mock(side_effect=failure))
    tasks.prepare(batch.tasks.get().pk)
    task = batch.tasks.get()
    assert task.reason == expected
    assert task.state == ("skipped" if stage == "resolve" else "failed")
    assert not task.rpa_task


@pytest.mark.parametrize("state", ["running", "manual_required", "offline"])
def test_snapshot_waits_for_free_station(joint, monkeypatch, state):
    agent = joint.agents[0]
    if state == "offline":
        agent.last_heartbeat_at = timezone.now() - timedelta(minutes=10)
        agent.save()
    else:
        earlier = joint.create().tasks.get()
        claim(agent)
        dispatch.RPATask.objects.filter(pk=earlier.rpa_task).update(status=state)
    read = Mock(wraps=tasks.read_snapshot)
    monkeypatch.setattr(tasks, "read_snapshot", read)
    batch = batches.create_batch(joint.user, dict(request_id=str(uuid4()), stores=[dict(store_id=101)]))
    task = batch.tasks.get()
    tasks.prepare(task.pk)
    task.refresh_from_db()
    read.assert_not_called()
    assert task.state == "preparing" and task.reason == "NO_CAPACITY"
    assert not task.rpa_task and not task.prepared_at and "wire" not in task.snapshot
    if state == "offline":
        agent.last_heartbeat_at = timezone.now()
        agent.save()
    else:
        previous = dispatch.RPATask.objects.get(pk=earlier.rpa_task)
        previous.claimed_by = None
        previous.save()
        tasks.prepare(task.pk)
        read.assert_not_called()
        dispatch.release_account_lock(previous)
    tasks.prepare(task.pk)
    tasks.prepare(task.pk)
    task.refresh_from_db()
    read.assert_called_once()
    assert task.rpa_task and task.prepared_at and not task.reason
    assert claim(agent, "after-release")["task_id"] == task.rpa_task


def test_busy_during_inventory_does_not_publish_snapshot(joint, monkeypatch):
    batch = batches.create_batch(joint.user, dict(request_id=str(uuid4()), stores=[dict(store_id=101)]))
    task = batch.tasks.get()
    monkeypatch.setattr(tasks, "station_ready", Mock(side_effect=[True, False]))
    tasks.prepare(task.pk)
    task.refresh_from_db()
    assert task.reason == "NO_CAPACITY" and not task.prepared_at and not task.rpa_task
    assert "wire" not in task.snapshot


def test_live_trigger_rejects_overrides_and_closed_gate(joint, settings):
    data = dict(request_id=str(uuid4()), mode="live", store_ids=[101])
    for extra in (dict(stores=[dict(store_id=101)]), dict(parent_batch_id=1), dict(run_count=4)):
        assert not batches.Trigger(data=data | extra).is_valid()
    fields = batches.Trigger(data=data)
    assert fields.is_valid(), fields.errors
    settings.LAZADA_FLASH_LIVE_ENABLED = False
    with pytest.raises(plans.Conflict):
        batches.create_batch(joint.user, fields.validated_data)
    assert not adapter.Batch.objects.exists()


@pytest.mark.skipif(not hasattr(api, "create_live_task"), reason="requires RPA live contract")
@pytest.mark.parametrize("unknown", [False, True])
def test_live_single_lz9ph(joint, settings, monkeypatch, unknown):
    from apps.lazada_flash.models import LazadaRule
    from apps.masterdata.models import StoreMaster, PlatformMaster
    from apps.rpa.models import RPAAction, RPAAgentGrant
    settings.FLASH_SALES_LIVE_ENABLED = settings.LAZADA_FLASH_LIVE_ENABLED = True
    settings.RPA_LAZADA_FLASH_LIVE_ENABLED = True
    tenant = joint.user.tenant_id
    platform = PlatformMaster.objects.create(tenant_id=tenant, platform_type="lazada", code="lz")
    monkeypatch.setitem(V, "sizes", [266, *V["sizes"][1:]])
    joint.shops[101].code = "LZ9PH"
    store = StoreMaster.objects.create(pk=101, tenant_id=tenant, platform=platform, code="LZ9PH")
    LazadaRule.objects.create(tenant_id=tenant, store=store, hours=[0,6,12,18], run_count=1,
                              stock=5, discount_percent=5)
    agent = joint.agents[0]
    action = RPAAction.objects.create(module=joint.action.module, code=api.LIVE, enabled=True)
    RPAAgentGrant.objects.create(agent=agent, action=action, granted_by_id=1, enabled=True)
    from apps.rpa.models import RPATask
    old = joint.create().tasks.get()
    adapter.Task.objects.filter(pk=old.pk).update(state="manual_required", reason="PAGE_CHANGED", receipt_id="old")
    RPATask.objects.filter(pk=old.rpa_task).update(status="manual_required", delivery_state="delivered")
    agent.client_version = "2.1.0"
    agent.capabilities = [api.LIVE]
    agent.save()
    data = dict(request_id=str(uuid4()), mode="live", store_ids=[101])
    batch = batches.create_batch(joint.user, data)
    assert batches.create_batch(joint.user, data) == batch
    with pytest.raises(plans.Conflict):
        batches.create_batch(joint.user, dict(data, request_id=str(uuid4())))
    task = batch.tasks.get()
    tasks.prepare(task.pk)
    task.refresh_from_db()
    assert task.rpa_task, task.reason
    assert not adapter.authorize(context=joint.ctx, phase="submit", business_id=task.pk)["allowed"]
    for seller, gate in (("wrong", True), ("100", False)):
        settings.RPA_LAZADA_FLASH_LIVE_ENABLED = gate
        assert not adapter.authorize(context=dict(joint.ctx, seller_ref=seller), phase="claim",
                                     action=api.LIVE, business_id=task.pk)["allowed"]
    settings.RPA_LAZADA_FLASH_LIVE_ENABLED = True
    monkeypatch.syspath_prepend(str(Path(api.__file__).parents[3]/"rpa-agent"/"agents"))
    import preview_v2
    calls = []

    def post(path, **body):
        if path == "heartbeat/":
            return {}
        if path == "tasks/claim/":
            return {"task": claim(agent, body["request_id"])}
        kw = dict(agent=agent, attempt_id=path.split("/")[1], **body)
        if path.endswith("events/"):
            return dispatch.heartbeat(**kw)
        if path.endswith("query/"):
            return dispatch.live_query(**kw)
        assert path.endswith("finish/")
        return dispatch.finish(**kw)

    def simulated_seller(job, step, query):
        assert job["request"]["action"] == api.LIVE
        wire = job["request"]["snapshot"]
        assert len(wire["rows"]) == 266
        assert all(r["price"] == "190.00" and r["sku_quantity"] == 5 for r in wire["rows"])
        for code in api.LIVE_STEPS[1:7]:
            step(code)
        assert query("lookup") == {"hits":[]}
        step("BEFORE_SUBMIT")
        calls.append(job["task_id"])
        # A slow post-submit lookup must not revalidate the original empty slot.
        adapter.Task.objects.filter(pk=task.pk).update(prepared_at=timezone.now()-timedelta(minutes=6))
        if unknown:
            raise TimeoutError
        start = timezone.datetime.fromisoformat(wire["slot"]["start"]).replace(tzinfo=None)
        monkeypatch.setattr(tasks, "scheduled_activities",
                            lambda client: [(start, start+timedelta(hours=6), "NOT_START", "902")])
        assert query("lookup")["hits"][0]["id"] == "902"
        detail = dict(id="902", status="NOT_START", period_start_time=str(start),
                      period_end_time=str(start+timedelta(hours=6)), sku_model_list=wire["rows"])
        monkeypatch.setattr(tasks.LazadaReadonlyClient, "_request", lambda *args: dict(success=True, data=detail))
        return query("detail", "902")["id"]

    preview_v2.run(post, threading.Event(), lambda: None, Mock(), None, execute_live=simulated_seller)
    task.refresh_from_db()
    assert calls == [task.rpa_task] and task.receipt_id
    if unknown:
        assert task.state == "manual_required" and task.reason == "RESULT_UNKNOWN"
        with pytest.raises(plans.Conflict):
            batches.create_batch(joint.user, dict(data, request_id=str(uuid4())))
    else:
        assert task.state == "passed" and task.snapshot["activity_id"] == "902"
