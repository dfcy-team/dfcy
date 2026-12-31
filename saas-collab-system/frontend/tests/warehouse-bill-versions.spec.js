import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import WarehouseBillVersions from '../src/components/WarehouseBillVersions.vue';

it('compares a candidate and requires a reason before adopting it', async () => {
  const api = vi.fn().mockResolvedValue({
    id: 8, state: 'review', counts: { changed: 1 }, before: { file_total: '10' }, after: { file_total: '12' },
    results: [{ change: 'changed', before: { row: 23, amount: '10' }, after: { row: 23, amount: '12', error: '缺仓库' } }],
  });
  const wrapper = mount(WarehouseBillVersions, {
    props: { job: { version: 3, status: 'review', summary: { candidate: { id: 8 } },
      revisions: [{ id: 8, version: 3, state: 'review' }] }, url: '/bills/1/', api, archiveLabel: () => '档案' },
    global: { stubs: { ElButton: { template: '<button><slot /></button>' }, ElPagination: true,
      ElInput: { template: '<input @input="$emit(\'update:modelValue\', $event.target.value)" />' } } },
  });
  await wrapper.get('button').trigger('click');
  await flushPromises();
  expect(api).toHaveBeenCalledWith({ url: '/bills/1/', params: { revision: 8, page: 1 } });
  expect(wrapper.text()).toContain('缺仓库');
  const adopt = wrapper.findAll('button').at(-1);
  expect(adopt.element.disabled).toBe(true);
  await wrapper.get('input').setValue('核对证据');
  await adopt.trigger('click');
  expect(wrapper.emitted('decide')).toEqual([[{ operation: 'adopt_revision', revision: 8, version: 3, reason: '核对证据' }]]);
  wrapper.unmount();
});