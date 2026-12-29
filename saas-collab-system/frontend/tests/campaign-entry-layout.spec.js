import { mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';

const navigation = vi.hoisted(() => ({ push: vi.fn(), getRoutes: () => [] }));
vi.mock('vue-router', () => ({ useRoute: () => ({ query: {} }), useRouter: () => navigation }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ hasPermission: () => true }) }));
vi.mock('../src/views/marketing/FlashSalesWorkspace.vue', () => ({ default: { template: '<div />' } }));
import PlatformCampaigns from '../src/views/marketing/PlatformCampaigns.vue';

it('groups entries by platform and preserves their navigation', async () => {
  const wrapper = mount(PlatformCampaigns);
  expect(wrapper.findAll('.platform-group h2').map(node => node.text())).toEqual(['Shopee', 'TikTok Shop', 'Lazada']);
  expect(wrapper.findAll('[aria-labelledby="campaign-shopee"] button')).toHaveLength(2);
  const entries = wrapper.findAll('.campaign-link');
  expect(entries.map(node => node.find('strong').text())).toEqual(['店内闪购', '折扣活动', '折扣活动', '促销价管理', '店内闪购']);
  for (const entry of entries) await entry.trigger('click');
  expect(navigation.push.mock.calls.map(([value]) => value.query)).toEqual([
    {activity:'flash',tab:'stores'},
    {activity:'discount',platform:'shopee'},
    {activity:'discount',platform:'tiktok'},
    {activity:'discount',platform:'lazada'},
    {activity:'lazada-flash'},
  ]);
  wrapper.unmount();
});
