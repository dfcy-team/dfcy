import { expect,it,vi } from 'vitest';
import { flushPromises,mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
const request=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:request}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';

it.each(['shopee','tiktok','lazada'])('%s counts, original line and confirmed price change',async platform=>{
  const target={op:'price',seller_sku:'SAMPLE-01-M',before:{price:'11.500000',original_price:'20.000000'},after:{price:'16'},currency:'PHP',rows:[8]};
  const record={id:'fixture',source:'quick',status:'partial',store_code:'A1',store_count:2,sku_count:3,config_count:1,
    configs:[{line:8,store:'A1',spu:'SAMPLE',spec1:'01',spec2:'M',activities:[],covered:2,matched:3,counts:{succeeded:1,failed:2}}],
    result_counts:{succeeded:1,failed:2},rows:[
      {id:1,status:'succeeded',target:{...target,readback_price:'12.000000'}},
      {id:2,status:'failed',target},{id:3,status:'failed',target:{...target,readback_price:'11.5'}}]};
  request.mockReset().mockImplementation(async c=>({success:true,data:c.url.endsWith('batches/fixture/')?record:
    c.params?.stats?{status_counts:{succeeded:27,partial:1,queued:2,running:1},rows:[record]}:{rows:[]}}));
  const w=mount(Workspace,{props:{platform},attachTo:document.body,global:{plugins:[ElementPlus]}});
  try{
    await flushPromises();
    const state=w.vm.$.setupState;
    state.tab='records';await state.loadRecords();await flushPromises();
    expect(document.querySelector('.record-stats').textContent).toContain('31');
    expect(document.body.textContent).toContain('A1 等 2 家');
    document.querySelector('[data-record-filter="in_progress"]').click();await flushPromises();
    expect(request.mock.calls.at(-1)[0].params).toMatchObject({status:'in_progress',page:1});
    await state.openRecord(record);await flushPromises();
    expect(document.body.textContent).toContain('已被覆盖 2');
    const tabs=[...document.querySelectorAll('.record-views button')];
    expect(tabs.map(b=>b.getAttribute('aria-pressed'))).toEqual(['true','false']);
    tabs[1].click();await flushPromises();
    expect(document.querySelector('.execution-items')).toBeTruthy();
    tabs[0].click();await flushPromises();
    expect(document.querySelector('.config-trace')).toBeTruthy();
    state.showLine(record.configs[0]);await flushPromises();
    expect(request.mock.calls.at(-1)[0].params.line).toBe(8);
    const text=document.querySelector('.execution-items').textContent;
    for(const header of ['原折扣价','目标促销价','回读价','实际变动'])expect(text).toContain(header);
    expect(text).not.toContain('11.500000');
    expect(state.deltaText(record.rows[0])).toBe('+0.5');
    expect(state.deltaText(record.rows[1])).toBe('');
    expect(state.deltaText(record.rows[2])).toBe('0');
    expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true);
  }finally{w.unmount();document.body.innerHTML='';}
});
