import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent } from 'vue';
const transport=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:transport}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';
const slot=defineComponent({template:'<section><slot/><slot name="footer"/></section>'});
let wrapper;
const state=()=>wrapper.vm.$.setupState;
beforeEach(async()=>{
  transport.mockReset().mockImplementation(async c=>({success:true,data:c.url.endsWith('draft/')?{id:'sheet',revision:'v1'}:{rows:[],more:false}}));
  wrapper=mount(Workspace,{props:{platform:'shopee'},global:{stubs:{DiscountQuickSheet:true,ElButton:slot,ElTabs:slot,ElTabPane:slot,ElAlert:true,ElSkeleton:true,ElTable:true,ElTableColumn:true,ElDrawer:true,ElDialog:true,ElDropdown:true,ElDropdownMenu:true,ElDropdownItem:true,ElPopover:true}}});
  await flushPromises();
  state().stores=[{id:1,code:'TEST',currency:'PHP',authorization:{read:true}}];
  state().configs=[{key:'a',store_id:1,activity_ids:[10],spu:'ABC',spec1:'',spec2:'80',price:'229'}, {key:'blank',activity_ids:[]}, {key:'c',store_id:1,activity_ids:[10],spu:'ABC',spec1:'01',spec2:'80',price:'225'}];
  await flushPromises();
  transport.mockClear();
});
afterEach(()=>wrapper.unmount());
it.each(['shopee','tiktok','lazada'])('only confirms a local sheet on %s', async platform=>{
  const draft=state().configs;
  await wrapper.setProps({platform});await flushPromises();
  state().stores=[{id:1,code:'TEST',currency:'PHP',authorization:{read:true}}];
  state().configs=draft;
  await flushPromises();transport.mockClear();
  state().quickPreview();await flushPromises();
  expect(transport).not.toHaveBeenCalled();
  expect(state().quickOpen).toBe(true);
  await Promise.all([state().confirmQuick(),state().confirmQuick()]);
  const writes=transport.mock.calls.filter(([c])=>c.method==='post');
  expect(writes).toHaveLength(2);
  expect(writes[0][0].url.endsWith('/draft/')).toBe(true);
  const c=writes[1][0];
  expect(c.data.draft).toEqual({id:'sheet',revision:'v1'});
  expect(c.url.endsWith('/submit/')).toBe(true);
  expect(c.data.row_numbers).toEqual([1,3]);
  expect(c.data.configs[0].activity_ids).toEqual(platform==='lazada'?[]:[10]);
  expect(c.data.configs[1].spec1).toBe('01');
});
it('uses the same request identity when the response is lost',async()=>{
  transport.mockImplementation(async c=>{if(c.url.endsWith('draft/'))return {success:true,data:{id:'sheet',revision:'v1'}};throw new Error('timeout');});
  state().quickPreview();await state().confirmQuick();
  state().quickPreview();await state().confirmQuick();
  const ids=transport.mock.calls.filter(([c])=>c.url.endsWith('submit/')).map(([c])=>c.data.request_id);
  expect(ids.length).toBe(2);expect(ids[0]).toBeTruthy();expect(ids[0]).toBe(ids[1]);
});
it('discards edited or cross-platform confirmation',async()=>{
  state().quickPreview();state().configs[0].price='45';await state().confirmQuick();
  expect(transport).not.toHaveBeenCalled();
  state().quickPreview();await wrapper.setProps({platform:'lazada'});await flushPromises();
  expect(state().quickOpen).toBe(false);
});
it('blocks conflicts and invalid precision without any request',()=>{
  state().configs[2].spec1='';state().configs[2].spu='abc';
  state().quickPreview();expect(state().quickOpen).toBe(false);
  state().configs[2].spec1='01';state().configs[0].price='1.123';
  state().quickPreview();expect(state().quickOpen).toBe(false);
  expect(transport).not.toHaveBeenCalled();
});

it('previews five stores locally without exposing the retired reader',async()=>{
  state().stores=['SP11PH','SP13PH','SP14PH','SP21PH','SP22PH'].map((code,i)=>({id:i+1,code,currency:'PHP',authorization:{read:true}}));
  const template=state().configs[0];
  state().configs=state().stores.map(s=>({...template,key:String(s.id),store_id:s.id,activity_ids:[s.id+10]}));
  await flushPromises();transport.mockClear();
  wrapper.findComponent({name:'DiscountQuickSheet'}).vm.$emit('preview');
  await flushPromises();
  expect(state().quickDraft.row_numbers).toEqual([1,2,3,4,5]);
  expect(state().quickOpen).toBe(true);
  expect(transport).not.toHaveBeenCalled();
  expect(state().resumePreview).toBeUndefined();
});
