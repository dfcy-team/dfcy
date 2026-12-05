import { requestApi } from './request';

const waitForSummary = (signal) => new Promise((resolve,reject) => {
  if(signal?.aborted){reject(new DOMException('Aborted','AbortError'));return;}
  const abort=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'));};
  const timer=setTimeout(()=>{signal?.removeEventListener('abort',abort);resolve();},2000);
  signal?.addEventListener('abort',abort,{once:true});
});
export const fetchInventoryDashboard = async (params = {}, { signal, onRetry } = {}) => {
  for(let attempt=0;attempt<30;attempt++){
    const query={...params};if(attempt)delete query.force_refresh;
    const result=await requestApi({ method:'get', url:'/api/internal/commerce/inventory/dashboard/', params:query, signal, timeout:60000 });
    if(params.section!=='core'||!result?.data?.processing||params.result_id||attempt===29)return result;
    onRetry?.();await waitForSummary(signal);
  }
};

export const fetchInventoryFollowups = ({ signal } = {}) =>
  requestApi({ method: 'get', url: '/api/internal/commerce/inventory/followups/', signal });
export const createInventoryFollowup = (data) =>
  requestApi({ method: 'post', url: '/api/internal/commerce/inventory/followups/', data, noMockFallback: true });
export const updateInventoryFollowup = (id, data) =>
  requestApi({ method: 'patch', url: `/api/internal/commerce/inventory/followups/${id}/`, data, noMockFallback: true });

// Endpoint is finalized by the inventory API router; keep the dashboard view
// dependent on this narrow API wrapper rather than exposing transport details.
export const importInventoryLotBalances = (data) =>
  requestApi({ method: 'post', url: '/api/internal/commerce/inventory/lot-evidence/', data, noMockFallback: true });
