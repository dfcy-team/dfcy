// @vitest-environment jsdom
import {flushPromises, mount} from '@vue/test-utils';
import {beforeEach,expect,it,vi} from 'vitest';
import LazadaPlans from './LazadaPlans.vue';
import LazadaBatches from './LazadaBatches.vue';
import {flashRequest} from '../../api/lazadaFlash';

vi.mock('../../api/lazadaFlash',()=>({flashRequest:vi.fn()}));
beforeEach(()=>flashRequest.mockReset());

it('keeps a read-only plan screen free of write actions',async()=>{
  flashRequest.mockResolvedValueOnce({rows:[]});
  const w=mount(LazadaPlans,{shallow:true,props:{stores:[],configure:false,execute:false},
    global:{stubs:{
      ElButton:{template:'<button><slot/></button>'},ElTable:{template:'<div><slot/></div>'},
      ElTableColumn:{template:'<div><slot :row="row"/></div>',data:()=>({row:{id:1,name:'example',stores:[],managed:true}})},
    }}});
  await flushPromises();
  expect(w.text()).toContain('example');
  expect(w.text()).not.toContain('新建计划');
  expect(w.text()).not.toContain('立即预览');
  expect(flashRequest.mock.calls).toEqual([['lazada/plans/']]);
  w.unmount();
});

it('opens the requested business batch directly and stops polling on unmount',async()=>{
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  try {
    flashRequest.mockResolvedValueOnce({id:12,pending:1,checked:304,total:304,consistent:301,difference_skus:3,
      difference_rows:4,tasks:[],status:'running'}).mockResolvedValue({rows:[]});
    const w=mount(LazadaBatches,{shallow:true,props:{initial:12,execute:false},
      global:{stubs:{ElDialog:{template:'<div><slot/></div>'}}}});
    await flushPromises();
    expect(flashRequest.mock.calls[0]).toEqual(['lazada/batches/12/']);
    expect(w.text()).toContain('一致 301');
    expect(w.text()).toContain('差异 3 个 SKU');
    expect(w.text()).not.toContain('取消本批');
    w.unmount();
    await vi.advanceTimersByTimeAsync(11000);
    expect(flashRequest.mock.calls.filter(c=>c[0]==='lazada/batches/12/')).toHaveLength(1);
  } finally { vi.useRealTimers(); }
});
