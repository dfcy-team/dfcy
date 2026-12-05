import unittest
from apps.sales_management.inventory_dashboard_scope import (
    InventoryDashboardScopeDenied, assert_actor_scope, normalize_scope, scope_fingerprint,
)


class ScopeContractTests(unittest.TestCase):
    def scope(self, **kw):
        values = dict(tenant_id=1, user_id=10, membership_id=20,
                      warehouse_ids=[3], country_codes=['PH'], platforms=['shopee'])
        values.update(kw)
        return normalize_scope(**values)

    def test_stable_fingerprint_and_identity_binding(self):
        a = self.scope(warehouse_ids=[3, 3])
        b = self.scope(warehouse_ids=[3])
        self.assertEqual(scope_fingerprint(a), scope_fingerprint(b))
        self.assertEqual(len(assert_actor_scope(a, tenant_id=1, user_id=10, membership_id=20)), 64)
        with self.assertRaises(InventoryDashboardScopeDenied):
            assert_actor_scope(a, tenant_id=1, user_id=11, membership_id=20)

    def test_menu_only_scope_requires_real_dimensions(self):
        self.assertEqual(self.scope()['warehouse_ids'], [3])
        with self.assertRaises(InventoryDashboardScopeDenied):
            self.scope(warehouse_ids=[])

    def test_cross_user_scope_changes_fingerprint(self):
        self.assertNotEqual(scope_fingerprint(self.scope()), scope_fingerprint(self.scope(user_id=11)))
        self.assertNotEqual(scope_fingerprint(self.scope()), scope_fingerprint(self.scope(platforms=['lazada'])))


if __name__ == '__main__':
    unittest.main()
