import { flushPromises, mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
import { createPinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Overview from '../src/components/TikTokAdsDailySpendOverview.vue';
import { downloadTikTokWeeklyReport, fetchTikTokDailySpend } from '../src/api/advertising';
import { useAuthStore } from '../src/stores/auth';

vi.mock('../src/api/advertising', () => ({ fetchTikTokDailySpend: vi.fn(), downloadTikTokWeeklyReport: vi.fn() }));
const wrappers = [];
const subject = { mapping_id: 1, store_id: 7, store_code: 'TK1', store_name: '店铺一', advertiser_id: '100',
  collection_enabled: false, local_evidence: 'unverified' };
const response = (spend = '0.000000') => ({ success: true, data: {
  subjects: [subject], selected_subjects: [subject], warnings: ['collection_disabled', 'local_evidence_unverified'],
  coverage: { visible_mappings: 1, mapping_days: 2, stored: 1, missing: 1, explicit_zero: 1 },
  complete: false, totals: [{ currency: 'PHP', total: null, known_subtotal: spend, expected_days: 2, stored_days: 1, missing_days: 1 }],
  results: [{ id: 1, date: '2026-10-01', spend, currency: 'PHP', mapping_timezone: 'Asia/Manila' }],
  gmv_max_snapshots: [{ date: '2026-10-01', store_code: 'TK1', advertiser_id: '100', cost: spend, currency: 'PHP', timezone: 'Asia/Manila' }],
  gmv_max_shop_overview: [{ store_code: 'TK1', currency: 'PHP', timezone: 'Asia/Manila', cost: null }],
  page: 1, page_size: 50, count: 1,
} });
function render(active = true, { performance = false, superuser = false } = {}) {
  const pinia = createPinia();
  if (superuser) useAuthStore(pinia).currentUser = { is_superuser: true };
  const wrapper = mount(Overview, { props: { active, performance }, global: { plugins: [ElementPlus, pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}
const query = (wrapper) => wrapper.findAllComponents({ name: 'ElButton' }).find((item) => item.text() === '查询已存数据').trigger('click');
async function dates(wrapper, from, to) {
  const fields = wrapper.findAllComponents({ name: 'ElDatePicker' });
  fields[0].vm.$emit('update:modelValue', from);
  fields[1].vm.$emit('update:modelValue', to);
  await wrapper.vm.$nextTick();
}
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

beforeEach(() => {
  fetchTikTokDailySpend.mockReset();
  fetchTikTokDailySpend.mockResolvedValue(response());
  downloadTikTokWeeklyReport.mockReset();
  downloadTikTokWeeklyReport.mockResolvedValue({ success: true });
});
afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  vi.useRealTimers();
});

describe('TikTok stored spend', () => {
  it('limits weekly export to authorized overview and downloads without requesting Ads again', async () => {
    expect(render(false).text()).not.toContain('导出周报');
    expect(render(false, { superuser: true, performance: true }).text()).not.toContain('导出周报');
    const wrapper = render(false, { superuser: true });
    const button = (name) => wrapper.findAllComponents({ name: 'ElButton' }).find((item) => item.text() === name);
    await button('导出周报').trigger('click');
    await flushPromises();
    await button('下载 Excel').trigger('click');
    expect(downloadTikTokWeeklyReport).toHaveBeenCalledWith({ weekEnd: '', storeId: null });
    expect(fetchTikTokDailySpend).not.toHaveBeenCalled();
  });
  it('pages long daily tables without requesting or summing the data again', async () => {
    const payload = response();
    payload.data.gmv_max_snapshots = Array.from({ length: 51 }, (_, i) => ({
      ...payload.data.gmv_max_snapshots[0], advertiser_name: 'row-' + String(i).padStart(2, '0'),
    }));
    fetchTikTokDailySpend.mockResolvedValue(payload);
    const wrapper = render();
    await flushPromises();
    expect(wrapper.text()).toContain('row-49');
    expect(wrapper.text()).not.toContain('row-50');
    await wrapper.find('nav[aria-label="明细分页"] button:last-child').trigger('click');
    expect(wrapper.text()).toContain('row-50');
    expect(wrapper.text()).not.toContain('row-49');
    expect(fetchTikTokDailySpend).toHaveBeenCalledTimes(1);
  });
  it('shows a complete reporting account and another unverified account instead of 7/14', async () => {
    const payload = response();
    payload.data.date_from = '2026-10-28';
    payload.data.date_to = '2026-11-03';
    payload.data.selected_subjects = [{ ...subject, historical_binding_confirmed: true }];
    const group = { store_code: 'TK1', platform_store_id: 'p', currency: 'USD', timezone: 'UTC',
      advertiser_count: 2, stored_days: 7, expected_days: 14, complete: false, cost: '5', orders: 1,
      api_coverage: { account_count: 1, stored_days: 7, expected_days: 7, complete: true, unverified_report_days: 0 } };
    payload.data.gmv_max_shop_overview = [group];
    payload.data.gmv_max_snapshots = Array.from({ length: 7 }, (_, day) => ({ ...group,
      advertiser_id: '100', date: new Date(Date.parse('2026-10-28') + day * 86400000).toISOString().slice(0, 10) }));
    fetchTikTokDailySpend.mockResolvedValue(payload);
    const wrapper = render();
    await flushPromises();
    const card = wrapper.find('.gmv-overview');
    expect(card.text()).toContain('1 个广告户');
    expect(card.text()).toContain('所选范围已覆盖 · 7/7 广告户日');
    expect(card.text()).not.toContain('2 个广告户');
    expect(card.text()).not.toContain('7/14');
    expect(card.text()).not.toContain('仅已采集小计');
    expect(card.text()).not.toContain('另 1 个广告户待核验');
  });
  it('distinguishes empty, failed and unverified days in analysis', async () => {
    const payload = response();
    payload.data.gmv_max_collection_days = [
      { store_code: 'TK1', advertiser_id: '100', date: '2026-11-01', status: 'no_data' },
      { store_code: 'TK1', advertiser_id: '100', date: '2026-11-02', status: 'failed', error_code: 'gmv_max_store_not_verified' },
      { store_code: 'TK1', advertiser_id: '100', date: '2026-11-03', status: 'not_collected' },
    ];
    fetchTikTokDailySpend.mockResolvedValue(payload);
    const wrapper = render(true, { performance: true });
    await flushPromises();
    expect(wrapper.text()).toContain('查询成功、无广告数据');
    expect(wrapper.text()).toContain('采集失败');
    expect(wrapper.text()).toContain('未采集／待核验');
    expect(wrapper.text()).toContain('GMV Max 店铺绑定未验证');
  });
  it('shows GMV snapshots separately without changing BASIC totals', async () => {
    const payload = response('3.000000');
    payload.data.gmv_max_snapshots = [{ date: '2026-10-30', store_code: 'TK1', advertiser_name: 'Example Ads',
      advertiser_id: '100', currency: 'USD', cost: '71.02', gross_revenue: '489.61', orders: 54,
      campaign_count: 18, timezone: 'Asia/Manila' }];
    fetchTikTokDailySpend.mockResolvedValue(payload);
    const wrapper = render();
    await flushPromises();
    expect(wrapper.text()).toContain('Example Ads');
    expect(wrapper.text()).toContain('71.02');
    const tables = wrapper.findAllComponents({ name: 'ElTable' });
    expect(tables[0].props('data')).toEqual(payload.data.gmv_max_snapshots);
    expect(tables).toHaveLength(4);
    expect(wrapper.text()).not.toContain('3.000000');
    expect(fetchTikTokDailySpend).toHaveBeenCalledTimes(1);
  });
  it('uses the analysis title and daily detail layer without implying plan-level metrics', async () => {
    const wrapper = render(true, { performance: true });
    await flushPromises();
    expect(wrapper.text()).toContain('TikTok 广告投放分析');
    expect(wrapper.text()).toContain('广告户每日明细与来源');
    expect(wrapper.text()).toContain('GMV Max 计划列表与详情');
    expect(wrapper.text()).not.toContain('GMV Max 已存单日快照');
    expect(wrapper.text()).toContain('2026-10-01');
  });
  it('shows GMV snapshot overflow as unavailable while retaining BASIC results', async () => {
    const payload = response('3.000000');
    payload.data.gmv_max_snapshots = null;
    payload.data.warnings.push('gmv_max_snapshot_limit_exceeded');
    fetchTikTokDailySpend.mockResolvedValue(payload);
    const wrapper = render();
    await flushPromises();
    expect(wrapper.text()).toContain('GMV Max 快照数量超过读取上限');
    expect(wrapper.text()).toContain('当前不显示金额');
    expect(wrapper.text()).not.toContain('3.000000');
  });
  it('loads only on selection with the last seven completed Manila days', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-10-17T16:30:00Z'));
    const wrapper = render(false);
    expect(fetchTikTokDailySpend).not.toHaveBeenCalled();
    await wrapper.setProps({ active: true });
    await flushPromises();
    expect(fetchTikTokDailySpend).toHaveBeenLastCalledWith({
      date_from: '2026-10-11', date_to: '2026-10-17', report_type: 'gmv_max', page: 1, page_size: 50,
    });
    await wrapper.setProps({ active: false });
    expect(wrapper.text()).not.toContain('0.000000');
  });

  it('rejects overlong dates and clears old results immediately on date changes', async () => {
    const wrapper = render();
    await flushPromises();
    expect(wrapper.text()).toContain('0.000000');
    await dates(wrapper, '2026-10-01', '2026-12-30');
    expect(wrapper.text()).not.toContain('0.000000');
    await query(wrapper);
    expect(fetchTikTokDailySpend).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain('90');
  });

  it('shows unknown versus zero, status warnings and scoped subject dropdowns', async () => {
    const wrapper = render();
    await flushPromises();
    expect(wrapper.text()).toContain('未知');
    expect(wrapper.text()).toContain('0.000000');
    expect(wrapper.text()).toContain('本地绑定证据');
    expect(wrapper.text()).toContain('历史数据仍可查看');
    expect(wrapper.text()).toContain('未核验');
    const selects = wrapper.findAllComponents({ name: 'ElSelect' });
    expect(selects).toHaveLength(2);
    const options = wrapper.findAllComponents({ name: 'ElOption' });
    expect(options.map((item) => item.props('value'))).toEqual([7, '100']);
    selects[0].vm.$emit('update:modelValue', 7);
    await wrapper.vm.$nextTick();
    expect(wrapper.text()).not.toContain('0.000000');
    await query(wrapper);
    expect(fetchTikTokDailySpend).toHaveBeenLastCalledWith(expect.objectContaining({ store_id: 7 }));
  });

  it('shows failure without stale content or fabricated data', async () => {
    const wrapper = render();
    await flushPromises();
    fetchTikTokDailySpend.mockRejectedValueOnce(new Error('forbidden'));
    await query(wrapper);
    await flushPromises();
    expect(wrapper.text()).toContain('forbidden');
    expect(wrapper.text()).not.toContain('0.000000');
    expect(wrapper.findAllComponents({ name: 'ElOption' })).toHaveLength(0);
  });

  it('ignores an older delayed success after a newer query succeeds', async () => {
    const first = deferred(), second = deferred();
    fetchTikTokDailySpend.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const wrapper = render();
    await dates(wrapper, '2026-10-01', '2026-10-02');
    await query(wrapper);
    second.resolve(response('2.000002'));
    await flushPromises();
    expect(wrapper.text()).toContain('2.000002');
    first.resolve(response('1.000001'));
    await flushPromises();
    expect(wrapper.text()).toContain('2.000002');
    expect(wrapper.text()).not.toContain('1.000001');
  });

  it('ignores delayed old success after a newer query fails', async () => {
    const first = deferred();
    fetchTikTokDailySpend.mockReturnValueOnce(first.promise);
    const wrapper = render();
    fetchTikTokDailySpend.mockRejectedValueOnce(new Error('new failure'));
    await dates(wrapper, '2026-10-01', '2026-10-02');
    await query(wrapper);
    await flushPromises();
    first.resolve(response('1.000001'));
    await flushPromises();
    expect(wrapper.text()).toContain('new failure');
    expect(wrapper.text()).not.toContain('1.000001');
  });

  it('ignores in-flight responses after filters change or tab is deselected', async () => {
    const first = deferred(), second = deferred();
    fetchTikTokDailySpend.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const wrapper = render();
    await dates(wrapper, '2026-10-01', '2026-10-02');
    first.resolve(response('1.000001'));
    await flushPromises();
    expect(wrapper.text()).not.toContain('1.000001');
    await query(wrapper);
    await wrapper.setProps({ active: false });
    second.resolve(response('2.000002'));
    await flushPromises();
    expect(wrapper.text()).not.toContain('2.000002');
  });
});
