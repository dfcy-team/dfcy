import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import HualeiProductionSettings from './HualeiProductionSettings.vue';

const snapshot = (overrides = {}) => ({
  contract_approved: true,
  latest_version: 8,
  current_version: { id: 6, version: 6, status: 'effective', value: true, created_by_id: 1, approved_by_id: 2 },
  pending_version: null,
  versions: [],
  permissions: { can_create: true, can_approve: true, can_rollback: true },
  ...overrides
});

const mountCard = (requestApi) => mount(HualeiProductionSettings, { props: { requestApi } });
afterEach(() => vi.unstubAllGlobals());

it.each([[true, '批准'], [false, '撤销']])('shows the actual boolean approval intent %s', async (value, label) => {
  const confirm = vi.fn(() => true); vi.stubGlobal('confirm', confirm);
  const version = { id: 9, version: 9, value, status: 'pending_approval', created_by_id: 3,
    can_approve: true, can_rollback: false };
  const requestApi = vi.fn().mockResolvedValue({ success: true, data: snapshot({ versions: [version] }) });
  const wrapper = mountCard(requestApi); await flushPromises();
  const button = wrapper.get('button.primary.small');
  expect(button.text()).toContain(label + '只读接入');
  await button.trigger('click');
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining(label + '华磊库存只读接入'));
  wrapper.unmount();
});

it('does not offer approval for an invalid non-boolean policy value', async () => {
  const requestApi = vi.fn().mockResolvedValue({ success: true, data: snapshot({ versions: [
    { id: 9, version: 9, value: null, status: 'pending_approval', can_approve: true, can_rollback: false }
  ] }) });
  const wrapper = mountCard(requestApi); await flushPromises();
  expect(wrapper.text()).toContain('内容无效');
  expect(wrapper.find('button.primary.small').exists()).toBe(false);
  wrapper.unmount();
});

describe('HualeiProductionSettings', () => {
  it('only reads on mount and exposes warehouse/network links', async () => {
    const requestApi = vi.fn().mockResolvedValue({ success: true, data: snapshot() });
    const wrapper = mountCard(requestApi);
    await flushPromises();

    expect(requestApi).toHaveBeenCalledTimes(1);
    expect(requestApi).toHaveBeenCalledWith(expect.objectContaining({ method: 'get', noMockFallback: true,
      url: '/api/internal/integrations/production-settings/hualei/' }));
    expect(wrapper.text()).toContain('合同审批已生效');
    expect(wrapper.text()).toContain('仓库档案 · 维护各仓接入与连接校验');
    expect(wrapper.text()).toContain('生产准入 · 审批仓库只读网络');
    expect(requestApi.mock.calls.some(([call]) => call.method === 'post')).toBe(false);
    wrapper.unmount();
  });

  it('creates a version through the Hualei-specific endpoint with optimistic versions', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true));
    const requestApi = vi.fn()
      .mockResolvedValueOnce({ success: true, data: snapshot() })
      .mockResolvedValueOnce({ success: true, data: snapshot({ contract_approved: false, latest_version: 9,
        pending_version: { id: 9, version: 9, status: 'pending_approval', value: false, created_by_id: 1 },
        versions: [{ id: 9, version: 9, status: 'pending_approval', change_reason: '调整华磊只读合同' }] }) });
    const wrapper = mountCard(requestApi);
    await flushPromises();
    await wrapper.get('input[type="checkbox"]').setValue(false);
    await wrapper.get('textarea').setValue('调整华磊只读合同');
    await wrapper.get('button.primary').trigger('click');
    await flushPromises();

    expect(requestApi).toHaveBeenNthCalledWith(2, expect.objectContaining({
      method: 'post', noMockFallback: true, url: '/api/internal/integrations/production-settings/hualei/',
      data: { contract_approved: false, expected_effective_version: 6, expected_latest_version: 8,
        change_reason: '调整华磊只读合同' }
    }));
    expect(wrapper.text()).toContain('变更已提交，等待另一位管理员审批。');
    wrapper.unmount();
  });

  it('honors server can_approve and never offers self approval when it is false', async () => {
    const requestApi = vi.fn().mockResolvedValue({ success: true, data: snapshot({
      permissions: { can_create: true, can_approve: true, can_rollback: true },
      versions: [{ id: 9, version: 9, status: 'pending_approval', value: false, created_by_id: 40,
        change_reason: '本次修改', can_approve: false, can_rollback: false }]
    }) });
    const wrapper = mountCard(requestApi);
    await flushPromises();
    expect(wrapper.text()).toContain('版本 9');
    expect(wrapper.text()).not.toContain('审批生效');
    expect(wrapper.text()).not.toContain('创建回滚待审批版本');
    expect(requestApi).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('calls the version approval endpoint only when the server allows it', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true));
    const requestApi = vi.fn()
      .mockResolvedValueOnce({ success: true, data: snapshot({ versions: [{ id: 9, version: 9,
        status: 'pending_approval', value: false, created_by_id: 3, can_approve: true, can_rollback: false }] }) })
      .mockResolvedValueOnce({ success: true, data: snapshot({ contract_approved: false, latest_version: 9,
        versions: [{ id: 9, version: 9, status: 'effective', can_approve: false, can_rollback: true }] }) });
    const wrapper = mountCard(requestApi);
    await flushPromises();
    await wrapper.get('button.primary.small').trigger('click');
    expect(requestApi).toHaveBeenNthCalledWith(2, expect.objectContaining({
      method: 'post', noMockFallback: true,
      url: '/api/internal/integrations/production-settings/hualei/versions/9/approve/',
      data: { expected_effective_version: 6, expected_latest_version: 8, change_reason: '审批华磊WMS合同配置版本9' }
    }));
    wrapper.unmount();
  });

  it('shows request errors and ignores a late response after unmount', async () => {
    const requestApi = vi.fn().mockRejectedValueOnce(new Error('读取失败'));
    const wrapper = mountCard(requestApi);
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toBe('读取失败');
    wrapper.unmount();

    let resolveLate;
    const lateApi = vi.fn(() => new Promise((resolve) => { resolveLate = resolve; }));
    const lateWrapper = mountCard(lateApi);
    lateWrapper.unmount();
    resolveLate({ success: true, data: snapshot() });
    await flushPromises();
  });

  it('lets the initial approved state be submitted as a first handoff version', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true));
    const requestApi = vi.fn()
      .mockResolvedValueOnce({ success: true, data: snapshot({ current_version: null, latest_version: 0 }) })
      .mockResolvedValueOnce({ success: true, data: snapshot({ current_version: { version: 1 }, latest_version: 1 }) });
    const wrapper = mountCard(requestApi);
    await flushPromises();
    expect(wrapper.get('button.primary').attributes('disabled')).toBeDefined();
    await wrapper.get('textarea').setValue('首次提交合同审批');
    await wrapper.get('button.primary').trigger('click');
    await flushPromises();
    expect(requestApi).toHaveBeenNthCalledWith(2, expect.objectContaining({ method: 'post',
      data: { contract_approved: true, expected_effective_version: 0, expected_latest_version: 0,
        change_reason: '首次提交合同审批' } }));
    wrapper.unmount();
  });

  it('does not submit a version when explicit confirmation is cancelled', async () => {
    vi.stubGlobal('confirm', vi.fn(() => false));
    const requestApi = vi.fn().mockResolvedValue({ success: true, data: snapshot({ current_version: null, latest_version: 0 }) });
    const wrapper = mountCard(requestApi);
    await flushPromises();
    await wrapper.get('textarea').setValue('提交初始合同审批');
    await wrapper.get('button.primary').trigger('click');
    expect(window.confirm).toHaveBeenCalledOnce();
    expect(requestApi).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('ignores an older GET response after a newer refresh completes', async () => {
    let resolveFirst;
    const requestApi = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockResolvedValueOnce({ success: true, data: snapshot({ contract_approved: false, latest_version: 9 }) });
    const wrapper = mountCard(requestApi);
    await wrapper.get('button.quiet').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('合同审批未生效');
    resolveFirst({ success: true, data: snapshot({ contract_approved: true, latest_version: 8 }) });
    await flushPromises();
    expect(wrapper.text()).toContain('合同审批未生效');
    wrapper.unmount();
  });
});
