// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { it, expect, vi } from 'vitest';
import PlatformCampaigns from './PlatformCampaigns.vue';
import LazadaFlashWorkspace from './LazadaFlashWorkspace.vue';
import { flashRequest } from '../../api/lazadaFlash';

const state = vi.hoisted(() => ({ query: {}, flash: true, push: vi.fn() }));
vi.mock('vue-router', () => ({ useRoute: () => state, useRouter: () => state }));
vi.mock('../../stores/auth', () => ({ useAuthStore: () => ({
  hasPermission: code => code === 'marketing.flash_sales.view' && state.flash,
}) }));
vi.mock('../../api/lazadaFlash', () => ({ flashRequest: vi.fn() }));

it('opens flash sales from the Lazada section', async () => {
  const w = mount(PlatformCampaigns);
  const entry = w.get('[aria-labelledby="campaign-lazada"] button');
  expect(entry.text()).toContain('店内闪购');
  await entry.trigger('click');
  expect(state.push).toHaveBeenCalledWith({query: {activity: 'lazada-flash'}});
});

it('blocks direct access without flash permission', () => {
  state.query = {activity: 'lazada-flash'};
  state.flash = false;
  const w = mount(PlatformCampaigns);
  expect(w.find('[aria-labelledby="campaign-lazada"]').exists()).toBe(false);
  expect(flashRequest).not.toHaveBeenCalled();
});

it('discards stale activity responses after a store switch', async () => {
  let resolve;
  flashRequest.mockResolvedValueOnce({stores: [{id: 1, code: 'A'}, {id: 2, code: 'B'}]})
    .mockReturnValueOnce(new Promise(done => {resolve = done;}))
    .mockResolvedValueOnce({rows: [{id: 'new'}], total: 1});
  const w = mount(LazadaFlashWorkspace, { shallow: true });
  await flushPromises();
  w.vm.tab = '活动管理';
  await flushPromises();
  const select = w.getComponent({name: 'ElSelect'});
  select.vm.$emit('update:modelValue', 2);
  select.vm.$emit('change', 2);
  await flushPromises();
  resolve({rows: [{id: 'old'}], total: 1});
  await flushPromises();
  expect(w.getComponent({name: 'ElTable'}).props('data')).toEqual([{id: 'new'}]);
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/', 'get', undefined, {store_id: 2, page: 1});
});
