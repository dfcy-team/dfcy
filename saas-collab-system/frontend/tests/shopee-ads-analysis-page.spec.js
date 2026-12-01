import { mount,flushPromises } from '@vue/test-utils';
import { describe,it,expect,vi } from 'vitest';
vi.mock('vue-router',()=>({useRoute:()=>({query:{}})}));
vi.mock('../src/api/advertising',()=>({fetchAdvertisingPerformance:vi.fn()}));
import { fetchAdvertisingPerformance } from '../src/api/advertising';
import Page from '../src/components/ShopeeAdsAnalysis.vue';
const metric={impression:100,clicks:2,expense:10,broad_gmv:20,broad_order:1,broad_order_amount:1};
const record=(id,kind,data,campaign='1')=>({id,kind,data,campaign_id:campaign,store_id:8,currency:'PHP',report_timezone:'Asia/Manila',report_date:'2026-11-23'});
describe('Local SaaS advertising page',()=>{
 it('requests local scoped pages and displays persisted GMS and single facts once',async()=>{
 const data={shop_daily:[record(1,'shop_daily',{...metric,impression:160,clicks:4,expense:16,broad_item_sold:2})],campaign:[record(2,'campaign',{ad_name:'API activity'})],campaign_daily:[record(3,'campaign_daily',metric)],gms_campaign:[record(4,'gms_campaign',{...metric,impression:50,clicks:1,expense:5,broad_gmv:10,period_start:'2026-11-23',period_end:'2026-11-23'},'2')],gms_item:[],shop_hourly:[],campaign_hourly:[]};
 fetchAdvertisingPerformance.mockImplementation(async p=>({success:true,data:{results:data[p.kind]||[],count:(data[p.kind]||[]).length,stores:[{store_id:8,store__name:'Local store'}]}}));
 const w=mount(Page,{global:{stubs:{ElSelect:{template:'<div><slot /></div>'},ElOption:true,ElDatePicker:true,ElButton:{template:'<button><slot /></button>'},ElTabs:{template:'<div><slot /></div>'},ElTabPane:true,ElAlert:true,ElSkeleton:true,ElEmpty:true,ElTable:true,ElPagination:true,ElRadioGroup:true,ElRadioButton:true,ElInput:true,ElPopover:true},mocks:{$route:{query:{}}}}});
 await flushPromises();expect(w.findAll('.metric')[0].text()).toContain('150');expect(w.text()).toContain('本地已同步真实报表');expect(fetchAdvertisingPerformance.mock.calls.slice(1).every(([p])=>p.platform==='shopee'&&p.store_id===8&&p.period_start==='2026-11-23')).toBe(true);w.unmount();
 });
});
