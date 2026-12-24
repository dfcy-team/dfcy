import {expect, it} from 'vitest';
import {failureReason} from '../src/views/marketing/discountFailure';

it('only labels a confirmed unlisted item and keeps the status code',()=>{
  const message='平台逐项拒绝。code=discount.item_status_invalid';
  const row={status:'failed',message};
  expect(failureReason('shopee',row).reason).toContain('商品状态无效');
  const result=failureReason('shopee',{...row,message:message+' 商品已下架'});
  expect(result.reason).toContain('商品已下架');
  expect(result.details).toContain('discount.item_status_invalid');
  expect(result.advice).toContain('上架');
});

it('distinguishes platform rejection from a readback discrepancy without guessing a lock',()=>{
  const result=failureReason('shopee',{status:'failed',message:'平台逐项拒绝',target:{after:{price:'239'},readback_price:'495'}});
  expect(result.reason).toContain('回读价 495 与目标价 239');
  expect(result.reason).not.toContain('锁价');
});
it('keeps unknown evidence, conflict rows and pre-submit rate limits separate',()=>{
  expect(failureReason('shopee',{status:'skipped',message:'所选活动中未匹配到商品'}).reason).toContain('未知');
  expect(failureReason('shopee',{status:'conflict',target:{rows:[2,4]}}).reason).toContain('2、4');
  const limit=failureReason('tiktok',{status:'failed',message:'写前核对失败，未提交。TikTok 读取触发接口限流（HTTP 429）'});
  expect(limit.stage).toContain('未提交');
  expect(limit.details).toContain('429');
});


it.each(['shopee','tiktok','lazada'])('%s distinguishes explicit causes and uncertain writes',platform=>{
  for(const cause of ['低于平台最低价','促销活动冲突','可用库存不足','商品已删除','活动已结束']){
    const message='写入被拒绝。code=123 '+cause;
    const result=failureReason(platform,{status:'failed',message});
    expect(result.reason).toBe(cause);
    expect(result.details).toContain('123');
    expect(result.retry).toContain('勿直接重试');
    expect(failureReason(platform,{status:'uncertain',message}).retry).toContain('先回查');
  }
});
