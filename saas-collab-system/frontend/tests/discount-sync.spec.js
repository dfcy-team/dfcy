import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent } from 'vue';
const transport=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:transport}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';
const slot=defineComponent({template:'<section><slot/><slot name="footer"/><slot name="dropdown"/></section>'});
const button=defineComponent({props:['disabled'],emits:['click'],template:'<button :disabled="disabled" @click="$emit(\'click\')"><slot/></button>'});
const make=(id=1)=>({id,code:`SP${id}`,currency:'PHP',timezone:'Asia/Manila',authorization:{read:true,label:'读取验证通过'},activity_count:0,sync:{status:'succeeded',stale:false,last_success_at:new Date().toISOString()}});
let shops,completed,failed,wrapper;
beforeEach(()=>{
  shops=[make(),{...make(2),authorization:{read:false,label:'未授权'}}];completed=false;failed=false;
  transport.mockReset();transport.mockImplementation(async c=>{
    let data={rows:[],more:false};
    if(c.url.endsWith('workspace/'))data={rows:shops,more:false};
    if(c.url.endsWith('sync/'))data={id:'batch',status:'queued'};
    if(c.url.endsWith('batches/batch/')){
      if(!failed){completed=true;shops[0]={...shops[0],activity_count:1,sync:{status:'succeeded',stale:false,last_success_at:new Date().toISOString()}};}
      data={id:'batch',status:failed?'failed':'succeeded',rows:[{store_id:1,status:failed?'failed':'succeeded',target:{op:'sync',activities:1,items:5},message:failed?'读取被拒绝':'同步完成'}],more:false};
    }
    if(c.url.endsWith('activities/'))data={rows:completed?[{id:101,name:'Current'}]:[],more:false};
    return {success:true,data};
  });
  wrapper=mount(Workspace,{props:{platform:'shopee'},global:{stubs:{ElButton:button,ElTabs:slot,ElTabPane:slot,ElAlert:defineComponent({props:['title'],template:'<p>{{title}}</p>'}),ElSkeleton:true,ElTable:true,ElTableColumn:true,ElDrawer:true,ElDialog:defineComponent({props:['modelValue','title'],template:'<section v-if="modelValue" role="dialog" :aria-label="title"><slot/><slot name="footer"/></section>'}),ElDropdown:slot,ElDropdownMenu:slot,ElDropdownItem:slot,ElPopover:defineComponent({template:'<span><slot name="reference"/></span>'})}}});
});
afterEach(()=>wrapper.unmount());
const state=()=>wrapper.vm.$.setupState;
it('all queues only authorized stores and refreshes counts and lists',async()=>{
  await flushPromises();await state().syncCommand('store');await flushPromises();
  expect(transport.mock.calls.find(([c])=>c.url.endsWith('sync/'))[0].data.store_ids).toEqual([1]);
  expect(wrapper.text()).toContain('SP1（1）');
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('activities/'))).toBe(true);
});
it('fresh store uses local activities without submitting sync',async()=>{
  await flushPromises();await wrapper.find('.quick-table select').setValue('1');await flushPromises();
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
});
it('stale store must synchronize before enabling activity selection',async()=>{
  shops[0].sync.stale=true;await flushPromises();await wrapper.find('.quick-table select').setValue('1');await flushPromises();
  const calls=transport.mock.calls.map(([c])=>c.url);
  expect(calls.findIndex(s=>s.endsWith('sync/'))).toBeLessThan(calls.findIndex(s=>s.endsWith('activities/')));
  expect(wrapper.find('.activity-trigger').attributes('disabled')).toBeUndefined();
});
it('failed stale sync keeps activity selection blocked and exposes retry',async()=>{
  shops[0].sync.stale=true;failed=true;await flushPromises();await wrapper.find('.quick-table select').setValue('1');await flushPromises();
  expect(wrapper.find('.activity-trigger').attributes('disabled')).toBeDefined();
  expect(wrapper.text()).toContain('读取被拒绝');expect(wrapper.text()).toContain('重试同步');
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('activities/'))).toBe(false);
});
it('unauthorized options are disabled and direct sync is rejected',async()=>{
  await flushPromises();expect(wrapper.find('.quick-table option[value="2"]').attributes('disabled')).toBeDefined();
  await state().syncStores([2]);expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
});
it('joins an already queued store instead of submitting a duplicate',async()=>{
  shops[0].sync={status:'queued',stale:true,batch_id:'batch'};await flushPromises();await wrapper.find('.quick-table select').setValue('1');await flushPromises();
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('batches/batch/'))).toBe(true);
});
it('ignores old store result after selection changes',async()=>{
  await flushPromises();let resolve;transport.mockImplementation(c=>c.url.endsWith('workspace/')?new Promise(r=>{resolve=r;}):Promise.resolve({success:true,data:{rows:[],more:false}}));
  await wrapper.find('.quick-table select').setValue('1');await flushPromises();await wrapper.find('.quick-table select').setValue('');await flushPromises();
  resolve({success:true,data:{rows:shops,more:false}});await flushPromises();
  expect(state().configs[0].store_id).toBe('');expect(state().configs[0].activities).toEqual([]);
});
it('manual success refreshes quick-price selectable activities',async()=>{
  await flushPromises();await wrapper.find('.quick-table select').setValue('1');await flushPromises();
  expect(state().configs[0].activities).toEqual([]);await state().syncStores([1]);await flushPromises();
  expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);
});

it.each(['shopee','tiktok','lazada'])('%s shows synchronization in a dialog with counts instead of a page-height list',async platform=>{
  await flushPromises();await wrapper.setProps({platform});await flushPromises();
  await state().syncStores([1]);await flushPromises();
  const dialog=wrapper.find('[role="dialog"]');expect(dialog.exists()).toBe(true);
  expect(dialog.find('.sync-store-list').text()).toContain('SP1');
  expect(dialog.text()).toContain('5 条商品规格');expect(dialog.text()).toContain('成功 1');
  expect(wrapper.find('.sync-progress').exists()).toBe(false);
});

it('minimizing keeps polling and only a completed task hint can be dismissed',async()=>{
  await flushPromises();const fallback=transport.getMockImplementation();let resolve;
  transport.mockImplementation(c=>c.url.endsWith('batches/batch/')?new Promise(r=>{resolve=r;}):fallback(c));
  const running=state().syncStores([1]);await flushPromises();expect(state().syncing).toBe(1);
  state().syncDialogOpen=false;await flushPromises();
  expect(wrapper.find('.sync-task-bar').text()).toContain('0/1 店已结束');
  expect(wrapper.findAll('.sync-task-bar button')).toHaveLength(1);
  expect(state().syncing).toBe(1);
  resolve({success:true,data:{id:'batch',status:'succeeded',rows:[{store_id:1,status:'succeeded',target:{activities:1,items:5},message:'同步完成'}],more:false}});
  await running;await flushPromises();
  expect(wrapper.find('.sync-task-bar').text()).toContain('1/1 店已结束');
  await wrapper.find('.sync-task-bar button').trigger('click');await flushPromises();expect(state().syncDialogOpen).toBe(true);
  state().syncDialogOpen=false;await flushPromises();
  const close=wrapper.findAll('.sync-task-bar button').find(b=>b.text()==='关闭');await close.trigger('click');
  expect(wrapper.find('.sync-task-bar').exists()).toBe(false);
  expect(transport.mock.calls.filter(([c])=>c.url.endsWith('sync/'))).toHaveLength(1);
});

it('failed store reason and retry stay available inside the synchronization dialog',async()=>{
  await flushPromises();failed=true;await state().syncStores([1]);await flushPromises();
  expect(wrapper.find('.sync-store-card').text()).toContain('读取被拒绝');
  expect(wrapper.find('.sync-summary').text()).toContain('失败 1');
  failed=false;await wrapper.find('.sync-store-card button').trigger('click');await flushPromises();
  expect(wrapper.find('.sync-summary').text()).toContain('失败 0');
  expect(transport.mock.calls.filter(([c])=>c.url.endsWith('sync/'))).toHaveLength(2);
});

it('refresh restores an existing queued batch without submitting another sync',async()=>{
  await flushPromises();shops[0].sync={status:'queued',batch_id:'batch',message:'等待前序店铺完成',activities:0,items:0};
  await state().refresh();await flushPromises();
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
  expect(wrapper.find('.sync-task-bar').text()).toContain('1/1 店已结束');
});

it('switching platform clears the previous synchronization dialog and task hint',async()=>{
  await flushPromises();await state().syncStores([1]);await flushPromises();expect(state().syncDialogOpen).toBe(true);
  await wrapper.setProps({platform:'lazada'});await flushPromises();
  expect(state().syncDialogOpen).toBe(false);expect(wrapper.find('.sync-task-bar').exists()).toBe(false);
});

it.each(['shopee','tiktok','lazada'])('%s suggests seller SKU codes rather than platform display attributes',async platform=>{
  await flushPromises();await wrapper.setProps({platform});await flushPromises();
  const row={store_id:1,spu:'HYYL510',spec1:'13',spec2:'80',catalog:[
    {seller_sku:'HYYL510-13-80',spu:'',spec1:'#C',spec2:'80*120cm'},
    {seller_sku:'HYYL510-24-80',spu:'',spec1:'#E',spec2:'80*120cm'},
    {seller_sku:'',spu:'',spec1:'#D',spec2:'80*120cm'},
  ]};
  expect(state().suggestions(row,'spu')).toEqual(['HYYL510']);
  expect(state().suggestions(row,'spec1')).toEqual(['13','24']);
  expect(state().suggestions(row,'spec2')).toEqual(['80']);
  expect(state().skuPattern(row)).toBe('HYYL510-13-80');
});
