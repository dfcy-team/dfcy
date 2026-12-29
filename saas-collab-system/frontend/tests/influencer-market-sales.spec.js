import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import CreatorMarketSales from '../src/views/influencers/CreatorMarketSales.vue';
import OutreachCoreMetrics from '../src/views/influencers/OutreachCoreMetrics.vue';
import { fetchCreatorMarketSales, saveCreatorProductStyle } from '../src/api/influencers';

vi.mock('../src/api/influencers', () => ({
  fetchCreatorMarketSales: vi.fn(), saveCreatorProductStyle: vi.fn()
}));
vi.mock('element-plus', async importOriginal => ({
  ...await importOriginal(),
  ElMessageBox: { prompt: async () => ({ value: '开箱测评' }) },
  ElMessage: { success: vi.fn(), error: vi.fn() }
}));

const product = { market: 'PH', store: 'KJ5PH', store_id: 9, product_id: '1735320540349826559',
  name: 'Carpet', currency: 'PHP', gmv: '100.2500', quantity: 3, version: 0 };
async function renderSales(products, editable = true) {
  fetchCreatorMarketSales.mockResolvedValueOnce({ success: true, data: { products } });
  const wrapper = mount(CreatorMarketSales, {
    props: { creatorId: 19, editable }, global: { stubs: { ElDatePicker: true, ElButton: true } }
  });
  await flushPromises();
  return wrapper;
}

it('groups visible stores and products without adding different currencies', async () => {
  const view = await renderSales([product, { ...product, product_id: '2' },
    { ...product, store_id: 12, store: 'TK2PH', currency: 'USD', gmv: '4' },
    { ...product, market: 'MY', currency: 'MYR', store_id: 10, store: 'KJ1MY', gmv: null }], false);
  const summaries = view.findAll('summary').map(row => row.text());
  expect(summaries).toHaveLength(3);
  expect(summaries[0]).toContain('PHP 200.50 / USD 4.00');
  expect(summaries[0]).toContain('9 件 · 2 家店');
  expect(summaries[1]).toContain('MYR 待补齐');
  expect(summaries[2]).toContain('泰国');
  expect(view.find('td button').exists()).toBe(false);
});

it('sums four-decimal GMV before rounding to cents, without floating point loss', async () => {
  const view = await renderSales([
    { ...product, gmv: '1000000000000000.0000' }, { ...product, product_id: '2', gmv: '0.0160' }
  ]);
  expect(view.get('summary').text()).toContain('PHP 1,000,000,000,000,000.02');
});

it('saves style on the exact store and product using the displayed version', async () => {
  const view = await renderSales([product]);
  saveCreatorProductStyle.mockResolvedValueOnce({ success: true, data: { style: '开箱测评', version: 1 } });
  await view.get('td button').trigger('click');
  await flushPromises();
  expect(saveCreatorProductStyle).toHaveBeenCalledWith(19, {
    store_id: 9, product_id: product.product_id, version: 0, style: '开箱测评'
  });
  expect(view.get('td button').text()).toBe('开箱测评');
});

function rates(metrics, sends, cycle) {
  return mount(OutreachCoreMetrics, { props: { metrics, sends, cycle } })
    .findAll('.rate-grid b').map(node => node.text());
}
it('uses the displayed application union and distinct people, not message volume', () => {
  const metrics = { sent: 240, approved: 18, daily_applications: {
    people: 5, combined: { people: 36, pending: 20, overlap: 2, complete: true }
  } };
  expect(rates(metrics, { total: 500 })).toEqual(['15.00%', '50.00%', '7.50%']);
  expect(rates({ ...metrics, sent: null }, { total: 500, message: 20 })).toEqual(['—', '50.00%', '—']);
  expect(rates({ ...metrics, sent: null }, { invite_source: 'TikTok', invite_captured: '2026-12-29',
    invited_people: 240, message: 0 })).toEqual(['15.00%', '50.00%', '7.50%']);
});
it('distinguishes unknowns and zero denominators from confirmed zero rates', () => {
  expect(rates({ sent: 0, approved: 0, daily_applications: { complete: true, people: 0 } })).toEqual(['—', '—', '—']);
  expect(rates({ sent: 10, approved: 0, daily_applications: { complete: false, people: 2 } })).toEqual(['—', '—', '0.00%']);
});
it('uses one verified cohort and never fills unknown approvals from other windows', () => {
  const metrics = { sent: 1, approved: 2, daily_applications: { complete: true, people: 5 } };
  const cycle = { invited: 240, applications: 36, approved: null };
  expect(rates(metrics, null, cycle)).toEqual(['15.00%', '—', '—']);
  expect(rates(metrics, null, { ...cycle, approved: 18 })).toEqual(['15.00%', '50.00%', '7.50%']);
});
it('keeps verified application and approval counts when send evidence is missing', () => {
  const metrics = { sent: 20, approved: 8, daily_applications: { complete: true, people: 10 } };
  const cycle = { invited: null, applications: 36, approved: 18 };
  expect(rates(metrics, null, cycle)).toEqual(['—', '50.00%', '—']);
  expect(rates(metrics, { invite_source: 'TikTok', invite_captured: '2026-12-29',
    invited_people: 240, message: 0 }, { ...cycle, approved: null })).toEqual(['—', '—', '—']);
});
it('does not use a partial or awaiting-final applicant count for conversion rates', () => {
  const metrics = { sent: 20, approved: 8, daily_applications: {
    complete: false, awaiting_final: true, combined: { complete: true, people: 10 }
  } };
  expect(rates(metrics)).toEqual(['—', '—', '40.00%']);
});
it('labels invitation-only estimates and never uses a pending send batch', () => {
  const metrics = { approved: 18, daily_applications: { complete: true, people: 36 } };
  const sends = { invite_source: 'TikTok', invite_captured: '2026-12-29', invited_people: 240,
    total: 280, invite: 280, message: null };
  const view = mount(OutreachCoreMetrics, { props: { metrics, sends } });
  expect(view.text()).toContain('邀请回应率（参考）');
  expect(view.text()).toContain('15.00%');
  expect(rates(metrics, { ...sends, pending: 1 })).toEqual(['—', '50.00%', '—']);
});
