import request, { downloadApiFile, requestApi, requestPendingOrMock } from './request';

export const fetchTikTokDailySpend = (params) => request.get(
  '/api/internal/analytics/advertising/tiktok-daily-spend/', { params, noMockFallback: true }
);

export function downloadTikTokWeeklyReport({ weekEnd, storeId } = {}) {
  const params = new URLSearchParams();
  if (weekEnd) params.set('week_end', weekEnd);
  if (storeId) params.set('store_id', String(storeId));
  const query = params.toString();
  return downloadApiFile(
    '/api/internal/analytics/advertising/tiktok-weekly-export/' + (query ? '?' + query : ''),
    `TikTok-商品周报${weekEnd ? '-' + weekEnd : ''}.xlsx`
  );
}

// Query persisted provider facts; never fall back to fabricated metrics.
export const fetchAdvertisingOverview = (params = {}) => {
  return requestApi({ url: '/api/internal/analytics/advertising/', method: 'get', params: { kind: 'shop_daily', ...params } });
};

export const fetchAdvertisingPerformance = (params = {}) => {
  return requestApi({ url: '/api/internal/analytics/advertising/', method: 'get', params: { kind: 'campaign_daily', ...params } });
};

export const fetchLazadaAdvertising = (params = {}) => requestApi({
  url: '/api/internal/analytics/advertising/', method: 'get',
  params: { ...params, kind: 'shop_daily', platform: 'lazada' }
});

export const fetchAdvertisingReconciliation = (params = {}) => {
  void params;
  return requestPendingOrMock(null, 'finance.advertising.reconciliation');
};
