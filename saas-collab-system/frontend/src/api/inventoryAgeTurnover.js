import { requestApi, fetchApiFile } from './request';

const endpoint = '/api/internal/sales-management/inventory/age-turnover/';

export const fetchInventoryAgeTurnover = (params, config = {}) => requestApi({
  method: 'get', url: endpoint, params, timeout: 120000, ...config
});

export const exportInventoryAgeTurnover = (params) => fetchApiFile(`${endpoint}?${new URLSearchParams({ ...params, export: 'csv' })}`);
