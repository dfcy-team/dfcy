import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import request from './request';
import {flashRequest} from './lazadaFlash';

vi.mock('./request', () => ({default:vi.fn()}));
const path='lazada/50/sku-preview/';
const params={activity_id:'123'};

beforeEach(()=>{ vi.useFakeTimers(); request.mockReset(); });
afterEach(()=>vi.useRealTimers());

it.each([502,503,504])('recovers a transient %i SKU read failure with the same store and source', async(status)=>{
  request.mockRejectedValueOnce({response:{status}}).mockResolvedValueOnce({success:true,data:{snapshot:'fresh'}});
  const read=flashRequest(path,'get',undefined,params);
  await vi.advanceTimersByTimeAsync(1000);
  await expect(read).resolves.toEqual({snapshot:'fresh'});
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.calls[1][0]).toEqual(request.mock.calls[0][0]);
  expect(request.mock.calls[1][0]).toMatchObject({method:'get',params,noMockFallback:true});
});

it('stops on persistent failure and explains that no task was sent',async()=>{
  request.mockRejectedValue({response:{status:502,data:{code:'LAZADA_SKU_FAILED'}}});
  const failure=expect(flashRequest(path)).rejects.toThrow(/数据不完整.*未下发/);
  await vi.advanceTimersByTimeAsync(5000);
  await failure;
  expect(request).toHaveBeenCalledTimes(2);
});

it.each([['lazada/50/execution/','post',502],['lazada/50/rules/','put',502],
  ['lazada/50/slots/','get',502],[path,'get',403],[path,'get',400],[path,'post',502]])(
  'never replays %s %s on %i',async(url,method,status)=>{
    const error={response:{status}};
    request.mockRejectedValueOnce(error);
    await expect(flashRequest(url,method)).rejects.toBe(error);
    expect(request).toHaveBeenCalledTimes(1);
  });

it.each([[400,'库存、商品或规则已变化，请重新预览。'],[502,'Lazada 读取商品库存失败，平台拒绝了只读请求。']])(
  'shows the server draft rejection %i without retrying the POST',async(status,message)=>{
  request.mockRejectedValueOnce({response:{status,data:{success:false,message}}});
  await expect(flashRequest('lazada/50/execution/','post',{op:'draft'})).rejects.toThrow(message);
  expect(request).toHaveBeenCalledTimes(1);
});

it('does not restart the catalog after a classified platform rejection',async()=>{
  const message='Lazada 读取商品库存失败，请检查店铺授权。';
  request.mockRejectedValueOnce({response:{status:502,data:{success:false,code:'LAZADA_FLASH_READ_REJECTED',message}}});
  const failed=expect(flashRequest(path)).rejects.toThrow(message);
  await vi.advanceTimersByTimeAsync(2000);
  await failed;
  expect(request).toHaveBeenCalledTimes(1);
});
