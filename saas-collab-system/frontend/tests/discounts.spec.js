import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent } from 'vue';

const transport = vi.hoisted(() => vi.fn());
vi.mock('../src/api/request', () => ({ default: transport }));
vi.mock('../src/stores/auth', () => ({useAuthStore:()=>({hasPermission:()=>true})}));
import { changedItems, copyConfig, discountRequest } from '../src/api/discounts';
import DiscountWorkspace from '../src/views/marketing/DiscountWorkspace.vue';
import DiscountQuickSheet from '../src/views/marketing/DiscountQuickSheet.vue';

const stub = defineComponent({props:['modelValue'],template:'<section><slot/><slot name="footer"/></section>'});
const button = defineComponent({props:['disabled'],emits:['click'],template:'<button :disabled="disabled" @click="$emit(\'click\')"><slot/></button>'});
function mountPage(platform='shopee', overrides={}) {
  return mount(DiscountWorkspace,{props:{platform},global:{stubs:{ElButton:button,ElTabs:stub,ElTabPane:stub,ElAlert:defineComponent({props:['title'],template:'<p>{{title}}</p>'}),ElSkeleton:true,ElTable:true,ElTableColumn:true,ElDrawer:true,ElDialog:true,ElDropdown:true,ElDropdownMenu:true,ElDropdownItem:true,ElPopover:defineComponent({template:'<span><slot name="reference"/></span>'}),...overrides}}});
}
const store={id:1,code:'SP1',name:'Synthetic',currency:'PHP',timezone:'Asia/Manila',authorization:{state:'unauthorized',label:'未授权',read:false,write:false},activity_count:0};
beforeEach(()=>{transport.mockReset();transport.mockImplementation(async config=>({success:true,data:config.url.endsWith('workspace/')?{rows:[store],more:false}:{rows:[],more:false}}));});

describe('discount request and configuration',()=>{
  it('fails closed and forwards cancellation',async()=>{const controller=new AbortController();await discountRequest('shopee','activities/',{signal:controller.signal});expect(transport.mock.calls[0][0]).toMatchObject({noMockFallback:true,signal:controller.signal});});
  it('rejects a false success envelope',async()=>{transport.mockResolvedValue({success:false,message:'未授权'});await expect(discountRequest('lazada','sync/',{method:'post'})).rejects.toThrow('未授权');});
  it('does not allow arbitrary platform paths',async()=>{await expect(discountRequest('../finance','activities/')).rejects.toThrow();expect(transport).not.toHaveBeenCalled();});
  it('copy without activities leaves selection empty',()=>{const r={store_id:1,activity_ids:[10],activities:[{id:10}],spu:'ABC',price:'10'};expect(copyConfig(r,['store_id','spu','price'])).toMatchObject({store_id:1,activity_ids:[],spu:'ABC',price:'10'});});
  it('copy without shop cannot retain activity identities',()=>{const r={store_id:1,activity_ids:[10],activities:[{id:10}]};expect(copyConfig(r,['activity_ids'])).toMatchObject({store_id:'',activity_ids:[]});});
  it('copy arrays are independent',()=>{const r={store_id:1,activity_ids:[10],activities:[{id:10}]};const result=copyConfig(r,['store_id','activity_ids']);result.activity_ids.push(11);expect(r.activity_ids).toEqual([10]);});
  it('LZ copies date intent only when selected',()=>{const row={time_mode:'set',start:'2026-12-01',end:'2026-12-02'};expect(copyConfig(row,[])).toMatchObject({time_mode:'keep',start:'',end:''});expect(copyConfig(row,['time'])).toMatchObject(row);});
  it('metadata-only editing does not rewrite untouched SKU prices',()=>{const originals={'1:2':{price:'10',purchase_limit:1}};expect(changedItems(originals,{'1:2':{product_id:'1',sku_id:'2',price:'10',purchase_limit:1,op:'price'}})).toEqual([]);});
  it('keeps removals and only changed edits',()=>{const originals={'1:2':{price:'10'}};expect(changedItems(originals,{'1:2':{product_id:'1',sku_id:'2',price:'9'}})).toHaveLength(1);});
});

describe('real page without authorization',()=>{
  it.each(['shopee','tiktok','lazada'])('%s shows three tabs and empty shop configuration',async platform=>{const wrapper=mountPage(platform);await flushPromises();expect(wrapper.find('.quick-table [data-col="0"]').text()).toBe('选择店铺');expect(wrapper.text()).toContain('尚未接入可用的店铺授权');expect(wrapper.text()).not.toContain('自动延续');wrapper.unmount();});
  it('does not query platform activities when selecting an unauthorized store',async()=>{const wrapper=mountPage();await flushPromises();await wrapper.find('.quick-table [data-col="0"]').trigger('dblclick');expect(wrapper.findAll('.sheet-options button').some(b=>b.text().startsWith('SP1'))).toBe(false);await flushPromises();expect(transport.mock.calls.filter(([c])=>c.url.endsWith('activities/'))).toHaveLength(0);wrapper.unmount();});
  it('shop configuration is discarded across platforms',async()=>{const wrapper=mountPage();await flushPromises();await wrapper.find('.quick-table [data-col="2"]').trigger('dblclick');await wrapper.find('.cell-editor').setValue('ABC');await wrapper.find('.cell-editor').trigger('blur');await wrapper.setProps({platform:'lazada'});await flushPromises();expect(wrapper.find('.quick-table [data-col="1"]').text()).toBe('');wrapper.unmount();});
  it('does not apply draft search until query',async()=>{const wrapper=mountPage();await flushPromises();const input=wrapper.find('input[placeholder="搜索"]');await input.setValue('Draft only');expect(transport.mock.calls.filter(([c])=>c.url.endsWith('activities/'))).toHaveLength(0);await input.trigger('keyup.enter');await flushPromises();expect(transport.mock.calls.find(([c])=>c.url.endsWith('activities/'))[0].params.search).toBe('Draft only');wrapper.unmount();});
  it('aborts in-flight reads on unmount',async()=>{let signal;transport.mockImplementation(config=>{signal=config.signal;return new Promise(()=>{});});const wrapper=mountPage();wrapper.unmount();expect(signal.aborted).toBe(true);});
});


describe('prototype parity',()=>{
  it('lets a new activity include a product and purchase limit in its preview',async()=>{
    const wrapper=mountPage('shopee',{ElDrawer:stub});await flushPromises();
    await wrapper.findAll('button').find(node=>node.text()==='创建活动').trigger('click');
    const drawer=wrapper.find('.discount-overlay');
    await drawer.find('select').setValue('1');await flushPromises();
    expect(transport.mock.calls.some(([config])=>config.url.endsWith('catalog/')&&config.params.purpose==='create')).toBe(true);
    await drawer.find('input[placeholder="平台商品ID"]').setValue('123');
    await drawer.find('input[placeholder="规格ID；无规格SP填0"]').setValue('456');
    await drawer.find('input[placeholder="促销价"]').setValue('10');
    await drawer.find('input[placeholder="限购数量，0为不限"]').setValue('2');
    await drawer.findAll('button').find(node=>node.text()==='加入本次编辑').trigger('click');
    await drawer.findAll('button').find(node=>node.text()==='预览修改').trigger('click');await flushPromises();
    const sent=transport.mock.calls.find(([config])=>config.url.endsWith('preview/'))?.[0];
    expect(sent.data).toMatchObject({op:'create',items:[{product_id:'123',sku_id:'456',price:'10',purchase_limit:2,op:'add'}]});
    wrapper.unmount();
  });
  it('forwards record source filtering without changing activity search',async()=>{
    const wrapper=mountPage();await flushPromises();
    const select=wrapper.findAll('select').find(node=>node.find('option[value="verify"]').exists());
    await select.setValue('manage');await flushPromises();
    expect(transport.mock.calls.some(([config])=>config.url.endsWith('batches/')&&config.params.source==='manage')).toBe(true);
    wrapper.unmount();
  });
});


it.each(['shopee','tiktok'])('%s keeps prototype quick-price columns and footer action',async platform=>{
  const wrapper=mountPage(platform);await flushPromises();
  const headers=wrapper.findAll('.quick-table th').map(node=>node.text());
  expect(headers.slice(6,9)).toEqual(['目标促销价','原价','原折扣价']);
  expect(wrapper.find('.quick-table select[multiple]').exists()).toBe(false);
  await wrapper.find('.quick-table [data-col="1"]').trigger('dblclick');
  expect(wrapper.find('.sheet-message').text()).toContain('先选择店铺');
  expect(wrapper.find('.quick-footer button').text()).toBe('预览改价');
  wrapper.unmount();
});


it('clears sheet rows with undo instead of using the retired copy dialog',async()=>{
  const wrapper=mountPage('tiktok');await flushPromises();
  await wrapper.find('.quick-table [data-col="2"]').trigger('dblclick');await wrapper.find('.cell-editor').setValue('QA-COPY-SPU');await wrapper.find('.cell-editor').trigger('blur');
  await wrapper.findAll('button').find(b=>b.text()==='清空全部').trigger('click');
  expect(wrapper.find('.quick-table [data-col="2"]').text()).toBe('QA-COPY-SPU');
  await wrapper.findAll('button').find(b=>b.text()==='确认清空').trigger('click');expect(wrapper.find('.quick-table [data-col="2"]').text()).toBe('');
  await wrapper.findAll('button').find(b=>b.text()==='撤销').trigger('click');expect(wrapper.find('.quick-table [data-col="2"]').text()).toBe('QA-COPY-SPU');
  wrapper.unmount();
});


it('shows record loading failures instead of leaving an unhandled promise',async()=>{
  const wrapper=mountPage();await flushPromises();
  transport.mockImplementation(async config=>{if(config.url.endsWith('batches/'))throw new Error('Synthetic record read failed');return {success:true,data:{rows:[],more:false}};});
  const select=wrapper.findAll('select').find(node=>node.find('option[value="verify"]').exists());
  await select.setValue('manage');await flushPromises();
  expect(wrapper.text()).toContain('Synthetic record read failed');
  wrapper.unmount();
});

it('remaps filtered blank rows to their displayed source lines and invalidates old prices on edits',async()=>{
  transport.mockImplementation(async config=>({success:true,data:config.url.endsWith('workspace/')?{rows:[store],more:false}:config.url.endsWith('preview/')?{id:'preview-test',targets:[{rows:[1],store_id:1,before:{price:'9',original_price:'20'}}]}:{rows:[],more:false}}));
  const wrapper=mountPage();await flushPromises();
  const sheet=wrapper.findComponent(DiscountQuickSheet),blank=copyConfig({},[]),filled={...copyConfig({},[]),store_id:1,spu:'ABC',spec2:'I',price:'10',activity_ids:[7],activities:[{id:7,name:'Activity'}]};
  sheet.vm.$emit('update:modelValue',[blank,filled]);await flushPromises();sheet.vm.$emit('preview',[filled]);await flushPromises();
  const payload=transport.mock.calls.find(([c])=>c.url.endsWith('preview/'))[0].data;
  expect(payload.configs).toHaveLength(1);expect(payload.configs[0]).toMatchObject({spu:'ABC',spec2:'I',price:'10'});
  const rows=wrapper.findAll('.quick-table tbody tr');expect(rows[0].text()).toContain('待预览');expect(rows[1].text()).toContain('20');
  sheet.vm.$emit('update:modelValue',[blank,{...filled,price:'11'}]);await flushPromises();expect(wrapper.findAll('.sheet-price').every(cell=>cell.text().includes('待预览')||cell.text().includes('店铺原币'))).toBe(true);
  wrapper.unmount();
});
