import { expect, it } from 'vitest';
import { resources, syncPlanSummary } from '../src/utils/syncPresentation';

it('GMV Max 显示独立完整日规则，不误报为普通广告七天回看', () => {
  expect(resources.gmv_max_report).toBe('GMV Max 报表');
  const text = syncPlanSummary({ resource_type: 'gmv_max_report', schedule_type: 'interval',
    interval_minutes: 60, query_mode: 'incremental', lookback_days: 7,
    advertiser_timezone: 'Asia/Manila', timezone: 'Asia/Shanghai', catch_up: 'skip' });
  expect(text).toContain('03时复查前两天');
  expect(text).toContain('其余时段采集昨天');
  expect(text).toContain('Asia/Manila');
  expect(text).not.toContain('最近 7');
  expect(text).not.toContain('未记录采集规则');
});
