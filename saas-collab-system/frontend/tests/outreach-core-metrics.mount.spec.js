// @vitest-environment jsdom
import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import OutreachCoreMetrics from '../src/views/influencers/OutreachCoreMetrics.vue';

it('shows a lower bound and keeps the latest observation separate', () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_unique: 13, pending_days: 3, pending_expected_days: 13,
      pending_review: 6, pending_is_today: true, approved: 13, total: 13 } },
  });
  expect(panel.get('[data-tone="pending"] strong').text()).toBe('至少 13');
  expect(panel.text()).toContain('快照覆盖 3/13 天');
  expect(panel.text()).toContain('最近快照 6 人');
});

it('shows pending separately from the deduplicated final total', () => {
  const panel = mount(OutreachCoreMetrics, {
    props: {
      metrics: { sent: 240, pending_review: 36, approved: 18, total: 18, pending_date: '2026-12-08', pending_is_today: false },
    },
  });
  expect(panel.get('[data-tone="sent"] strong').text()).toBe('240');
  expect(panel.get('[data-tone="pending"] strong').text()).toBe('36');
  expect(panel.get('[data-tone="approved"] strong').text()).toBe('18');
  expect(panel.get('footer').text()).toContain('最终总人数：18');
  expect(panel.text()).toContain('不是今日数据');
  expect(panel.text()).not.toContain('100%');
});

it('distinguishes a verified zero from a missing pending snapshot', async () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_review: null, approved: 0, total: 0 } },
  });
  expect(panel.get('[data-tone="pending"] strong').text()).toBe('待采集');
  await panel.setProps({ metrics: { pending_review: 0, approved: 0, total: 0, pending_date: '2026-12-08' } });
  expect(panel.get('[data-tone="pending"] strong').text()).toBe('0');
});
