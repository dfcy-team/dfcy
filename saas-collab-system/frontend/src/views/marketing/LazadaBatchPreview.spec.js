// @vitest-environment jsdom
import {mount,flushPromises} from '@vue/test-utils';
import {expect,it,vi} from 'vitest';
import LazadaBatchPreview from './LazadaBatchPreview.vue';
import {flashRequest} from '../../api/lazadaFlash';
vi.mock('../../api/lazadaFlash',()=>({flashRequest:vi.fn()}));

it('skips unbound and busy stores and sends a draft once after confirmation',async()=>{
  flashRequest.mockResolvedValueOnce({rows:[{status:'pending'}]})
    .mockResolvedValueOnce({rows:[]})
    .mockResolvedValueOnce({source:'123',slots:[{recommended:true,action:'ready',start:'2030-01-01 18:00:00'}],version:1})
    .mockResolvedValueOnce({rows:[{}],eligible:1,discount:5,stock:5,snapshot:'example',version:1});
  const w=mount(LazadaBatchPreview,{shallow:true,global:{stubs:{ElDialog:{template:'<div><slot name="footer"/></div>'}}}});
  await w.vm.show([{id:1,bound:false},{id:2,bound:true},{id:3,bound:true}]);
  expect(flashRequest.mock.calls.some(c=>c[1]==='post')).toBe(false);
  const action=w.findAllComponents({name:'ElButton'}).at(-1);
  action.vm.$emit('click');
  action.vm.$emit('click');
  await flushPromises();
  expect(flashRequest.mock.calls.filter(c=>c[1]==='post')).toEqual([['lazada/3/execution/','post',
    {op:'draft',source:'123',start:'2030-01-01 18:00:00',snapshot:'example'}]]);
  w.unmount();
});

it('posts one managed batch and reuses its id after a lost response',async()=>{
  flashRequest.mockReset();
  for(let i=0;i<3;i++) {
    flashRequest.mockResolvedValueOnce({source:'123',slots:[{recommended:true,action:'ready',start:'2030-01-01 18:00:00'}],version:1})
      .mockResolvedValueOnce({rows:[{}],eligible:1,discount:5,stock:5,snapshot:'a'.repeat(64),version:1});
  }
  flashRequest.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({id:99});
  const w=mount(LazadaBatchPreview,{shallow:true,global:{stubs:{ElDialog:{template:'<div><slot name="footer"/></div>'}}}});
  await w.vm.show([1,2,3].map(id=>({id,bound:false,preview_route:'v1'})));
  const button=w.findAllComponents({name:'ElButton'}).at(-1);
  button.vm.$emit('click');
  button.vm.$emit('click');
  await flushPromises();
  button.vm.$emit('click');
  await flushPromises();
  const writes=flashRequest.mock.calls.filter(c=>c[1]==='post');
  expect(writes).toHaveLength(2);
  expect(writes[0][0]).toBe('lazada/batches/');
  expect(writes[0][2].stores.map(s=>s.store_id)).toEqual([1,2,3]);
  expect(writes[0][2].request_id).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
  expect(w.emitted('created')).toEqual([[99]]);
  w.unmount();
});

it('routes LZ10PH and LZ7PH to RPA2 and shows the rejection without retrying',async()=>{
  flashRequest.mockReset();
  for(let i=0;i<2;i++){
    flashRequest.mockResolvedValueOnce({rule:{run_count:4},version:1,source:'123',
      slots:[{recommended:true,start:'2030-01-01 12:00:00',action:'ready'}]})
      .mockResolvedValueOnce({rows:[{}],eligible:1,discount:5,stock:5,snapshot:'b'.repeat(64),version:1});
  }
  flashRequest.mockRejectedValueOnce({response:{status:400,data:{message:'规则已变化'}}});
  const w=mount(LazadaBatchPreview,{shallow:true});
  await w.vm.show([{id:51,code:'LZ10PH'},{id:49,code:'LZ7PH'}].map(s=>({...s,preview_route:'v1',bound:true})));
  const vm=w.vm.$.setupState;
  await vm.queue();
  expect(vm.jobs.map(j=>j.state)).toEqual(['下发失败：规则已变化','下发失败：规则已变化']);
  expect(vm.jobs.every(j=>!j.ready)).toBe(true);
  const writes=flashRequest.mock.calls.filter(c=>c[1]==='post');
  expect(writes).toHaveLength(1);
  expect(writes[0][0]).toBe('lazada/batches/');
  expect(writes[0][2].stores.map(s=>[s.store_id,s.run_count])).toEqual([[51,4],[49,4]]);
  w.unmount();
});

it('can preview one slot without changing a four-slot rule',async()=>{
  flashRequest.mockReset();
  const rule={run_count:4};
  flashRequest.mockResolvedValueOnce({rule,version:1,source:'123',
    slots:[{recommended:true,start:'2030-01-01 12:00:00',action:'ready'}]})
    .mockResolvedValueOnce({rows:[{}],eligible:1,discount:5,stock:5,snapshot:'b'.repeat(64),version:1})
    .mockResolvedValueOnce({id:27});
  const w=mount(LazadaBatchPreview,{shallow:true});
  await w.vm.show([{id:51,code:'LZ10PH',preview_route:'v1',bound:true}]);
  const vm=w.vm.$.setupState;
  expect(vm.jobs[0].maxCount).toBe(4);
  vm.jobs[0].runCount=undefined;
  await vm.queue();
  expect(flashRequest).toHaveBeenCalledTimes(2);
  vm.jobs[0].runCount=1;
  await vm.queue();
  expect(flashRequest.mock.calls[2][2].stores[0].run_count).toBe(1);
  expect(rule.run_count).toBe(4);
  w.unmount();
});

it('labels catalog fallback and sends a single managed preview only',async()=>{
  flashRequest.mockReset();
  flashRequest.mockResolvedValueOnce({rule:{run_count:4},version:1,source:'123',
    slots:[{recommended:true,start:'2030-01-01 18:00:00',action:'ready'}]})
    .mockResolvedValueOnce({source:'catalog',rows:[{}],eligible:1,discount:5,stock:5,snapshot:'c'.repeat(64),version:1})
    .mockResolvedValueOnce({id:28});
  const w=mount(LazadaBatchPreview,{shallow:true});
  await w.vm.show([{id:49,code:'LZ7PH',preview_route:'v1',bound:true}]);
  const vm=w.vm.$.setupState;
  expect(vm.jobs[0]).toMatchObject({source:'catalog',runCount:1,maxCount:1});
  await vm.queue();
  expect(flashRequest.mock.calls[2][2].stores[0]).toMatchObject({source:'catalog',store_id:49,run_count:1});
  w.unmount();
});
