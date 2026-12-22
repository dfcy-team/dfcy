// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import LazadaExecution from './LazadaExecution.vue';
import { flashRequest } from '../../api/lazadaFlash';

vi.mock('../../api/lazadaFlash', () => ({flashRequest: vi.fn()}));

it('requires explicit activation and sends only one reviewed task', async () => {
  const slot = {start:'2030-12-24 12:00:00', end:'2030-12-24 18:00:00', action:'review', activity_ids:['9']};
  const task = {id:1, status:'pending'};
  flashRequest.mockResolvedValueOnce({slot, store:'PH', source:'8', ticket:'preview', rows:[{}], discount:5, stock:5})
    .mockResolvedValueOnce(task).mockResolvedValueOnce({rows:[task]});
  const w = mount(LazadaExecution, {props:{storeId:3}, shallow:true, global:{renderStubDefaultSlot:true,
    stubs:{ElTableColumn:{template:'<div />'}}}});
  w.vm.show(slot);
  await flushPromises();
  w.getComponent({name:'ElInput'}).vm.$emit('update:modelValue', '8');
  await flushPromises();
  w.findAllComponents({name:'ElButton'})[1].vm.$emit('click');
  await flushPromises();
  const submit = w.findAllComponents({name:'ElButton'})[2];
  expect(submit.props('disabled')).toBe(true);
  submit.vm.$emit('click');
  expect(flashRequest).toHaveBeenCalledTimes(1);
  w.getComponent({name:'ElCheckbox'}).vm.$emit('update:modelValue', true);
  await flushPromises();
  submit.vm.$emit('click');
  submit.vm.$emit('click');
  await flushPromises();
  expect(flashRequest).toHaveBeenCalledTimes(3);
  expect(flashRequest).toHaveBeenNthCalledWith(2, 'lazada/3/execution/', 'post',
    expect.objectContaining({op:'enqueue', confirm_resume:true, targets:['9'], ticket:'preview'}));
  expect(w.emitted('queued')).toHaveLength(1);
  w.unmount();
});
