import { requestApi, requestWithMockFallback } from './request';
import { salesManagementMocks } from '../mock/salesManagement';

const endpointByMode = {
  overview: '/api/internal/commerce/overview/',
  orders: '/api/internal/commerce/orders/',
  returns: '/api/internal/commerce/refunds/',
  stores: '/api/internal/commerce/sales/stores/',
  skus: '/api/internal/commerce/sales/skus/',
  exports: '/api/internal/sales-management/exports/',
  'data-quality': '/api/internal/commerce/quality/'
};

const mockModeByMode = { returns: 'refunds', 'data-quality': 'data-quality' };

const mockFor = (mode, params = {}) => {
  const handler = salesManagementMocks[mockModeByMode[mode] || mode];
  return typeof handler === 'function' ? () => handler(params) : undefined;
};

const salesRequest = (config, mockHandler, moduleName) =>
  requestWithMockFallback(config, mockHandler, moduleName);

export const fetchMonthlySalesProgress = (storeId = null, platformId = null, month = null, options = {}) => requestApi({
  method: 'get',
  url: '/api/internal/commerce/dashboard/monthly-sales/',
  timeout: 60000,
  signal: options.signal,
  params: {
      ...(month ? { month } : {}),
      ...(Array.isArray(storeId)
        ? (storeId.length ? { store_ids: storeId.join(',') } : {})
        : (storeId == null ? {} : { store_id: storeId })),
      ...(platformId === null || platformId === undefined ? {} : { platform_id: platformId })
  }
});

export const fetchSalesFilters = (params = {}) =>
  salesRequest(
    { method: 'get', url: params.catalog === 'quality' ? '/api/internal/commerce/quality/' : '/api/internal/commerce/filters/', params },
    mockFor('filters', params),
    'sales_management.filters'
  );

export const fetchSalesPage = (mode, params = {}) => {
  const url = endpointByMode[mode];
  if (!url) {
    return Promise.resolve({
      success: false,
      code: 'SALES_MODE_NOT_SUPPORTED',
      message: `销售管理页面模式未配置：${mode}`,
      data: null
    });
  }
  const qualitySummary = mode === 'data-quality' && (params.include_summary === true || params.include_summary === 'true');
  return salesRequest(
    {
      method: 'get', url,
      ...(qualitySummary ? { timeout: 60000, params: { ...params, summary_projection: 'quality' } } : { params: mode === 'orders' ? { ...params, unified_status: 'true' } : params }),
      ...(mode === 'orders' && String(params.search || '').trim() ? { timeout: 20000 } : {})
    },
    mockFor(mode, params),
    `sales_management.${mode}`
  );
};

export const fetchSalesOrderSummary = (params, signal) => requestApi({
  method: 'get',
  url: endpointByMode.orders,
  params: { ...params, workspace_summary: 'only' },
  signal,
});

export const fetchSalesOrderDetail = (id, params = {}, options = {}) =>
  salesRequest(
    { method: 'get', url: `/api/internal/commerce/orders/${id}/`, params: { ...params, unified_status: 'true' }, timeout: 10000, signal: options.signal },
    salesManagementMocks.orderDetail ? () => salesManagementMocks.orderDetail(id) : undefined,
    'sales_management.orders.detail'
  );

export const fetchOrderWarehouse = id => requestApi({ method: 'get', url: `/api/internal/commerce/orders/${id}/warehouse/` });
export const fetchOrderEvents = (id, params = {}) => requestApi({ method: 'get', url: `/api/internal/commerce/orders/${id}/events/`, params });
export const retryOrderWarehouse = id => requestApi({ method: 'post', url: `/api/internal/commerce/orders/${id}/warehouse/`, data: {} });

export const createSalesExport = (payload, idempotencyKey) =>
  salesRequest(
    {
      method: 'post',
      url: '/api/internal/sales-management/exports/',
      data: payload,
      headers: { 'Idempotency-Key': idempotencyKey }
    },
    salesManagementMocks.createExport ? () => salesManagementMocks.createExport(payload) : undefined,
    'sales_management.exports.create'
  );

export const fetchOrderWorkspaceSummary = (params, signal) => requestApi({
  method: 'get', url: endpointByMode.orders,
  timeout: 20000,
  params: { ...params, workspace_summary: 'only', include_summary: 'false', unified_status: 'true' }, signal
});
