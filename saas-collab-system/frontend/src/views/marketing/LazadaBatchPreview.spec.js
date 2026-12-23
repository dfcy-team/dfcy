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
