import {expect, it} from 'vitest';
import {failureReason} from '../src/views/marketing/discountFailure';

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
