export function historyBadge(row) {
  const p = row.profile || {};
  const history = p.historical_performance || {};
  if (row.has_settled_order || p.historical_orders > 0 || history.video_total_orders > 0 || history.order_video_count > 0) return '历史出单';
  if (row.has_valid_sample || p.first_cooperation_at || p.cooperation_count > 0 || p.fulfilled_cooperation_count > 0 || p.completed_cooperation_count > 0 || history.auto_cooperation?.cooperation_count > 0) return '历史合作';
  return '';
}

const beijing = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

export function accountTime(stamp) {
  return stamp && Number.isFinite(Date.parse(stamp)) ? beijing.format(new Date(stamp)) : '暂无同步时间';
}
