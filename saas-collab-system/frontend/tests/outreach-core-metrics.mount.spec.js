// @vitest-environment jsdom
import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import OutreachCoreMetrics from '../src/views/influencers/OutreachCoreMetrics.vue';

it('shows cumulative and first-time applicants, preserving ambiguous history', async () => {
  const report = { people: '5', complete: true, lines: '2026-12-16      1 人\n2026-12-15      4 人' };
  const panel = mount(OutreachCoreMetrics, { props: { metrics: { daily_applications: report } } });
  const cells = () => panel.findAll('tbody tr').map(row => row.findAll('th,td').map(cell => cell.text()));
  expect(panel.findAll('thead th').map(cell => cell.text())).toEqual(['日期', '累计人数', '当天新增']);
  expect(cells()).toEqual([['2026-12-16', '5', '1'], ['2026-12-15', '4', '4']]);
  await panel.setProps({ metrics: { daily_applications: { ...report, people: '4' } } });
  expect(panel.find('table').exists()).toBe(false);
  expect(panel.get('pre').text()).toContain('2026-12-16');
  const growth = [{ date: '2026-12-16', cumulative: 4, new: 0 }];
  await panel.setProps({ metrics: { daily_applications: { ...report, people: '4', growth } } });
  expect(cells()).toEqual([['2026-12-16', '4', '0']]);
  await panel.setProps({ metrics: { daily_applications: { complete: false,
    growth: [{ date: '2026-12-16', cumulative: 4, new: null }] } } });
  expect(cells()).toEqual([['2026-12-16', '≥4', '待核实']]);
});

it('shows the union separately from the daily creation counts', async () => {
  const report = { people: '2', complete: true, combined: { pending: 6, overlap: 0, people: 9, complete: true } };
  const panel = mount(OutreachCoreMetrics, { props: { metrics: { approved: 3, daily_applications: report } } });
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('9');
  expect(panel.get('summary').text()).toContain('2 人');
  await panel.setProps({ metrics: { approved: 3, daily_applications: { ...report, combined: null } } });
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('待采集');
  await panel.setProps({ metrics: { daily_applications: { ...report, combined: { complete: false } } } });
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('待核验');
});

it('uses cycle applicants rather than either pending count', () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_unique: 13, pending_days: 3, pending_expected_days: 13,
      daily_applications: { people: '33', complete: true },
      pending_review: 6, pending_date: '2026-12-12', approved: 13, total: 13 } },
  });
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('33');
  expect(panel.text()).toContain('全部状态');
  expect(panel.findAll('details')).toHaveLength(1);
  expect(panel.text()).not.toContain('每日待审核人数');
});

it('does not display stale pending snapshots when the full report is missing', () => {
  const panel = mount(OutreachCoreMetrics, {
    props: {
      metrics: { sent: 240, pending_review: 36, approved: 18, total: 18, pending_date: '2026-12-08', pending_is_today: false },
    },
  });
  expect(panel.get('[data-tone="sent"] strong').text()).toBe('240');
  expect(panel.get('[data-tone="applications"] strong').text()).toBe('待采集');
  expect(panel.get('[data-tone="approved"] strong').text()).toBe('18');
  expect(panel.get('footer').text()).toContain('有效送样人数：18');
  expect(panel.get('[data-tone="applications"]').text()).toContain('申请达人总数');
  expect(panel.find('details').exists()).toBe(false);
  expect(panel.text()).not.toContain('100%');
});

it('distinguishes zero, incomplete and missing applicant data', async () => {
  const panel = mount(OutreachCoreMetrics, {
    props: { metrics: { pending_review: null, approved: 0, total: 0 } },
  });
  const count = () => panel.get('[data-tone="applications"] strong').text();
  expect(count()).toBe('待采集');
  await panel.setProps({ metrics: { daily_applications: { people: '0', complete: true } } });
  expect(count()).toBe('0');
  await panel.setProps({ metrics: { daily_applications: { people: '至少 9', complete: false } } });
  expect(count()).toBe('至少 9');
  expect(panel.get('[data-tone="applications"]').text()).toContain('未取全');
  await panel.setProps({ metrics: { daily_applications: { people: '14', complete: true, awaiting_final: true } } });
  expect(count()).toBe('14');
  expect(panel.text()).toContain('待补齐至任务完成时间');
});
