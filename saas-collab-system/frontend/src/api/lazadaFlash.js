import request from './request';

export async function flashRequest(path, method = 'get', data, params) {
  const readSku = method === 'get' && /^lazada\/\d+\/sku-preview\/$/.test(path);
  const send = () => request({
    url: `/api/internal/marketing/flash-sales/${path}`, method, data, params, timeout: 60000, noMockFallback: true,
  });
  let result;
  try {
    result = await send();
  } catch (error) {
    const response = error.response;
    const draft = method === 'post' && data?.op === 'draft' && /^lazada\/\d+\/execution\/$/.test(path);
    if ((draft || response?.data?.code === 'LAZADA_FLASH_READ_REJECTED')
        && [400, 502].includes(response?.status) && response.data?.success === false
        && typeof response.data.message === 'string' && response.data.message.trim()) {
      throw Object.assign(new Error(response.data.message), {response});
    }
    if (!readSku || ![502, 503, 504].includes(error.response?.status)) throw error;
    await new Promise(resolve => setTimeout(resolve, 1000));
    try {
      result = await send();
    } catch (retryError) {
      const response = retryError.response;
      if (response?.data?.code === 'LAZADA_FLASH_READ_REJECTED') throw Object.assign(new Error(response.data.message), {response});
      if (response?.data?.code === 'LAZADA_SKU_FAILED') {
        throw new Error('活动或商品数据不完整，已重试一次，未下发任务。请核对来源活动和商品库存。');
      }
      if (![502, 503, 504].includes(response?.status)) throw retryError;
      throw new Error('读取商品暂时失败，已重试一次，未下发任务。请稍后重新预览。');
    }
  }
  if (!result?.success) throw new Error(result?.message || '闪购请求未完成');
  return result.data;
}
