import { beforeEach, expect, it, vi } from 'vitest';

vi.mock('../src/api/request', () => ({ requestApi: vi.fn(), requestWithMockFallback: vi.fn() }));
import { requestApi, requestWithMockFallback } from '../src/api/request';
import { fetchSalesPage, fetchSalesOrderDetail, fetchOrderWorkspaceSummary } from '../src/api/salesManagement';

beforeEach(() => { vi.clearAllMocks(); });

it('bounds comprehensive order search independently and requests unified statuses', () => {
  fetchSalesPage('orders', { search: 'ORDER-EXAMPLE' });
  expect(requestWithMockFallback.mock.calls[0][0]).toMatchObject({ timeout: 20000, params: { search: 'ORDER-EXAMPLE', unified_status: 'true' } });
  fetchSalesPage('orders', { search: '   ' });
  expect(requestWithMockFallback.mock.calls[1][0].timeout).toBeUndefined();
  fetchSalesPage('data-quality', { include_summary: true });
  expect(requestWithMockFallback.mock.calls[2][0].timeout).toBe(60000);
});

it('keeps detail cancellable with a shorter request deadline', () => {
  const controller = new AbortController();
  fetchSalesOrderDetail(42, { currency_basis: 'CNY' }, { signal: controller.signal });
  expect(requestWithMockFallback.mock.calls[0][0]).toMatchObject({ timeout: 10000, signal: controller.signal, params: { unified_status: 'true' } });
});

it('uses the same unified status projection for requested summaries', () => {
  fetchOrderWorkspaceSummary({ date_from: '2026-12-02' });
  expect(requestApi.mock.calls[0][0].timeout).toBe(20000);
  expect(requestApi.mock.calls[0][0].params).toMatchObject({ workspace_summary: 'only', unified_status: 'true' });
});
