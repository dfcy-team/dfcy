const NOT_RETURNED = '未返回';

const normalizeHandle = (value) => typeof value === 'string'
  ? value.normalize('NFKC').trim().replace(/^@+/, '').trim().toLowerCase() : '';

export function safeCreatorAvatar(value) {
  if (typeof value !== 'string' || value.length > 2048) return '';
  try {
    const url = new URL(value);
    const allowed = ['tiktokcdn.com', 'tiktokcdn-us.com', 'tiktokcdn-eu.com']
      .some(domain => url.hostname === domain || url.hostname.endsWith('.' + domain));
    return url.protocol === 'https:' && allowed && !url.username && !url.password
      && (!url.port || url.port === '443') ? value : '';
  } catch {
    return '';
  }
}

function observationTime(value) {
  const time = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? time : -1;
}

export function creatorAvatarUrl(row) {
  if (String(row?.platform || '').toLowerCase() !== 'tiktok') return '';
  const handle = normalizeHandle(row.nickname_id);
  const numericId = String(row.profile?.external_influencer_id || '').trim();
  const records = row.profile?.historical_performance?.tiktok_creator_api_snapshots;
  if (!handle || !/^[1-9][0-9]{0,19}$/.test(numericId) || !records || typeof records !== 'object') return '';
  let latest = -1;
  let avatar = '';
  for (const record of Object.values(records)) {
    if (!record || !Number.isSafeInteger(record.snapshot_id) || record.snapshot_id <= 0
        || record.external_influencer_id !== numericId || normalizeHandle(record.username) !== handle) continue;
    const url = safeCreatorAvatar(record.metrics?.avatar_url);
    const time = observationTime(record.metric_observed_at?.avatar_url);
    if (url && time > latest) { latest = time; avatar = url; }
  }
  return avatar;
}

export function creatorAvatarInitial(row) {
  return Array.from(String(row?.nickname_id || row?.account_nickname || row?.name || '?').trim())[0]?.toUpperCase() || '?';
}

export const creatorAvatarFrameStyle = {
  display: 'inline-flex', position: 'relative', flex: '0 0 38px', width: '38px', height: '38px',
  alignItems: 'center', justifyContent: 'center', overflow: 'hidden', borderRadius: '50%',
  color: '#667887', backgroundColor: '#edf2f6', border: '1px solid #dce4e9', fontWeight: '600',
};

export const creatorAvatarImageStyle = {
  position: 'absolute', inset: '0', width: '100%', height: '100%', objectFit: 'cover',
};

export function hideCreatorAvatar(event) {
  if (event?.currentTarget) event.currentTarget.style.display = 'none';
}

export function creatorMetricCount(value) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString('zh-CN') : NOT_RETURNED;
}

export function creatorCategoryIds(value) {
  if (!Array.isArray(value)) return NOT_RETURNED;
  return value.length ? value.join('、') : '无类目';
}

export function creatorGmv(value) {
  return typeof value?.amount === 'string' && /^[0-9]{1,24}(?:\.[0-9]{1,12})?$/.test(value.amount)
    && typeof value.currency === 'string' && /^[A-Z]{3}$/.test(value.currency)
    ? `${value.amount} ${value.currency}` : NOT_RETURNED;
}

export function creatorMetricTime(snapshot, field) {
  const time = observationTime(snapshot?.metric_observed_at?.[field]);
  return time >= 0 ? `观测：${new Date(time).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })}` : '';
}
