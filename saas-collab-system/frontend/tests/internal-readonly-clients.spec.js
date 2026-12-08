import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { mockCreateInternalReadonlyClient, mockInternalReadonlyClients, mockReviewInternalReadonlyClient, mockRotateInternalReadonlyCredential, mockSetInternalReadonlyClientStatus } from '../src/mock/internalReadonly';
import { internalReadonlyModules, internalReadonlyResources } from '../src/config/internalReadonlyResources';
import { menuItems } from '../src/router/menu';

const read = (file) => fs.readFileSync(path.resolve(process.cwd(), file), 'utf8');

describe('内部系统只读调用方配置', () => {
  it('使用统一后端端点并为轮换传递幂等键', () => {
    const api = read('src/api/internalReadonly.js');
    expect(api).toContain("'/api/internal/integrations/internal-api-clients/'");
    expect(api).toContain("'Idempotency-Key': idempotencyKey");
    expect(api).toContain('/status/'); expect(api).toContain('/rotate/'); expect(api).toContain('audit/');
    expect(api).toContain('/review/'); expect(api).toContain('/api/internal-readonly/v1/capabilities/');
  });

  it('创建和轮换仅在响应中返回一次性密钥，列表不泄露', () => {
    const created = mockCreateInternalReadonlyClient({ name: '测试系统', resources: ['products'] });
    expect(created.data.client_secret).toContain('only_once');
    expect(created.data.resources.products).toEqual(internalReadonlyResources.find((item) => item.code === 'products').fields);
    expect(JSON.stringify(mockInternalReadonlyClients().data.items)).not.toContain('client_secret');
    expect(mockRotateInternalReadonlyCredential(created.data.id).data.client_secret).toContain('only_once');
    expect(created.data.status).toBe('disabled');
    expect(created.data.approval_status).toBe('pending');
    expect(mockSetInternalReadonlyClientStatus(created.data.id, 'active').success).toBe(false);
    expect(mockReviewInternalReadonlyClient(created.data.id, 'approve').data.client.approval_status).toBe('approved');
    expect(mockSetInternalReadonlyClientStatus(created.data.id, 'active').success).toBe(true);
  });

  it('页面提供审核闭环并只报告实时核实的数据块可读', () => {
    const page = read('src/views/integrations/AIExternalApiSettings.vue');
    for (const text of ['新增调用系统','编辑','停用','轮换密钥','调用审计','一次性凭据','二次确认','强制只读']) expect(page).toContain(text);
    for (const field of ['name','caller_type','resources','cidrs','rate_limit','page_size','expires_at']) expect(page).toContain(field);
    expect(page).not.toContain('允许字段');
    expect(page).toContain('无需逐字段配置');
    expect(page).toContain('resources:[...form.resources]');
    expect(page).toContain('另一位管理员审核');
    expect(page).toContain('审核通过');
    expect(page).toContain('驳回');
    expect(page).toContain('readyCodes.has(r.code)');
    expect(page).toContain('无法核实业务只读 API 的实时状态');
    expect(page).toContain('@closed="oneTimeCredential=null"');
  });

  it('所列模块的数据块均可选择，并由服务端确定块内可读字段', () => {
    expect(internalReadonlyModules).toHaveLength(14);
    expect(internalReadonlyResources).toHaveLength(103);
    expect(internalReadonlyResources.map((item) => item.code)).toEqual(expect.arrayContaining([
      'products', 'product_details', 'product_mappings', 'product_costs', 'product_bundles',
      'supply_dashboard_v2',
      'platform_products', 'product_categories', 'product_attributes', 'product_colors',
      'product_specifications', 'platforms', 'country_sites', 'foundation_settings',
      'suppliers', 'stores', 'warehouses', 'purchase_orders',
      'supplier_shipments', 'sales_orders', 'sales_returns', 'inventory_snapshots', 'shipments',
      'influencers', 'outreach_tasks', 'sample_fulfillments',
      'advertising_overview', 'advertising_performance', 'advertising_reconciliation',
      'product_research', 'development_projects', 'finance_imports', 'platform_statements',
      'analytics_overview', 'lifecycle_reviews', 'basic_reports', 'approval_records', 'rpa_runs',
    ]));
    expect(internalReadonlyResources.find((item) => item.code === 'supply_dashboard_v2')).toMatchObject({
      module: 'supply_chain', label: '供应链驾驶舱', fields: ['id', 'country_id', 'updated_at'],
    });
    expect(internalReadonlyResources.every((item) => item.module && item.fields.includes('id') && item.fields.length > 1)).toBe(true);
    expect(internalReadonlyResources.every((item) =>
      (Array.isArray(item.module) ? item.module : [item.module]).every((code) =>
        internalReadonlyModules.some((module) => module.code === code)))).toBe(true);
    const counts = Object.fromEntries(internalReadonlyModules.map((module) => [module.code,
      internalReadonlyResources.filter((item) => (Array.isArray(item.module) ? item.module : [item.module]).includes(module.code)).length]));
    expect(counts).toEqual({ master_data: 18, product_development: 9, listing: 9, supply_chain: 12,
      inventory: 6, sales: 13, influencer_collaboration: 5, advertising: 4, analytics: 5,
      business_decision: 4, finance: 9, reports: 2, workflow: 3, rpa: 7 });
    // Composite screens combine existing separately granted capabilities; they
    // do not register a new machine-client resource or widen any client grant.
    // This is capability coverage, not a claim that the board calls these APIs.
    const compositeMenus = {
      '/analytics/advertising-overview': {label:'广告分析',module:'analytics',resources:{advertising_overview:'advertising'}},
      '/sales-management/realtime-board': {
        label: '实时数据大屏', module: 'sales',
        resources: { sales_overview: 'sales', store_sales: 'sales', sku_sales: 'sales',
          inventory_snapshots: 'inventory', advertising_overview: 'advertising' },
      },
    };
    for (const [route, composition] of Object.entries(compositeMenus)) {
      const matches = menuItems.flatMap(menu => menu.children || []).filter(child => child.path === route);
      expect(matches, route).toHaveLength(1);
      expect(matches[0].label).toBe(composition.label);
      for (const [code, module] of Object.entries(composition.resources)) {
        const resources = internalReadonlyResources.filter(resource => resource.code === code);
        expect(resources, code).toHaveLength(1);
        expect([resources[0].module].flat(), code).toContain(module);
      }
    }
    const movements = menuItems.find(item => item.label === '库存管理').children.find(item => item.path === '/inventory/movements');
    expect(movements).toMatchObject({ label: '出入库明细', permissions: ['sales_management.view'], allPermissions: ['supply.v2.view'] });
    expect(internalReadonlyResources.some(resource => resource.label === movements.label)).toBe(false);
    expect(internalReadonlyResources.some(resource => resource.code === 'inventory_movements' || resource.code === 'warehouse_outbound_lines')).toBe(false);
    const ready = read('../backend/apps/integrations/internal_readonly_api.py').split('READY = {')[1].split('\n}')[0];
    expect(ready).not.toMatch(/"(?:inventory_movements|warehouse_outbound_lines)":/);
    for (const module of internalReadonlyModules.filter((item) => item.code !== 'advertising')) {
      const menu = menuItems.find((item) => item.label === module.label);
      expect(menu, module.label).toBeTruthy();
      const labels = new Set(internalReadonlyResources
        .filter((item) => (Array.isArray(item.module) ? item.module : [item.module]).includes(module.code))
        .map((item) => item.label));
      // New private registrations are not enrolled in the external readonly API.
      const privateRegistrations = ['/inventory/warehouse-details', '/inventory/category-query', '/inventory/movements', '/inventory/cost-ledger', '/sales/pre-shipment-adjustments', '/sales/special-order-registrations', '/finance/gcash-refunds', '/finance/warehouse-fees', '/influencers/requirements'];
      expect(internalReadonlyResources.some(resource => resource.label === '达人模块需求反馈')).toBe(false);
      for (const child of menu.children.filter(item => !privateRegistrations.includes(item.path))) {
        if (child.path === '/workflow/payment-flows') {
          // Flow administration does not expose a machine-client read resource.
          expect(child.label).toBe('流程管理');
          expect(child.permissions).toEqual(['workflow.approvals.manage']);
          expect(internalReadonlyResources.some((resource) => resource.label === child.label)).toBe(false);
          continue;
        }
        if (child.path === '/integrations/platform-sites') {
          // Platform sites are ordinary master data, not a separately exposed internal read-only API resource.
          expect(child.label).toBe('平台站点');
          expect(child.permissions).toEqual(['masterdata.view']);
          expect(internalReadonlyResources.some((resource) => resource.label === child.label)).toBe(false);
          continue;
        }
        if (child.path === '/inventory/settings') {
          // Settings is an internal management page, not a read-only API resource.
          expect(child.menuPermissions).toEqual(['menu.inventory.settings.view']);
          expect(child.permissions).toEqual(['inventory.settings.manage']);
          continue;
        }
        if (child.path === '/inventory/operations') {
          // Registered human workspace; no new machine-client capability/grant.
          expect(child.menuPermissions).toEqual(['menu.sales_management.inventory_operations.view']);
          expect(internalReadonlyResources.some(resource => resource.code === 'inventory_operations')).toBe(false);
          continue;
        }
        if (child.path === '/inventory/age-turnover') {
          // UI report is not an externally exposed API resource.
          expect(child.menuPermissions).toEqual(['menu.sales_management.inventory_age_turnover.view']);
          expect(child.permissions).toEqual([]);
          continue;
        }
        const composition = compositeMenus[child.path];
        if (composition) {
          expect(composition.module).toBe(module.code);
          expect(child.label).toBe(composition.label);
        } else expect(labels.has(child.label), `${module.label} / ${child.label}`).toBe(true);
      }
      expect([...labels]).not.toEqual(expect.arrayContaining(['换货登记', '订单推广登记', 'GCash退款登记']));
    }
    const backendCatalog = read('../backend/apps/integrations/serializers.py')
      .split('INTERNAL_API_RESOURCE_FIELDS = {')[1].split('\n}')[0];
    const backendCodes = [...backendCatalog.matchAll(/^    "([^"]+)":/gm)].map((match) => match[1]);
    for (const file of ['readonly_sales_inventory.py', 'readonly_finance.py', 'readonly_advertising.py']) {
      backendCodes.push(...[...read(`../backend/apps/integrations/${file}`).matchAll(/^    "([^"]+)": \(/gm)].map(match => match[1]));
    }
    expect(new Set(backendCodes)).toEqual(new Set(internalReadonlyResources.map((item) => item.code)));
    const page = read('src/views/integrations/AIExternalApiSettings.vue');
    expect(page).toContain('v-for="r in availableResources"');
    expect(page).not.toContain(':disabled="r.');
    expect(page).toContain('!item.retired');
    expect(internalReadonlyResources.filter(item => item.retired).map(item => item.code).sort()).toEqual(
      ['consolidations', 'purchase_orders', 'shipments', 'supplier_performance', 'supplier_shipments']);
    const readContract = read('../backend/apps/integrations/internal_readonly_api.py').split('READY = {')[1].split('\n}')[0];
    for (const code of ['supplier_prices_v2', 'freight_companies_v2', 'supply_purchase_orders_v2', 'supply_supplier_shipments_v2', 'supply_logistics_batches_v2', 'supply_costs_v2', 'supply_notifications_v2', 'supply_number_rules_v2', 'operating_orders_v2']) {
      expect(internalReadonlyResources.some(item => item.code === code)).toBe(true);
      expect(readContract).not.toContain(`"${code}":`);
    }
    expect(read('../backend/apps/integrations/readonly_sales_inventory.py')).toContain('"operating_orders_v2": (OperatingOrder,');
  });
});
