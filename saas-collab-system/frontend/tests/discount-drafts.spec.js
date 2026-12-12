import {afterEach,expect,it,vi} from 'vitest';
import {mount,flushPromises} from '@vue/test-utils';
import ElementPlus from 'element-plus';
import Drafts from '../src/views/marketing/DiscountDrafts.vue';
const request=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:request}));

let w;
const meta={id:'one',revision:'v1',name:'调价表',saved_at:'2026-12-01T10:00:00Z',count:2};
const rows=[{store_id:'',activity_ids:[],spu:''},{store_id:1,spu:'A',spec1:'01',price:'',activity_ids:[2]}];
function start(platform){
  request.mockReset().mockImplementation(async c=>{
    if(c.url.endsWith('draft/'))return {success:true,data:{...meta,revision:'v2'}};
    if(c.url.endsWith('activities/'))return {success:true,data:{rows:[{id:2,name:'活动'}]}};
    return {success:true,data:c.params.draft==='list'?{rows:[meta]}:{...meta,rows}};
  });
  w=mount(Drafts,{props:{platform,rows:[rows[0]],stores:[{id:1,authorization:{read:true}}]},global:{plugins:[ElementPlus]}});
}
afterEach(()=>{w?.unmount();vi.useRealTimers();});
it.each(['shopee','tiktok','lazada'])('isolated draft actions on %s',async p=>{
  start(p);await flushPromises();
  expect(w.text()).toContain('恢复草稿');
  await w.vm.$.setupState.restore(meta);await flushPromises();
  const restored=w.emitted('restore')[0][0];
  expect(restored[1].spec1).toBe('01');
  expect(restored).toHaveLength(2);
  expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true);
  await w.setProps({rows:restored});await flushPromises();
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  for(const price of ['1','12','120'])await w.setProps({rows:[restored[0],{...restored[1],price}]});
  await vi.advanceTimersByTimeAsync(1600);await flushPromises();
  const writes=request.mock.calls.filter(([c])=>c.method==='post');
  expect(writes).toHaveLength(1);
  expect(writes[0][0].url).toContain('/'+p+'/draft/');
  expect(writes[0][0].data).toMatchObject({action:'save',id:'one',revision:'v1'});
  expect(writes[0][0].data.rows[1]).toMatchObject({price:'120',spec1:'01'});
  expect(writes[0][0].data.rows[1]).not.toHaveProperty('activities');
});
it('preserves the new revision after a previous submission finishes',async()=>{
  start('shopee');await flushPromises();
  await w.setProps({rows});
  const ref=await w.vm.flush();
  expect(ref.id).toBe('one');
  w.vm.submitted('batch',ref);
  w.vm.finished({id:'batch',status:'partial'});
  expect(w.vm.$.setupState.current.id).toBe('one');
  w.vm.finished({id:'batch',status:'succeeded'});
  expect(w.vm.$.setupState.current).toBeNull();
});
