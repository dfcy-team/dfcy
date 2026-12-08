import { mount, flushPromises } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchInventoryDashboard = vi.hoisted(() => vi.fn());
const fetchInventoryFollowups = vi.hoisted(() => vi.fn());
const createInventoryFollowup = vi.hoisted(() => vi.fn());
const updateInventoryFollowup = vi.hoisted(() => vi.fn());
const importInventoryLotBalances = vi.hoisted(() => vi.fn());
const canManageFollowups = vi.hoisted(() => ({ value: false }));
const canManageLots = vi.hoisted(() => ({ value: false }));
vi.mock('../src/api/inventoryDashboard', () => ({ fetchInventoryDashboard, fetchInventoryFollowups, createInventoryFollowup, updateInventoryFollowup, importInventoryLotBalances }));
vi.mock('../src/router/menu', async importOriginal => ({ ...await importOriginal(), canAccessPath: () => false }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ currentUser: null, hasPermission: code => code === 'inventory.followup.manage' ? canManageFollowups.value : code === 'inventory.lot.manage' && canManageLots.value }) }));
import InventoryDashboard from '../src/views/inventory/InventoryDashboard.vue';

const stock = {
  snapshot: { refreshed_at: '2026-09-23T00:00:00Z', row_count: 1 }, totals: { on_hand: 100, available: 72, reserved: 28 },
  cost: { status: 'available', by_currency: [{ currency: 'MYR', value: '123.45', sku_count: 8 }], coverage: { ratio: 0.8 } }, mapping_coverage: { ratio: 0.8 },
  risk_counts: { out: 2, low: 3, locked: 1, unmapped: 2 }, options: { countries: [], warehouses: [], categories: [] },
  alerts: { status: 'available', items: [{ country_id: 1, scope: 'country', status: 'available', country_code: 'MY', summary: { forecast_stockout: 4, key_variant_shortage: 2, supply_risk: 1, excess_stock: 3, new_product: 5 }, results: [{ spu_code: 'SPU-01', product_name: '真实商品', warnings: ['低库存'] }] }] },
  warehouses: [{ warehouse_id: 1, warehouse_name: '测试仓', on_hand: 50 }],
  cost: { status: 'available', by_currency: [{ currency: 'MYR', value: '123.45', sku_count: 8 }], by_warehouse: [{ warehouse_id: 1, warehouse_name: '测试仓', currency: 'MYR', value: '123.45', sku_count: 8 }], coverage: { ratio: 0.8 } },
  trend: [{ date: '2026-09-22', total: 90, available: 60 }],
  platform_operations: { status: 'available', scope: 'platform_sales', shared_inventory: true, start: '2026-09-01', end: '2026-09-30', inventory_warning: '覆盖来自国家共享库存；平台间不可相加。', results: [{ platform_id: 3, platform: 'MY', name: 'Marketplace', order_count: 2, units: 7, active_sku_count: 3, covered_sku_count: 2, coverage_ratio: 2 / 3, sales_by_currency: [{ currency: 'MYR', amount: '88.10' }], unmapped_lines: 1 }] },
  capital_metrics: { transit: { status: 'unavailable', reason: '币种未知，金额不合计', by_currency: [], coverage: { rows: 2, outstanding_quantity: 4, priced_rows: 0, ratio: 0 } }, excess: { status: 'empty' }, observation_age: { status: 'available', basis: '首次正库存快照观察距今天数', is_batch_age: false, buckets_quantity: { '0_30': 2, '31_90': 3, '91_plus': 0, unknown: 1 }, coverage: { rows: 4 }, limitation: '观察龄不是现存批次库龄。' }, turnover: { status: 'unavailable', reason: 'monthly_cost_coverage_incomplete', coverage: {expected_pairs:3,expected_rows:6,present_rows:4,missing_month_rows:2,unfinalized_rows:1,incomplete_rows:0,missing_amount_rows:0,complete_pairs:1,unknown_on_hand_rows:2,unmapped_rows:1,discontinuous_months:1}, limitation: '仅使用连续完整月份。' }, lot_age: {status:'partial',buckets:{'0_30':2,'31_60':1,'61_90':0,'91_180':0,'181_plus':0},coverage:{expected_qty:8,evidence_qty:3,reconciled_qty:2,uncovered_qty:5,stale_evidence_qty:0,unknown_quantity_rows:2,unreconciled_qty:1,ratio:0.25},details:[]} },
  drilldown: { scope: 'persisted_sku_intersection', formula_scope: 'country', country_metrics_allocated: false, warning: '国家需求及补货公式未按仓库或分类分摊。', alerts: [{ country_id: 1, country_code: 'MY', run_id: 9, count: 1, results: [{ sku_id: 4, payload: { spu_code: 'SPU-4' } }] }], replenishment: [{ country_id: 1, country_code: 'MY', count: 1, results: [{ sku_id: 4, sku_code: 'SKU-4', suggested_quantity: 2, risk_level: 'high' }] }] },
  focus: [{ warehouse_name: '测试仓', source_sku: 'SKU-1', internal_sku: null, available_qty: 0, risk: 'out' }], focus_total: 1,
};
const stubs = {
  'router-link': { props: ['to'], template: '<a><slot /></a>' },
  'el-button': { props: ['nativeType','disabled'], template: '<button :type="nativeType || \'button\'" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>' },
  'el-checkbox': { props: ['modelValue'], emits: ['update:modelValue','change'], template: '<label><input type="checkbox" :checked="modelValue" @change="$emit(\'update:modelValue\',$event.target.checked);$emit(\'change\')"><slot /></label>' },
  'el-alert': { props: ['title'], template: '<p>{{ title }}</p>' },
  'el-table': { props: ['data','emptyText'], template: '<div>{{ emptyText }}<slot /></div>' },
  'el-table-column': { template: '<div><slot :row="{}" /></div>' },
};

describe('库存新版仪表盘', () => {
  beforeEach(() => { history.replaceState(null, '', location.pathname); canManageFollowups.value = false; canManageLots.value=false; importInventoryLotBalances.mockReset(); fetchInventoryDashboard.mockReset().mockImplementation(({ section }) => Promise.resolve({ success: true, data: section === 'platform' ? { platform_operations: stock.platform_operations } : section === 'capital' ? { capital_metrics: stock.capital_metrics } : stock })); fetchInventoryFollowups.mockReset().mockResolvedValue({success:true,data:{count:0,results:[]}}); createInventoryFollowup.mockReset(); updateInventoryFollowup.mockReset(); });
  it('uses four business categories allowing procurement and expedite to overlap', async () => {
    const fixture={...stock,replenishment:{status:'available',items:[{status:'available',counts:{positive:2095,zero:100,arrival_gap:2459},business_counts:{purchase:11,expedite:7,no_sales:0,sufficient:18},business_counts_meta:{status:'ready',scope:'country',generated_at:'2026-12-04T08:00:00Z'}}]}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?fixture:{}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();const actions=wrapper.findAll('.supply-action');
    expect(actions[0].text()).toContain('建议采购');expect(actions[0].text()).toContain('11');expect(actions[0].text()).not.toContain('2,095');
    expect(actions[1].text()).toContain('需催货 / 调拨');expect(actions[1].text()).toContain('7');
    expect(actions[2].text()).toContain('0 SKU');expect(actions[3].text()).toContain('18');
    expect(wrapper.text()).toContain('按国家累计 SKU 数，跨国家未去重');expect(wrapper.text()).toContain('催办可与建议采购重叠');expect(wrapper.text()).toContain('未按仓库或分类分摊');
    expect(wrapper.findAll('.supply-action svg')).toHaveLength(4);wrapper.unmount();
  });
  it('keeps unknown business categories unknown without repurposing legacy counts',async()=>{
    const fixture={...stock,replenishment:{items:[{counts:{positive:99,zero:42,arrival_gap:8}}]}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?fixture:{}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    for(const action of wrapper.findAll('.supply-action')){expect(action.text()).toContain('未知');expect(action.find('a').exists()).toBe(false)}
    expect(wrapper.text()).toContain('待接入工作台');wrapper.unmount();
  });
  it('marks partial country coverage instead of presenting a whole-country total',async()=>{
    const fixture={...stock,replenishment:{items:[{business_counts:{purchase:4,expedite:3,no_sales:0,sufficient:5},business_counts_meta:{status:'ready',scope:'country'}},{business_counts:{purchase:null,expedite:null,no_sales:null,sufficient:null},business_counts_meta:{status:'partial',scope:'country'}}]}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?fixture:{}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.find('.supply-action').text()).toContain('部分4');expect(wrapper.findAll('[aria-label="库存风险"] .partial-badge')).toHaveLength(2);expect(wrapper.text()).toContain('1/2 个国家');expect(wrapper.text()).toContain('未覆盖不计入');wrapper.unmount();
  });
  it('shows explicitly classified partial counts without treating them as complete totals',async()=>{
    const fixture={...stock,replenishment:{items:[{business_counts:{purchase:null,expedite:null,no_sales:null,sufficient:null},business_counts_meta:{status:'partial',scope:'country',known_counts:{purchase:2,expedite:1,no_sales:0,sufficient:3},coverage:{rows:8,classified_rows:6,missing_category_rows:2}}}]}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?fixture:{}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();expect(wrapper.find('.supply-action').text()).toContain('部分2');expect(wrapper.text()).toContain('已分类部分');wrapper.unmount();
  });
  it('renders formal priority warning dates and maximum shortages in five-column structure',async()=>{
    const fixture={...stock,alerts:{...stock.alerts,items:[{...stock.alerts.items[0],results:[{spu_code:'QA',product_name:'核对商品',warnings:['forecast_stockout','key_variant_shortage'],first_shortage_date:'2026-12-06',maximum_shortage_quantity:86}]}]}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?fixture:{}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    const table=wrapper.find('.priority-table');expect(table.findAll('th')).toHaveLength(5);
    expect(table.text()).toContain('预计断货、主要规格缺货');expect(table.text()).toContain('2026-12-06');expect(table.text()).toContain('86');
    expect(table.find('.product-image-placeholder').exists()).toBe(true);expect(table.find('img').exists()).toBe(false);
    expect(wrapper.find('.extended-details').attributes('open')).toBeUndefined();wrapper.unmount();
  });
  it('loads dashboard data with applied filters and presents supported and pending sections', async () => {
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    expect(fetchInventoryDashboard).toHaveBeenCalledWith({ include_virtual: false, section: 'core', subsection:'summary' }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(wrapper.text()).toContain('100 件在手');
    expect(wrapper.text()).toContain('MYR 123.45');
    expect(wrapper.text()).toContain('补货与供应行动');
    expect(wrapper.text()).toContain('紧急优先');
    expect(wrapper.text()).toContain('测试仓');
    expect(wrapper.text()).toContain('MYR（不跨币种合计）');
    expect(wrapper.text()).toContain('预计断货 4');
    expect(wrapper.text()).toContain('主要规格缺货 2');
    expect(wrapper.findAll('.risk-card')).toHaveLength(6);
    expect(wrapper.text()).not.toContain('[object Object]');
    expect(wrapper.text()).not.toContain('country_id');
    expect(wrapper.text()).not.toContain('处理跟踪');
    expect(wrapper.findAll('[aria-label="库存风险"] .risk-card')).toHaveLength(6);
    expect(wrapper.findAll('.supply-action')).toHaveLength(4);
    expect(wrapper.text()).toContain('平台经营');
    expect(wrapper.text()).toContain('平台筛选仅作用于本区销售指标');
    expect(wrapper.text()).toContain('MYR 88.1');
    expect(wrapper.text()).toContain('观察龄（非批次库龄）');
    expect(wrapper.text()).toContain('91 天以上：0 件');
    expect(wrapper.text()).toContain('币种未知，金额不合计');
    expect(wrapper.text()).toContain('匹配 1 SKU');
    expect(wrapper.text()).toContain('国家需求及补货公式未按仓库或分类分摊');
    expect(wrapper.find('.quality-overview').exists()).toBe(false); // no actionable quality count in fixture
    expect(wrapper.text()).toContain('无访问权限');
    expect(wrapper.vm.data.alerts.items[0].results[0]).toMatchObject({ spu_code: 'SPU-01', product_name: '真实商品', warnings: ['低库存'] });
    wrapper.unmount();
  });
  it('does not show complete risk totals when a country is unavailable', async () => {
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    wrapper.vm.data.alerts.items[0].status = 'unavailable';
    await flushPromises();
    expect(wrapper.text()).toContain('部分国家未就绪，暂不汇总');
    expect(wrapper.findAll('.risk-card')[0].text()).toContain('—');
    wrapper.unmount();
  });
  it('keeps the page shell and displays API failure independently', async () => {
    fetchInventoryDashboard.mockResolvedValue({ success: false, message: 'down' });
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('main').exists()).toBe(true);
    expect(wrapper.text()).toContain('库存数据读取失败');
    wrapper.unmount();
  });
  it('shows dashboard data when followup reads fail and hides write actions without permission', async () => {
    fetchInventoryFollowups.mockRejectedValue(new Error('tasks offline'));
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    expect(wrapper.text()).toContain('100 件在手');
    expect(wrapper.text()).not.toContain('处理跟踪');
    expect(wrapper.find('form').exists()).toBe(false);
    expect(fetchInventoryFollowups).not.toHaveBeenCalled();
    wrapper.unmount();
  });
  it('keeps applied results while draft filters are edited and ignores stale requests', async () => {
    let failFirst;
    fetchInventoryDashboard.mockImplementation(({ section }) => section === 'core' ? (failFirst ? Promise.resolve({ success: true, data: { ...stock, totals: { ...stock.totals, on_hand: 200 } } }) : new Promise((resolve, reject) => { failFirst = reject; })) : Promise.resolve({ success: true, data: section === 'platform' ? { platform_operations: stock.platform_operations } : { capital_metrics: stock.capital_metrics } }));
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    wrapper.vm.data = stock;
    wrapper.vm.draft.site_code = 'PH';
    expect(wrapper.vm.data.totals.on_hand).toBe(100);
    await wrapper.vm.applyFilters();
    await flushPromises();
    failFirst(new Error('stale failure'));
    await flushPromises();
    expect(wrapper.vm.data.totals.on_hand).toBe(200);
    expect(wrapper.vm.applied.site_code).toBe('PH');
    expect(fetchInventoryDashboard).toHaveBeenCalledWith({ include_virtual: false, site_code: 'PH', section: 'core', subsection:'summary' }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    wrapper.unmount();
  });
  it('does not commit failed filter drafts or replace previously loaded results', async () => {
    let coreCalls = 0; fetchInventoryDashboard.mockImplementation(({ section }) => section === 'core' ? (++coreCalls === 1 ? Promise.resolve({ success: true, data: stock }) : Promise.resolve({ success: false, message: 'bad filter' })) : Promise.resolve({ success: true, data: section === 'platform' ? { platform_operations: stock.platform_operations } : { capital_metrics: stock.capital_metrics } }));
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    wrapper.vm.draft.site_code = 'BAD';
    await wrapper.vm.applyFilters();
    expect(wrapper.vm.applied.site_code).toBe('');
    expect(wrapper.vm.draft.site_code).toBe('BAD');
    expect(wrapper.vm.data.totals.on_hand).toBe(100);
    expect(wrapper.text()).toContain('库存数据读取失败');
    expect(location.search).toBe('');
    wrapper.unmount();
  });
  it('sends platform selection as a filter and presents turnover gaps without a zero value', async () => {
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    wrapper.vm.draft.platform = 'marketplace';
    await wrapper.vm.applyFilters(); await flushPromises();
    expect(fetchInventoryDashboard).toHaveBeenCalledWith({ include_virtual: false, platform: 'marketplace', section: 'core', subsection:'summary' }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(wrapper.text()).toContain('连续完整月份的正式月成本覆盖不足');
    expect(wrapper.text()).not.toContain('成本周转\n0 次');
    wrapper.unmount();
  });
  it('shows core results before extensions settle and isolates an extension failure', async () => {
    let finishPlatform;
    fetchInventoryDashboard.mockImplementation(({ section }) => {
      if (section === 'core') return Promise.resolve({ success: true, data: stock });
      if (section === 'platform') return new Promise(resolve => { finishPlatform = resolve; });
      return Promise.reject(new Error('capital offline'));
    });
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    expect(wrapper.text()).toContain('100 件在手');
    expect(wrapper.vm.capitalLoading).toBe(false); // Capital starts only after platform completes.
    expect(wrapper.text()).toContain('平台经营数据加载中');
    finishPlatform({ success: true, data: { platform_operations: stock.platform_operations } });
    await flushPromises();
    expect(wrapper.text()).toContain('Marketplace');
    expect(wrapper.text()).toContain('资金与观察数据读取失败');
    expect(wrapper.text()).toContain('100 件在手');
    wrapper.unmount();
  });
  it('ignores delayed extension results from an aborted filter request', async () => {
    const delayed = [];
    fetchInventoryDashboard.mockImplementation(({ section, site_code }) => {
      if (section === 'core') return Promise.resolve({ success: true, data: { ...stock, totals: { ...stock.totals, on_hand: site_code === 'PH' ? 200 : 100 } } });
      if (section === 'platform') return new Promise(resolve => delayed.push({ site_code, resolve }));
      return Promise.resolve({ success: true, data: { capital_metrics: stock.capital_metrics } });
    });
    const wrapper = mount(InventoryDashboard, { global: { stubs } });
    await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    wrapper.vm.draft.site_code = 'PH';
    await wrapper.vm.applyFilters(); await flushPromises();
    expect(wrapper.text()).toContain('200 件在手');
    delayed[0].resolve({ success: true, data: { platform_operations: { ...stock.platform_operations, results: [{ platform_id: 99, name: 'STALE' }] } } });
    await flushPromises();
    wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    delayed.find(x => x.site_code === 'PH').resolve({ success: true, data: { platform_operations: stock.platform_operations } });
    await flushPromises();
    expect(wrapper.text()).not.toContain('STALE');
    expect(wrapper.text()).toContain('Marketplace');
    wrapper.unmount();
  });
  it('does not restore the removed followup workflow even with management permission', async () => {
    canManageFollowups.value=true;
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.text()).not.toContain('处理跟踪');
    expect(wrapper.find('input[placeholder="任务标题"]').exists()).toBe(false);
    expect(createInventoryFollowup).not.toHaveBeenCalled();
    wrapper.unmount();
  });
  it('labels verified CNY transit as partial rather than total capital', async () => {
    const transit = {status:'partial',currency:'CNY',currency_basis:'业务确认：当前账本统一人民币',by_currency:[{currency:'CNY',value:'31.37417933'}],coverage:{rows:40,outstanding_quantity:3431,priced_rows:5,priced_quantity:6,quantity_ratio:6/3431},excluded_rows:{estimated:29,recalculation_required:6,missing_cost:0},constraint_violations:{receipts_exceed_shipped:13}};
    fetchInventoryDashboard.mockImplementation(params => Promise.resolve({success:true,data:params?.section==='capital'?{capital_metrics:{...stock.capital_metrics,transit}}:stock}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    expect(wrapper.text()).toContain('不是全部在途资金');
    expect(wrapper.text()).toContain('业务确认：当前账本统一人民币');
    expect(wrapper.text()).toContain('金额覆盖 5 行 / 6 件');
    expect(wrapper.text()).toContain('暂估 29 行');
    wrapper.unmount();
  });

  it('shows monthly cost gaps and real lot age coverage separately from observation age', async () => {
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    expect(wrapper.text()).toContain('缺月 2');
    expect(wrapper.text()).toContain('未定稿 1');
    expect(wrapper.text()).toContain('真实批次库龄');
    expect(wrapper.text()).toContain('未覆盖 5 件');
    expect(wrapper.text()).toContain('余额不符 1 件');
    expect(wrapper.text()).toContain('31–60 天：1 件');
    expect(wrapper.text()).toContain('未知库存数量 2 行');
    expect(wrapper.text()).toContain('SKU 未映射 1 行');
    expect(wrapper.text()).toContain('月份连续性缺口 1');
    expect(wrapper.text()).toContain('观察龄（非批次库龄）');
    expect(wrapper.text()).toContain('当前账号无批次证据导入权限');
    wrapper.unmount();
  });

  it('keeps batch evidence submission behind lot permission and reports failed submissions', async () => {
    canManageLots.value=true;
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.find('input[type="file"]').exists()).toBe(true);
    wrapper.vm.lotCsvRows=[{warehouse_code:'WH-1',sku_code:'SKU-1',source_key:'R-1',as_of_date:'2026-11-30',lot_code:'LOT, A',received_date:'2026-10-01',remaining_qty:'2.125',source_type:'warehouse_balance_report',evidence_reference:'report-1'}];
    wrapper.vm.lotCompleteConfirmed=true;
    expect(importInventoryLotBalances).not.toHaveBeenCalled();
    importInventoryLotBalances.mockResolvedValue({success:false,message:'backend rejected'});
    await wrapper.vm.submitLotCsv();await flushPromises();
    expect(importInventoryLotBalances).toHaveBeenCalledWith(expect.objectContaining({lots:[expect.objectContaining({lot_code:'LOT, A',remaining_qty:'2.125'})]}));
    expect(wrapper.text()).toContain('成功 0 组，失败 1 组');
    wrapper.unmount();
  });

  it('shows imported historical cost coverage without monthly ledger gaps or invented turnover', async () => {
    const turnover={status:'unavailable',value:null,reason:'historical_turnover_balances_unavailable',cost_basis:'imported_period_cost',ledger_start_month:'2026-12',period_cost_coverage:{status:'incomplete',expected_days:'30.5',covered_days:'27.25',missing_range_count:24,missing_ranges:[{sku_id:4,warehouse_id:2,start:'2026-11-04',end:'2026-11-06'}],conflicting_range_count:0,conflicting_ranges:[],source:'ProductCostVersion',matched_version_count:3}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='capital'?{capital_metrics:{...stock.capital_metrics,turnover}}:section==='platform'?{platform_operations:stock.platform_operations}:stock}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    expect(wrapper.text()).toContain('历史导入期间单位成本');
    expect(wrapper.text()).toContain('月台账启用点 2026-12');
    expect(wrapper.text()).toContain('应覆盖 SKU仓库·天：30');
    expect(wrapper.text()).toContain('已覆盖 SKU仓库·天：27');
    expect(wrapper.text()).toContain('缺少历史期初期末库存估值，无法计算周转');
    expect(wrapper.text()).not.toContain('缺月 0');
    expect(wrapper.text()).not.toContain('0 次');
    expect(wrapper.text()).toContain('缺失期间 24 个日期区间');
    wrapper.unmount();
  });

  it('shows core first and serializes platform then capital while keeping core interactive', async () => {
    let finishCore,finishPlatform;
    fetchInventoryDashboard.mockImplementation(({section})=>section==='core'?new Promise(resolve=>{finishCore=resolve}):section==='platform'?new Promise(resolve=>{finishPlatform=resolve}):Promise.resolve({success:true,data:{capital_metrics:stock.capital_metrics}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});
    expect(fetchInventoryDashboard.mock.calls.map(([p])=>p.section)).toEqual(['core']);
    finishCore({success:true,data:stock});await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    expect(wrapper.vm.loading).toBe(false);expect(wrapper.text()).toContain('100 件在手');
    expect(fetchInventoryDashboard.mock.calls.map(([p])=>p.section)).toEqual(['core','platform']);
    finishPlatform({success:true,data:{platform_operations:stock.platform_operations}});await flushPromises();
    expect(fetchInventoryDashboard.mock.calls.map(([p])=>p.section)).toEqual(['core','platform','capital']);
    wrapper.unmount();
  });
  it('does not start old capital after a filter change aborts the previous platform', async () => {
    let oldPlatform;
    fetchInventoryDashboard.mockImplementation(({section,site_code})=>section==='platform'&&!site_code?new Promise(resolve=>{oldPlatform=resolve}):Promise.resolve({success:true,data:section==='core'?stock:section==='platform'?{platform_operations:stock.platform_operations}:{capital_metrics:stock.capital_metrics}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    await wrapper.find('details.extended-details').trigger('toggle', { }); wrapper.vm.toggleExtensions({currentTarget:{open:true}}); await flushPromises();
    wrapper.vm.draft.site_code='PH';await wrapper.vm.applyFilters();await flushPromises();
    oldPlatform({success:true,data:{platform_operations:{stale:true}}});await flushPromises();
    const capitals=fetchInventoryDashboard.mock.calls.filter(([p])=>p.section==='capital');
    expect(capitals).toHaveLength(1);expect(capitals[0][0].site_code).toBe('PH');
    expect(wrapper.vm.data.platform_operations.stale).toBeUndefined();wrapper.unmount();
  });

  it('shows summary cache timing separately and refreshes the applied filters instead of click events or drafts', async () => {
    const withCache={...stock,cache:{generated_at:'2026-12-04T01:00:00Z',expires_at:'2026-12-04T01:01:00Z',cache_hit:true,max_age_seconds:60}};
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?withCache:section==='platform'?{platform_operations:stock.platform_operations}:{capital_metrics:stock.capital_metrics}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.text()).toContain('汇总计算时间');expect(wrapper.text()).toContain('缓存复用');expect(wrapper.text()).toContain('最近同步');
    wrapper.vm.applied.site_code='MY';wrapper.vm.draft.site_code='PH';
    const button=wrapper.findAll('button').find(b=>b.text()==='刷新汇总');await button.trigger('click');await flushPromises();
    const core=fetchInventoryDashboard.mock.calls.filter(([p])=>p.section==='core').at(-1)[0];
    expect(core).toMatchObject({site_code:'MY',force_refresh:true});expect(core.site_code).not.toBe('PH');
    const extensions=fetchInventoryDashboard.mock.calls.filter(([p])=>p.section!=='core');expect(extensions.every(([p])=>!p.force_refresh)).toBe(true);
    wrapper.unmount();
  });

  it('keeps old data and applied filters when processing has not finished and never starts extensions', async () => {
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();fetchInventoryDashboard.mockClear();fetchInventoryDashboard.mockResolvedValue({success:true,data:{processing:true,retry_after:2}});
    wrapper.vm.draft.site_code='PH';await wrapper.vm.applyFilters();await flushPromises();
    expect(wrapper.vm.applied.site_code).toBe('');expect(wrapper.vm.data.totals.on_hand).toBe(100);expect(wrapper.text()).toContain('库存汇总正在更新');expect(fetchInventoryDashboard.mock.calls.map(([p])=>p.section)).toEqual(['core']);wrapper.unmount();
  });

  it('keeps business sections visible before core returns instead of a blank page', async () => {
    fetchInventoryDashboard.mockImplementation(()=>new Promise(()=>{}));const wrapper=mount(InventoryDashboard,{global:{stubs}});
    expect(wrapper.find('[aria-label="库存概览占位"]').exists()).toBe(true);expect(wrapper.find('[aria-label="库存风险占位"]').exists()).toBe(true);
    expect(wrapper.text()).toContain('库存资金');expect(wrapper.text()).toContain('仓库库存分布');expect(wrapper.text()).toContain('期间出入库趋势');expect(wrapper.text()).not.toContain('0 件在手');wrapper.unmount();
  });
  it('keeps placeholders and a retry action when initial processing or failure has no data', async () => {
    fetchInventoryDashboard.mockResolvedValue({success:true,data:{processing:true}});const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.vm.data).toBeNull();expect(wrapper.text()).toContain('汇总正在计算');expect(wrapper.text()).toContain('重新读取汇总');wrapper.unmount();
  });
  it('distinguishes actual zero from missing quantities and shows risk before extensions', async () => {
    fetchInventoryDashboard.mockImplementation(({section})=>Promise.resolve({success:true,data:section==='core'?{...stock,totals:{on_hand:0,available:null,reserved:0}}:section==='platform'?{platform_operations:{status:'empty'}}:{capital_metrics:{}}}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();expect(wrapper.text()).toContain('0 件在手');expect(wrapper.text()).toContain('可用 —');const text=wrapper.text();expect(text.indexOf('预计断货')).toBeLessThan(text.indexOf('平台经营'));wrapper.unmount();
  });

  it('shows only proven freshness times and optional published batch status', async () => {
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();expect(wrapper.text()).toContain('估值计算更新时间待获取');expect(wrapper.text()).toContain('预警计算更新时间待获取');
    wrapper.vm.data.precompute={source:'published_inventory_batches',generated_at:'2026-12-04T08:00:00Z',stale:true,build_status:'ready',batch_fingerprint:'123456789abcdef'};await flushPromises();expect(wrapper.text()).toContain('已过期，等待后台更新');expect(wrapper.text()).toContain('批次 12345678');expect(wrapper.text()).not.toContain('published_inventory_batches');wrapper.unmount();
  });
  it('draws actual inbound/outbound series and never converts unknown movement values to zero', async () => {
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();wrapper.vm.data.movement_trend={status:'available',items:[{date:'2026-10-01',inbound:99999,outbound:99999},{date:'2026-12-03',inbound:null,outbound:0,on_hand:999},{date:'2026-12-04',inbound:10,outbound:5,on_hand:2000}]};await flushPromises();
    const lines=wrapper.findAll('svg[aria-label="近14日实际出入库数量"] polyline');expect(lines[0].attributes('points')).toBe('390,20');expect(lines[1].attributes('points')).toBe('45,140 390,80');expect(wrapper.text()).toContain('近14日出入库趋势');wrapper.unmount();
  });

  it('prefers frozen core batch age and leaves missing evidence buckets unknown', async () => {
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();wrapper.vm.data.lot_age={status:'partial',buckets:{'0_30':0,'31_60':0},coverage:{expected_qty:100,reconciled_qty:0,uncovered_qty:100,unknown_quantity_rows:0}};await flushPromises();const box=wrapper.find('.lot-age-overview');expect(box.text()).toContain('分段数量未知');expect(box.findAll('.age-bucket-grid strong').every(x=>x.text()==='—')).toBe(true);expect(box.text()).not.toContain('MYR');
    wrapper.vm.data.lot_age={status:'partial',buckets:{'0_30':9},coverage:{expected_qty:100,reconciled_qty:9,uncovered_qty:91}};await flushPromises();expect(box.findAll('.age-bucket-grid strong')[0].text()).toBe('9');expect(box.text()).toContain('已对账部分');wrapper.unmount();
  });

  it('formats inventory CNY totals and warehouse amounts as two decimals without changing source precision', async()=>{
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();wrapper.vm.data.cost={status:'available',by_currency:[{currency:'CNY',value:'11049907.337',sku_count:4369}],by_warehouse:[{currency:'CNY',warehouse_id:1,warehouse_name:'真实仓',value:'9562987.741'}],coverage:{ratio:0.95}};await flushPromises();expect(wrapper.find('.money').text()).toContain('11,049,907.34');expect(wrapper.find('.chart-grid').text()).toContain('9,562,987.74');expect(wrapper.vm.data.cost.by_currency[0].value).toBe('11049907.337');wrapper.unmount();
  });

  it('renders summary first then reads at most two pinned blocks and isolates a failed block',async()=>{
    const pending={};fetchInventoryDashboard.mockImplementation(p=>p.section!=='core'?Promise.resolve({success:true,data:{}}):p.subsection==='summary'?Promise.resolve({success:true,data:{...stock,warehouses:undefined,precompute:{result_id:'generation-1',build_status:'ready'}}}):new Promise(resolve=>{pending[p.subsection]=resolve}));
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();
    expect(wrapper.text()).toContain('100 件在手');expect(fetchInventoryDashboard.mock.calls.map(([p])=>p.subsection)).toEqual(['summary','warehouses','trend']);
    pending.warehouses({success:true,data:{warehouses:stock.warehouses,precompute:{result_id:'generation-1'}}});await flushPromises();expect(pending.age).toBeDefined();expect(wrapper.vm.blockStates.warehouses.loading).toBe(false);
    pending.age({success:true,data:{lot_age:{status:'available',coverage:{reconciled_qty:4},buckets:{'0_30':4}},precompute:{result_id:'wrong-generation'}}});pending.trend({success:false,message:'offline'});await flushPromises();
    expect(wrapper.vm.blockStates.age.error).not.toBe('');expect(wrapper.vm.data.lot_age).toBeUndefined();expect(wrapper.vm.blockStates.trend.error).not.toBe('');expect(wrapper.vm.data.totals.on_hand).toBe(100);
    const chunks=fetchInventoryDashboard.mock.calls.filter(([p])=>p.result_id);expect(chunks.every(([p])=>p.result_id==='generation-1'&&!p.force_refresh)).toBe(true);wrapper.unmount();
  });
  it('cancels old pinned blocks when filters change and refresh never carries an old token',async()=>{
    const old={};fetchInventoryDashboard.mockImplementation(p=>{if(p.section!=='core')return Promise.resolve({success:true,data:{}});const id=p.site_code?'new-generation':'old-generation';if(p.subsection==='summary')return Promise.resolve({success:true,data:{...stock,precompute:{result_id:id}}});if(id==='old-generation')return new Promise(resolve=>old[p.subsection]=resolve);return Promise.resolve({success:true,data:{precompute:{result_id:id},warehouses:[{warehouse_name:'新仓',on_hand:2}]}})});
    const wrapper=mount(InventoryDashboard,{global:{stubs}});await flushPromises();wrapper.vm.draft.site_code='PH';await wrapper.vm.applyFilters();await flushPromises();old.warehouses({success:true,data:{warehouses:[{warehouse_name:'旧仓',on_hand:99}],precompute:{result_id:'old-generation'}}});old.trend({success:true,data:{precompute:{result_id:'old-generation'}}});await flushPromises();expect(wrapper.vm.data.warehouses[0].warehouse_name).toBe('新仓');expect(fetchInventoryDashboard.mock.calls.some(([p])=>p.result_id==='old-generation'&&p.subsection==='age')).toBe(false);
    await wrapper.vm.refreshSummary();await flushPromises();const summary=fetchInventoryDashboard.mock.calls.filter(([p])=>p.subsection==='summary').at(-1)[0];expect(summary.force_refresh).toBe(true);expect(summary.result_id).toBeUndefined();wrapper.unmount();
  });

});
