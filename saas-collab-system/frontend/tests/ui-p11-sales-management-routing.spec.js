import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import router from '../src/router';
import { canAccessPath, filterMenuItems, filterSidebarMenuItems, flattenMenuItems, menuItems, menuPermissionRegistry, routeCapabilities } from '../src/router/menu';

const read = (path) => readFileSync(resolve(process.cwd(), path), 'utf8');

const salesRoutes = [
  '/sales-management/overview',
  '/sales-management/realtime-board',
  '/sales-management/orders',
  '/sales-management/operating-orders',
  '/sales/pre-shipment-adjustments',
  '/sales/special-order-registrations',
  '/sales-management/returns',
  '/sales-management/stores',
  '/sales-management/skus',
  '/sales-management/exports',
  '/sales-management/data-quality'
];

const salesPermissions = [
  'sales_management.view',
  'sales_management.orders.view',
  'sales_management.operating_orders.view',
  'sales_management.returns.view',
  'sales_management.stores.view',
  'sales_management.skus.view',
  'sales_management.export',
  'sales_management.data_quality.view',
  'sales_management.sync.view',
  'sales_management.exchange.view',
  'sales_management.promotion.view'
];

describe('sales management routing contract', () => {
  it('keeps the board discoverable when its grant is independent of the workbench', () => {
    const user = { user_type: 'internal', permissions: [], action_permission_codes: [], menu_permission_codes: ['menu.sales_management.sales_management_realtime_board.view'] };
    expect(canAccessPath(user, '/sales-management/overview')).toBe(false);
    expect(canAccessPath(user, '/sales-management/realtime-board')).toBe(true);
    expect(flattenMenuItems(filterSidebarMenuItems(user)).map(row => row.path)).toContain('/sales-management/realtime-board');
  });
  it('registers sales fact routes and the two internal registration routes', () => {
    for (const path of salesRoutes) {
      expect(router.resolve(path).matched.length, path).toBeGreaterThan(0);
      expect(routeCapabilities.find((item) => item.path === path), path).toBeTruthy();
    }
    expect(read('src/router/index.js')).not.toContain("path: 'analytics/sales', component: SalesOverview");
  });

  it('keeps the approved top-level order after removing业务协同', () => {
    const labels = menuItems.map((item) => item.label);
    expect(labels).toEqual([
      '工作台', '基础档案', '产品开发', '供应链协同', '库存管理', '全球刊登', '销售管理', '营销管理', '达人管理',
      '财务中心', '经营分析', '经营决策', '报表中心', '流程协同', 'RPA协同', '授权中心', '系统管理', '治理与试点'
    ]);
    expect(labels).not.toContain('业务协同');
    expect(labels.indexOf('销售管理')).toBe(labels.indexOf('全球刊登') + 1);
    expect(labels.indexOf('营销管理')).toBe(labels.indexOf('销售管理') + 1);
    expect(labels.indexOf('达人管理')).toBe(labels.indexOf('营销管理') + 1);
    const salesMenu = menuItems.find((item) => item.label === '销售管理');
    expect(salesMenu.internal).toBe(true);
    expect(salesMenu.showWhenChildAccessible).toBe(true);
    expect(salesMenu.children.map((item) => item.path)).toEqual([
      ...salesRoutes.filter((path) => path !== '/sales-management/data-quality'), '/pricing/prices'
    ]);
    expect([...new Set(salesMenu.permissions)].sort()).toEqual([...salesPermissions].sort());
    expect(salesMenu.children.at(-1)).toMatchObject({ label: '价格中心', internal: true });
  });

  it('filters each sales route by its exact internal permission and denies external users', () => {
    const viewer = { user_type: 'internal', permissions: ['sales_management.orders.view'] };
    const paths = flattenMenuItems(filterMenuItems(viewer)).map((item) => item.path);
    expect(paths.filter((path) => path.startsWith('/sales-management/'))).toEqual(['/sales-management/orders']);
    expect(paths).toContain('/pricing/prices');
    expect(canAccessPath(viewer, '/sales-management/orders')).toBe(true);
    expect(canAccessPath(viewer, '/sales-management/returns')).toBe(false);
    expect(canAccessPath({ ...viewer, user_type: 'external' }, '/sales-management/orders')).toBe(false);
  });

  it('includes operating demand in the authorized sales sidebar', () => {
    const viewer = { user_type: 'internal', permissions: salesPermissions };
    const authorizedPaths = flattenMenuItems(filterMenuItems(viewer)).map((item) => item.path);
    const sidebarSales = (filterSidebarMenuItems(viewer)
      .find((item) => item.label === '销售管理')?.children || [])
      .filter((item) => item.path.startsWith('/sales-management/'));
    expect(authorizedPaths).toEqual(expect.arrayContaining(salesRoutes.filter(path => path !== '/sales/pre-shipment-adjustments')));
    expect(authorizedPaths).not.toContain('/sales/pre-shipment-adjustments');
    const exchange = menuPermissionRegistry.find(item => item.code === 'menu.sales_management.sales_pre_shipment_adjustments.view');
    expect(exchange).toMatchObject({ metadata: { status: 'inactive', path: '/sales/pre-shipment-adjustments' } });
    for (const actor of [viewer, { ...viewer, is_superuser: true }]) {
      expect(canAccessPath(actor, exchange.metadata.path)).toBe(false);
      expect(flattenMenuItems(filterSidebarMenuItems(actor)).some(item => item.path === exchange.metadata.path)).toBe(false);
    }
    expect(sidebarSales.map((item) => item.label)).toEqual([
      '销售工作台', '实时数据大屏', '销售订单', '运营订货单', '订单售后', '销售明细导出'
    ]);
    expect(sidebarSales).toHaveLength(6);
    expect(canAccessPath(viewer, '/sales-management/realtime-board')).toBe(true);
    const apiMenu = filterSidebarMenuItems(viewer).find((item) => item.label === '授权中心');
    expect(apiMenu?.children.map((item) => item.path)).toContain('/sales-management/data-quality');
    expect(flattenMenuItems(filterSidebarMenuItems(viewer)).find((item) => item.path === '/pricing/prices')?.label)
      .toBe('价格中心');
    expect(canAccessPath(viewer, '/sales-management/stores')).toBe(true);
    expect(canAccessPath(viewer, '/sales-management/skus')).toBe(true);
    expect(canAccessPath({ ...viewer, permissions: [] }, '/sales-management/stores')).toBe(false);
  });

  it('authorizes operating demand independently from customer sales and procurement', () => {
    const path = '/sales-management/operating-orders';
    const operator = { user_type: 'internal', permissions: ['sales_management.operating_orders.view'] };
    expect(canAccessPath(operator, path)).toBe(true);
    expect(canAccessPath(operator, '/sales-management/orders')).toBe(false);
    expect(canAccessPath({ user_type: 'internal', permissions: ['supply.v2.view'] }, path)).toBe(false);
    expect(canAccessPath({ ...operator, user_type: 'external' }, path)).toBe(false);
  });

  it('shows the internal price center without sales permission and hides it externally', () => {
    const internalPaths = flattenMenuItems(filterMenuItems({ user_type: 'internal', permissions: [] }))
      .map((item) => item.path);
    expect(internalPaths).toContain('/pricing/prices');
    expect(internalPaths).not.toContain('/sales-management/overview');

    const externalPaths = flattenMenuItems(filterMenuItems({ user_type: 'external', permissions: [] }))
      .map((item) => item.path);
    expect(externalPaths).not.toContain('/pricing/prices');
  });

  it('keeps current entries under their owning parent and hides retired supply links', () => {
    const visibleChildren = (user, parentLabel) => {
      const parent = filterMenuItems(user).find((item) => item.label === parentLabel);
      return parent?.children.map((item) => item.path) || [];
    };

    expect(visibleChildren({ user_type: 'internal', permissions: ['products.research.view'] }, '产品开发'))
      .toContain('/products/research');
    const supplyPaths = visibleChildren({ user_type: 'internal', permissions: ['supply.v2.view'] }, '供应链协同');
    expect(supplyPaths).toContain('/supply-chain/purchase-orders');
    expect(supplyPaths).not.toContain('/purchasing/orders');
    expect(supplyPaths).not.toContain('/suppliers/performance');

    const internalWithoutSalesPermission = { user_type: 'internal', permissions: [] };
    expect(visibleChildren(internalWithoutSalesPermission, '销售管理')).toContain('/pricing/prices');
    expect(visibleChildren({ user_type: 'internal', permissions: ['sales_management.data_quality.view'] }, '授权中心'))
      .toContain('/sales-management/data-quality');
    expect(visibleChildren({ user_type: 'external', permissions: [] }, '销售管理')).toEqual([]);
  });

  it('keeps the role increment inside system management without changing sales ownership', () => {
    const systemMenu = menuItems.find((item) => item.label === '系统管理');
    expect(systemMenu?.children.map((item) => item.path)).toContain('/system/tenants');
    expect(routeCapabilities.find((item) => item.path === '/system/tenants')).toMatchObject({
      superuserOnly: true,
      userTypes: ['internal']
    });
    const salesChildren = menuItems.find((item) => item.label === '销售管理')?.children || [];
    expect(salesChildren.map((item) => item.path)).toEqual([
      ...salesRoutes.filter((path) => path !== '/sales-management/data-quality'), '/pricing/prices'
    ]);
    expect(salesChildren.map((item) => item.path)).not.toContain('/sales-management/data-quality');
  });
});
