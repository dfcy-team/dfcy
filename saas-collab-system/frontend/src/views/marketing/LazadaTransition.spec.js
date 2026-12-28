// @vitest-environment jsdom
import {mount,flushPromises} from '@vue/test-utils';
import {expect,it,vi} from 'vitest';
import LazadaTransition from './LazadaTransition.vue';
import {flashRequest} from '../../api/lazadaFlash';
vi.mock('../../api/lazadaFlash',()=>({flashRequest:vi.fn()}));

it('reviews first, sends each at most once and stops on an uncertain result',async()=>{
  const rows=['1','2','3'].map(id=>({id,storeId:9,status:'NOT_START',sku_count:5,start:'2030-01-01 12:00:00',end:'2030-01-01 18:00:00'}));
  for(const row of rows) flashRequest.mockResolvedValueOnce({...row,store:9,count:5,future:true,ticket:'example'});
  flashRequest.mockResolvedValueOnce({verified:true,id:'1'}).mockRejectedValueOnce(new Error('timeout'));
  const w=mount(LazadaTransition,{shallow:true,global:{stubs:{ElDialog:{template:'<div><slot name="footer"/></div>'}}}});
  await w.vm.show(rows,false);
  expect(flashRequest.mock.calls.map(c=>c[2].op)).toEqual(['review','review','review']);
  const button=w.findAllComponents({name:'ElButton'}).at(-1);
  button.vm.$emit('click');
  button.vm.$emit('click');
  await flushPromises();
  expect(flashRequest.mock.calls.filter(c=>c[2].op==='apply').map(c=>c[2].id)).toEqual(['1','2']);
  expect(w.emitted('changed')).toHaveLength(1);
});
