vi.mock('../src/api/request',()=>({requestApi:vi.fn(async()=>({success:true,data:{results:[]}}))}));
import { mount,flushPromises } from '@vue/test-utils';
import { describe,it,expect,vi } from 'vitest';
vi.mock('vue-router',()=>({useRoute:()=>({query:{}})}));
vi.mock('../src/api/advertising',()=>({fetchAdvertisingPerformance:vi.fn()}));
import { fetchAdvertisingPerformance } from '../src/api/advertising';
import Page from '../src/components/ShopeeAdsAnalysis.vue';
const metric={impression:100,clicks:2,expense:10,broad_gmv:20,broad_order:1,broad_order_amount:1};
const record=(id,kind,data,campaign='1')=>({id,kind,data,campaign_id:campaign,store_id:8,currency:'PHP',report_timezone:'Asia/Manila',report_date:'2026-11-23'});
describe('Local SaaS advertising page',()=>{
 it('defaults to today rather than stale report dates and switches a single store',async()=>{
 const today=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Manila',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
 const data={shop_daily:[record(1,'shop_daily',{...metric,impression:160,clicks:4,expense:16,broad_item_sold:2})],campaign:[record(2,'campaign',{ad_name:'API activity'})],campaign_daily:[record(3,'campaign_daily',metric)],gms_campaign:[record(4,'gms_campaign',{...metric,impression:50,clicks:1,expense:5,broad_gmv:10,period_start:'2026-11-23',period_end:'2026-11-23'},'2')],gms_item:[],shop_hourly:[],campaign_hourly:[]};
 fetchAdvertisingPerformance.mockImplementation(async p=>({success:true,data:{results:data[p.kind]||[],count:(data[p.kind]||[]).length,stores:[{store_id:8,store__name:'Local store'},{store_id:9,store__name:'Second store'}]}}));
 const w=mount(Page,{global:{stubs:{ElSelect:{template:'<div><slot /></div>'},ElOption:true,ElDatePicker:true,ElButton:{template:'<button><slot /></button>'},ElTabs:{template:'<div><slot /></div>'},ElTabPane:true,ElAlert:true,ElSkeleton:true,ElEmpty:true,ElTable:true,ElPagination:true,ElRadioGroup:true,ElRadioButton:true,ElInput:true,ElPopover:true},mocks:{$route:{query:{}}}}});
 await flushPromises();expect(w.findAll('.metric')[0].text()).toContain('150');expect(w.text()).toContain('本地已同步真实报表');expect(fetchAdvertisingPerformance.mock.calls.slice(1).every(([p])=>p.platform==='shopee'&&p.store_id===8&&p.period_start===today&&p.period_end===today)).toBe(true);const buttons=w.findAll('.store-options button');expect(buttons.map(b=>b.text())).toEqual(['Local store','Second store']);expect(buttons[0].attributes('aria-pressed')).toBe('true');fetchAdvertisingPerformance.mockClear();await buttons[1].trigger('click');await flushPromises();expect(buttons[1].attributes('aria-pressed')).toBe('true');expect(fetchAdvertisingPerformance.mock.calls.every(([p])=>p.store_id===9&&p.period_start===today&&p.period_end===today)).toBe(true);expect(fetchAdvertisingPerformance).toHaveBeenCalled();fetchAdvertisingPerformance.mockClear();await buttons[1].trigger('click');expect(fetchAdvertisingPerformance).not.toHaveBeenCalled();w.unmount();
 });
});
