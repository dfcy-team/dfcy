import { expect,it,vi } from 'vitest';
import { flushPromises,mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
const request=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:request}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';

it.each(['shopee','tiktok','lazada'])('%s original lines, scope, restoration preview and execution timer',async platform=>{
  const target={op:'price',external_id:'123',seller_sku:'TEST-01-80',rows:[7],before:{price:'320',original_price:'400'},after:{price:'312'},readback_price:'312',currency:'PHP'};
  const record={id:'fixture',source:'quick',status:'succeeded',notification:'sent',configs:[{store:'EXAMPLE',line:7,spec1:'01',activities:['test'],matched:1,counts:{succeeded:1}}],rows:[{id:77,reversible:true,status:'succeeded',target}]};
  request.mockReset().mockImplementation(async c=>({success:true,data:c.url.endsWith('batches/fixture/')?record:{rows:[]}}));
  const w=mount(Workspace,{props:{platform},attachTo:document.body,global:{plugins:[ElementPlus]}});
  try{
    await flushPromises();
    const state=w.vm.$.setupState;
    await state.openRecord(record);await flushPromises();
    expect(document.body.textContent).toContain('飞书已发送');
    expect(document.body.textContent).toContain('01');
    state.showLine(record.configs[0]);await flushPromises();
    expect(request.mock.calls.at(-1)[0].params.line).toBe(7);
    expect(document.body.textContent).toContain('TEST-01-80');
    expect(state.deltaText(record.rows[0])).toBe('-8');
    state.chosen=[77];state.prepareRestore(false);await flushPromises();
    expect(state.restorePlan.rows[0]).toMatchObject({from:'312 PHP',to:'320 PHP'});
    expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true);
    state.restorePlan=null;
    vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
    state.track({...record,status:'running'});
    await vi.advanceTimersByTimeAsync(5001);
    expect(request.mock.calls.filter(([c])=>c.params?.progress)).toHaveLength(1);
    expect(state.runningRecord).toBeNull();
  }finally{vi.useRealTimers();w.unmount();document.body.innerHTML='';}
});
