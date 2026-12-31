import { requestApi, requestWithMockFallback } from './request';
import { influencerMocks } from '../mock/influencers';

const API_ROOT = '/api/internal/influencers';
export const fetchCrmPage = (page, channel, timeout = 15000) => requestApi({
  method: 'get', url: `${API_ROOT}/outreach-crm/`, params: { page, channel }, timeout
});
export const saveCrmRow = data => requestApi({ method: 'post', url: `${API_ROOT}/outreach-crm/`, data });
export const fetchInvitePlans = (store, product) => requestApi({
  method: 'get', url: `${API_ROOT}/outreach-crm/`, params: { channel: 'invite', store, product }, timeout: 30000
});
export const outreachMarketplace = (id, action, data) => requestApi({
  ...((action === 'search' && data?.filters?.no_invite) || ['invite-history','approve','deliver','batch'].includes(action) ? { timeout: 60000 } : {}),
  method: 'post', url: `${API_ROOT}/outreach-tasks/${id}/marketplace/${action}/`, data,
});

export const OUTREACH_STATUS_LABELS = Object.freeze({
  pending: '待开始',
  in_progress: '进行中',
  paused: '已暂停',
  completed: '已完成',
  cancelled: '已取消'
});

export const OUTREACH_PRIORITY_LABELS = Object.freeze({
  low: '低',
  normal: '普通',
  high: '高',
  urgent: '紧急'
});

export const OUTREACH_RESULT_LABELS = Object.freeze({
  pending: '待处理',
  success: '已成功',
  rejected: '已拒绝',
  no_response: '无响应',
  blocked: '已阻断'
});

export const FULFILLMENT_STATUS_LABELS = Object.freeze({
  pending: '待处理',
  processing: '处理中',
  shipped: '已发货',
  delivered: '已送达',
  completed: '已完成',
  cancelled: '已取消',
  creating: '创建中',
  published: '已发布',
  live_creator: '达人直播中',
  overdue: '已逾期',
  blacklisted: '已拉黑',
  blank: '空白'
});

export const FULFILLMENT_LINK_TYPE_LABELS = Object.freeze({
  DRJL: 'BD建联',
  YYJL: '运营建联',
  PKDJ: '品库达人',
  ZBDR: '直播达人',
  TKOne: 'TikTokOne建联'
});

export const FULFILLMENT_STATUS_TRANSITIONS = Object.freeze({
  pending: Object.freeze(['completed', 'cancelled']),
  creating: Object.freeze(['completed', 'cancelled']),
  published: Object.freeze(['completed', 'cancelled']),
  live_creator: Object.freeze(['completed', 'cancelled']),
  overdue: Object.freeze(['completed', 'cancelled']),
  blank: Object.freeze(['completed', 'cancelled']),
  processing: Object.freeze(['completed', 'cancelled']),
  shipped: Object.freeze(['completed', 'cancelled']),
  delivered: Object.freeze(['completed', 'cancelled']),
  completed: Object.freeze([]),
  cancelled: Object.freeze([])
});

export const PRICING_STATUS_LABELS = Object.freeze({
  pending: '待匹配',
  full: '完整匹配',
  partial: '部分匹配',
  not_found: '未匹配'
});

export const PRICE_MATCH_STATUS_LABELS = Object.freeze({
  matched: '销售价已匹配',
  not_imported: '销售价未导入'
});

export const COST_MATCH_STATUS_LABELS = Object.freeze({
  pending: '采购成本待匹配',
  matched_new_sku: '采购成本已匹配',
  matched_legacy_sku: '采购成本已匹配',
  matched_normalized: '采购成本已匹配',
  not_priced: 'SKU 无采购价',
  ambiguous: 'SKU 匹配有歧义',
  not_found: 'SKU 未匹配'
});

export const statusLabel = (labels, value) => labels[value] || value || '—';

export const BD_PERFORMANCE_ATTRIBUTION_LABELS = Object.freeze({
  strict: '方式一',
  fallback: '方式二'
});

export const BD_PERFORMANCE_CURRENCIES = Object.freeze([
  { value: 'CNY', label: '人民币 CNY' },
  { value: 'PHP', label: '菲律宾比索 PHP' },
  { value: 'MYR', label: '马来西亚令吉 MYR' },
  { value: 'THB', label: '泰铢 THB' },
  { value: 'USD', label: '美元 USD' }
]);

export const INFLUENCER_COOPERATION_STATUS_LABELS = Object.freeze({
  prospect: '待接洽',
  contacted: '已联系',
  cooperating: '合作中',
  paused: '已暂停'
});

export const INFLUENCER_PLATFORM_LABELS = Object.freeze({
  tiktok: 'TikTok',
  facebook: 'Facebook',
  instagram: 'Instagram',
  youtube: 'YouTube',
  shopee: 'Shopee'
});

export const INFLUENCER_CONTACT_CHANNEL_LABELS = Object.freeze({
  email: '邮箱',
  phone: '电话',
  whatsapp: 'WhatsApp',
  wechat: '微信',
  telegram: 'Telegram',
  tiktok: 'TikTok 私信',
  instagram: 'Instagram',
  messenger: 'Facebook Messenger',
  line: 'LINE',
  viber: 'Viber',
  other: '其他'
});

const mockWrite = (data = {}) => () => ({
  success: true,
  code: 'OK',
  message: 'Mock操作已记录',
  data: { ...data, api_status: 'mock' }
});

const mockCollection = () => ({
  success: true,
  code: 'OK',
  message: 'success',
  data: { status: 'mock', count: 0, next: null, previous: null, results: [] }
});

const mockDetail = (data = {}) => () => ({
  success: true,
  code: 'OK',
  message: 'success',
  data: { ...data, api_status: 'mock' }
});

const ifMatchHeaders = (version) => {
  if (version === undefined || version === null || version === '') return {};
  const value = String(version).replace(/^"|"$/g, '');
  return { headers: { 'If-Match': `"${value}"` } };
};

const requestKey = () => globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;

export function formatInfluencerError(response, fallback = '操作失败，请稍后重试。') {
  const responseDetails = `${response?.message || ''} ${JSON.stringify(response?.data || {})}`;
  const nestedMessage = (() => {
    const visit = (value) => {
      if (typeof value === 'string') return value.trim();
      if (Array.isArray(value)) {
        for (const item of value) {
          const found = visit(item);
          if (found) return found;
        }
      } else if (value && typeof value === 'object') {
        for (const item of Object.values(value)) {
          const found = visit(item);
          if (found) return found;
        }
      }
      return '';
    };
    return visit(response?.data);
  })();
  const message = nestedMessage || response?.message || '';
  if (/需要该建联任务负责人创建送样|Sample owner must be assigned to the outreach task/i.test(responseDetails)) {
    return '需要该建联任务负责人创建送样。';
  }
  if (/blacklist|blacklisted|黑名单/i.test(message)) return '该达人已被加入黑名单，不能执行本次操作。';
  if (/task number.*already in use|任务编号.*(?:占用|重复)/i.test(message)) return '任务编号已被占用，请使用其他编号。';
  if (/送样编号或类型流水号.*占用/i.test(message)) return message;
  if (response?.http_status === 409 || response?.code === 'STATE_CONFLICT' || response?.code === 'CONFLICT') {
    if (/terminal|completed|cancelled|终态/i.test(message)) return `任务已进入终态，不能再修改目标或送样。${message ? ` ${message}` : ''}`;
    if (response?.data?.version || /changed by another request|resource version is stale|version.*(?:conflict|mismatch)/i.test(message)) {
      return '记录已被更新，本次修改未保存。请保留已填写内容，重新打开最新记录后核对并提交。';
    }
    return message && message !== '提交内容校验失败，请检查字段提示。'
      ? message : '保存发生冲突，本次修改未保存。请重新打开记录核对；若仍失败，请联系管理员检查具体冲突原因。';
  }
  if (response?.http_status === 403) return '当前角色或数据范围无权执行此操作。';
  return message || fallback;
}

export function isInfluencerRequestTimeout(response) {
  return response?.code === 'ECONNABORTED'
    || /timeout|超时/i.test(response?.message || '');
}

export function sampleDuplicateWarning(influencer) {
  const labels = { pending: '待处理', shipped: '已发货', overdue: '已逾期' };
  const statuses = Array.isArray(influencer?.open_sample_statuses)
    ? influencer.open_sample_statuses.filter((status) => labels[status])
    : [];
  if (!statuses.length) return '';
  return `该达人已有${statuses.map((status) => labels[status]).join('、')}送样记录，请确认是否重复送样；仍可继续创建。`;
}

export const fetchDuplicateSampleRecords = (influencer, { signal } = {}) => requestWithMockFallback(
  { signal, method: 'get', url: `${API_ROOT}/resolve/`, params: { duplicate_influencer: influencer } },
  mockDetail({ records: [] }),
  'influencers.resolve.duplicate-samples'
);

export const fetchInfluencers = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/`, params, noMockFallback: true },
  () => influencerMocks.list(params),
  'influencers.list'
);

export const searchInfluencersByContact = (params, contact) => requestApi({
  method: 'post', url: `${API_ROOT}/contact-search/`, params, data: contact
});

const emptyPerformance = () => ({
  success: true,
  code: 'OK',
  message: 'success',
  data: {
    source_status: 'not_imported',
    rows: [],
    results: [],
    totals: {},
    video_status: 'unavailable',
    data_as_of: null,
    updated_at: null,
    api_status: 'mock'
  }
});

export const fetchBdPerformance = (params = {}) => requestWithMockFallback(
  {
    method: 'get',
    url: `${API_ROOT}/bd-performance/`,
    params,
    timeout: 60000,
    noMockFallback: true
  },
  emptyPerformance,
  'influencers.bd_performance'
);

// Keep the acronym spelling available to callers that use the backend name.
export const fetchBDPerformance = fetchBdPerformance;

export const fetchCreatorMarketSales = (id, params) => requestApi({
  method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/market-sales/`, params
});

export const saveCreatorProductStyle = (id, data) => requestApi({
  method: 'patch', url: `${API_ROOT}/${encodeURIComponent(id)}/market-sales/`, data
});

export const fetchInfluencer = (id, params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/`, params },
  () => influencerMocks.detail(id, params),
  'influencers.detail'
);

// Identity editing and aggregate writes must not fall back to synthetic success.
export const fetchInfluencerForm = (id) => requestApi({
  method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/`, params: { include_form: 'true' }
});

export const deleteInfluencerArchive = (id, version) => requestApi({
  method: 'delete', url: `${API_ROOT}/${encodeURIComponent(id)}/archive-deletion/`, ...ifMatchHeaders(version)
});

export const restoreInfluencerArchive = (id, version) => requestApi({
  method: 'post', url: `${API_ROOT}/${encodeURIComponent(id)}/archive-deletion/`, ...ifMatchHeaders(version)
});

export const saveInfluencerForm = (id, payload, version) => requestApi({
  method: id ? 'patch' : 'post',
  url: id ? `${API_ROOT}/${encodeURIComponent(id)}/` : `${API_ROOT}/`,
  params: { include_form: 'true' },
  data: payload,
  ...(id ? ifMatchHeaders(version) : {})
});

export const fetchRelatedInfluencerArchives = (id) => requestApi({
  method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/related-archives/`
});

export const createRelatedInfluencerArchive = (sourceId, archive, version) => requestApi({
  method: 'post', url: `${API_ROOT}/${encodeURIComponent(sourceId)}/related-archives/`,
  data: { archive }, ...ifMatchHeaders(version)
});

export const fetchTikTokCreatorSnapshots = (id) => requestApi({
  method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/tiktok-creator/`
});

export const queryTikTokCreator = (id, storeId) => requestApi({
  method: 'post', url: `${API_ROOT}/${encodeURIComponent(id)}/tiktok-creator/`,
  data: { store_id: storeId }, timeout: 20000
});

export const renameTikTokCreator = (id, token) => requestApi({
  method: 'post', url: `${API_ROOT}/${encodeURIComponent(id)}/tiktok-creator/`,
  data: { rename_token: token }
});

export const updateInfluencer = (id, payload, version) => requestWithMockFallback(
  {
    method: 'patch',
    url: `${API_ROOT}/${encodeURIComponent(id)}/`,
    data: payload,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, ...payload, updated_at: version }),
  'influencers.update'
);

export const fetchInfluencerContacts = (id) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/${encodeURIComponent(id)}/contacts/` },
  mockCollection,
  'influencers.contacts.list'
);

export const updateInfluencerContacts = (id, contacts, version) => requestWithMockFallback(
  {
    method: 'patch',
    url: `${API_ROOT}/${encodeURIComponent(id)}/contacts/`,
    data: { contacts },
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, contacts, updated_at: version }),
  'influencers.contacts.update'
);

export const updateInfluencerBlacklist = (id, payload, version) => requestWithMockFallback(
  {
    method: 'post',
    url: `${API_ROOT}/${encodeURIComponent(id)}/blacklist/`,
    data: payload,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, ...payload, updated_at: version }),
  'influencers.blacklist.update'
);

export const fetchInfluencerBlacklistHistory = (id, params = {}) => requestWithMockFallback(
  {
    method: 'get',
    url: `${API_ROOT}/${encodeURIComponent(id)}/blacklist-history/`,
    params
  },
  mockCollection,
  'influencers.blacklist.history'
);

export const updateInfluencerRestriction = updateInfluencerBlacklist;
export const fetchInfluencerRestrictionHistory = fetchInfluencerBlacklistHistory;

export const createInfluencer = (payload) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/`, data: payload },
  mockWrite(payload),
  'influencers.create'
);

export const updateInfluencerStatus = (row, status) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/${row.id}/status/`, data: { status }, ...ifMatchHeaders(row.updated_at) },
  mockWrite({ id: row.id, status }),
  'influencers.status'
);

export const fetchOutreachTasks = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-tasks/`, params },
  mockCollection,
  'influencers.outreach.list'
);

export const fetchOutreachTaskOptions = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-task-options/`, params },
  () => ({ success: true, data: { stores: [], bd_users: [] } }),
  'influencers.outreach.options'
);

export const matchOutreachProduct = (productId) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-product-match/`, params: { product_id: productId } },
  () => ({ success: true, data: { matched: false, unique: false, reason: 'data_source_not_imported', candidates: [] } }),
  'influencers.outreach.product_match'
);

export const fetchOutreachTask = (id, params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-tasks/${id}/`, params },
  mockDetail({ id }),
  'influencers.outreach.detail'
);

export const fetchOutreachProgress = (id) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-tasks/${id}/progress/` },
  mockDetail({ task_id: id, linked_count: 0, target_count: 0, remaining_count: 0, result_counts: {} }),
  'influencers.outreach.progress'
);

export const fetchOutreachTargets = (taskId, params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/outreach-tasks/${taskId}/targets/`, params },
  mockCollection,
  'influencers.outreach.targets'
);

export const createOutreachTask = (payload) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/outreach-tasks/`, data: payload },
  mockWrite(payload),
  'influencers.outreach.create'
);

export const updateOutreachStatus = (id, status, version) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/outreach-tasks/${id}/status/`, data: { status }, ...ifMatchHeaders(version) },
  mockWrite({ id, status, version: Number(version || 1) + 1 }),
  'influencers.outreach.status'
);

export const updateOutreachTask = (id, payload, version) => requestWithMockFallback(
  {
    method: 'patch',
    url: `${API_ROOT}/outreach-tasks/${id}/`,
    data: payload,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, ...payload, version: Number(version || 1) + 1 }),
  'influencers.outreach.update'
);

export const deleteOutreachTask = (id, version) => requestWithMockFallback(
  { method: 'delete', url: `${API_ROOT}/outreach-tasks/${id}/`, ...ifMatchHeaders(version) },
  mockWrite({ id, is_deleted: true, version: Number(version || 1) + 1 }),
  'influencers.outreach.delete'
);

export const restoreOutreachTask = (id, version) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/outreach-tasks/${id}/restore/`, ...ifMatchHeaders(version) },
  mockWrite({ id, is_deleted: false, version: Number(version || 1) + 1 }),
  'influencers.outreach.restore'
);

export const fetchInfluencerResolve = (query = '') => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/resolve/`, params: { q: query } },
  () => ({ success: true, data: { query, candidates: [], results: [] } }),
  'influencers.resolve'
);

export const resolveOrCreateInfluencer = (handle) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/resolve/`, data: { handle } },
  mockDetail({ id: `mock-${handle}`, handle, name: handle, platform: 'TikTok', is_blacklisted: false, created: true }),
  'influencers.resolve.create'
);

export const resolveOrCreateInfluencerNickname = (nickname, requestKey = '', storeId = null) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/resolve/`, data: { nickname, ...(storeId ? { store_id: storeId } : {}), ...(requestKey ? { request_key: requestKey } : {}) } },
  mockDetail({ id: `mock-nickname-${nickname}`, handle: '', name: nickname, platform: 'TikTok', is_blacklisted: false, created: true }),
  'influencers.resolve.create'
);

export const fetchSampleFulfillmentOptions = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/sample-fulfillment-options/`, params },
  () => ({ success: true, data: { tasks: [], influencers: [], owners: [], stores: [] } }),
  'influencers.fulfillment.options'
);

export const fetchSampleWarehouseOptions = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/sample-warehouse-options/`, params },
  () => ({ success: true, data: { warehouses: [] } }),
  'influencers.fulfillment.warehouses'
);

export const addOutreachTarget = (taskId, influencer, version, notes = '') => requestWithMockFallback(
  {
    method: 'post',
    url: `${API_ROOT}/outreach-tasks/${taskId}/targets/`,
    data: { influencer, ...(notes ? { notes } : {}) },
    ...ifMatchHeaders(version)
  },
  mockWrite({ task: taskId, influencer, version: Number(version || 1) + 1 }),
  'influencers.outreach.target.add'
);

export const updateOutreachTarget = (taskId, targetId, payload, version) => requestWithMockFallback(
  {
    method: 'patch',
    url: `${API_ROOT}/outreach-tasks/${taskId}/targets/${targetId}/`,
    data: payload,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id: targetId, task: taskId, ...payload, version: Number(version || 1) + 1 }),
  'influencers.outreach.target.update'
);

export const deleteOutreachTarget = (taskId, targetId, version) => requestWithMockFallback(
  {
    method: 'delete',
    url: `${API_ROOT}/outreach-tasks/${taskId}/targets/${targetId}/`,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id: targetId, task: taskId, is_deleted: true, version: Number(version || 1) + 1 }),
  'influencers.outreach.target.delete'
);

export const restoreOutreachTarget = (taskId, target, version, notes = '') =>
  addOutreachTarget(taskId, target.influencer, version, notes || target.notes || '');

export const fetchSampleFulfillments = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/sample-fulfillments/`, params },
  mockCollection,
  'influencers.fulfillment.list'
);

export const fetchSampleFulfillment = (id, params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/sample-fulfillments/${id}/`, params },
  mockDetail({ id }),
  'influencers.fulfillment.detail'
);

export const createSampleFulfillment = (payload, idempotencyKey = requestKey()) => requestWithMockFallback(
  {
    method: 'post',
    url: `${API_ROOT}/sample-fulfillments/`,
    data: payload,
    headers: { 'Idempotency-Key': idempotencyKey },
    timeout: 60000
  },
  mockWrite(payload),
  'influencers.fulfillment.create'
);

export const updateSampleFulfillmentStatus = (id, status, version, reason = '') => requestWithMockFallback(
  {
    method: 'post',
    url: `${API_ROOT}/sample-fulfillments/${id}/status/`,
    data: { status, confirm_terminal: true, ...(reason ? { reason } : {}) },
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, status, version: Number(version || 1) + 1 }),
  'influencers.fulfillment.status'
);

export const updateSampleFulfillment = (id, payload, version) => requestWithMockFallback(
  {
    method: 'patch',
    url: `${API_ROOT}/sample-fulfillments/${id}/`,
    data: payload,
    ...ifMatchHeaders(version)
  },
  mockWrite({ id, ...payload, version: Number(version || 1) + 1 }),
  'influencers.fulfillment.update'
);

export const deleteSampleFulfillment = (id, version) => requestWithMockFallback(
  { method: 'delete', url: `${API_ROOT}/sample-fulfillments/${id}/`, ...ifMatchHeaders(version) },
  mockWrite({ id, is_deleted: true, version: Number(version || 1) + 1 }),
  'influencers.fulfillment.delete'
);

export const restoreSampleFulfillment = (id, version) => requestWithMockFallback(
  { method: 'post', url: `${API_ROOT}/sample-fulfillments/${id}/restore/`, ...ifMatchHeaders(version) },
  mockWrite({ id, is_deleted: false, version: Number(version || 1) + 1 }),
  'influencers.fulfillment.restore'
);

export const lookupProductPrice = (params = {}) => requestWithMockFallback(
  { method: 'get', url: `${API_ROOT}/product-price-lookup/`, params },
  mockDetail({ matched: false, reason: 'data_source_not_imported', results: [] }),
  'influencers.catalog.price_lookup'
);
