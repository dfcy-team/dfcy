import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import router from '../src/router';
import { hasRouteCapability, menuItems } from '../src/router/menu';

const inventoryRoutes = [
  ['/inventory/workbench', 'InventoryWorkbench'],
  ['/inventory/settings', 'InventorySettings'],
  ['/inventory/warehouse-details', 'WarehouseInventoryDetails'],
  ['/inventory/movements', 'InventoryMovements'],
  ['/inventory/operations', 'InventoryOperations'],
  ['/decision/inventory/alerts', 'InventoryAlertList'],
  ['/decision/inventory/replenishment', 'ReplenishmentSuggestionList']
];

const decisionRoutes = [
  ['/decision/lifecycle/reviews', 'LifecycleReviewList'],
  ['/decision/lifecycle/history', 'LifecycleReviewHistory'],
  ['/decision/lifecycle/clearance-requests', 'ClearanceRequestList'],
  ['/decision/alerts/business', 'BusinessAlertList']
];

describe('Vue decision routing', () => {
  it('keeps every decision submenu inside the host Vue workspace', () => {
    const decision = menuItems.find((item) => item.label === '经营决策');
    expect(decision.children.map((item) => item.path)).toEqual(decisionRoutes.map(([path]) => path));
    expect(decision.children.every((item) => item.external !== true)).toBe(true);

    for (const [path] of decisionRoutes) {
      expect(router.resolve(path).matched.length, path).toBeGreaterThan(0);
      expect(hasRouteCapability(path), path).toBe(true);
    }
  });

  it('places inventory alerts and replenishment under the dedicated inventory menu', () => {
    const inventory = menuItems.find((item) => item.label === '库存管理');
    const visibleInventoryPaths = inventory.children.filter((item) => !item.sidebarHidden).map((item) => item.path);
    expect(visibleInventoryPaths.filter((path) => path !== '/inventory/cost-ledger' && path !== '/inventory/age-turnover')).toEqual(inventoryRoutes.map(([path]) => path));
    expect(visibleInventoryPaths).toContain('/inventory/cost-ledger');
    expect(visibleInventoryPaths[1]).toBe('/inventory/age-turnover');
    expect(inventory.permissions).toEqual(['sales_management.view', 'alerts.view', 'replenishment.view', 'products.cost.view', 'inventory.settings.manage']);

    for (const [path] of inventoryRoutes) {
      expect(router.resolve(path).matched.length, path).toBeGreaterThan(0);
      expect(hasRouteCapability(path), path).toBe(true);
    }
  });

  it('maps decision paths directly to the existing Vue pages', () => {
    const source = readFileSync(resolve(process.cwd(), 'src/router/index.js'), 'utf8');
    for (const [path, component] of [...inventoryRoutes, ...decisionRoutes]) {
      expect(source).toContain(`path: '${path.slice(1)}'`);
      if (path === '/inventory/workbench') expect(source).toContain("path: 'inventory/workbench', component: () => import('../views/inventory/InventoryDashboard.vue')");
    }
    expect(source).toContain("{ path: 'inventory/category-query', redirect:");
    expect(source).not.toContain('DecisionEmbeddedPage');
    expect(source).not.toContain('/decision-app');
  });
});
