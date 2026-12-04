export const metrics = [
  ['impression','展示次数','count'],['clicks','点击数','count'],['ctr','点击率','percent'],['broad_order','订单量','count'],
  ['broad_item_sold','商品已出售','count'],['broad_gmv','销售额','money'],['expense','花费','money'],['broad_roas','广告支出回报率','ratio'],
  ['voucher','优惠券金额','money'],['voucher_sales','优惠券带来的销售额','money'],['cart','加入购物车','count'],['cart_rate','加入购物车频率','percent']
];
export const additive = ['impression','clicks','broad_order','broad_item_sold','broad_gmv','expense'];
export function fact(row) {
  const d = row.data || row;
  const n = key => d[key] == null || d[key] === '' || !Number.isFinite(Number(d[key])) ? null : Number(d[key]);
  return { ...d, ...Object.fromEntries(additive.map(k => [k,n(k === 'broad_item_sold' && d[k] == null ? 'broad_order_amount' : k)])) };
}
export function ratios(r) { return { ...r, ctr:r.impression>0 && r.clicks!=null?r.clicks/r.impression:null, broad_roas:r.expense>0 && r.broad_gmv!=null?r.broad_gmv/r.expense:null }; }
export function sum(rows) {
  if (!rows.length) return {};
  return ratios(Object.fromEntries(additive.map(k => [k,rows.every(r=>r[k]!=null)?Math.round(rows.reduce((v,r)=>v+r[k],0)*100)/100:null])));
}
export function difference(a,b) {
  const values=Object.fromEntries(additive.map(k=>{
    const value=a[k]!=null&&b[k]!=null?Math.round((a[k]-b[k])*100)/100:null;
    return [k,value!=null&&value>=0?value===0?0:value:null];
  }));
  return additive.some(k=>values[k]!=null)?ratios(values):{};
}
export function smoothPath(values, width=1000, height=195) {
  let path='',segment=[];
  function flush(){
    if(!segment.length)return;
    const slopes=segment.slice(1).map((p,i)=>(p.y-segment[i].y)/(p.x-segment[i].x));
    const tangent=segment.map((p,i)=>i===0?slopes[0]||0:i===segment.length-1?slopes[i-1]:slopes[i-1]*slopes[i]<=0?0:2*slopes[i-1]*slopes[i]/(slopes[i-1]+slopes[i]));
    path+=`M ${segment[0].x} ${segment[0].y} `;
    segment.slice(1).forEach((p,i)=>{const a=segment[i],dx=(p.x-a.x)/3;path+=`C ${a.x+dx} ${a.y+dx*tangent[i]} ${p.x-dx} ${p.y-dx*tangent[i+1]} ${p.x} ${p.y} `;});segment=[];
  }
  const max=Math.max(0,...values.filter(v=>v!=null));
  values.forEach((v,i)=>{if(v==null){flush();return;}segment.push({x:values.length===1?width/2:width*i/(values.length-1),y:height*(1-(max?v/max:0))});});flush();return path;
}

// Missing facts are excluded from subtotals, never assumed to be zero.
export function subtotal(rows) {
  if (!rows.length) return {};
  const value=Object.fromEntries(additive.map(k=>{const known=rows.filter(r=>r[k]!=null);return [k,known.length?Math.round(known.reduce((n,r)=>n+r[k],0)*100)/100:null];}));
  const result=ratios(value);
  if(rows.some(r=>(r.impression==null)!==(r.clicks==null)))result.ctr=null;
  if(rows.some(r=>(r.expense==null)!==(r.broad_gmv==null)))result.broad_roas=null;
  return result;
}
export function dateRange(period) {
  if(!period?.length)return [];
  const days=[];
  for(let day=Date.parse(period[0]);day<=Date.parse(period[1]);day+=86400000)days.push(new Date(day).toISOString().slice(0,10));
  return days;
}

// Prefer complete daily coverage; never add a legacy aggregate to its daily facts.
export function selectGms(rows, period) {
  const days=dateRange(period),groups=new Map();
  for(const row of rows){const key=String(row.store_id)+':'+row.campaign_id;if(!groups.has(key))groups.set(key,[]);groups.get(key).push(row);}
  return [...groups.values()].flatMap(group=>{
    const daily=group.filter(r=>r.data.period_start===r.data.period_end&&days.includes(r.data.period_start));
    const unique=[...new Map(daily.map(r=>[r.data.period_start,r])).values()];
    if(unique.length===days.length)return unique;
    const exact=group.find(r=>r.data.period_start===period?.[0]&&r.data.period_end===period?.[1]);
    return exact?[exact]:unique;
  });
}

export function productCoverage(data, period) {
  const days=dateRange(period),gms=selectGms(data.gms_campaign||[],period),ids=new Set(gms.map(r=>r.campaign_id));
  const facts=(data.campaign_daily||[]).filter(r=>days.includes(r.report_date)&&!ids.has(r.campaign_id));
  const campaigns=(data.campaign||[]).filter(r=>!ids.has(r.campaign_id));
  let excluded=0,missing=0;
  for(const day of days)for(const r of campaigns){
    if(facts.some(f=>f.report_date===day&&f.campaign_id===r.campaign_id))continue;
    const proof=r.data.report_unavailable;
    if(r.data.campaign_status==='deleted'&&proof?.reason==='invalid_deleted_campaign'&&proof.daily===true)excluded++;
    else missing++;
  }
  const gmsComplete=gms.length>0&&[...ids].every(id=>{
    const rows=gms.filter(r=>r.campaign_id===id);
    return rows.some(r=>r.data.period_start===period[0]&&r.data.period_end===period[1])||days.every(day=>rows.some(r=>r.data.period_start===day&&r.data.period_end===day));
  });
  const shop=data.shop_daily||[];
  const complete=days.length>0&&campaigns.length+ids.size>0&&gmsComplete&&!missing&&shop.length===days.length&&days.every(day=>shop.some(r=>r.report_date===day));
  return {gms,excluded,missing,gmsComplete,product:complete?sum([...facts,...gms].map(fact)):{}};
}
