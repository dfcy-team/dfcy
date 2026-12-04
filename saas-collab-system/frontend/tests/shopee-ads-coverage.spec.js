import { describe,it,expect } from 'vitest';
import { selectGms,productCoverage,difference,additive } from '../src/utils/shopeeAdsAnalysis';
const day='2026-11-30',period=[day,day];
const metrics=n=>Object.fromEntries(additive.map(k=>[k,n]));
const gms=(start=day,end=day,n=10)=>({store_id:32,campaign_id:'g',data:{...metrics(n),period_start:start,period_end:end}});
const data=()=>({campaign:[{campaign_id:'a',data:{campaign_status:'deleted',report_unavailable:{reason:'invalid_deleted_campaign',daily:true}}}],campaign_daily:[],shop_daily:[{report_date:day,data:metrics(100)}],gms_campaign:[gms()]});
describe('Shop+ coverage',()=>{
 it('estimates only confirmed deleted gaps and subtracts GMS',()=>{const c=productCoverage(data(),period);expect(c.excluded).toBe(1);expect(difference(metrics(100),c.product).expense).toBe(90);});
 it('keeps unconfirmed deleted gaps empty',()=>{const d=data();delete d.campaign[0].data.report_unavailable;expect(productCoverage(d,period).product).toEqual({});});
 it('does not skip active campaigns even with old evidence',()=>{const d=data();d.campaign[0].data.campaign_status='ongoing';expect(productCoverage(d,period).product).toEqual({});});
 it('retains existing deleted-ad daily facts',()=>{const d=data();d.campaign_daily=[{campaign_id:'a',report_date:day,data:metrics(20)}];const c=productCoverage(d,period);expect(c.excluded).toBe(0);expect(c.product.expense).toBe(30);});
 it('does not infer missing GMS or missing metrics as zero',()=>{const d=data();d.gms_campaign=[];expect(productCoverage(d,period).product).toEqual({});d.gms_campaign=[gms()];delete d.gms_campaign[0].data.expense;expect(productCoverage(d,period).product.expense).toBeNull();});
 it('does not double count daily and legacy ranges',()=>{const a=gms('2026-11-29','2026-11-29'),b=gms(),legacy=gms('2026-11-29',day,999);expect(selectGms([legacy,a,b],['2026-11-29',day])).toEqual([a,b]);expect(selectGms([legacy,a],['2026-11-29',day])).toEqual([legacy]);});
 it('requires GMS daily coverage across the whole selection',()=>{const d=data();d.shop_daily.push({report_date:'2026-11-29',data:metrics(100)});expect(productCoverage(d,['2026-11-29',day]).product).toEqual({});});
 it('retains negative differences as unknown',()=>{expect(difference(metrics(1),metrics(2)).expense).toBeUndefined();});
});
