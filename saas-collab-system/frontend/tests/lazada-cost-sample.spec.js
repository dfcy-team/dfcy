import { expect, it } from 'vitest';
import { dailyCosts } from '../src/components/lazadaAds/report';

it('uses the full sample for daily and range costs without changing live spend', () => {
  const spend = [10, 60];
  const series = { spend, impressions: [1000, 2000], clicks: [20, 80], storeOrders: [2, 4] };
  const sums = { spend: 70, impressions: 3000, clicks: 100, storeOrders: 6 };
  expect(dailyCosts(series, sums, { fullTime: '00:05', fullSpend: 20 })).toEqual({ cpm: 10, cpc: 0.3, cpo: 5 });
  expect(series.cpm).toEqual([10, 10]);
  expect(series.cpc.at(-1)).toBe(0.25);
  expect(series.cpo.at(-1)).toBe(5);
  expect(spend).toEqual([10, 60]);
  expect(dailyCosts(series, sums, { fullTime: '00:05' })).toEqual({ cpm: null, cpc: null, cpo: null });
  expect(dailyCosts(series, sums, { fullTime: '00:05', fullSpend: 0 }).cpc).toBe(0.1);
});
