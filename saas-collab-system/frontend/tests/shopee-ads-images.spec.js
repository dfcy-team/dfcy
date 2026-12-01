import {mount,flushPromises} from '@vue/test-utils';
import {describe,it,expect,vi,beforeEach} from 'vitest';
vi.mock('vue-router',()=>({useRoute:()=>({query:{store_id:8,period_start:'2026-11-23',period_end:'2026-11-23'}})}));
vi.mock('../src/api/advertising',()=>({fetchAdvertisingPerformance:vi.fn()}));
vi.mock('../src/api/request',()=>({requestApi:vi.fn()}));
import {fetchAdvertisingPerformance as api} from '../src/api/advertising';
import {requestApi} from '../src/api/request';
import Page from '../src/components/ShopeeAdsAnalysis.vue';
const data={shop_daily:[{id:1,store_id:8,report_date:'2026-11-23',currency:'PHP',data:{}}],campaign:[{id:2,campaign_id:'ad1',data:{ad_name:'Product',item_id_list:['item1']}}]};
const stubs={ElSelect:{template:'<div><slot /></div>'},ElOption:true,ElDatePicker:true,ElButton:{template:'<button><slot /></button>'},ElTabs:true,ElTabPane:true,ElAlert:true,ElSkeleton:true,ElEmpty:true,ElTable:{props:['data'],template:'<div><slot v-for="row in data" :row="row" /></div>'},ElTableColumn:true,ElPagination:true,ElRadioGroup:true,ElRadioButton:true,ElInput:true,ElPopover:true};
beforeEach(()=>{api.mockReset();requestApi.mockReset();api.mockImplementation(async p=>({success:true,data:{results:data[p.kind]||[],count:(data[p.kind]||[]).length,stores:[{store_id:8,store__name:'Store'}]}}));});
describe('advertising product images',()=>{
 it('looks up existing product images by current store and product id only',async()=>{requestApi.mockResolvedValue({success:true,data:{results:[{store:9,platform_product_id:'item1',platform_image_url:'https://example.com/wrong.jpg'},{store:8,platform_product_id:'item1',platform_image_url:'https://example.com/correct.jpg'}]}});const w=mount(Page,{global:{stubs}});await flushPromises();expect(requestApi).toHaveBeenCalledWith({url:'/api/internal/listings/product-details/',method:'get',params:{store_id:8,platform_product_id:'item1',page:1,page_size:100}});expect(w.vm.images['8:item1']).toBe('https://example.com/correct.jpg');w.unmount();});
 it('keeps data usable if image permission or source is unavailable',async()=>{requestApi.mockRejectedValue(new Error('denied'));const w=mount(Page,{global:{stubs}});await flushPromises();expect(w.vm.images['8:item1']).toBe('');expect(w.text()).toContain('已获取数据小计');w.unmount();});
});
