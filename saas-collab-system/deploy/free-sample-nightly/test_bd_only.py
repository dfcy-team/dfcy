from collections import Counter
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import textwrap
import unittest
from unittest.mock import MagicMock, patch

import bd_only
from bd_only import INSERT, PROTECT


class Candidate(unittest.TestCase):
    def test_upgrade_replaces_both_blocks_without_overwriting_source(self):
        runner = (b"def scan():\n" + bd_only.PENDING_831 + b"    for sale in recent:\n"
                  + bd_only.SELECT + b"\n            pass\n"
                  + b"def create():\n    if not planned:\n" + INSERT.splitlines(keepends=True)[0]
                  + b"        return 'old', None\n" + bd_only.ANCHOR)
        with tempfile.TemporaryDirectory() as folder:
            source, module, target = (Path(folder) / name for name in ("runner", "module", "candidate"))
            source.write_bytes(runner)
            module.write_bytes(b"# fixture\n")
            with patch.multiple(bd_only, BD_831=hashlib.sha256(runner).hexdigest(),
                                MODULES={"sample_reconcile.py": hashlib.sha256(module.read_bytes()).hexdigest()}):
                bd_only.prepare(source, module, target)
                self.assertEqual(source.read_bytes(), runner)
                self.assertEqual(target.read_bytes().count(bd_only.PENDING), 1)
                self.assertEqual(target.read_bytes().count(INSERT), 1)
                self.assertNotIn(b"return 'old'", target.read_bytes())
                with self.assertRaises(FileExistsError):
                    bd_only.prepare(source, module, target)
                source.write_bytes(runner + b"# drift\n")
                with self.assertRaises(ValueError):
                    bd_only.prepare(source, module, Path(folder) / "unexpected")


class Nightly(unittest.TestCase):
    def run_case(self, count=1, apply=True, verified="refreshed_bd", exact=False, product="p",
                 status="pending", deadline=44, mixed=False, **changes):
        row = Obj(pk=4, owner_id=5, status=status, shipped_at=None, outreach_task_id=3, video_deadline_at=deadline,
                  items=MagicMock(), is_deleted=False, source="manual", link_type="DRJL",
                  influencer_id=10, external_product_id=product, sample_sent_at=-86400)
        row.items.all.return_value = [Obj(**dict(dict(quantity=1, warehouse_id=7,
                                                      sku_id=None, requested_sku=None), **changes))]
        query = MagicMock()
        query.filter.return_value.order_by.return_value = [row] * count
        module = MagicMock()
        module.reconcile_verified.return_value = verified
        module._bd_deadline.return_value = 44
        facts = (5, 3, None, -86400, deadline, None)
        env = dict(Counter=Counter, sample_query=query, SampleFulfillment=MagicMock(),
                   bd_facts=MagicMock(return_value=facts), verify_bd=MagicMock(),
                   matches=[row]*count if exact else [],
                   tenant=1, store=2, creator=Obj(handle="creator", pk=10), owner=Obj(pk=6),
                   warehouse=Obj(pk=7), checked=[({"quantity": 1, "sku": "WH-A"}, Obj(pk=8))],
                   row=dict(product="p", warehouse_source=True, quantity=1, order="order"),
                   sent_at=1, shipped_at=2, apply=apply)
        if mixed:
            row.items.all.return_value.append(Obj(quantity=1, warehouse_id=7, sku_id=9, requested_sku="WH-B"))
            env["checked"].append(({"quantity": 1, "sku": "WH-B"}, Obj(pk=9)))
            env["row"]["quantity"] = 2
        body = textwrap.indent(textwrap.dedent(INSERT.decode()), "    ")
        with patch.dict("sys.modules", {"apps.influencers.sample_reconcile": module}):
            exec("def check():\n" + body + "    return 'original',None", env)
            result = env["check"]()[0]
        if exact:
            query.filter.assert_not_called()
        else:
            self.assertEqual(set(query.filter.call_args.kwargs), {
                "tenant", "store", "influencer", "external_product_id", "is_deleted",
                "sample_order_no", "source", "link_type", "status__in"})
            self.assertIn(status, query.filter.call_args.kwargs["status__in"])
        if apply and result == "refreshed_bd":
            env["verify_bd"].assert_called_once_with(row, facts[:4] + (44, None), "order", "shipped", 2)
        else:
            env["verify_bd"].assert_not_called()
        return result, module.reconcile_verified

    def test_cross_day_and_order_precedence(self):
        self.assertEqual(self.run_case()[1].call_args.kwargs["sent_at"], -86400)
        self.assertEqual(self.run_case(exact=True)[1].call_args.kwargs["sent_at"], 1)
        for args in (dict(count=2), dict(product="other")):
            self.run_case(exact=True, **args)[1].assert_not_called()

    def test_typed_sku_needs_matching_order_and_outbound_code(self):
        self.assertEqual(self.run_case(exact=True, deadline=None)[0], "refreshed_bd")
        self.assertEqual(self.run_case(exact=True, requested_sku=" wh-a ")[0], "refreshed_bd")
        for exact, sku in [(False, "WH-A"), (True, "WH-B")]:
            result, call = self.run_case(exact=exact, requested_sku=sku)
            self.assertEqual(result, "sample_conflict")
            call.assert_not_called()

    def test_mixed_sku_lines_must_match_independently(self):
        self.assertEqual(self.run_case(exact=True, requested_sku="WH-A", mixed=True)[0], "refreshed_bd")
        for exact, typed in [(True, "WH-B"), (False, "WH-A"), (True, None)]:
            result, call = self.run_case(exact=exact, requested_sku=typed, mixed=True)
            self.assertEqual(result, "sample_conflict")
            call.assert_not_called()

    def test_no_match_preserves_creation(self):
        self.assertEqual(self.run_case(0)[0], "original")

    def test_later_status_never_falls_through_to_new_import(self):
        for status in ("shipped", "delivered", "published", "completed", "overdue", "live_creator"):
            result, call = self.run_case(status=status)
            self.assertEqual(result, "ambiguous_sample")
            call.assert_not_called()

    def test_ambiguous_or_conflicting_never_creates(self):
        for options in (dict(count=2), dict(quantity=2), dict(warehouse_id=9), dict(sku_id=99)):
            result, call = self.run_case(**options)
            self.assertIn(result, ("ambiguous_sample", "sample_conflict"))
            call.assert_not_called()

    def test_verified_and_preview(self):
        self.assertEqual(self.run_case(sku_id=8)[0], "refreshed_bd")
        result, call = self.run_case(apply=False, verified="would_refresh_bd")
        self.assertEqual(result, "would_refresh_bd")
        self.assertFalse(call.call_args.kwargs["apply"])
        self.assertEqual(self.run_case(verified=None)[0], "sample_conflict")


class Readback(unittest.TestCase):
    def setUp(self):
        self.sample = Obj(pk=1, owner_id=5, tenant_id=2, influencer_id=3, store_id=4,
                          outreach_task_id=6, outreach_target_id=7, sample_sent_at=11,
                          video_deadline_at=55, finalized_at=44, source="manual", link_type="DRJL",
                          type_no="T", external_product_id="p", status="completed", shipped_at=22,
                          sample_order_no="order", is_deleted=False, refresh_from_db=MagicMock())
        self.models = MagicMock()
        modules = patch.dict("sys.modules", {"apps.influencers.models": self.models})
        modules.start()
        self.addCleanup(modules.stop)
        self.snap = self.models.BdSampleAttributionSnapshot.objects.select_for_update().get
        self.snap.return_value.pk = 8
        self.videos = self.models.VideoResult.objects.select_for_update().filter().order_by().values_list
        self.videos.return_value = [(9, 6)]
        self.count = self.models.SampleFulfillment.objects.filter().count
        self.count.return_value = 1
        env = {"SampleFulfillment": self.models.SampleFulfillment}
        exec(PROTECT.decode(), env)
        self.verify = env["verify_bd"]
        self.args = (self.sample, env["bd_facts"](self.sample), "order", "completed", 22)

    def test_cost_can_change_without_changing_attribution(self):
        self.sample.calculated_cost = 42
        self.verify(*self.args)
        self.snap.assert_called_with(tenant_id=2, fulfillment_id=1, owner_id=5, influencer_id=3, store_id=4)

    def test_reject_regression_or_reassignment(self):
        for key, value in dict(status="shipped", owner_id=90, video_deadline_at=77, finalized_at=None,
                               sample_sent_at=88, outreach_task_id=None, sample_order_no="other").items():
            with self.subTest(field=key), patch.object(self.sample, key, value), self.assertRaises(ValueError):
                self.verify(*self.args)

    def test_reject_lost_video_replaced_snapshot_or_duplicate_order(self):
        for obj, attr, change in ((self.videos, "return_value", []), (self.snap.return_value, "pk", 40),
                                  (self.count, "return_value", 2)):
            with patch.object(obj, attr, change), self.assertRaises(ValueError):
                self.verify(*self.args)
