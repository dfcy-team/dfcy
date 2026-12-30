// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import ElementPlus from 'element-plus';
import OutreachCrm from './OutreachCrm.vue';
import { fetchCrmPage, saveCrmRow } from '../../api/influencers';

vi.mock('../../api/influencers', () => ({ fetchCrmPage: vi.fn(), saveCrmRow: vi.fn() }));
vi.mock('../../stores/auth', () => ({ useAuthStore: () => ({currentUser:{id:5,tenant_id:1}}) }));

it('copies only editable inputs and preserves long product IDs', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const editable = {建联次数:'500', 商品ID:'1730934384725494271', 建联话术:'hello', 商品类目:['家电'], 是否过滤X天内的消息:'30'};
  const fields = {...editable, 店铺名:'PH', 下发人:'A', 发送成功次数:'8', 是否运行完成:'是'};
  const columns = Object.keys(fields).map(name => ({name, readonly:!(name in editable),
    options:name==='商品类目'?['家电']:[], multi:name==='商品类目'}));
  fetchCrmPage.mockResolvedValue({success:true,data:{
    columns,stores:[{id:3,name:'PH',status:'active'}],more:false,
    items:[{source:'r1',id:42,store:3,fields,planned:500,success:8}],
  }});
  saveCrmRow.mockResolvedValue({success:true});
  const wrapper = mount(OutreachCrm, {attachTo:document.body,props:{canManage:true},global:{plugins:[ElementPlus]}});
  async function click(text) {
    const btn = [...document.querySelectorAll('button')].find(b => b.textContent.trim()===text);
    expect(btn).toBeTruthy();
    btn.click();
    await flushPromises();
  }
  try {
    await flushPromises();
    expect(wrapper.text()).toContain('1 条匹配');
    await click('复制');
    await click('保存计划，不发送');
    expect(saveCrmRow).toHaveBeenCalledWith({store:3, channel:'im', fields:editable});
    expect(fetchCrmPage).toHaveBeenCalledTimes(2);
    fetchCrmPage.mockResolvedValueOnce({success:true,data:{
      columns:['邀约内容','佣金百分百','广告佣金百分百','邀约有效期'].map(name => ({name,options:[]})),
      items:[],stores:[],more:false,
    }});
    wrapper.findAll('.el-radio-button').find(b => b.text() === '邀请函').element.click();
    await flushPromises();
    expect(fetchCrmPage).toHaveBeenLastCalledWith(1, 'invite');
    await click('新增邀请函');
    expect(document.body.textContent).toContain('有效期 15 天');
    expect(document.body.textContent).toContain('邀请函预览');
    const content = document.querySelector('.el-drawer textarea');
    content.value = 'Hello creator';
    content.dispatchEvent(new Event('input', {bubbles:true}));
    await flushPromises();
    expect(document.querySelector('.invite-preview').textContent).toContain('Hello creator');
    expect(document.body.textContent).toContain('邀约内容');
    expect(saveCrmRow).toHaveBeenCalledTimes(1);
  } finally {
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});

it('retries only the timed out page and keeps partial results out of exports', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const first = {success:true,data:{columns:[],stores:[],more:true,items:[{id:1,fields:{}}]}};
  fetchCrmPage.mockReset().mockResolvedValueOnce(first)
    .mockResolvedValueOnce({success:false,message:'timeout of 15000ms exceeded'})
    .mockRejectedValueOnce(new Error('读取超时'));
  const wrapper = mount(OutreachCrm, {global:{plugins:[ElementPlus]}});
  try {
    await flushPromises();
    expect(fetchCrmPage.mock.calls).toEqual([[1,'im'],[2,'im'],[2,'im',30000]]);
    expect(wrapper.text()).toContain('第 2 页读取超时');
    expect(wrapper.text()).toContain('1 条匹配');
    const button = label => wrapper.findAll('button').find(b => b.text() === label);
    expect(button('导出 CSV').element.disabled).toBe(true);
    fetchCrmPage.mockResolvedValueOnce(first)
      .mockResolvedValueOnce({success:true,data:{items:[{id:2,fields:{}}],more:false}});
    await button('刷新').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('2 条匹配');
    expect(button('导出 CSV').element.disabled).toBe(false);
  } finally {
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});
