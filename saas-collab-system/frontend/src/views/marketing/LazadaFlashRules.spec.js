// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import LazadaFlashRules from './LazadaFlashRules.vue';
import { flashRequest } from '../../api/lazadaFlash';

vi.mock('../../api/lazadaFlash', () => ({ flashRequest: vi.fn() }));
vi.mock('../../stores/auth', () => ({ useAuthStore: () => ({hasPermission: () => true}) }));

it('loads a store rule on demand, saves it and previews only the saved version', async () => {
  const defaults = {discount_percent: 5, stock: 5, hours: [0,6,12,18], version: 0};
  flashRequest.mockResolvedValueOnce({...defaults}).mockResolvedValueOnce({...defaults, stock: 7, version: 1})
    .mockResolvedValueOnce({version: 1, slots: [{action:'review', activity_ids:['456']}]});
  const w = mount(LazadaFlashRules, {props: {storeId: 42}, shallow: true, global: {renderStubDefaultSlot: true, stubs: {ElTableColumn: {template: '<div />'}}}});
  expect(flashRequest).not.toHaveBeenCalled();
  w.getComponent({name:'ElCollapse'}).vm.$emit('change', ['rules']);
  await flushPromises();
  expect(flashRequest).toHaveBeenCalledWith('lazada/42/rules/');
  w.findAllComponents({name:'ElInputNumber'})[1].vm.$emit('update:modelValue', 7);
  w.getComponent({name:'ElDatePicker'}).vm.$emit('update:modelValue', '2026-12-24');
  await flushPromises();
  const buttons = w.findAllComponents({name:'ElButton'});
  expect(buttons[1].props('disabled')).toBe(true);
  buttons[0].vm.$emit('click');
  await flushPromises();
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/42/rules/', 'put', {...defaults, stock: 7});
  buttons[1].vm.$emit('click');
  await flushPromises();
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/42/slots/', 'get', undefined, {day:'2026-12-24'});
  expect(w.getComponent({name:'ElTable'}).props('data')[0].action).toBe('review');
  w.getComponent({name:'ElDatePicker'}).vm.$emit('update:modelValue', null);
  flashRequest.mockResolvedValueOnce({version:1, slots:[{recommended:true, action:'ready'}]});
  buttons[1].vm.$emit('click');
  await flushPromises();
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/42/slots/', 'get', undefined, {});
  expect(w.getComponent({name:'ElTable'}).props('data')[0].recommended).toBe(true);
});
