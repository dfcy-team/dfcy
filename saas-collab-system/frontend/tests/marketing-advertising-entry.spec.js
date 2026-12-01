import { shallowMount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import MarketingAdvertising from '../src/views/analytics/MarketingAdvertising.vue';
import ShopeeAdvertisingReport from '../src/components/ShopeeAdvertisingReport.vue';
import ShopeeAdsAnalysis from '../src/components/ShopeeAdsAnalysis.vue';
import TikTokAdsDailySpendOverview from '../src/components/TikTokAdsDailySpendOverview.vue';

describe('marketing advertising platform entries', () => {
  it('switches Shopee analysis while preserving the overview entry', async () => {
    const wrapper = shallowMount(MarketingAdvertising, { props: { platform: 'shopee', performance: false } });
    const first = wrapper.findComponent(ShopeeAdvertisingReport).vm;
    await wrapper.setProps({ performance: true });
    expect(wrapper.findComponent(ShopeeAdvertisingReport).exists()).toBe(false);
    expect(wrapper.findComponent(ShopeeAdsAnalysis).exists()).toBe(true);
    await wrapper.setProps({ performance: false });
    expect(wrapper.findComponent(ShopeeAdsAnalysis).exists()).toBe(false);
    expect(wrapper.findComponent(ShopeeAdvertisingReport).vm).not.toBe(first);
    wrapper.unmount();
  });

  it.each([
    ['shopee', false]
  ])('passes fixed platform and performance=%s to the Shopee report', (platform, performance) => {
    const wrapper = shallowMount(MarketingAdvertising, { props: { platform, performance } });
    const report = wrapper.findComponent(ShopeeAdvertisingReport);
    expect(report.props('fixedPlatform')).toBe('shopee');
    expect(report.props('performance')).toBe(performance);
    expect(wrapper.findComponent(TikTokAdsDailySpendOverview).exists()).toBe(false);
  });

  it.each([false, true])('passes performance=%s to TikTok stored report', (performance) => {
    const wrapper = shallowMount(MarketingAdvertising, { props: { platform: 'tiktok', performance } });
    expect(wrapper.findComponent(TikTokAdsDailySpendOverview).props('performance')).toBe(performance);
    expect(wrapper.findComponent(TikTokAdsDailySpendOverview).props('active')).toBe(true);
    expect(wrapper.findComponent(ShopeeAdvertisingReport).exists()).toBe(false);
  });
});
