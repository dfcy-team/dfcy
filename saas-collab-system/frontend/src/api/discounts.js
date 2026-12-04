import request from './request';

export const platforms = { shopee: 'Shopee', tiktok: 'TikTok Shop', lazada: 'Lazada' };
export const statusLabels = { ongoing: '进行中', upcoming: '未开始', expired: '已结束', deactivated: '已停用', draft: '草稿', configured: '已有促销', queued: '排队中', running: '执行中', succeeded: '成功', failed: '失败', partial: '部分成功', uncertain: '待核对', changed: '来源已变化', noop: '无需修改', skipped: '未匹配', blocked: '待修改', conflict: '冲突', ready: '可执行', dispatch_failed: '未投递' };
export async function discountRequest(platform, path, { method = 'get', data, params, signal } = {}) {
  if (!Object.hasOwn(platforms, platform)) throw new Error('平台无效');
  const result = await request({ url: `/api/internal/marketing/discounts/${platform}/${path}`, method, data, params, signal, timeout: 30000, noMockFallback: true });
  if (!result?.success) throw new Error(result?.message || '折扣请求未完成');
  return result.data;
}
export function copyConfig(row, fields) {
  const next = { key: crypto.randomUUID(), store_id: '', activity_ids: [], spu: '', spec1: '', spec2: '', price: '', activities: [], time_mode: 'keep', start: '', end: '' };
  for (const field of fields) if (field !== 'activity_ids') next[field] = row[field];
  if (fields.includes('store_id') && fields.includes('activity_ids')) {
    next.activity_ids = [...row.activity_ids]; next.activities = [...row.activities];
  }
  if (fields.includes('time')) for (const key of ['time_mode','start','end']) next[key] = row[key];
  delete next.time;
  return next;
}
export function changedItems(originals, edits) {
  return Object.values(edits).filter(edit => {
    if (edit.op === 'add' || edit.op === 'remove') return true;
    const before = originals[`${edit.product_id}:${edit.sku_id}`];
    return before && ['price', 'discount', 'purchase_limit', 'start', 'end'].some(k => String(edit[k] ?? '') !== String(before[k] ?? ''));
  });
}
