import { expect, it } from 'vitest';
import { accountTime, historyBadge } from '../src/views/influencers/InfluencerResourceLibrary.vue';

it('uses settled orders before sample history and accepts legacy order evidence', () => {
  expect(historyBadge({ has_valid_sample: true, has_settled_order: true })).toBe('历史出单');
  expect(historyBadge({ profile: { historical_orders: 1 } })).toBe('历史出单');
  expect(historyBadge({ profile: { historical_performance: { video_total_orders: 2 } } })).toBe('历史出单');
});

it('does not infer an order from GMV or a cooperation from a contact status', () => {
  expect(historyBadge({ profile: { historical_gmv: 100 }, cooperation_status: 'interested' })).toBe('');
  expect(historyBadge({ has_valid_sample: true })).toBe('历史合作');
  expect(historyBadge({ profile: { cooperation_count: 1 } })).toBe('历史合作');
});

it('shows Beijing time without substituting the archive edit date', () => {
  expect(accountTime('2026-12-26T16:12:00Z')).toBe('2026-12-27 00:12');
  expect(accountTime(null)).toBe('暂无同步时间');
});
