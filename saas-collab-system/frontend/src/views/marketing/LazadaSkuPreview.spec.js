// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import LazadaSkuPreview from './LazadaSkuPreview.vue';
import { flashRequest } from '../../api/lazadaFlash';

vi.mock('../../api/lazadaFlash', () => ({flashRequest: vi.fn()}));
const slot = {start:'2030-01-01 12:00:00',end:'2030-01-01 18:00:00'};
const snapshot = {stock:5,rows:[{item_id:'5',sku_id:'1',reason:'',price:'9.50',promotion:'10',quantity:5,available:15}],eligible:1,version:3,snapshot:'example'};
function open() {
  flashRequest.mockReset().mockResolvedValueOnce(snapshot);
  return mount(LazadaSkuPreview, {props:{storeId:50,bound:true},shallow:true,global:{renderStubDefaultSlot:true,
    stubs:{ElTableColumn:{template:'<div />'}}}});
}

it('does not enqueue on open and sends only one dry-run operation on double click', async () => {
  const w = open();
  await w.vm.show('123',slot,3);
  await flushPromises();
  expect(flashRequest).toHaveBeenCalledTimes(1);
  const action = w.findAllComponents({name:'ElButton'}).at(-1);
  action.vm.$emit('click');
  action.vm.$emit('click');
  await flushPromises();
  expect(flashRequest).toHaveBeenCalledTimes(2);
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/50/execution/','post',
    {op:'draft',start:slot.start,source:'123',snapshot:'example'});
  expect(w.emitted('queued')).toHaveLength(1);
  w.unmount();
});

it('does not offer a draft after a rule change or from plain activity details', async () => {
  const w = open();
  await w.vm.show('123',slot,1);
  await flushPromises();
  expect(w.findComponent({name:'ElButton'}).exists()).toBe(false);
  flashRequest.mockResolvedValueOnce(snapshot);
  await w.vm.show('123');
  await flushPromises();
  expect(w.findComponent({name:'ElButton'}).exists()).toBe(false);
  expect(flashRequest.mock.calls.every(call => call[1] === 'get')).toBe(true);
  w.unmount();
});
