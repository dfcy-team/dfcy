import { mount, flushPromises } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';
vi.mock('vue-router',()=>({useRoute:()=>({query:{period_start:'2026-11-30',period_end:'2026-11-30'}})}));
vi.mock('../src/api/request',()=>({requestApi:vi.fn(async()=>({success:true,data:{results:[]}}))}));
vi.mock('../src/api/advertising',()=>({fetchAdvertisingPerformance:vi.fn()}));
import { fetchAdvertisingPerformance as api } from '../src/api/advertising';
import Page from '../src/components/ShopeeAdsAnalysis.vue';
const stubs={ElDatePicker:true,ElButton:{props:['disabled'],template:'<button :disabled="disabled"><slot /></button>'},ElTabs:{template:'<div><slot /></div>'},ElTabPane:true,ElSkeleton:{template:'<div class="skeleton" />'},ElAlert:{props:['title'],template:'<p role="alert">{{title}}</p>'},ElRadioGroup:{name:'ElRadioGroup',template:'<div />'},ElRadioButton:true,ElTable:true,ElTableColumn:true,ElPagination:true,ElInput:true,ElSelect:true,ElPopover:true,ElEmpty:true};
const metric={impression:10,clicks:2,expense:10,broad_gmv:20,broad_order:1,broad_item_sold:1};
const row=(id,kind,data)=>({id,kind,data,campaign_id:String(id),store_id:8,currency:'PHP',report_timezone:'Asia/Manila',report_date:'2026-11-30'});
const reply=(rows=[])=>({success:true,data:{results:rows,count:rows.length,stores:[{store_id:8,store__name:'First'},{store_id:9,store__name:'Second'}]}});
const normal=p=>reply(p.kind==='shop_daily'?[row(1,p.kind,metric)]:p.kind==='campaign'?[row(2,p.kind,{ad_name:'Activity'})]:p.kind==='campaign_daily'?[row(2,p.kind,{...metric,expense:p.store_id===9?60:10})]:[]);
beforeEach(()=>{api.mockReset();});
describe('Advertising loading latency and correctness',()=>{
 it('shows complete daily data before hourly responses and loads GMS items only on demand',async()=>{
  const pending=[];api.mockImplementation(p=>p.kind.endsWith('_hourly')?new Promise(resolve=>pending.push(()=>resolve(reply()))):Promise.resolve(normal(p)));
  const w=mount(Page,{global:{stubs}});await flushPromises();
  expect(w.find('.skeleton').exists()).toBe(false);expect(w.findAll('.metric')[6].text()).toContain('10.00');expect(w.text()).toContain('正在加载小时趋势');expect(w.find('.plot').exists()).toBe(false);expect(api.mock.calls.some(([p])=>p.kind==='gms_item')).toBe(false);
  w.findComponent({name:'ElRadioGroup'}).vm.$emit('update:modelValue','gms');await flushPromises();
  pending.forEach(resolve=>resolve());await flushPromises();expect(api.mock.calls.filter(([p])=>p.kind==='gms_item')).toHaveLength(1);expect(w.text()).not.toContain('正在加载小时趋势');w.unmount();
 });
 it('bounds all report requests to two while fetching pages in parallel',async()=>{
  let active=0,peak=0;api.mockImplementation(async p=>{active++;peak=Math.max(peak,active);await Promise.resolve();active--;if(p.kind==='campaign_hourly'){const count=301,rows=Array.from({length:Math.min(100,count-(p.page-1)*100)},(_,i)=>row((p.page-1)*100+i,p.kind,{...metric,hour:0}));return {success:true,data:{results:rows,count}};}return normal(p);});
  const w=mount(Page,{global:{stubs}});await flushPromises();expect(peak).toBe(2);expect(api.mock.calls.filter(([p])=>p.kind==='campaign_hourly').map(([p])=>p.page)).toEqual([1,2,3,4]);expect(w.text()).not.toContain('加载失败');w.unmount();
 });
 it('keeps daily totals visible when hourly loading fails',async()=>{
  api.mockImplementation(async p=>{if(p.kind==='campaign_hourly')throw Error('Network unavailable');return normal(p);});
  const w=mount(Page,{global:{stubs}});await flushPromises();expect(w.findAll('.metric')[6].text()).toContain('10.00');expect(w.find('[role=alert]').text()).toContain('小时趋势加载失败');expect(w.find('.plot').exists()).toBe(false);w.unmount();
 });
 it('discards old store hourly responses after switching stores',async()=>{
  const pending=[];api.mockImplementation(p=>p.store_id===8&&p.kind.endsWith('_hourly')?new Promise(resolve=>pending.push(()=>resolve(reply([row(99,p.kind,{...metric,expense:999,hour:0})])))):Promise.resolve(normal(p)));
  const w=mount(Page,{global:{stubs}});await flushPromises();await w.findAll('.store-options button')[1].trigger('click');pending.forEach(resolve=>resolve());await flushPromises();expect(w.findAll('.metric')[6].text()).toContain('60.00');expect(w.text()).not.toContain('999');expect(w.findAll('.store-options button')[1].attributes('aria-pressed')).toBe('true');w.unmount();
 });
 it('keeps the new store skeleton while old initialization finishes',async()=>{
  const oldHourly=[];let newDaily;
  api.mockImplementation(p=>p.store_id===8&&p.kind.endsWith('_hourly')?new Promise(resolve=>oldHourly.push(()=>resolve(reply()))):p.store_id===9&&p.kind==='campaign_daily'?new Promise(resolve=>{newDaily=()=>resolve(normal(p));}):Promise.resolve(normal(p)));
  const w=mount(Page,{global:{stubs}});await flushPromises();await w.findAll('.store-options button')[1].trigger('click');oldHourly.forEach(resolve=>resolve());await flushPromises();expect(w.find('.skeleton').exists()).toBe(true);expect(w.findAll('.metric')).toHaveLength(0);newDaily();await flushPromises();expect(w.findAll('.metric')[6].text()).toContain('60.00');w.unmount();
 });
});
