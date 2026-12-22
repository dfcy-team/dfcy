import request from './request';

export async function flashRequest(path, method = 'get', data, params) {
  const result = await request({ url: `/api/internal/marketing/flash-sales/${path}`, method, data, params, timeout: 60000, noMockFallback: true });
  if (!result?.success) throw new Error(result?.message || '闪购请求未完成');
  return result.data;
}
