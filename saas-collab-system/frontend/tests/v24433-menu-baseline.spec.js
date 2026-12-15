import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import menuV542 from './fixtures/menu-v542-baseline.json';
import { canAccessPath, canAccessWarehouseExceptions, filterMenuItems, filterSidebarMenuItems, flattenMenuItems, menuItems } from '../src/router/menu';

describe('current deployment menu baseline', () => {
  it('preserves every V542 menu object and order except the V544 configuration and the two registered additions', () => {
    const cloned = JSON.parse(JSON.stringify(menuItems));
    const inventory = cloned.find(item => item.label === '库存管理');
    expect(inventory.permissions).toEqual(['sales_management.view', 'alerts.view', 'replenishment.view', 'products.cost.view']);
    inventory.permissions = inventory.permissions.filter(permission => permission !== 'products.cost.view');
    inventory.children.find(item => item.path === '/inventory/warehouse-details').label = '仓库库存明细查询';
    const exchange = flattenMenuItems(cloned).find(item => item.path === '/sales/pre-shipment-adjustments');
    delete exchange.menuPermissionStatus;
    inventory.children = inventory.children.filter(item => item.path !== '/inventory/cost-ledger');
    const ads = cloned.find(item => item.label === '营销管理').children.find(item => item.label === '广告管理');
    const lazada = ads.children.find(item => item.label === 'Lazada广告');
    expect(lazada.children.map(item => item.path)).toEqual([
      '/marketing/advertising/lazada/overview', '/marketing/advertising/lazada/performance'
    ]);
    ads.children = ads.children.filter(item => item !== lazada);
    const system = cloned.find(item => item.label === '系统管理');
    system.children = system.children.filter(item => item.path !== '/system/automation-tasks');
    expect(system.children.filter(item => item.path === '/system/issue-tracking')).toEqual([
      { path: '/system/issue-tracking', label: '事件跟踪配置', permissions: ['issue_tracking.configure'], menuPermissions: ['menu.system.issue_tracking.view'] }
    ]);
    system.children = system.children.filter(item => item.path !== '/system/issue-tracking');
    const expected = JSON.parse(JSON.stringify(menuV542));
    expected.find(item => item.label === '库存管理').children.find(item => item.path === '/inventory/warehouse-details').label = '仓库库存明细查询';
    expect(cloned).toEqual(expected);
    expect(flattenMenuItems(menuItems).some(item => item.path === '/issue-tracking')).toBe(false);
  });

  it('consolidates inventory menus without granting access to the other inventory view', () => {
    const category = 'menu.sales_management.category_inventory.view';
    const warehouse = 'menu.sales_management.warehouse_details.view';
    const user = (menu, actions) => ({ user_type: 'internal', menu_permission_codes: [menu], action_permission_codes: actions });
    const categoryUser = user(category, ['sales_management.skus.view']);
    const warehouseUser = user(warehouse, ['sales_management.view']);
    for (const actor of [categoryUser, warehouseUser]) {
      const links = flattenMenuItems(filterSidebarMenuItems(actor)).map(item => item.path);
      expect(links).toContain('/inventory/warehouse-details');
      expect(links).not.toContain('/inventory/category-query');
      expect(canAccessPath(actor, '/inventory/warehouse-details')).toBe(true);
    }
    expect(canAccessWarehouseExceptions(categoryUser)).toBe(false);
    expect(canAccessPath(warehouseUser, '/inventory/category-query')).toBe(false);
  });

  it('keeps the approved top-level order and exposes the reorganized workspaces', () => {
    expect(menuItems.map((item) => item.label)).toEqual([
      '工作台', '基础档案', '产品开发', '供应链协同', '库存管理', '全球刊登', '销售管理', '营销管理', '达人管理',
      '财务中心', '经营分析', '经营决策', '报表中心', '流程协同', 'RPA协同', '授权中心', '系统管理',
      '治理与试点'
    ]);

    const inventory = menuItems.find((item) => item.label === '库存管理');
    expect(inventory).toMatchObject({ internal: true, permissions: ['sales_management.view', 'alerts.view', 'replenishment.view', 'products.cost.view'] });
    expect(inventory.children.filter((item) => item.path !== '/inventory/cost-ledger').map((item) => item.label)).toEqual(['库存工作台', '仓库库存明细查询', '分类库存查询', '出入库明细', '库存预警', '补货建议']);

    const development = menuItems.find((item) => item.label === '产品开发');
    expect(development.children.map((item) => item.label)).toEqual([
      '新品市调', '选品提报', '需求审核', '开发项目', '开发产品档案', '成本核算', '销售数据', '选品复盘', '效能看板'
    ]);

    const supplyChain = menuItems.find((item) => item.label === '供应链协同');
    expect(supplyChain.children.map((item) => item.label)).toEqual([
      '供应链驾驶舱', '采购协同', '供应商发货单', '集货发运与入库', '费用与结算', '供应商订单通知', '供应链设置'
    ]);

    const listings = menuItems.find((item) => item.label === '全球刊登');
    expect(listings.children.map((item) => item.label)).toEqual([
      '全球刊登工作台', '刊登任务', '在线商品', '平台类目映射', '商品属性映射', '刊登日志', '刊登异常', '刊登资料', '刊登模板'
    ]);

    const sales = menuItems.find((item) => item.label === '销售管理');
    expect(sales).toMatchObject({ internal: true, showWhenChildAccessible: true });
    expect(sales.children[1]).toMatchObject({ path: '/sales-management/realtime-board', label: '实时数据大屏', permissions: ['sales_management.view'] });
    expect(canAccessPath({ user_type: 'external', permissions: ['sales_management.view'] }, sales.children[1].path)).toBe(false);
    expect(sales.permissions).toEqual(expect.arrayContaining([
      'sales_management.view', 'sales_management.orders.view', 'sales_management.returns.view',
      'sales_management.stores.view', 'sales_management.skus.view', 'sales_management.export',
      'sales_management.data_quality.view', 'sales_management.sync.view'
    ]));
    expect(sales.children.at(-1)).toMatchObject({ path: '/pricing/prices', label: '价格中心', internal: true });

    const api = menuItems.find((item) => item.label === '授权中心');
    expect(api.permissions).toEqual(expect.arrayContaining([
      'integrations.view', 'integrations.store.view', 'integrations.audit.view', 'integrations.config.view',
      'config.system.manage', 'masterdata.view'
    ]));
    expect(api.children.map((item) => item.path)).toEqual(expect.arrayContaining([
      '/master-data/platforms', '/integrations/configs', '/integrations/sync-runs'
    ]));
    expect(menuItems.find((item) => item.label === '基础档案').children.map((item) => item.path)).toContain('/integrations/platform-sites');
    expect(menuItems.find((item) => item.label === '系统管理').children.map((item) => item.path)).toContain('/integrations/production-settings');

    const system = menuItems.find((item) => item.label === '系统管理');
    expect(system).toBeTruthy();
    const demoSync = system.children.filter((item) => item.path === '/system/demo-data-sync');
    expect(demoSync).toHaveLength(1);
    expect(demoSync[0]).toMatchObject({
      label: '开发环境数据同步',
      permissions: ['system.demo_sync.view'],
      menuPermissions: ['menu.system.demo_data_sync.view'],
      userTypes: ['internal'],
    });
    expect(canAccessPath({ user_type: 'external', permissions: ['system.demo_sync.view'] }, '/system/demo-data-sync')).toBe(false);
    expect(menuItems.some((item) => item.label === '系统治理')).toBe(false);
    expect(menuItems.some((item) => item.label === '业务协同')).toBe(false);
    // V2.44.62 adds the superuser-only tenant administration entry inside
    // system management; all other baseline entries remain unchanged.
    // V2.44.67 consolidates the two mapping menus and the duplicate store
    // archive entry into the two foundation pages.
    // Four aggregate governance/pilot centers replace eight legacy menu
    // entries; supply-chain navigation now exposes only the V2 workspaces.
    expect(flattenMenuItems(menuItems).filter((item) => !['/inventory/cost-ledger', '/system/automation-tasks', '/marketing/advertising/lazada/overview', '/marketing/advertising/lazada/performance'].includes(item.path))).toHaveLength(134);
    expect(menuItems.find(item => item.label === '达人管理').children.filter(item => item.path === '/influencers/requirements')).toHaveLength(1);
  });

  it('keeps migrated and global-listing routes in one menu with the API entries routable', () => {
    const flatItems = flattenMenuItems(menuItems);
    const parentFor = (route) => menuItems.find((item) => item.children?.some((child) => child.path === route))?.label;
    const migratedParents = { '/products/research': '产品开发', '/pricing/prices': '销售管理' };
    for (const [route, parent] of Object.entries(migratedParents)) {
      expect(flatItems.filter((item) => item.path === route), route).toHaveLength(1);
      expect(parentFor(route), route).toBe(parent);
    }
    for (const route of [
      '/listings/workbench', '/listings/tasks', '/listings/online-products', '/listings/category-mappings',
      '/listings/attribute-mappings', '/listings/logs', '/listings/exceptions', '/listings/sites', '/listings/templates',
      '/integrations/production-settings'
    ]) {
      expect(flatItems.filter((item) => item.path === route), route).toHaveLength(1);
    }
    const internal = { user_type: 'internal', permissions: ['supply.v2.view', 'purchasing.orders.view', 'suppliers.performance.view'] };
    for (const route of ['/purchasing/orders', '/suppliers/performance', '/supply-chain/consolidations', '/supply-chain/shipments']) {
      expect(flatItems.some((item) => item.path === route), route).toBe(false);
      expect(canAccessPath(internal, route), route).toBe(false);
    }
  });

  it('removes the retired supply-chain routes while preserving the supplier portal', () => {
    const router = fs.readFileSync(path.resolve(process.cwd(), 'src/router/index.js'), 'utf8');
    for (const route of [
      "path: 'purchasing/orders'", "path: 'purchasing/orders/:id'", "path: 'supply-chain/consolidations'",
      "path: 'supply-chain/shipments'", "path: 'suppliers/performance'", "path: 'suppliers/performance/list'",
      "path: 'suppliers/performance/:supplierId'"
    ]) expect(router).not.toContain(route);
    expect(router).toContain("path: 'suppliers/tasks', component: SupplierTaskList");
    expect(router).toContain("path: 'suppliers/shipments', component: SupplierShipmentList");
    expect(router).toContain("path: 'orders', component: SupplierOrdersV2");
    expect(router).toContain("path: 'shipments', component: SupplyShipmentsV2, props: { supplier: true }");
  });

  it('keeps the internal price-center entry visible without sales permissions', () => {
    const internalPriceOnly = { user_type: 'internal', is_superuser: false, permissions: [] };
    const internalPaths = flattenMenuItems(filterMenuItems(internalPriceOnly)).map((item) => item.path);
    expect(internalPaths).toContain('/pricing/prices');
    expect(internalPaths).not.toContain('/sales-management/overview');

    const externalPaths = flattenMenuItems(filterMenuItems({
      user_type: 'external', is_superuser: false, permissions: []
    })).map((item) => item.path);
    expect(externalPaths).not.toContain('/pricing/prices');
  });

  it('exposes governance and pilot as four aggregate centers while keeping detail routes routable', () => {
    const governance = menuItems.find((item) => item.label === '治理与试点');
    expect(governance).toMatchObject({ internal: true });
    expect(governance.children.map(({ label, path }) => ({ label, path }))).toEqual([
      { label: '治理中心', path: '/governance' },
      { label: '验证中心', path: '/pilot/validation' },
      { label: '发布中心', path: '/pilot/releases' },
      { label: '运维控制台', path: '/pilot/control-room' }
    ]);
    const flatItems = flattenMenuItems(menuItems);
    for (const route of ['/governance', '/pilot/validation', '/pilot/releases', '/pilot/control-room']) {
      expect(flatItems.filter((item) => item.path === route), route).toHaveLength(1);
    }
    expect(menuItems.some((item) => item.label === '系统治理')).toBe(false);
    expect(flatItems.filter((item) => !['/inventory/cost-ledger', '/system/automation-tasks', '/marketing/advertising/lazada/overview', '/marketing/advertising/lazada/performance'].includes(item.path))).toHaveLength(134);
  });

  it('keeps the current dark desktop and mobile navigation palette', () => {
    const layout = fs.readFileSync(path.resolve(process.cwd(), 'src/layouts/MainLayout.vue'), 'utf8');
    for (const color of ['#171e2d', '#1e293b', '#232d3f', '#3b4960', '#cbd5e1', '#f8fafc']) {
      expect(layout).toContain(color);
    }
    expect(layout).toContain('class="navigation-surface"');
    expect(layout).toContain('class="navigation-drawer"');
    expect(layout).toContain(':global(.navigation-drawer .el-drawer__body)');
  });
});
