import { mount, flushPromises } from '@vue/test-utils';
import { computed } from 'vue';
import { beforeEach, describe, expect, it, vi } from 'vitest';
const api = vi.hoisted(() => ({ fetchSalesPage: vi.fn(), fetchOrderWorkspaceSummary: vi.fn(), fetchSalesFilters: vi.fn(), fetchSalesOrderDetail: vi.fn(), createSalesExport: vi.fn() }));
const testRoute = vi.hoisted(() => ({ query: {} }));
vi.mock('../src/api/feishuReminders', () => ({ reminderOptions: vi.fn().mockResolvedValue({ success: true, data: { can_send: false, sources: [] } }) }));
const priceApi = vi.hoisted(() => ({ fetchPrices: vi.fn() }));
vi.mock('../src/api/salesManagement', () => api);
vi.mock('../src/api/pricing', () => priceApi);
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => testRoute }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ currentUser: { permissions: [] }, hasPermission: () => false }) }));
import SalesWorkspace from '../src/views/sales-management/SalesWorkspace.vue';
import PriceList from '../src/views/pricing/PriceList.vue';

const stubs = {
  'el-form': { template: '<form><slot /></form>' },
  'el-form-item': { props: ['label'], template: '<label>{{ label }}<slot /></label>' },
  'el-button': { template: '<button><slot /></button>' },
  'el-select': { template: '<select><slot /></select>' },
  'el-option': { props: ['label', 'value'], template: '<option :value="value">{{ label }}</option>' },
  'el-date-picker': true, 'el-input': true, 'el-pagination': true,
  'el-alert': { props: ['title'], template: '<p>{{ title }}</p>' },
  'el-tag': { template: '<span><slot /></span>' },
  'el-table': { props: ['data'], provide() { return { rows: computed(() => this.data) }; }, template: '<div><slot /></div>' },
  'el-table-column': { props: ['label'], inject: ['rows'], template: '<section>{{ label }}<slot v-for="row in rows" :row="row" /></section>' },
  'el-empty': { props: ['description'], template: '<p>{{ description }}</p>' },
  'el-drawer': { props: ['modelValue', 'title'], template: '<aside v-if="modelValue">{{ title }}<slot /></aside>' },
  'el-dialog': { props: ['modelValue', 'title'], template: '<aside v-if="modelValue">{{ title }}<slot /></aside>' }
};
const render = mode => mount(SalesWorkspace, { props: { mode }, global: { stubs, directives: { loading: () => {} } } });
beforeEach(() => {
  vi.clearAllMocks();
  testRoute.query = {};
  api.fetchSalesFilters.mockResolvedValue({ success: true, data: {} });
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [], quality: { checked_rows: 0, score: 100 } } });
});

describe('销售页面展示验收', () => {
  it('retains canonical SKU ID scope from the board and lets the user clear it', async () => {
    testRoute.query = { internal_sku_id: '7', exclude_cancelled: 'true' };
    const wrapper = render('orders'); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({ internal_sku_id: '7', exclude_cancelled: 'true' });
    expect(wrapper.find('[aria-label="系统SKU限定"]').text()).toContain('7');
    await wrapper.find('[aria-label="系统SKU限定"] button').trigger('click'); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).not.toHaveProperty('internal_sku_id');
    expect(wrapper.find('[aria-label="系统SKU限定"]').exists()).toBe(false);
    wrapper.unmount();
  });
  it.each(['overview', 'orders', 'returns', 'stores', 'skus'])('offers automatic CNY conversion in %s currency basis', async mode => {
    api.fetchSalesFilters.mockResolvedValue({ success: true, data: { currencies: ['PHP'] } });
    api.fetchSalesPage.mockResolvedValue({ success: true, data: {
      results: [], currency_conversion: { target: 'CNY', rate_dates: ['2026-09-17'], formula: '原币金额 ÷ 汇率' }
    } });
    const wrapper = render(mode); await flushPromises();
    expect(wrapper.vm.optionsFor('currencies')).toEqual([
      { label: 'CNY', value: '__AUTO_CNY__' },
      { label: 'PHP', value: 'PHP' }
    ]);
    wrapper.vm.query.currency = '__AUTO_CNY__';
    wrapper.vm.applyFilters(); await flushPromises();
    const params = api.fetchSalesPage.mock.lastCall[1];
    expect(params.currency_basis).toBe('CNY');
    expect(params).not.toHaveProperty('currency');
    expect(wrapper.text()).toContain('汇率日期：2026-09-17');
    wrapper.unmount();
  });
  it('sorts order headers on the server and retains sorting during pagination', async () => {
    const wrapper = render('orders'); await flushPromises();
    wrapper.vm.page = 3;
    wrapper.vm.query.external_order_id = 'ORDER';
    wrapper.vm.sortStores({ prop: 'order_total_amount', order: 'descending' }); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('orders', expect.objectContaining({ page: 1, ordering: '-order_total_amount', external_order_id: 'ORDER' }));
    wrapper.vm.page = 2; await wrapper.vm.loadData();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({ page: 2, ordering: '-order_total_amount' });
    wrapper.vm.sortStores({ prop: 'store.name', order: 'ascending' }); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1].ordering).toBe('store.name');
    wrapper.vm.sortStores({ prop: 'store.name', order: null }); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).not.toHaveProperty('ordering');
    wrapper.vm.sortStores({ prop: 'item_count', order: 'ascending' }); await flushPromises();
    wrapper.vm.resetFilters(); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).not.toHaveProperty('ordering');
    wrapper.unmount();
  });
  it.each(['orders', 'returns'])('inherits SKU alias mode and cutoff date for %s drill routes', async mode => {
    const wrapper = render(mode); await flushPromises();
    wrapper.vm.applyRouteFilters({ sku: 'OLD-1', sku_mode: 'related', mapping_as_of: '2026-09-20' }, false);
    await wrapper.vm.loadData();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith(mode, expect.objectContaining({ sku: 'OLD-1', sku_mode: 'related', mapping_as_of: '2026-09-20' }));
    wrapper.unmount();
  });
  it('shows no-data guidance instead of asking for metrics on an empty SKU report', async () => {
    const wrapper = render('skus'); await flushPromises();
    expect(wrapper.text()).toContain('当前币种暂无趋势数据');
    expect(wrapper.text()).not.toContain('请选择至少一个趋势指标');
    wrapper.unmount();
  });
  it('moves overview dates to one summary toolbar across currencies', async () => {
    api.fetchSalesPage.mockResolvedValue({ success: true, data: { currency_groups: [{currency:'PHP',metrics:[]},{currency:'THB',metrics:[]}] } });
    const wrapper = render('overview'); await flushPromises();
    expect(wrapper.find('.sales-filters .quick-dates').exists()).toBe(false);
    expect(wrapper.find('.sales-filters el-date-picker-stub').exists()).toBe(false);
    expect(wrapper.findAll('.summary-dates')).toHaveLength(1);
    expect(wrapper.find('.analysis-tabs').exists()).toBe(false);
    await wrapper.findAll('.summary-dates button')[1].trigger('click'); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({date_from:wrapper.vm.query.date_range[0],date_to:wrapper.vm.query.date_range[1]});
    expect(wrapper.vm.hasUnappliedFilters).toBe(false);
    wrapper.unmount();
  });
  it('separates order report from SKU report and keeps SKU sorting server-backed', async () => {
    const overview = render('overview'); await flushPromises();
    expect(overview.text()).toContain('订单汇总明细');
    expect(overview.text()).not.toContain('SKU 销量明细');
    overview.unmount();
    const wrapper = render('skus'); await flushPromises();
    expect(wrapper.text()).toContain('按店铺 SKU 汇总');
    expect(wrapper.text()).toContain('产品销量信息');
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('skus', expect.objectContaining({ report: 'true', grouping: 'store' }));
    wrapper.vm.changeSkuGrouping('product'); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('skus', expect.objectContaining({ grouping: 'product', page: 1 }));
    wrapper.vm.query.sku = 'DRAFT';
    wrapper.vm.sortSkus({ prop: 'units_sold', order: 'descending' }); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({ grouping: 'product', ordering: '-units_sold' });
    expect(api.fetchSalesPage.mock.lastCall[1]).not.toHaveProperty('sku');
    wrapper.vm.applyFilters(); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1].sku).toBe('DRAFT');
    wrapper.unmount();
  });
  it.each(['overview', 'stores'])('supports multiple platforms and stores in %s without changing applied filters', async mode => {
    api.fetchSalesFilters.mockResolvedValue({ success: true, data: { platforms: ['shopee', 'tiktok'], stores: [
      { id: 1, name: 'A', platform: 'shopee', region: 'PH' }, { id: 2, name: 'B', platform: 'tiktok', region: 'PH' }
    ] } });
    const wrapper = render(mode); await flushPromises();
    expect(wrapper.vm.query.platform).toEqual([]);
    expect(wrapper.vm.query.store_id).toEqual([]);
    wrapper.vm.query.platform = ['tiktok', 'shopee'];
    wrapper.vm.query.store_id = [2, 1];
    wrapper.vm.applyFilters(); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith(mode, expect.objectContaining({ platforms: 'shopee,tiktok', store_ids: '1,2' }));
    wrapper.vm.query.platform.splice(0, 1);
    wrapper.vm.onPlatformChange();
    expect(wrapper.vm.query.store_id).toEqual([1]);
    expect(wrapper.vm.hasUnappliedFilters).toBe(true);
    await wrapper.vm.loadData(true);
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith(mode, expect.objectContaining({ platforms: 'shopee,tiktok', store_ids: '1,2' }));
    api.createSalesExport.mockResolvedValue({ success: true, data: {} });
    await wrapper.vm.submitExport(); await flushPromises();
    expect(api.createSalesExport.mock.calls[0][0].filters).toMatchObject({ platforms: ['shopee', 'tiktok'], store_ids: [1, 2] });
    wrapper.vm.query.platform = []; wrapper.vm.query.store_id = [];
    wrapper.vm.applyFilters(); await flushPromises();
    const params = api.fetchSalesPage.mock.calls.at(-1)[1];
    expect(params).not.toHaveProperty('platforms');
    expect(params).not.toHaveProperty('store_ids');
    wrapper.unmount();
  });
  it.each(['overview', 'orders', 'returns', 'stores', 'skus', 'exports', 'data-quality'])('renders %s with correct empty and quality states', async mode => {
    const wrapper = render(mode);
    await flushPromises();
    expect(wrapper.text()).not.toContain('100 / 100');
    expect(wrapper.text()).not.toContain('[object Object]');
    if (mode !== 'exports') expect(wrapper.text()).toContain('尚未评估');
    else expect(wrapper.text()).toContain('任务列表已读取');
    wrapper.unmount();
  });
  it('renders real currency-object trends and no invented anomaly success', async () => {
    api.fetchSalesPage.mockResolvedValue({ success: true, data: {
      trend: [{ date: '2026-09-10', net_sales: { PHP: '0', THB: '-125.5' } }],
      anomalies: [{ id: 1, issue_type: 'missing_required', message: 'Source field missing' }],
      currency_groups: [{ currency: 'PHP', metrics: [{ code: 'gross_sales', label: 'Sales', value: '12345.5', unit: 'PHP' }, {code:'net_sales',label:'净销售额',value:'0',unit:'PHP'}] }, {currency:'THB',metrics:[{code:'net_sales',label:'净销售额',value:'-125.5',unit:'THB'}]}]
    } });
    const wrapper = render('overview'); await flushPromises();
    expect(wrapper.text()).toContain('12,345.50');
    expect(wrapper.text()).toContain('接口返回 1 条异常记录');
    expect(wrapper.text()).toContain('数据质量异常');
    expect(wrapper.text()).toContain('请查看同步记录');
    expect(wrapper.text()).not.toContain('missing_required');
    expect(wrapper.text()).not.toContain('Source field missing');
    expect(wrapper.find('svg').attributes('aria-label')).toContain('PHP');
    expect(wrapper.find('circle title').text()).toContain('0.00');
    expect(wrapper.findAll('.overview-analysis')).toHaveLength(2);
    expect(wrapper.findAll('svg')[1].attributes('aria-label')).toContain('THB');
    expect(wrapper.findAll('.overview-analysis')[1].text()).toContain('THB');
    expect(wrapper.findAll('circle title').some(node => node.text().includes('-125.50'))).toBe(true);
    const ids = wrapper.findAll('[role=tabpanel]').map(node => node.attributes('id'));
    expect(new Set(ids).size).toBe(ids.length);
    wrapper.unmount();
  });
  it('keeps request success separate from unknown source freshness', async () => {
    api.fetchSalesPage.mockResolvedValueOnce({ success: true, data: { source_status: 'ready', results: [{ id: 1 }] } });
    const unknown = render('orders'); await flushPromises();
    expect(unknown.text()).toContain('读取成功 · 来源时间未知');
    expect(unknown.text()).toContain('尚无来源时间');
    expect(unknown.text()).not.toContain('数据已更新');
    unknown.unmount();

    api.fetchSalesPage.mockResolvedValueOnce({ success: true, data: { source_status: 'ready', refreshed_at: '2026-10-18T02:00:00Z', results: [] } });
    const known = render('orders'); await flushPromises();
    expect(known.text()).toContain('本次读取成功');
    expect(known.text()).not.toContain('来源时间未知');
    known.unmount();
  });
  it('formats order list and detail consistently and leaves identifiers intact', async () => {
    const row = { id: 1, external_order_id: '001234567890123456789', platform: 'tiktok', normalized_status: 'cancelled', order_total_amount: '12345.6789', created_at_utc: '2026-09-11T02:00:00Z', currency: 'PHP' };
    api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [row], count: 1 } });
    api.fetchSalesOrderDetail.mockResolvedValue({ success: true, data: { ...row, items: [{ seller_sku: 'SKU-TEST', internal_sku: null, quantity: 0, line_total_amount: '0.0000' }] } });
    const wrapper = render('orders'); await flushPromises();
    expect(wrapper.text()).toContain('001234567890123456789');
    expect(wrapper.text()).toContain('已取消');
    expect(wrapper.text()).toContain('12,345.68');
    await wrapper.vm.selectRow(row); await flushPromises();
    expect(wrapper.find('aside').text()).toContain('原始金额：12345.6789');
    expect(wrapper.find('aside').text()).toContain('未关联');
    wrapper.unmount();
  });
  it('keeps overview filters server-backed and only queries on filter submission', async () => {
    const wrapper = render('overview'); await flushPromises();
    expect(wrapper.vm.resolvedFilters.map(filter => filter.key)).toEqual(['platform', 'store_id', 'currency']);
    Object.assign(wrapper.vm.query, { platform: 'tiktok', store_id: 67, currency: 'PHP', date_range: ['2026-08-01', '2026-08-31'] });
    wrapper.vm.applyFilters(); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('overview', expect.objectContaining({ platform: 'tiktok', store_id: 67, currency: 'PHP', date_from: '2026-08-01', date_to: '2026-08-31' }));
    expect(api.createSalesExport).not.toHaveBeenCalled();
    expect(api.fetchSalesOrderDetail).not.toHaveBeenCalled();
    wrapper.vm.applyQuickRange(7); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('overview', expect.objectContaining({ platform: 'tiktok', store_id: 67, currency: 'PHP', date_from: wrapper.vm.query.date_range[0], date_to: wrapper.vm.query.date_range[1] }));
    wrapper.unmount();
  });
  it('shows provided sync source fields but not credential metadata', async () => {
    api.fetchSalesPage.mockResolvedValue({ success: true, data: { sources: [{ id: 5, resource: 'sales_order', run_status: 'failed', fetched_count: 1234, credential_mask: 'DO-NOT-DISPLAY' }] } });
    const wrapper = render('data-quality'); await flushPromises();
    expect(wrapper.text()).toContain('销售订单');
    expect(wrapper.text()).toContain('1,234');
    expect(wrapper.text()).not.toContain('DO-NOT-DISPLAY');
    wrapper.unmount();
  });
  it('shows readable store name and code on data-quality rows', async () => {
    api.fetchSalesPage.mockResolvedValue({ success: true, data: { issues: [{ id: 1, issue_type: 'SKU missing', severity: 'high', status: 'failed', platform: 'shopee', region: 'PH', store_id: '67', store_name: '马尼拉旗舰店', store_code: 'shopee-ph-main', message: 'missing SKU', detected_at: '2026-10-19T03:00:00Z' }] } });
    const wrapper = render('data-quality'); await flushPromises();
    expect(wrapper.text()).toContain('马尼拉旗舰店');
    expect(wrapper.text()).toContain('shopee-ph-main');
    expect(wrapper.text()).toContain('门店标识');
    wrapper.unmount();
  });
  it.each(['overview', 'stores'])('keeps %s queries, exports and pagination on the applied conditions', async mode => {
    const wrapper = render(mode); await flushPromises();
    expect(wrapper.vm.isQuickRange(30)).toBe(true);
    const original = { ...api.fetchSalesPage.mock.lastCall[1] };
    const calls = api.fetchSalesPage.mock.calls.length;
    wrapper.vm.query.platform = 'tiktok';
    wrapper.vm.onPlatformChange(); await flushPromises();
    wrapper.vm.query.currency = 'THB';
    expect(api.fetchSalesPage.mock.calls.length).toBe(calls);
    expect(wrapper.vm.hasUnappliedFilters).toBe(true);
    expect(wrapper.text()).toContain('筛选已修改，请点击查询');
    await wrapper.vm.loadData(true); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject(original);
    api.createSalesExport.mockResolvedValueOnce({ success: true });
    await wrapper.vm.submitExport(); await flushPromises();
    const exported = api.createSalesExport.mock.lastCall[0].filters;
    expect(exported).not.toHaveProperty('currency');
    expect(exported).not.toHaveProperty('platform');
    expect(exported).not.toHaveProperty('page');
    expect(exported.date_from).toBe(original.date_from);
    wrapper.vm.applyFilters(); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({ platform: 'tiktok', currency: 'THB' });
    expect(wrapper.vm.hasUnappliedFilters).toBe(false);
    wrapper.unmount();
  });
  it('renders store report controls and sends sorting to the full-result API', async () => {
    api.fetchSalesPage.mockResolvedValue({ success: true, data: {
      results: [{ store_name: 'TEST SHOP', currency: 'PHP', gross_sales: '100', valid_order_count: 2 }], count: 1,
      currency_groups: [{ currency: 'PHP', metrics: [{ code: 'gross_sales', value: '100', unit: 'PHP', label: '非取消订单销售额', definition: '非取消订单的订单总金额' }] }],
      trend: [{ date: '2026-09-10', gross_sales: { PHP: '100' } }]
    } });
    const wrapper = render('stores'); await flushPromises();
    expect(wrapper.text()).toContain('店铺概览');
    expect(wrapper.text()).toContain('汇总明细');
    expect(wrapper.text()).toContain('非取消订单的订单总金额');
    expect(wrapper.findAll('.performance-strip')).toHaveLength(1);
    expect(wrapper.vm.displayedColumns.some(column => column.prop === 'store_code')).toBe(false);
    wrapper.vm.storeColumns.push('store_code');
    await flushPromises();
    expect(wrapper.vm.displayedColumns.some(column => column.prop === 'store_code')).toBe(true);
    wrapper.vm.page = 3;
    wrapper.vm.sortStores({ prop: 'gross_sales', order: 'descending' }); await flushPromises();
    expect(api.fetchSalesPage).toHaveBeenLastCalledWith('stores', expect.objectContaining({ page: 1, ordering: '-gross_sales' }));
    wrapper.vm.sortStores({ prop: 'gross_sales', order: null }); await flushPromises();
    expect(api.fetchSalesPage.mock.lastCall[1]).not.toHaveProperty('ordering');
    wrapper.vm.openExportDialog();
    expect(wrapper.vm.exportForm.export_type).toBe('store_sales');
    expect(api.createSalesExport).not.toHaveBeenCalled();
    wrapper.unmount();
  });
  it('clears stale numbers on errors and ignores a delayed old failure', async () => {
    const wrapper = render('overview'); await flushPromises();
    let rejectOld;
    api.fetchSalesPage.mockImplementationOnce(() => new Promise((_, reject) => { rejectOld = reject; }));
    const old = wrapper.vm.loadData();
    api.fetchSalesPage.mockResolvedValueOnce({ success: true, data: { order_daily: [{ date: '2026-08-17', currency: 'PHP', gross_sales: '123456.78' }], count: 1 } });
    await wrapper.vm.loadData(); rejectOld(new Error('old failure')); await old; await flushPromises();
    expect(wrapper.text()).toContain('123,456.78');
    expect(wrapper.text()).not.toContain('old failure');
    api.fetchSalesPage.mockResolvedValueOnce({ success: false, message: '测试读取失败' });
    await wrapper.vm.loadData(); await flushPromises();
    expect(wrapper.text()).not.toContain('123,456.78');
    expect(wrapper.text()).toContain('读取失败');
    api.fetchSalesPage.mockResolvedValueOnce({ success: true, data: { api_status: 'degraded', api_error: 'Network Error', results: [] } });
    await wrapper.vm.loadData(); await flushPromises();
    expect(wrapper.text()).toContain('销售数据读取失败');
    expect(wrapper.text()).not.toContain('Network Error');
    expect(wrapper.text()).not.toContain('API_ERROR');
    wrapper.unmount();
  });
  it.each([{}, { date_from: '2026-01-01' }, { date_to: '2026-02-01' }])('opens reminder selections without adding a default date range: %s', async dates => {
    testRoute.query = { reminder_id: '12', reminder_membership: '0', ...dates };
    const wrapper = render('orders'); await flushPromises();
    const params = api.fetchSalesPage.mock.lastCall[1];
    expect(params.reminder_id).toBe('12');
    expect(params).not.toHaveProperty('date_from');
    expect(params).not.toHaveProperty('date_to');
    wrapper.unmount();
  });
  it('shows pricing as pending and keeps writes disabled', async () => {
    priceApi.fetchPrices.mockResolvedValue({ success: true, data: { api_status: 'pending', items: [] } });
    const wrapper = mount(PriceList, { global: { stubs, directives: { loading: () => {} } } }); await flushPromises();
    expect(wrapper.text()).toContain('待接入');
    expect(wrapper.text()).not.toContain('暂无 Mock 数据');
    expect(wrapper.findAll('button').every(button => button.attributes('disabled') !== undefined)).toBe(true);
    wrapper.unmount();
  });
});


describe('目录请求隔离与恢复', () => {
  it('does not request an unrelated catalogue for export task inputs', async () => {
    api.fetchSalesFilters.mockRejectedValue(new Error('目录超时'));
    const wrapper = render('exports'); await flushPromises();
    expect(api.fetchSalesFilters).not.toHaveBeenCalled();
    expect(api.fetchSalesPage).toHaveBeenCalledWith('exports', expect.any(Object));
    expect(wrapper.text()).not.toContain('重试筛选目录');
    wrapper.unmount();
  });
  it('retries only the failed catalogue and clears its warning after recovery', async () => {
    api.fetchSalesFilters.mockRejectedValueOnce(new Error('目录超时'));
    const wrapper = render('data-quality'); await flushPromises();
    const pageCalls = api.fetchSalesPage.mock.calls.length;
    expect(wrapper.text()).toContain('重试筛选目录');
    api.fetchSalesFilters.mockResolvedValue({ success: true, data: { platforms: ['shopee'] } });
    await wrapper.findAll('button').find(button => button.text() === '重试筛选目录').trigger('click');
    await flushPromises();
    expect(wrapper.text()).not.toContain('重试筛选目录');
    expect(api.fetchSalesPage).toHaveBeenCalledTimes(pageCalls);
    expect(wrapper.vm.optionsFor('platforms')).toEqual([{ label: 'Shopee', value: 'shopee' }]);
    wrapper.unmount();
  });
  it('discards a late catalogue failure after switching to export tasks', async () => {
    let rejectCatalogue;
    api.fetchSalesFilters.mockImplementationOnce(() => new Promise((resolve, reject) => { rejectCatalogue = reject; }));
    const wrapper = render('orders'); await flushPromises();
    await wrapper.setProps({ mode: 'exports' }); await flushPromises();
    rejectCatalogue(new Error('旧目录超时')); await flushPromises();
    expect(wrapper.text()).not.toContain('重试筛选目录');
    wrapper.unmount();
  });
});


it('reads quality issues first and keeps them when optional summary statistics fail', async () => {
  api.fetchSalesPage.mockResolvedValue({success:true,data:{api_status:'connected',source_status:'unknown',quality:{status:'not_evaluated',score:null,checked_rows:null},issues:[{id:7,issue_type:'缺少关联',message:'待核对'}]}});
  const w=render('data-quality');await flushPromises();
  expect(api.fetchSalesPage).toHaveBeenCalledWith('data-quality',expect.objectContaining({include_summary:'false'}));
  expect(w.vm.rows).toHaveLength(1);
  expect(w.text()).toContain('列表已读取 · 质量统计未评估');
  api.fetchSalesPage.mockRejectedValueOnce(new Error('统计超时'));
  await w.findAll('button').find(b=>b.text()==='读取质量统计').trigger('click');await flushPromises();
  expect(api.fetchSalesPage).toHaveBeenLastCalledWith('data-quality',expect.objectContaining({include_summary:'true'}));
  expect(w.vm.rows).toHaveLength(1);
  expect(w.vm.errorMessage).toBe('');
  expect(w.vm.qualitySummaryError).toBeTruthy();
  w.unmount();
});


it('binds quality statistics to the last successful list filters and rejects unsubmitted edits', async () => {
  api.fetchSalesPage.mockResolvedValue({success:true,data:{api_status:'connected',source_status:'unknown',quality:{score:null},issues:[{id:7}]}});
  const w=render('data-quality');await flushPromises();
  w.vm.query.store_id=1;await w.vm.applyFilters();await flushPromises();
  const calls=api.fetchSalesPage.mock.calls.length;
  w.vm.query.store_id=2;await flushPromises();
  expect(w.vm.qualityFiltersChanged).toBe(true);
  await w.vm.loadQualitySummary();
  expect(api.fetchSalesPage).toHaveBeenCalledTimes(calls);
  expect(w.text()).toContain('请先查询');
  w.vm.query.store_id=1;await flushPromises();
  let finish;
  api.fetchSalesPage.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
  const pending=w.vm.loadQualitySummary();
  expect(api.fetchSalesPage).toHaveBeenLastCalledWith('data-quality',expect.objectContaining({store_id:1,include_summary:'true'}));
  w.vm.query.store_id=2;await flushPromises();
  finish({success:true,data:{api_status:'connected',quality:{score:100,checked_rows:10}}});await pending;await flushPromises();
  expect(w.vm.quality.score).toBeNull();expect(w.vm.rows).toHaveLength(1);
  w.unmount();
});


it('uses server status counts and keeps warehouse/search filters when switching tabs', async () => {
 api.fetchSalesPage.mockResolvedValue({ success: true, data: { count: 100, results: [], workspace_summary: {
  statuses: [{ normalized_status: 'completed', count: 80 }, { normalized_status: 'cancelled', count: 20 }],
  warehouse_counts: { matched: 50, not_found: 20, not_requested: 30 }, warehouses: [{ value: 7, label: 'WH-7' }]
 } } });
 api.fetchOrderWorkspaceSummary.mockImplementation(() => api.fetchSalesPage());
 const wrapper = render('orders'); await flushPromises();
 await wrapper.vm.loadOrderSummary(); await flushPromises();
 expect(wrapper.find('[aria-label="订单状态"]').text()).toContain('全部订单 100');
 wrapper.vm.query.search = 'TRACK'; wrapper.vm.query.warehouse_id = 7; wrapper.vm.query.warehouse_status = 'matched';
 await wrapper.find('[aria-label="订单状态"]').findAll('button')[1].trigger('click'); await flushPromises();
 expect(api.fetchSalesPage.mock.lastCall[1]).toMatchObject({ page: 1, order_statuses: 'completed', search: 'TRACK', warehouse_id: 7, warehouse_status: 'matched' });
 expect(wrapper.vm.optionsFor('order_warehouses')).toEqual([{ value: 7, label: 'WH-7' }]);
 wrapper.unmount();
});

it('loads order summary only on request and discards it when list conditions change', async () => {
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [], workspace_warehouses: [{value: 7, label: 'WH'}] } });
  const wrapper = render('orders'); await flushPromises();
  expect(api.fetchSalesPage.mock.lastCall[1].workspace_summary).toBe('false');
  expect(api.fetchOrderWorkspaceSummary).not.toHaveBeenCalled();
  expect(wrapper.vm.optionsFor('order_warehouses')).toEqual([{value: 7, label: 'WH'}]);
  let resolve;
  api.fetchOrderWorkspaceSummary.mockImplementation(() => new Promise(done => { resolve = done; }));
  const button = wrapper.findAll('button').find(b => b.text() === '加载订单及仓库状态汇总');
  await button.trigger('click');
  const signal = api.fetchOrderWorkspaceSummary.mock.lastCall[1];
  await button.trigger('click');
  expect(api.fetchOrderWorkspaceSummary).toHaveBeenCalledTimes(1);
  wrapper.vm.query.search = 'NEW'; wrapper.vm.applyFilters(); await flushPromises();
  expect(signal.aborted).toBe(true);
  resolve({ success: true, data: {workspace_summary: {statuses: [{normalized_status: 'old', count: 99}]}} });
  await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(false);
  api.fetchOrderWorkspaceSummary.mockRejectedValue(new Error('timeout'));
  await button.trigger('click'); await flushPromises();
  expect(wrapper.text()).toContain('订单列表仍可使用');
  wrapper.unmount();
});

it('keeps status tabs through pending status loads and rejects an old summary after base filters change', async () => {
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [] } });
  const wrapper = render('orders'); await flushPromises();
  api.fetchOrderWorkspaceSummary.mockResolvedValueOnce({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'completed', count: 4 }] } } });
  await wrapper.vm.loadOrderSummary(); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(true);
  let resolveOldSummary;
  api.fetchOrderWorkspaceSummary.mockImplementationOnce(() => new Promise(resolve => { resolveOldSummary = resolve; }));
  wrapper.vm.loadOrderSummary();
  const oldSignal = api.fetchOrderWorkspaceSummary.mock.lastCall[1];
  expect(api.fetchOrderWorkspaceSummary.mock.lastCall[0]).not.toHaveProperty('status');

  let finishStatusLoad;
  api.fetchSalesPage.mockImplementationOnce(() => new Promise(resolve => { finishStatusLoad = resolve; }));
  wrapper.vm.selectOrderStatus('completed');
  await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(true);
  expect(wrapper.find('[aria-label="订单状态"]').text()).toContain('全部订单');
  finishStatusLoad({ success: true, data: { results: [] } }); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(true);

  let finishNewBaseLoad;
  api.fetchSalesPage.mockImplementationOnce(() => new Promise(resolve => { finishNewBaseLoad = resolve; }));
  wrapper.vm.query.search = 'NEW-BASE'; wrapper.vm.applyFilters();
  await flushPromises();
  expect(oldSignal.aborted).toBe(true);
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(false);
  finishNewBaseLoad({ success: true, data: { results: [] } }); await flushPromises();

  let resolveFreshSummary;
  api.fetchOrderWorkspaceSummary.mockImplementationOnce(() => new Promise(resolve => { resolveFreshSummary = resolve; }));
  wrapper.vm.loadOrderSummary();
  resolveFreshSummary({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'fresh', count: 7 }] } } });
  await flushPromises();
  resolveOldSummary({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'stale', count: 99 }] } } });
  await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').text()).toContain('fresh 7');
  expect(wrapper.find('[aria-label="订单状态"]').text()).not.toContain('stale 99');
  wrapper.unmount();
});


it('clears cached status counts on mode exit and access rejection and discards their late summaries', async () => {
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [] } });
  const wrapper = render('orders'); await flushPromises();
  api.fetchOrderWorkspaceSummary.mockResolvedValueOnce({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'old', count: 4 }] } } });
  await wrapper.vm.loadOrderSummary(); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').text()).toContain('old 4');
  let late;
  api.fetchOrderWorkspaceSummary.mockImplementationOnce(() => new Promise(resolve => { late = resolve; }));
  wrapper.vm.loadOrderSummary(); const signal = api.fetchOrderWorkspaceSummary.mock.lastCall[1];
  await wrapper.setProps({ mode: 'returns' }); await flushPromises();
  expect(signal.aborted).toBe(true);
  await wrapper.setProps({ mode: 'orders' }); await flushPromises();
  late({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'late', count: 99 }] } } });
  await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(false);
  api.fetchOrderWorkspaceSummary.mockResolvedValueOnce({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'new', count: 7 }] } } });
  await wrapper.vm.loadOrderSummary(); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').text()).toContain('new 7');
  api.fetchSalesPage.mockRejectedValueOnce(Object.assign(new Error('Forbidden'), { status: 403 }));
  wrapper.vm.selectOrderStatus('completed'); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(false);
  wrapper.unmount();
});


it.each(['transport', 'envelope'])('clears cached order counts after summary access rejection (%s)', async kind => {
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [] } });
  const wrapper = render('orders'); await flushPromises();
  api.fetchOrderWorkspaceSummary.mockResolvedValueOnce({ success: true, data: { workspace_summary: { statuses: [{ normalized_status: 'completed', count: 4 }] } } });
  await wrapper.vm.loadOrderSummary(); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(true);
  if (kind === 'transport') api.fetchOrderWorkspaceSummary.mockRejectedValueOnce(Object.assign(new Error('访问被拒绝'), { response: { status: 403 } }));
  else api.fetchOrderWorkspaceSummary.mockResolvedValueOnce({ success: false, http_status: 403, message: '访问被拒绝' });
  await wrapper.vm.loadOrderSummary(); await flushPromises();
  expect(wrapper.find('[aria-label="订单状态"]').exists()).toBe(false);
  const calls = api.fetchOrderWorkspaceSummary.mock.calls.length;
  await wrapper.vm.loadOrderSummary();
  expect(api.fetchOrderWorkspaceSummary.mock.calls.length).toBe(calls);
  wrapper.unmount();
});
