export function sampleCompletionBadge(row, label) {
  if (row.status !== 'completed') return { label };
  const kind = row.completion_evidence?.kind;
  if (kind === 'manual') return { label: '人工标记完成', type: 'warning' };
  if (kind === 'system' || kind === 'report_date') return { label: '系统匹配完成', type: 'success' };
  return { label, type: 'info' };
}
