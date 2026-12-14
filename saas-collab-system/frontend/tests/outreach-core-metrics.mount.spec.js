// @vitest-environment jsdom
import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import OutreachCoreMetrics from '../src/views/influencers/OutreachCoreMetrics.vue';

it('uses only the union of pending observations', () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_unique: 13, pending_days: 3, pending_expected_days: 13,
      daily_applications: { people: '33', complete: true },
      pending_review: 6, pending_date: '2026-12-12', approved: 13, total: 13 } },
  });
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('至少 13');
  expect(panel.text()).toContain('至少 13');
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
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('待采集');
  expect(panel.get('[data-tone="approved"] strong').text()).toBe('18');
  expect(panel.get('footer').text()).toContain('最终总人数：18');
  expect(panel.text()).toContain('最近快照 36 人');
  expect(panel.text()).not.toContain('100%');
});

it('distinguishes zero, incomplete and missing applicant data', async () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_review: null, approved: 0, total: 0 } },
  });
  const count = () => panel.get('[data-tone="applications"] strong').text();
  expect(count()).toBe('待采集');
  await panel.setProps({ metrics: { pending_unique: 0, pending_days: 1, pending_expected_days: 1 } });
  expect(count()).toBe('0');
  await panel.setProps({ metrics: { pending_unique: 9, pending_days: 1, pending_expected_days: 2 } });
  expect(count()).toBe('至少 9');
});
