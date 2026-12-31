// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import ElementPlus, { ElMessageBox } from 'element-plus';
import OutreachMarketplace from './OutreachMarketplace.vue';
import { outreachMarketplace, fetchInvitePlans } from '../../api/influencers';

vi.mock('../../api/influencers', () => ({ outreachMarketplace: vi.fn(), fetchInvitePlans: vi.fn() }));

it('keeps one selection across pages and saves a draft without sending', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const person = { uid: 'one', username: 'alice', ticket: 'signature', categories: ['1'] };
  const context = crypto.randomUUID();
  outreachMarketplace.mockImplementation(async (_, action) => ({
    success: true,
    data: {
      load: { revision: 0, context_token: context },
      categories: [{ id: '1', label: '家纺布艺' }],
      search: { items: [person], cursor: 'next', scanned: 20 },
      save: { revision: 1 },
    }[action],
  }));
  const wrapper = mount(OutreachMarketplace, {
    props: { task: { id: 8, external_product_id: '1738746262694823447', store_name: 'PH' } },
    attachTo: document.body,
    global: { plugins: [ElementPlus] },
  });
  async function click(name) {
    Array.from(document.querySelectorAll('button')).find(btn => btn.textContent.trim() === name).click();
    await flushPromises();
  }
  try {
    await click('筛选达人与建联');
    await click('查找达人');
    await click('选中本页');
    await click('下一页');
    await click('选中本页');
    expect(document.body.textContent).toContain('已选 1 / 500');
    await click('配置话术');
    const textarea = document.querySelector('textarea');
    textarea.value = 'Hello';
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    await flushPromises();
    await click('保存草稿');
    expect(outreachMarketplace.mock.calls.map(call => call[1])).toEqual(['load', 'categories', 'search', 'search', 'save']);
    expect(outreachMarketplace.mock.lastCall[2].selected).toEqual(['signature']);
    expect(outreachMarketplace.mock.lastCall[2].context_token).toBe(context);
  } finally {
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});

it('requires explicit confirmation for each stage and sends no further DMs in batch', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm');
  const selected = ['a','b','c'].map(uid => ({uid,username:uid,ticket:uid}));
  outreachMarketplace.mockReset().mockImplementation(async (_,action) => ({success:true,data:{
    load:{revision:1,selected,plan:{channel:'both',rate:700,ads_rate:300,message:'Hello'},approval:'abc',can_deliver:true},
    categories:[],deliver:{approval:'abc',can_batch:true,accepted_invites:1,reports:[]},
    batch:{approval:'abc',batch_status:'accepted',batch_count:2,accepted_invites:3},
  }[action]}));
  const wrapper = mount(OutreachMarketplace,{props:{task:{id:701}},attachTo:document.body,global:{plugins:[ElementPlus]}});
  async function click(label) {
    Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === label).click();
    await flushPromises();
  }
  try {
    await click('筛选达人与建联');
    await click('单人试发 / 重试');
    expect(outreachMarketplace.mock.calls.map(c=>c[1])).toEqual(['load','categories','deliver']);
    await click('批量发送邀请函 / 继续');
    expect(outreachMarketplace.mock.lastCall).toEqual([701,'batch',{approval:'abc'}]);
    expect(confirm).toHaveBeenCalledTimes(2);
  } finally {
    confirm.mockRestore();
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});

it('uses only the matching invitation for a read-only search before explicit draft save', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm');
  const task = {id:701, store:18, external_product_id:'1737884917968700700'};
  const fields = {商品ID:task.external_product_id, 任务名:'HY154', 预计发布率:'优秀', 佣金百分百:'7', 广告佣金百分百:'3',
    邀约有效期:'15', 建联次数:'500', 邀约内容:'Hello', 商品类目:['家电'], GMV:['10K+'], 成交件数:['1000+'],
    粉丝数:'1200', 平均每个视频的播放量:'150', 是否过滤X天内的消息:'30', 过去90天未邀约的达人:'是'};
  const row = {id:869, channel:'invite', store:18, fields};
  fetchInvitePlans.mockResolvedValue({success:true,data:{items:[row,{...row,id:2,store:19}]}});
  outreachMarketplace.mockReset().mockImplementation(async (_,action) => ({success:true,data:{
    load:{revision:0}, 'invite-history':{historical:148}, categories:[{id:'600942',label:'家用电器'}], search:{items:[],scanned:20}, save:{revision:1},
  }[action]}));
  const wrapper = mount(OutreachMarketplace,{props:{task},attachTo:document.body,global:{plugins:[ElementPlus]}});
  async function click(label) {
    Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === label).click();
    await flushPromises();
  }
  try {
    await click('筛选达人与建联');
    await click('读取同店同商品邀请函');
    await click('套用并试筛');
    expect(fetchInvitePlans).toHaveBeenCalledWith(18,task.external_product_id);
    expect(outreachMarketplace.mock.calls.map(c => c[1])).toEqual(['load','categories','invite-history','search']);
    expect(document.body.textContent).toContain('0 / 352');
    expect(outreachMarketplace.mock.lastCall[2].filters).toMatchObject({categories:['600942'],followers:1200,views:150,no_invite:true,post_rate:'BETTER'});
    expect(document.body.textContent).toContain('不会自动调整佣金');
    await click('配置话术');
    await click('保存草稿');
    expect(outreachMarketplace.mock.lastCall[2].plan).toMatchObject({channel:'invite',rate:700,ads_rate:300,
      days:30,no_invite:true,limit:500,historical:148,crm_id:869,message:'Hello'});
  } finally {
    confirm.mockRestore();
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});
