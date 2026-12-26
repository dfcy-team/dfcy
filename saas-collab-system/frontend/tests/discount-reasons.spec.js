import { expect,it,vi } from 'vitest';
import { flushPromises,mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
const request=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:request}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';

it.each([
  ['shopee','failed','平台逐项拒绝。code=discount.item_ineligible Shopee: This item is already in another discount promotion.','This item is already','discount.item_ineligible'],
  ['shopee','failed','平台逐项拒绝。code=-10001','错误码 -10001','平台标识'],
  ['shopee','failed','平台逐项拒绝。code=discount.price-rule_not_met_for_this_product','平台拒绝','discount.price-rule_not_met_for_this_product'],
  ['shopee','failed','平台逐项拒绝。未识别平台错误码','未保留原始错误码','平台标识'],
  ['shopee','failed','Readonly discount sync execution budget exhausted; incomplete cache is not marked successful.','同步读取超时','未标为成功'],
  ['lazada','failed','Lazada 写入被拒绝。 HTTP 200 req-37e269fff1b6ec88 code=501 未分类#fc7cecfa5ec2 SKU_PRICE','价格更新被拒绝','E0501'],
  ['tiktok','uncertain','平台提交结果待核对，请勿直接重复提交。 HTTP 400 code=36009004 fields=products hints=required','商品列表','先只读回查'],
  ['shopee','dispatch_failed','任务未投递，未提交平台','未投递','任务服务'],
  ['shopee','failed','写前核对失败，未提交。平台读取失败，请稍后手动重试。','写前核对','未提交'],
  ['tiktok','failed','本组前序操作中断，此项未提交；可手动重试','前序中断','未提交'],
  ['lazada','failed','Lazada 写入被拒绝。 code=501 code=E0501 SKU_PRICE 平台提示价格锁定','价格锁定','锁价'],
  ['shopee','failed','Shopee 写入被拒绝。code=error_auth 授权无效','授权','授权'],
  ['tiktok','uncertain','写后回读失败，结果待核对，请勿重复提交。 TikTok 读取被拒绝。','写后回读','先只读回查'],
])('%s %s %s',async(platform,status,message,cause,advice)=>{
  const row={id:11,store__code:'EXAMPLE',status,message,target:{op:'price',seller_sku:'TEST-01',rows:[1]}};
  const record={id:'fixture',source:'quick',status,rows:[row,{...row,id:12},{...row,id:13,status:'succeeded',message:'已回查确认'}]};
  request.mockReset().mockImplementation(async c=>({success:true,data:c.url.endsWith('batches/fixture/')?record:{rows:[]}}));
  const w=mount(Workspace,{props:{platform},attachTo:document.body,global:{plugins:[ElementPlus]}});
  try{
    await flushPromises();
    await w.vm.$.setupState.openRecord(record);await flushPromises();
    const body=document.body.textContent;
    expect(body).toContain(cause);
    expect(body).toContain(advice);
    expect(body).toContain('2 项');
    expect(body).not.toContain('未分类#');
    expect(body).not.toContain('req-37e269fff1b6ec88');
    expect(body).toContain('已回查确认');
    if(message.includes('fc7cecfa'))expect(body).not.toContain('已锁价');
    if (message.includes('fc7cecfa')) {
      let blob;
      const create=URL.createObjectURL,revoke=URL.revokeObjectURL;
      const click=vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{});
      try {
        URL.createObjectURL = b=>{blob=b;return 'blob:fixture'};
        URL.revokeObjectURL = ()=>{};
        w.vm.$.setupState.exportRecord(true);await flushPromises();
        expect(request.mock.calls.at(-1)[0].params.result).toBe('reason:all');
        const text=await new Promise(resolve=>{const file=new FileReader();file.onload=()=>resolve(file.result);file.readAsText(blob);});
        expect(text).toContain('E0501');
        expect(text).toContain('活动锁价');
        expect(text).not.toContain('未分类#');
      } finally {URL.createObjectURL=create;URL.revokeObjectURL=revoke;click.mockRestore();}
    }
    expect(request.mock.calls.some(([c])=>c.method==='post')).toBe(false);
  }finally{w.unmount();}
});


it.each(['shopee','tiktok','lazada'])('%s shows live read progress without submitting',async platform=>{
  const row={id:1,status:'queued',store__code:'SHOP',target:{op:'quick_check'},message:'等待核对'};
  const record={id:'progress',status:'running',source:'quick_check',rows:[row],result_counts:{queued:1}};
  const checking={id:1,store__code:'SHOP',message:'已核对活动 3/4 · 限速等待 12 秒 · 续跑 2 次'};
  request.mockReset().mockImplementation(async c=>({success:true,data:c.url.endsWith('batches/progress/')?
    (c.params?.progress?{...record,checking}:record):{rows:[]}}));
  const w=mount(Workspace,{props:{platform},attachTo:document.body,global:{plugins:[ElementPlus]}});
  try{
    await flushPromises();
    vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
    await w.vm.$.setupState.openRecord(record);
    await vi.advanceTimersByTimeAsync(5001);
    await flushPromises();
    expect(document.body.textContent).toContain(checking.message);
    expect(request.mock.calls.some(([c])=>c.method==='post')).toBe(false);
  }finally{w.unmount();vi.useRealTimers();}
});
