import {createPinia,setActivePinia} from 'pinia';
import {beforeEach,afterEach,describe,it,expect,vi} from 'vitest';
import {mount,flushPromises} from '@vue/test-utils';
import InventoryAgeTurnover from '../src/views/inventory/InventoryAgeTurnover.vue';
import {fetchInventoryAgeTurnover,exportInventoryAgeTurnover} from '../src/api/inventoryAgeTurnover';
vi.mock('../src/api/inventoryAgeTurnover',()=>({fetchInventoryAgeTurnover:vi.fn(),exportInventoryAgeTurnover:vi.fn()}));
const generation='2026-12-03T14:00:00+00:00';
const row=(key,units)=>({key,sku_code:'SAME-SKU',legacy_sku_code:'OLD',product_name:'库存商品',warehouse_name:`仓库${key}`,country_code:'PH',on_hand:units,available:units,age:{average_days:30,oldest_days:200,over180_units:0,unknown_units:0,batches:[]},turnover:{status:'insufficient_data',days:null},forecast:{status:'insufficient_data'}});
const base={rows:Array.from({length:20},(_,i)=>row(String(i),1)),summary:{on_hand:100,over180_units:12,unknown_units:3,slow_units:0},total:21,page:1,page_size:20,generated_at:generation,options:{countries:[{code:'PH',name:'菲律宾'}],warehouses:[]}};
const result=(metric,units,rows=[],total=rows.length,unevaluated=0)=>({success:true,data:{...base,rows,total,drilldown:{metric,total_units:units,matched_rows:total,unevaluated_rows:unevaluated}}});
// jsdom omits the browser Blob URL API; provide test-only spies.
const urlApiOriginal = {create: URL.createObjectURL, revoke: URL.revokeObjectURL};
let wrappers=[];
beforeEach(()=>{if (!URL.createObjectURL) URL.createObjectURL=vi.fn();if (!URL.revokeObjectURL) URL.revokeObjectURL=vi.fn();vi.clearAllMocks();fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:base});});
afterEach(()=>{wrappers.forEach(w=>w.unmount());wrappers=[];vi.restoreAllMocks();if (!urlApiOriginal.create) delete URL.createObjectURL;if (!urlApiOriginal.revoke) delete URL.revokeObjectURL;});
async function start(){const w=mount(InventoryAgeTurnover,{attachTo:document.body});wrappers.push(w);await flushPromises();return w;}
async function open(w,label){await w.get(`[aria-label="查看${label}明细"]`).trigger('click');await flushPromises();return w.get('.metric-dialog');}

describe('库存指标穿透明细',()=>{
 it('四张卡片均可点击，穿透使用已提交筛选及同一计算快照',async()=>{
  const w=await start();expect(w.findAll('.kpi-card')).toHaveLength(4);
  await w.get('.filters select').setValue('PH'); // Unsaved edits must not change the card's scope.
  fetchInventoryAgeTurnover.mockResolvedValueOnce(result('over180_units',12,[{...row('old',80),contribution_units:12,age:{over180_units:12,batches:[{inbound_id:1,inbound_date:'2026-01-01',age_days:200,remaining_units:12},{inbound_id:2,inbound_date:'2026-11-01',age_days:32,remaining_units:68}]}}]));
  const dialog=await open(w,'库龄超180天');const request=fetchInventoryAgeTurnover.mock.calls.at(-1)[0];
  expect(request).toMatchObject({drilldown_metric:'over180_units',expected_generated_at:generation,days:30});expect(request.country_code).toBeUndefined();
  expect(dialog.text()).toContain('明细合计 12 件');expect(dialog.text()).toContain('80件');
  await dialog.get('.disclosure').trigger('click');expect(dialog.text()).toContain('2026-01-01');expect(dialog.text()).not.toContain('2026-11-01');
 });
 it('0件慢周转仍可穿透，说明未参与判断的记录',async()=>{
  const w=await start();fetchInventoryAgeTurnover.mockResolvedValueOnce(result('slow_units',0,[],0,21));
  const dialog=await open(w,'周转超90天');expect(dialog.text()).toContain('暂无符合该指标的明细');expect(dialog.text()).toContain('21 条记录因周转数据不足');expect(dialog.text()).toContain('0 件不代表全部库存周转正常');
 });
 it('分页保留贡献合计和原始快照',async()=>{
  const w=await start();fetchInventoryAgeTurnover.mockResolvedValueOnce(result('on_hand',100,base.rows.map(r=>({...r,contribution_units:1})),21));
  const dialog=await open(w,'实物库存');fetchInventoryAgeTurnover.mockResolvedValueOnce(result('on_hand',100,[{...row('last',80),contribution_units:80}],21));
  await dialog.findAll('button').find(b=>b.text()==='下一页').trigger('click');await flushPromises();
  expect(fetchInventoryAgeTurnover.mock.calls.at(-1)[0]).toMatchObject({page:2,page_size:20,drilldown_metric:'on_hand',expected_generated_at:generation});expect(dialog.text()).toContain('明细合计 100 件');expect(dialog.text()).toContain('仓库last');
 });
 it('快照更新不混入新明细，显示刷新提示',async()=>{
  const w=await start();fetchInventoryAgeTurnover.mockResolvedValueOnce({success:false,code:'REPORT_SNAPSHOT_CHANGED',message:'数据已更新，请刷新主报表后重新查看。'});
  const dialog=await open(w,'库龄未知');expect(dialog.get('[role=alert]').text()).toContain('刷新主报表');expect(dialog.find('tbody').exists()).toBe(false);
 });
 it('导出沿用全部指标结果、筛选和快照，关闭后忽略迟到响应',async()=>{
  const w=await start();fetchInventoryAgeTurnover.mockResolvedValueOnce(result('unknown_units',3,[{...row('unknown',80),contribution_units:3,age:{unknown_units:3}}]));
  const dialog=await open(w,'库龄未知');
  vi.spyOn(URL,'createObjectURL').mockReturnValue('blob:report');vi.spyOn(URL,'revokeObjectURL').mockImplementation(()=>{});vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{});
  exportInventoryAgeTurnover.mockResolvedValueOnce({success:true,blob:new Blob(['指标,本项数量\n未知,3'],{type:'text/csv'})});
  await dialog.findAll('button').find(b=>b.text()==='导出明细').trigger('click');await flushPromises();
  expect(exportInventoryAgeTurnover).toHaveBeenCalledWith(expect.objectContaining({drilldown_metric:'unknown_units',expected_generated_at:generation,export:'csv'}));
  await dialog.get('[aria-label="关闭明细"]').trigger('click');
  let resolve;fetchInventoryAgeTurnover.mockImplementationOnce(()=>new Promise(r=>{resolve=r;}));await open(w,'实物库存');await w.get('[aria-label="关闭明细"]').trigger('click');
  resolve(result('on_hand',100,[{...row('late',100),contribution_units:100}]));await flushPromises();expect(w.find('.metric-dialog tbody').exists()).toBe(false);
 });
 it('下载层归一化的409提供中文提示并可刷新主报表',async()=>{
  const w=await start();fetchInventoryAgeTurnover.mockResolvedValueOnce(result('on_hand',100,base.rows.map(r=>({...r,contribution_units:1})),21));
  const dialog=await open(w,'实物库存');exportInventoryAgeTurnover.mockResolvedValueOnce({success:false,code:'HTTP_409',http_status:409,message:'Request failed with status code 409',data:null});
  await dialog.findAll('button').find(b=>b.text()==='导出明细').trigger('click');await flushPromises();
  expect(dialog.get('[role=alert]').text()).toContain('刷新主报表后重新导出');expect(dialog.text()).not.toContain('Request failed');
  fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:base});await dialog.get('[role=alert] button').trigger('click');await flushPromises();
  expect(fetchInventoryAgeTurnover.mock.calls.at(-1)[0].drilldown_metric).toBeUndefined();expect(w.find('.metric-dialog tbody').exists()).toBe(false);
 });
 it('库存数据不足仍展示已有实际与加权日均销量',async()=>{
  fetchInventoryAgeTurnover.mockReset();
  fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...base,rows:[{...row('known',10),turnover:{status:'insufficient_data',days:null,daily_sales:3,average_inventory:null},forecast:{status:'insufficient_data',days:null,weighted_daily_sales:3.2,windows:{'7':21,'15':45,'30':120}}}]}});
  const w=await start();await w.get('.report .disclosure').trigger('click');
  const detail=w.get('.report .detail').text();expect(detail).toContain('实际平均日净销量 3件/天');expect(detail).toContain('加权日均销量 3.2件/天');expect(detail).toContain('按已有销售与退货记录计算');
 });
 it('净退货保留负日均值并说明无法计算周转天数',async()=>{
  fetchInventoryAgeTurnover.mockReset();
  fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...base,rows:[{...row('negative',10),turnover:{status:'no_sales',days:null,daily_sales:-0.4},forecast:{status:'no_sales',days:null,weighted_daily_sales:-0.2}}]}});
  const w=await start();await w.get('.report .disclosure').trigger('click');
  const detail=w.get('.report .detail').text();expect(detail).toContain('实际平均日净销量 -0.4件/天');expect(detail).toContain('加权日均销量 -0.2件/天');expect(detail).toContain('净销量≤0，暂不可计算天数');
 });

 it('独立阈值同步卡片表头穿透参数与批次边界',async()=>{
  fetchInventoryAgeTurnover.mockReset();
  const config={age_warning_days:120,turnover_warning_days:60,signature:'age:120:turnover:60'};
  fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...base,warning_config:config}});
  const w=await start();expect(w.find('[aria-label="查看库龄超120天明细"]').exists()).toBe(true);expect(w.find('[aria-label="查看周转超60天明细"]').exists()).toBe(true);expect(w.get('.report thead').text()).toContain('超120天');
  fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...result('over180_units',12,[{...row('configured',20),contribution_units:12,age:{batches:[{inbound_date:'exact boundary',age_days:120,remaining_units:8},{inbound_date:'above boundary',age_days:121,remaining_units:12}]}}]).data,warning_config:config}});
  const dialog=await open(w,'库龄超120天');expect(fetchInventoryAgeTurnover.mock.calls.at(-1)[0].expected_config_signature).toBe(config.signature);
  await dialog.get('.disclosure').trigger('click');expect(dialog.text()).toContain('above boundary');expect(dialog.text()).not.toContain('exact boundary');expect(dialog.text()).toContain('严格大于120天');
 });

});

 it('用户字段选择持久化且展开列数匹配，可恢复默认',async()=>{
  const pinia=createPinia();setActivePinia(pinia);pinia.state.value.auth={currentUser:{id:10,tenant_id:1}};
  localStorage.clear();const w=await start();await w.findAll('button').find(b=>b.text()==='显示字段').trigger('click');
  await w.get('.column-settings').findAll('input')[3].setValue(false);
  expect(w.findAll('.report>table>thead th').map(t=>t.text())).not.toContain('货值成本');
  expect(JSON.parse(localStorage.getItem('inventory-age-columns:1:10'))).toContain('stock_cost');
  await w.get('.column-settings').findAll('input')[4].setValue(false);await w.get('.column-settings').findAll('input')[5].setValue(false);
  exportInventoryAgeTurnover.mockResolvedValueOnce({success:false,message:'test-download-skipped'});await w.findAll('button').find(b=>b.text()==='导出报表').trigger('click');await flushPromises();
  const exported=exportInventoryAgeTurnover.mock.calls.at(-1)[0].visible_columns.split(',');expect(exported).not.toContain('stock_cost');expect(exported).not.toContain('purchase_transit_qty');expect(exported).not.toContain('purchase_production_qty');expect(exported).toContain('identity');
  await w.get('.report .disclosure').trigger('click');expect(w.get('.report .detail>td').attributes('colspan')).toBe('11');
  await w.findAll('button').find(b=>b.text()==='恢复默认').trigger('click');expect(w.findAll('.report>table>thead th').map(t=>t.text())).toContain('货值成本');
  pinia.state.value.auth={currentUser:{id:11,tenant_id:1}};await flushPromises();expect(w.findAll('.report>table>thead th')).toHaveLength(14);setActivePinia(undefined);
 });
