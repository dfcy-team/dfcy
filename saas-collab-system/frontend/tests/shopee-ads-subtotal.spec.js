import { describe, it, expect } from 'vitest';
import { subtotal, dateRange, fact } from '../src/utils/shopeeAdsAnalysis';
describe('partial advertising facts',()=>{
 it('sums available fields without turning absent fields into zero',()=>{expect(subtotal([fact({expense:10,clicks:2}),fact({clicks:3})])).toMatchObject({expense:10,clicks:5,broad_gmv:null,broad_roas:null});});
 it('does not compute ratios from different coverage',()=>{expect(subtotal([fact({expense:10,broad_gmv:20}),fact({broad_gmv:5})])).toMatchObject({expense:10,broad_gmv:25,broad_roas:null});});
 it('preserves real zero and recalculates compatible ratios',()=>{expect(subtotal([fact({expense:10,broad_gmv:20}),fact({expense:0,broad_gmv:0})])).toMatchObject({expense:10,broad_gmv:20,broad_roas:2});expect(subtotal([])).toEqual({});});
 it('keeps missing dates in the axis',()=>{expect(dateRange(['2026-11-02','2026-11-04'])).toEqual(['2026-11-02','2026-11-03','2026-11-04']);});
});
