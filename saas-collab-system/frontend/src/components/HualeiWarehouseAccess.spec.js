import { flushPromises, mount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import HualeiWarehouseAccess from './HualeiWarehouseAccess.vue';

const { requestApi } = vi.hoisted(() => ({ requestApi: vi.fn() }));
vi.mock('../api/request', () => ({ requestApi }));

const wrapperFor = (props = {}) => mount(HualeiWarehouseAccess, {
  props: { warehouseId: 17, canManage: true, canCheck: true, ...props },
  global: { stubs: {
    'el-alert': true, 'el-descriptions': true, 'el-descriptions-item': true,
    'el-form': { template: '<form @submit="$emit(\'submit\', $event)"><slot /></form>' },
    'el-form-item': { template: '<div><slot /></div>' },
    'el-input': { props: ['modelValue', 'type', 'placeholder'], emits: ['update:modelValue'], template: '<input :type="type" :placeholder="placeholder" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">' },
    'el-button': { template: '<button @click="$emit(\'click\')"><slot /></button>' }
  } }
});

describe('HualeiWarehouseAccess', () => {
  it('loads, saves without checking, then explicitly checks the bound warehouse with an empty body', async () => {
    requestApi.mockReset()
      .mockResolvedValueOnce({ success: true, data: { key_configured: false, version: 2 } })
      .mockResolvedValueOnce({ success: true, data: { key_configured: true, warehouse_code: 'RU-01', version: 3 } })
      .mockResolvedValueOnce({ success: true, data: { verified: true, inventory_count: 4, warehouse_code: 'RU-01' } });
    const wrapper = wrapperFor();
    await flushPromises();
    expect(requestApi).toHaveBeenNthCalledWith(1, expect.objectContaining({ method: 'get', url: '/api/internal/integrations/warehouses/17/hualei-access/' }));

    const inputs = wrapper.findAll('input');
    await inputs[0].setValue('partner-1');
    await inputs[1].setValue(('fixture-' + 'key'));
    await inputs[2].setValue('RU-01');
    await wrapper.find('form').trigger('submit');
    await flushPromises();
    expect(requestApi).toHaveBeenNthCalledWith(2, expect.objectContaining({
      method: 'post', url: '/api/internal/integrations/warehouses/17/hualei-access/',
      data: expect.objectContaining({ partner_code: 'partner-1', api_key: ('fixture-' + 'key'), external_warehouse_code: 'RU-01', version: 2 })
    }));
    expect(requestApi).toHaveBeenCalledTimes(2);
    expect(inputs[1].element.value).toBe('');

    await wrapper.findAll('button').find(button => button.text() === '校验已绑定仓库').trigger('click');
    await flushPromises();
    expect(requestApi).toHaveBeenNthCalledWith(3, expect.objectContaining({ method: 'post', url: '/api/internal/integrations/warehouses/17/hualei-access/check/', data: {} }));
  });

  it('hides save and check controls without their respective permissions', async () => {
    requestApi.mockReset().mockResolvedValue({ success: true, data: { key_configured: true, warehouse_code: 'RU-01' } });
    const wrapper = wrapperFor({ canManage: false, canCheck: true });
    await flushPromises();
    expect(wrapper.text()).not.toContain('保存配置');
    expect(wrapper.text()).not.toContain('校验已绑定仓库');
  });
});
