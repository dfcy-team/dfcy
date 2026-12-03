import { expect, it } from 'vitest';
import { sampleCompletionBadge } from '../src/views/influencers/sampleCompletionBadge';

it.each([
  ['manual', '人工标记完成', 'warning'],
  ['system', '系统匹配完成', 'success'],
  ['report_date', '系统匹配完成', 'success'],
  ['linked', '已完成', 'info'],
  [undefined, '已完成', 'info'],
])('displays completed source %s using the correct label and color', (kind, label, type) => {
  expect(sampleCompletionBadge({ status: 'completed', completion_evidence: kind ? { kind } : null }, '已完成')).toEqual({ label, type });
});

it('does not relabel a non-completed status even if evidence exists', () => {
  expect(sampleCompletionBadge({ status: 'shipped', completion_evidence: { kind: 'report_date' } }, '已发货')).toEqual({ label: '已发货' });
});
