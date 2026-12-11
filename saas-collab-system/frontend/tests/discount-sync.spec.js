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
  wrapper=mount(Workspace,{props:{platform:'shopee'},global:{stubs:{teleport:true,ElButton:button,ElTabs:slot,ElTabPane:slot,ElAlert:defineComponent({props:['title'],template:'<p>{{title}}</p>'}),ElSkeleton:true,ElTable:true,ElTableColumn:true,ElDrawer:true,ElDialog:defineComponent({props:['modelValue','title'],template:'<section v-if="modelValue" role="dialog" :aria-label="title"><slot/><slot name="footer"/></section>'}),ElDropdown:slot,ElDropdownMenu:slot,ElDropdownItem:slot,ElPopover:defineComponent({template:'<span><slot name="reference"/></span>'})}}});
});
afterEach(()=>wrapper.unmount());
const state=()=>wrapper.vm.$.setupState;
async function chooseStore(id){await wrapper.find('.quick-table [data-col="0"]').trigger('dblclick');const option=wrapper.findAll('.sheet-options button').find(b=>id?b.text().startsWith('SP'+id+' ·'):b.text()==='清空店铺');await option.trigger('click');await flushPromises();}
it.each(['shopee','tiktok'])('%s selecting a store syncs without opening details',async platform=>{
  shops[0].sync.stale=true;await wrapper.setProps({platform});await flushPromises();
  let finish;const fallback=transport.getMockImplementation();
  transport.mockImplementation(c=>c.url.endsWith('batches/batch/')?new Promise(resolve=>{finish=resolve;}):fallback(c));
  await chooseStore('1');await flushPromises();
  expect(state().syncing).toBe(1);expect(state().syncDialogOpen).toBe(false);
  expect(wrapper.find('.sync-task-bar').exists()).toBe(true);
  expect(state().configs[0].activitiesPending).toBe(true);
  await wrapper.find('.sync-task-bar button').trigger('click');expect(state().syncDialogOpen).toBe(true);
  state().syncDialogOpen=false;
  completed=true;shops[0]={...shops[0],sync:{...shops[0].sync,status:'succeeded',stale:false}};
  finish({success:true,data:{id:'batch',status:'succeeded',rows:[{store_id:1,status:'succeeded',target:{activities:1,items:5},message:'同步完成'}],more:false}});
  await flushPromises();expect(state().syncDialogOpen).toBe(false);
  expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);
  expect(transport.mock.calls.filter(([c])=>c.url.endsWith('sync/'))).toHaveLength(1);
});
it('joining a queued TikTok quick sync after store selection does not open details',async()=>{
  await flushPromises();await wrapper.setProps({platform:'tiktok'});await flushPromises();
  shops[0].sync={status:'queued',scope:'quick',stale:true,batch_id:'batch'};
  await chooseStore('1');await flushPromises();
  expect(state().syncDialogOpen).toBe(false);
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
  expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);
});
it('waits for a background preview without submitting prices',async()=>{
  await flushPromises();let resolve;
  const prior=transport.getMockImplementation();
  transport.mockImplementation(c=>{
    if(c.url.endsWith('/preview/'))return Promise.resolve({success:true,data:{read_batch_id:'read-preview'}});
    if(c.url.endsWith('batches/read-preview/'))return new Promise(r=>{resolve=r;});
    return prior(c);
  });
  const pending=state().quickPreview();await flushPromises();
  expect(state().previewOpen).toBe(false);expect(state().busy).toBe(true);
  resolve({success:true,data:{status:'succeeded',preview:{id:'p',targets:[]}}});
  await pending;await flushPromises();expect(state().previewOpen).toBe(true);
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('submit/'))).toBe(false);
});
it('rejects a completed preview if the draft changed while reading',async()=>{
  await flushPromises();let resolve;const prior=transport.getMockImplementation();
  transport.mockImplementation(c=>{
    if(c.url.endsWith('/preview/'))return Promise.resolve({success:true,data:{read_batch_id:'read-preview'}});
    if(c.url.endsWith('batches/read-preview/'))return new Promise(r=>{resolve=r;});
    return prior(c);
  });
  const pending=state().quickPreview();await flushPromises();state().configs[0].price='999';
  resolve({success:true,data:{status:'succeeded',preview:{id:'p',targets:[]}}});
  await pending;await flushPromises();expect(state().previewData).toBe(null);
  expect(state().error).toContain('配置已改变');
});
it('all queues only authorized stores and refreshes counts and lists',async()=>{
  await flushPromises();await state().syncCommand('store');await flushPromises();
  expect(transport.mock.calls.find(([c])=>c.url.endsWith('sync/'))[0].data.store_ids).toEqual([1]);
  expect(wrapper.text()).toContain('SP1（1）');
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('activities/'))).toBe(true);
});
it('quick pricing refreshes only ongoing headers even when full sync is fresh',async()=>{
  await flushPromises();await chooseStore('1');await flushPromises();
  expect(transport.mock.calls.filter(([c])=>c.url.endsWith('sync/')).map(([c])=>c.data.scope)).toEqual(['quick']);
});
it('stale store must synchronize before enabling activity selection',async()=>{
  shops[0].sync.stale=true;await flushPromises();await chooseStore('1');await flushPromises();
  const calls=transport.mock.calls.map(([c])=>c.url);
  expect(calls.findIndex(s=>s.endsWith('sync/'))).toBeLessThan(calls.findIndex(s=>s.endsWith('activities/')));
  expect(state().configs[0].activitiesPending).toBe(false);expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);
});
it('failed stale sync keeps activity selection blocked and exposes retry',async()=>{
  shops[0].sync.stale=true;failed=true;await flushPromises();await chooseStore('1');await flushPromises();
  expect(state().configs[0].activity_ids).toEqual([]);
  expect(state().syncDialogOpen).toBe(false);
  expect(wrapper.text()).toContain('读取被拒绝');failed=false;await wrapper.find('.quick-table [data-col="1"]').trigger('dblclick');await flushPromises();expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);
});
it('unauthorized options are disabled and direct sync is rejected',async()=>{
  await flushPromises();await wrapper.find('.quick-table [data-col="0"]').trigger('dblclick');expect(wrapper.findAll('.sheet-options button').some(b=>b.text().startsWith('SP2'))).toBe(false);
  await state().syncStores([2]);expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
});
it('joins an already queued store instead of submitting a duplicate',async()=>{
  shops[0].sync={status:'queued',scope:'quick',stale:true,batch_id:'batch'};await flushPromises();await chooseStore('1');await flushPromises();
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('sync/'))).toBe(false);
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('batches/batch/'))).toBe(true);
});
it.each(['shopee','tiktok'])('%s requests quick headers separately while full history sync is queued',async platform=>{
  await wrapper.setProps({platform});await flushPromises();
  shops[0].sync={status:'queued',scope:'full',stale:true,batch_id:'full-history'};
  await flushPromises();await chooseStore('1');await flushPromises();
  expect(transport.mock.calls.find(([c])=>c.url.endsWith('sync/'))[0].data.scope).toBe('quick');
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('batches/full-history/'))).toBe(false);
});
it('ignores old store result after selection changes',async()=>{
  await flushPromises();let resolve;transport.mockImplementation(c=>c.url.endsWith('workspace/')?new Promise(r=>{resolve=r;}):Promise.resolve({success:true,data:{rows:[],more:false}}));
  await chooseStore('1');await flushPromises();await chooseStore('');await flushPromises();
  resolve({success:true,data:{rows:shops,more:false}});await flushPromises();
  expect(state().configs[0].store_id).toBe('');expect(state().configs[0].activities).toEqual([]);
});
it('manual success refreshes quick-price selectable activities',async()=>{
  await flushPromises();await chooseStore('1');await flushPromises();
  expect(state().configs[0].activities).toEqual([{id:101,name:'Current'}]);await state().syncStores([1]);await flushPromises();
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

it.each(['shopee','tiktok','lazada'])('%s accepts Seller SKU segments without per-cell catalog reads',async platform=>{
  await flushPromises();await wrapper.setProps({platform});await flushPromises();
  const col=platform==='lazada'?1:2;
  await wrapper.find(`.quick-table [data-col="${col}"]`).trigger('dblclick');
  await wrapper.find('.cell-editor').setValue('HYYL510');await wrapper.find('.cell-editor').trigger('blur');
  expect(state().configs[0].spu).toBe('HYYL510');
  expect(transport.mock.calls.some(([c])=>c.url.endsWith('catalog/'))).toBe(false);
});
