from collections import Counter
from types import SimpleNamespace as Obj
import textwrap
import unittest
from unittest.mock import MagicMock, patch

from bd_only import INSERT


class Nightly(unittest.TestCase):
    def run_case(self, count=1, apply=True, verified="refreshed_bd", exact=False, product="p", **changes):
        row = Obj(pk=4, owner_id=5, status="pending", shipped_at=None, outreach_task_id=3,
                  items=MagicMock(), is_deleted=False, source="manual", link_type="DRJL",
                  influencer_id=10, external_product_id=product, sample_sent_at=-86400)
        row.items.all.return_value = [Obj(**dict(dict(quantity=1, warehouse_id=7,
                                                      sku_id=None, requested_sku=None), **changes))]
        query = MagicMock()
        query.filter.return_value.order_by.return_value = [row] * count
        module = MagicMock()
        module.reconcile_verified.return_value = verified
        env = dict(Counter=Counter, sample_query=query, SampleFulfillment=MagicMock(),
                   matches=[row]*count if exact else [],
                   tenant=1, store=2, creator=Obj(handle="creator", pk=10), owner=Obj(pk=6),
                   warehouse=Obj(pk=7), checked=[({"quantity": 1}, Obj(pk=8))],
                   row=dict(product="p", warehouse_source=True, quantity=1, order="order"),
                   sent_at=1, shipped_at=2, apply=apply)
        body = textwrap.indent(textwrap.dedent(INSERT.decode()), "    ")
        with patch.dict("sys.modules", {"apps.influencers.sample_reconcile": module}):
            exec("def check():\n" + body + "    return 'original',None", env)
            result = env["check"]()[0]
        if exact:
            query.filter.assert_not_called()
        else:
            self.assertEqual(set(query.filter.call_args.kwargs), {
                "tenant", "store", "influencer", "external_product_id", "is_deleted",
                "sample_order_no", "source", "link_type", "status"})
        return result, module.reconcile_verified

    def test_cross_day_and_order_precedence(self):
        self.assertEqual(self.run_case()[1].call_args.kwargs["sent_at"], -86400)
        self.assertEqual(self.run_case(exact=True)[1].call_args.kwargs["sent_at"], 1)
        for args in (dict(count=2), dict(product="other")):
            self.run_case(exact=True, **args)[1].assert_not_called()

    def test_no_match_preserves_creation(self):
        self.assertEqual(self.run_case(0)[0], "original")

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
