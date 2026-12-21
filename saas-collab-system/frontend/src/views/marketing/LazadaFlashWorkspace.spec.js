// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { it, expect, vi } from 'vitest';
import PlatformCampaigns from './PlatformCampaigns.vue';
import LazadaFlashWorkspace from './LazadaFlashWorkspace.vue';
import { flashRequest } from '../../api/flashSales';

const state = vi.hoisted(() => ({ query: {}, flash: true, discount: true, push: vi.fn(),
  getRoutes: () => ['ozon', 'wildberries'].map(m => ({path: '/marketing/campaigns/' + m})) }));
vi.mock('vue-router', () => ({ useRoute: () => state, useRouter: () => state }));
vi.mock('../../stores/auth', () => ({ useAuthStore: () => ({
  hasPermission: code => code === 'marketing.flash_sales.view' ? state.flash : state.discount,
}) }));
vi.mock('../../api/discounts', () => ({ platforms: { tiktok: 'TikTok Shop', lazada: 'Lazada' } }));
vi.mock('../../api/flashSales', () => ({ flashRequest: vi.fn() }));
vi.mock('./FlashSalesWorkspace.vue', () => ({ default: { template: '<div>Shopee workspace</div>' } }));

it('opens an independent Lazada route beside promotional prices', async () => {
  const w = mount(PlatformCampaigns);
  expect(w.findAll('h2').map(h => h.text())).toEqual(['Shopee', 'TikTok Shop', 'Lazada', 'OZON', 'WB']);
  const groups = w.findAll('.platform-group');
  await groups[3].get('button').trigger('click');
  expect(state.push).toHaveBeenLastCalledWith('/marketing/campaigns/ozon');
  await groups[4].get('button').trigger('click');
  expect(state.push).toHaveBeenLastCalledWith('/marketing/campaigns/wildberries');
  const cards = w.get('[aria-labelledby="campaign-lazada"]').findAll('button');
  expect(cards.map(c => c.get('strong').text())).toEqual(['促销价管理', '店内闪购']);
  await cards[0].trigger('click');
  expect(state.push).toHaveBeenLastCalledWith({query: {activity: 'discount', platform: 'lazada'}});
  await cards[1].trigger('click');
  expect(state.push).toHaveBeenCalledWith({query: {activity: 'lazada-flash'}});
  await w.get('[aria-labelledby="campaign-shopee"] button').trigger('click');
  expect(state.push).toHaveBeenLastCalledWith({query: {activity: 'flash', tab: 'stores'}});
});

it('blocks direct access without flash permission', () => {
  state.query = {activity: 'lazada-flash'};
  state.flash = false;
  const w = mount(PlatformCampaigns);
  expect(w.get('[aria-labelledby="campaign-lazada"]').findAll('button')).toHaveLength(1);
  expect(flashRequest).not.toHaveBeenCalled();
});

it('discards stale activity responses after a store switch', async () => {
  let resolve;
  flashRequest.mockResolvedValueOnce({stores: [{id: 1, code: 'A'}, {id: 2, code: 'B'}]})
    .mockReturnValueOnce(new Promise(done => {resolve = done;}))
    .mockResolvedValueOnce({rows: [{id: 'new'}], total: 1});
  const w = mount(LazadaFlashWorkspace, { shallow: true });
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
