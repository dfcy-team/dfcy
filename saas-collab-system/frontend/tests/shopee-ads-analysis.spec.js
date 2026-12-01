import { describe,it,expect } from 'vitest';
import { sum,difference,fact,smoothPath } from '../src/utils/shopeeAdsAnalysis';
describe('Shopee persisted report calculations',()=>{
 it('retains missing facts and recalculates ratios after summing',()=>{const r=sum([fact({impression:100,clicks:2,expense:10,broad_gmv:50,broad_order:1,broad_order_amount:2}),fact({impression:50,clicks:1,expense:5,broad_gmv:10})]);expect(r.ctr).toBe(.02);expect(r.broad_roas).toBe(4);expect(r.broad_order).toBe(null);});
 it('calculates Shop+ differences and rejects incompatible totals',()=>{const a={impression:86511,clicks:2148,expense:7080.5,broad_gmv:49482,broad_order:84,broad_item_sold:115},b={...a,impression:86356,clicks:2144,expense:7066.1};expect(difference(a,b)).toMatchObject({impression:155,clicks:4,expense:14.4,ctr:4/155,broad_roas:0});expect(difference(b,a)).toMatchObject({impression:null,clicks:null,expense:null,broad_gmv:0,broad_order:0,broad_item_sold:0,broad_roas:null,ctr:null});expect(difference(a,{})).toEqual({});});
 it('keeps gaps and zero denominators without fabricating a curve',()=>{expect(sum([fact({expense:0,broad_gmv:0})]).broad_roas).toBe(null);const d=smoothPath([1,null,2,3]);expect((d.match(/M /g)||[]).length).toBe(2);expect((d.match(/C /g)||[]).length).toBe(1);});
 it('isolates a negative expense difference while retaining valid metrics',()=>{const a={impression:100,clicks:10,expense:10,broad_gmv:20,broad_order:2,broad_item_sold:3},b={impression:80,clicks:8,expense:10.02,broad_gmv:10,broad_order:1,broad_item_sold:1};expect(difference(a,b)).toEqual({impression:20,clicks:2,expense:null,broad_gmv:10,broad_order:1,broad_item_sold:2,ctr:.1,broad_roas:null});});
 it('does not let a missing sales field suppress a known expense',()=>{expect(difference({expense:10,clicks:3,impression:30},{expense:8,clicks:2,impression:20})).toMatchObject({expense:2,clicks:1,impression:10,ctr:.1,broad_roas:null});});

});
