import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount, flushPromises } from '@vue/test-utils';
import { defineComponent } from 'vue';
import { ElSelect } from 'element-plus';
const api = vi.hoisted(() => ({ fetch: vi.fn(), save: vi.fn() }));
vi.mock('../src/api/supplySettingsV2', () => ({ fetchInboundNotificationConfig: api.fetch, saveInboundNotificationConfig: api.save }));
import Panel from '../src/components/supply-chain/InboundNotificationSettings.vue';
import { useAuthStore } from '../src/stores/auth';
const Stub = defineComponent({ template: '<div><slot /></div>' });
const Button = defineComponent({ props: ['disabled', 'loading'], emits: ['click'], template: '<button :disabled="disabled || loading" @click="$emit(\'click\')"><slot /></button>' });
const stubs = { 'el-button': Button, 'el-form': Stub, 'el-form-item': Stub, 'el-alert': Stub, 'el-input': Stub, 'el-input-number': Stub, 'el-switch': Stub };
const config = { can_manage: false, can_manage_todo: true, version: 4, enabled: true, chat_id: '', chat_name: '', todo_recipients: [], todo_recipient_options: [{ id: 2, name: '接收人乙' }] };
const ok = data => ({ success: true, data });
beforeEach(() => {
  vi.clearAllMocks(); setActivePinia(createPinia());
  useAuthStore().setCurrentUser({ user_type: 'internal', permissions: ['supply.v2.manage'], action_permission_codes: ['supply.v2.manage'] });
  useAuthStore().authorizationStale = false;
});
describe('unified todo settings', () => {
  it('selects a loaded recipient using the real dynamic Element Plus dropdown', async () => {
    api.fetch.mockResolvedValueOnce(ok(config));
    const wrapper = mount(Panel, { attachTo: document.body, global: { stubs } });
    try {
      await flushPromises();
      await wrapper.findComponent(ElSelect).get('.el-select__wrapper').trigger('click'); await flushPromises();
      const option = [...document.querySelectorAll('.el-select-dropdown__item')].find(e => e.textContent.includes('接收人乙'));
      expect(option).toBeTruthy(); option.click(); await flushPromises();
      expect(wrapper.vm.form.todo_recipients).toEqual([2]);
      expect(wrapper.vm.validTodo).toBe(true); expect(wrapper.vm.valid).toBe(false);
      api.save.mockResolvedValueOnce(ok({ ...config, version: 5, todo_recipients: [2] }));
      await wrapper.vm.save('todo');
      expect(api.save).toHaveBeenCalledWith({ section: 'todo', expected_version: 4, todo_recipients: [2], arrival_unreceived_reminder_days: 3 });
      expect(wrapper.vm.form.version).toBe(5);
    } finally { wrapper.unmount(); }
  });
  it('unions legacy country selections and refuses saving when authorization becomes stale', async () => {
    api.fetch.mockResolvedValueOnce(ok({ ...config, todo_recipients: { MY: [2, 2], PH: [3] } }));
    const wrapper = mount(Panel, { global: { stubs } }); await flushPromises();
    expect(wrapper.vm.form.todo_recipients).toEqual([2, 3]);
    useAuthStore().authorizationStale = true; await flushPromises();
    await wrapper.vm.save('todo'); expect(api.save).not.toHaveBeenCalled(); wrapper.unmount();
  });
  it('keeps todo and reminder fields out of a Feishu-only save', async () => {
    useAuthStore().setCurrentUser({ user_type: 'internal', is_superuser: true, permissions: ['supply.v2.manage', 'feishu.notification.manage'], action_permission_codes: ['supply.v2.manage', 'feishu.notification.manage'] });
    const data = { ...config, can_manage: true, enabled: false, todo_recipients: [2], arrival_unreceived_reminder_days: 7 };
    api.fetch.mockResolvedValueOnce(ok(data)); api.save.mockResolvedValueOnce(ok({ ...data, version: 5 }));
    const wrapper = mount(Panel, { global: { stubs } }); await flushPromises(); await wrapper.vm.save('feishu');
    expect(api.save).toHaveBeenCalledOnce(); const payload = api.save.mock.calls[0][0];
    expect(payload.section).toBe('feishu'); expect(payload).not.toHaveProperty('todo_recipients'); expect(payload).not.toHaveProperty('arrival_unreceived_reminder_days'); wrapper.unmount();
  });
});
