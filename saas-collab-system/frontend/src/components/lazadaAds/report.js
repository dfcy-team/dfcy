export function dailyCosts(series, sums, today) {
  const spend = series.spend.slice();
  if (today?.fullTime) spend[spend.length - 1] = today.fullSpend;
  const total = spend.some(n => n == null) ? null : spend.reduce((sum, n) => sum + Math.round(n * 100), 0) / 100;
  const costs = {};
  for (const [key, field, scale] of [['cpm', 'impressions', 1000], ['cpo', 'storeOrders', 1], ['cpc', 'clicks', 1]]) {
    const cost = (n, count) => n == null || !count ? null : scale * n / count;
    series[key] = spend.map((n, i) => cost(n, series[field]?.[i]));
    costs[key] = cost(total, sums[field]);
  }
  return costs;
}

export function mountReport(document, ADS_DATA, selection = {}) {
  const $ = id => document.getElementById(id);
  const colors = ['#2875e7', '#30bfc0', '#6a639e', '#cf5b29'];
  const metrics = [
    ['spend','花费','money',1], ['revenue','Guided GMV','money',6], ['storeOrders','订单','number',9], ['roi','广告支出回报率','ratio',8],
    ['impressions','曝光','number',2], ['clicks','点击','number',3], ['unitsSold','店铺销售件数','number',5], ['ctr','点击率','percent',4],
    ['cpm','千次曝光成本','money'], ['cpc','平均点击费用','money',7], ['storeA2c','店铺加购','number',10], ['storeCvr','店铺转化率','percent'],
    ['cpo','每单成本','money']
  ].map(([key,label,type,metric]) => ({key,label,type,metric}));
  const byKey = Object.fromEntries(metrics.map(m => [m.key,m]));
  const sdKeys = ['impressions','clicks','ctr','unitsSold','revenue','spend','cpc','roi'];
  const state = {shop:ADS_DATA.stores[0].id, tab:'smax', first:ADS_DATA.days.length-7,last:ADS_DATA.days.length-1,dailyOnly:false,vs:false,view:'report', attr:'order', more:false, selected:['spend','revenue'], page:1, size:10, sort:'date', descending:false};
  let chartPoints=[], chartKeys=[], toastTimer;
  const store = () => ADS_DATA.stores.find(s => s.id===state.shop);
  const integers=new Intl.NumberFormat('en-US',{maximumFractionDigits:0});
  const decimals=new Intl.NumberFormat('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  const ratePrecision=new Intl.NumberFormat('en-US',{maximumFractionDigits:2,useGrouping:false});
  const format = (value,type='number') => {
    if(value===null || value===undefined || value==='') return '—';
    const n = typeof value==='number'?value:Number.parseFloat(String(value).replaceAll(',',''));
    if(!Number.isFinite(n)) return '—';
    return (type==='money'?'₱':'') + (type==='number'?integers:decimals).format(n) + (type==='percent'?'%':'');
  };
  const el = (tag,text,cls) => {const e=document.createElement(tag); if(text!==undefined)e.textContent=text; if(cls)e.className=cls; return e;};
  const notify = message => {clearTimeout(toastTimer); $('toast').textContent=message;$('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,3200);};
  const {days,today,stores}=ADS_DATA, last=days.length;
  const dates=[...days,today], keys=metrics.map(m=>m.key);
  const ratio=(a,b,m=1)=>b?m*a/b:null;
  const rangeText=(a,b)=>dates[a]===dates[b]?dates[a]:dates[a]+' → '+dates[b];
  const selectedRange=()=>rangeText(state.first,state.last);
  const attrLabel=()=>state.tab==='sd'?'平台默认':state.attr==='order'?'购买日期':'点击日期';
  const source=s=>state.tab==='sd'?s.sd:s[state.attr];
  const change=(a,b)=>a==null||b==null||Number(b)===0?null:(a/b-1)*100;
  const signed=n=>n==null?'—':(n>0?'+':'')+format(n,'percent');
  const calc=r=>r.storeOrders==null?{}:{cpm:ratio(r.spend,r.impressions,1000),storeCvr:ratio(r.storeOrders,r.clicks,100),cpo:ratio(r.spend,r.storeOrders)};
  function daily(s,first,end){
    const data=source(s),start=dates[first],finish=dates[end];
    const series=Object.fromEntries(Object.entries(data.series).map(([k,arr])=>[k,arr.slice(first,end+1)]));
    if(end===last)for(const k in series)series[k].push(Number(data.today.overview[k]));
    for(const key of (state.tab==='sd'?[]:['storeCvr'])) series[key]=series.spend.map((spend,i)=>calc({spend,impressions:series.impressions[i],storeOrders:series.storeOrders[i],clicks:series.clicks[i]})[key]);
    const native=state.tab==='sd'?data.summaries[start+'/'+finish]:undefined, sums={};
    for(const key of ['spend','revenue','clicks','impressions','storeOrders','unitsSold','storeA2c'])if(series[key])sums[key]=series[key].reduce((t,n)=>t+Math.round(n*100),0)/100;
    const costs=state.tab==='sd'?{}:dailyCosts(series,sums,end===last?data.today:null);
    // Preserve the reported ratios for a single date or a verified all-zero period.
    const zero=data.zeroRanges?.includes(start+'/'+finish);
    const reported=first===end||zero?Object.fromEntries(Object.entries(series).map(([k,v])=>[k,v[0]])):{};
    const overview={...sums,ctr:ratio(sums.clicks,sums.impressions,100),roi:ratio(sums.revenue,sums.spend),cpc:ratio(sums.spend,sums.clicks),...calc(sums),...costs,...reported,...native};
    // Match the platform's precision before comparing periods. CPM uses the raw totals.
    if(state.tab==='smax'&&end<last){
      for(const k of ['ctr','roi','cpc','storeCvr','cpo']){
        if(overview[k]!=null)overview[k]=Number(ratePrecision.format(overview[k]));
      }
    }
    return {overview,series,dates:dates.slice(first,end+1),mode:'daily',keys:state.tab==='sd'?sdKeys:keys,native:!!native,zero};
  }
  let lastView, lastViewKey;
  function view(){
    const key=[state.shop,state.tab,state.attr,state.first,state.last,state.dailyOnly,state.vs].join('/');
    if(lastViewKey!==key){lastView=computeView();lastViewKey=key;}
    return lastView;
  }
  const history=()=>state.attr==='order'&&state.first===state.last&&(store().history?.[dates[state.first]] || store().hourlyDifferences?.[dates[state.first]] || store().partialHours?.[dates[state.first]]);
  function computeView(){
    const s=store();

    if(state.first===last){
      const h=source(s).today;
      return {overview:{...(h.fullTime?{}:calc(h.overview)),...h.overview},series:h.series,dates:h.hours.map(n=>n.padStart(2,'0')+':00'),time:h.time,fullTime:h.fullTime,mode:'hourly',keys:state.tab==='sd'?sdKeys:keys};
    }
    const v=daily(s,state.first,state.last);
    const verified=history();
    if(state.first===state.last&&!state.dailyOnly){
      if(!verified||verified===s.partialHours?.[dates[state.first]]){
        const series=verified?.series||{spend:Array(24).fill(null),revenue:Array(24).fill(null)};
        return {...v,mode:'hourly',archived:true,partial:true,time:verified?.time,series,
          dates:series.spend.map((_,i)=>String(i).padStart(2,'0')+':00')};
      }
      return {...v,mode:'hourly',archived:true,verified:!verified.delta,delta:verified.delta,time:verified.time,series:verified.series,
        dates:verified.series.spend.map((_,i)=>String(i).padStart(2,'0')+':00')};
    }
    if(state.vs)v.prev=daily(s,state.first-(state.last-state.first+1),state.first-1);
    return v;
  }
  function selectMetric(key){
    if(!(key in view().series)){notify('这项指标只有期间汇总。');return;}
    const i=state.selected.indexOf(key);
    if(i>=0){
      if(state.selected.length===1){notify('请至少保留一项趋势指标。');return;}
      state.selected.splice(i,1);
    }else{
      if(state.selected.length===4){notify('一次最多选择 4 项指标。');return;}
      state.selected.push(key);
    }
    renderMetrics();drawChart();
  }
  function renderMetrics(){
    const v=view(),shown=v.keys.filter(k=>v.overview[k]!==undefined);
    $('metrics').replaceChildren();
    shown.filter((_,i)=>state.more||i<8).forEach(key=>{
      const m=byKey[key],active=state.selected.includes(key),selectable=key in v.series;
      const b=el('button',undefined,'metric'+(active?' selected':''));b.dataset.metric=key;
      b.setAttribute('aria-pressed',active);b.setAttribute('aria-disabled',!selectable);
      b.style.setProperty('--series',colors[state.selected.indexOf(key)]||colors[0]);
      b.append(el('span',m.label,'metric-label'),el('span',format(v.overview[key],m.type),'metric-value'));
      b.title=selectable?'点击切换曲线':'仅提供期间汇总';
      if(v.prev){
        const prev=v.prev.overview[key],delta=change(v.overview[key],prev);
        b.append(el('span','上期 '+format(prev,m.type),'metric-note'),el('span',signed(delta),'delta '+(delta>0?'up':delta<0?'down':'')));
      }
      b.onclick=()=>selectMetric(key);$('metrics').append(b);
    });
    $('more').hidden=shown.length<=8;
    $('more').textContent=state.more?'收起指标 ⌃':'更多指标 ⌄';$('more').setAttribute('aria-expanded',state.more);
    $('chart-guidance').textContent='点击指标卡切换曲线，最多选择 4 项'+(v.prev?'   ·   实线为本期，虚线为上期':'');
  }
  function render(){
    for(const b of $('shop').children)b.setAttribute('aria-pressed',Number(b.dataset.store)===state.shop);
    const sd=state.tab==='sd',v=view(),hour=v.mode==='hourly',span=state.last-state.first+1;

    $('dates').querySelector('summary').textContent=selectedRange();

    $('attribution').querySelector('[value=sd]').hidden=!sd;$('attribution').value=state.attr;$('attribution').disabled=sd;
    $('archive').hidden=state.first!==state.last||state.first===last;
    $('archive').textContent=v.archived?'查看全天日报':'查看小时趋势';
    $('vs').disabled=hour||state.first<span||state.last===last;
    $('vs').checked=state.vs;
    $('vs-range').textContent=v.prev?rangeText(state.first-span,state.first-1):$('vs').disabled?(v.archived?'切换至全天日报可比较':hour||state.last===last?'未完结快照不比较':'无完整上期'):'';

    document.querySelectorAll('[data-tab]').forEach(b=>{const on=b.dataset.tab===state.tab;b.classList.toggle('active',on);b.setAttribute('aria-pressed',on);});
    document.querySelectorAll('[data-days]').forEach(b=>b.setAttribute('aria-pressed',(+b.dataset.days<2?span===1&&b.title===dates[state.first]:state.last===last-1&&span===+b.dataset.days)));
    $('period-label').textContent=(v.partial?'全天日报 · '+(v.time?'部分小时快照 '+v.time:'暂无小时数据'):v.delta?'小时累计与日报有差异 · '+v.time:v.verified?'24 小时已核对 · '+v.time:hour?'累计快照 · '+v.time:state.last===last?'含未完结快照 · '+source(store()).today.time:v.zero?'按日报汇总（全零）':v.native?'平台期间汇总':span===1?'平台单日日报':'按所选日报汇总')+' · '+attrLabel()+'归因 · GMT+8';
    $('export').textContent=hour?'导出时点 ↓':'导出日报 ↓';
    $('overview').hidden=sd;
    $('overview').replaceChildren();
    if(!sd)for(const c of store().campaigns){
      const panel=el('div',undefined,'settings');
      for(const [title,val] of [['广告活动概览',c.campaignName],['投放状态',campaignStatus(c)],['目标 ROI',format(c.targetRoi,'ratio')],['每日预算',budget(c.dayBudget)],['竞价方式',bid(c)],['已排除商品',store().excluded.filter(x=>x.campaignId===c.campaignId).length+' 件 ›']]){
        const box=el(title==='已排除商品'?'button':'div');
        if(box.tagName==='BUTTON')box.onclick=()=>{setView('items');$('views').scrollIntoView({block:'start'});};
        box.append(el('span',title),el('strong',val));panel.append(box);
      }
      $('overview').append(panel);
    }
    if(!sd && store().advice){
      const a=store().advice,panel=el('div',undefined,'settings');
      panel.id='advice';
      for(const [title,val] of [['官方竞价建议',a.time+' 快照'],['建议竞价方式',bid({biddingType:a.sugBiddingType})],['建议最高 CPC',format(a.smaxSugMaxCpc,'money')],['预填最高 CPC',format(a.prefilledMaxCpc,'money')],['算法平均每单点击数',format(a.avgClicksPerOrder)]]){
        const cell=el('div');cell.append(el('span',title),el('strong',val));panel.append(cell);
      }
      $('overview').append(panel);
    }
    renderMetrics();focusedIndex=0;drawChart();renderReport();
  }
  const budget=n=>state.tab==='smax'&&Number(n)===-1?'无限制':n<0?'—':format(n,'money');
  const bid=c=>({troi:'目标 ROI',bcb:'预算出价',mcb:'最高 CPC'}[c.biddingType]||'—');
  const campaignStatus=c=>{
    const sd=state.tab==='sd',status=sd?c.status:c.onlineStatus,on=sd?c.campaignSwitchStatus:c.switchStatus;
    if(on===0&&status===0)return '已暂停';
    if(on===1&&status===1)return '进行中';
    return status===0?'未投放':'—';
  };
  // Shape-preserving cubic Hermite interpolation; passes through each native point without overshooting.
  function smoothPath(points) {
    if(points.length<2)return '';
    const d=points.slice(1).map((p,i)=>(p[1]-points[i][1])/(p[0]-points[i][0]));
    const t=points.map((_,i)=>i===0?d[0]:i===points.length-1?d.at(-1):(d[i-1]*d[i]<=0?0:2/(1/d[i-1]+1/d[i])));
    let out=`M${points[0][0]},${points[0][1]}`;
    for(let i=0;i<points.length-1;i++){const a=points[i],b=points[i+1],h=(b[0]-a[0])/3;out+=` C${a[0]+h},${a[1]+h*t[i]} ${b[0]-h},${b[1]-h*t[i+1]} ${b[0]},${b[1]}`;}
    return out;
  }
  function svgNode(tag,attrs,text){const n=document.createElementNS('http://www.w3.org/2000/svg',tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));if(text!==undefined)n.textContent=text;return n;}
  let focusedIndex=0;
  function drawChart(){
    const v=view(),svg=$('plot'),sets=v.prev?[v,v.prev]:[v];
    $('tooltip').hidden=true;$('legend').replaceChildren();svg.replaceChildren();
    chartKeys=state.selected.filter(k=>k in v.series);
    const moneyAxis=chartKeys.every(k=>byKey[k].type==='money'),shared=moneyAxis||chartKeys.length===1;
    const maxFor=k=>Math.max(0,...sets.flatMap(d=>d.series[k].filter(n=>n!=null)));
    const peakAll=Math.max(...chartKeys.map(maxFor),1);
    const countAxis=shared&&byKey[chartKeys[0]].type==='number';
    const raw=Math.max(peakAll/3,countAxis?1:0),pow=10**Math.floor(Math.log10(raw)),step=[1,2,5,10].find(n=>n*pow>=raw)*pow;
    const ceiling=shared?Math.ceil(peakAll/step)*step:100;
    $('chart-title').textContent=v.mode==='hourly'?'小时累计趋势':'每日趋势';
    const axis=moneyAxis?'金额（PHP）':shared?byKey[chartKeys[0]].label:'各指标按所选期间的峰值缩放，悬停查看原值';
    let note='';
    if(v.mode==='hourly'){
      const diffs=[];
      for(const k of chartKeys){
        const m=byKey[k],end=format(v.series[k].at(-1),m.type),total=format(v.overview[k],m.type);
        if(end!==total)diffs.push(m.label+' '+end+' / '+total);
      }
      if(v.partial){
        const coverage=['spend','revenue'].map(k=>{
          const count=v.series[k].filter(x=>x!=null).length;
          return byKey[k].label+' '+count+'/24 小时';
        });
        note=v.time?'指标卡保留全天日报。'+coverage.join('，')+'，缺失时段留空，累计值请勿相加。':'当前日期和归因方式暂无小时数据，指标卡显示全天日报。';
      }else note=v.delta?'指标卡保留日报。23 点累计减日报：'+['spend','revenue'].map(k=>byKey[k].label+' '+(v.delta[k]>0?'+':'')+format(v.delta[k],'money')).join('，')+'。小时累计值请勿相加。':v.verified?'花费和 Guided GMV 的 23 点累计值已与日报核对。小时累计值请勿相加。':'末小时未完结。'+(diffs.length?'曲线末值与稍后采样的汇总有差异（末值 / 汇总）：'+diffs.join('，'):'各时点为累计值，请勿相加。');
    }
    if(v.fullTime)note='花费、Guided GMV、ROAS 更新至 '+v.time+'，其他指标截至 '+v.fullTime+'。末小时未完结，缺失时段留空。';
    $('chart-note').textContent=[axis,note].filter(Boolean).join(' · ');
    const width=$('chart').clientWidth,height=$('chart').clientHeight,left=shared?53:38,right=12,top=13,bottom=31;
    const w=width-left-right,h=height-top-bottom;
    svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
    svg.dataset.axis=moneyAxis?'money':shared?'value':'normalized';
    const nticks=shared?Math.round(ceiling/step):4;
    for(let i=0;i<=nticks;i++){
      const y=top+h*(1-i/nticks),p=ceiling*i/nticks;
      svg.append(svgNode('line',{x1:left,x2:width-right,y1:y,y2:y,stroke:'#dfe6f3'}),svgNode('text',{x:left-7,y:y+4,'text-anchor':'end',fill:'#656d7f','font-size':11},p.toLocaleString('en-US')+(!shared||byKey[chartKeys[0]].type==='percent'?'%':'')));
    }
    const len=v.dates.length;
    chartPoints=v.dates.map((date,i)=>({x:left+(len===1?w/2:i*w/(len-1)),date}));
    const ticks=Math.min(len,width<500?3:len<=10?4:7);
    for(let i=0;i<ticks;i++){
      const p=chartPoints[Math.round(i*(len-1)/Math.max(ticks-1,1))];
      svg.append(svgNode('text',{x:p.x,y:height-8,'text-anchor':ticks===1?'middle':!i?'start':i===ticks-1?'end':'middle',fill:'#656d7f','font-size':11},v.mode==='daily'?p.date.slice(5).replace('-','/'):p.date));
    }
    chartKeys.forEach((key,j)=>{
      const peak=shared?ceiling:maxFor(key);
      [...sets].reverse().forEach(d=>{
        const prev=d!==v,seg=[];
        const line=()=>{
          if(seg.length>1)svg.append(svgNode('path',{d:smoothPath(seg),fill:'none',stroke:colors[j],'stroke-width':prev?1.6:2,'stroke-dasharray':prev?'5 5':'none',opacity:prev ? .65 : 1}));
          if(len<=31||seg.length===1)seg.forEach(([cx,cy])=>svg.append(svgNode('circle',{cx,cy,r:len===1?4:2.6,fill:prev?'white':colors[j],stroke:colors[j],opacity:prev ? .75 : 1})));
          seg.length=0;
        };
        d.series[key].forEach((val,i)=>{if(val==null){line();return;}seg.push([chartPoints[i].x,top+h*(1-(peak?val/peak:0))]);});line();
      });
      const b=el('button');b.setAttribute('aria-label','移除 '+byKey[key].label+' 曲线');
      const dot=el('span',undefined,'dot');dot.style.setProperty('--series',colors[j]);b.append(dot,document.createTextNode(byKey[key].label));b.onclick=()=>selectMetric(key);$('legend').append(b);
    });
    svg.append(svgNode('line',{id:'crosshair',x1:0,x2:0,y1:top,y2:top+h,stroke:'#a8acb8','stroke-dasharray':'3 3',visibility:'hidden'}));
  }
  function showTooltip(index){
    if(index===focusedIndex&&!$('tooltip').hidden)return;
    const v=view(),point=chartPoints[index];if(!point)return;focusedIndex=index;
    const tip=$('tooltip');tip.replaceChildren();
    for(const side of v.prev?[v,v.prev]:[v]){
      tip.append(el('strong',(v.prev?(side===v?'本期  ':'上期  '):'')+side.dates[index]));
      chartKeys.forEach((key,j)=>{
        const row=el('div',undefined,'tiprow'),dot=el('span',undefined,'dot');dot.style.setProperty('--series',colors[j]);
        row.append(dot,el('span',byKey[key].label),el('strong',format(side.series[key][index],byKey[key].type)));tip.append(row);
      });
    }
    tip.hidden=false;tip.style.top='0px';tip.style.left=Math.max(0,Math.min($('chart').clientWidth-tip.offsetWidth,point.x+14))+'px';
    const line=$('crosshair');line.setAttribute('x1',point.x);line.setAttribute('x2',point.x);line.setAttribute('visibility','visible');
  }
  $('chart').onpointermove=e=>{
    const x=e.clientX-$('chart').getBoundingClientRect().left;
    const lastPoint=chartPoints.length-1;
    const width=chartPoints[lastPoint].x-chartPoints[0].x;
    showTooltip(width?Math.max(0,Math.min(lastPoint,Math.round((x-chartPoints[0].x)*lastPoint/width))):0);
  };
  $('chart').onpointerleave=$('chart').onblur=()=>{$('tooltip').hidden=true;$('crosshair')?.setAttribute('visibility','hidden');};
  $('chart').onkeydown=e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();showTooltip(Math.max(0,Math.min(chartPoints.length-1,focusedIndex+(e.key==='ArrowRight'?1:-1))));}};
  const columnsByView={};
  let productRows=new Map(),productColumns='';
  const exposedReport=()=>store().exposed[dates[state.first]+'/'+dates[state.last]];
  const labels={date:'日期',itemName:'排除商品',itemId:'商品 ID',retailPrice:'价格',quantity:'库存',campaignName:'广告活动',campaignId:'活动 ID',status:'状态',budget:'每日预算',bid:'竞价方式',targetRoi:'目标 ROI',startDate:'开始日期',prior:'上期日期'};
  Object.assign(labels,{exposedName:'推广商品',storeRevenue:'店铺销售额',storeRoi:'店铺 ROI'});
  const itemMetrics={productUnitSold:'商品直接销售件数',productOrders:'商品直接订单',productCvr:'商品直接转化率',productRevenue:'商品直接销售额',storeOrders:'店铺订单'};
  const title=(k,exposed=false)=>k.startsWith('prev_')?'上期'+title(k.slice(5)):(exposed&&itemMetrics[k])||labels[k]||byKey[k].label;
  const columnTypes={retailPrice:'money',quantity:'number',targetRoi:'ratio',storeRevenue:'money',storeRoi:'ratio',productOrders:'number',productCvr:'percent',productRevenue:'money',productUnitSold:'number'};
  const type=k=>byKey[k.replace(/^prev_/,'')]?.type||columnTypes[k];
  const display=(k,x)=>type(k)?format(x,type(k)):x??'—';
  function tableData(kind){
    const s=store(),v=view(),sd=state.tab==='sd',hour=v.mode==='hourly',q=$('search').value.toLowerCase().trim();
    const matches=(...fields)=>fields.join(' ').toLowerCase().includes(q);
    let all,defaults,rows,note;
    if(kind==='exposed'){
      defaults=['exposedName','itemId','spend','storeRevenue','storeRoi','storeOrders','impressions','clicks','ctr','cpc'];
      all=[...defaults,'productRevenue','productOrders','productUnitSold','storeCvr','productCvr'];
      const report=exposedReport();
      rows=(report?.rows||[]).filter(x=>matches(x.exposedName,x.itemId));
      note='店铺广告活动 · '+selectedRange();
      if(report){
        note+=' · '+report.time+' 快照'+(state.first===last?'，今日数据未完结':'');
      }
    }else if(kind==='items'){
      all=['itemName','itemId','retailPrice','quantity','campaignName','campaignId'];
      rows=s.excluded.map(x=>({...x,campaignName:s.campaigns.find(c=>c.campaignId===x.campaignId)?.campaignName}))
        .filter(x=>matches(x.itemName,x.itemId,x.campaignName,x.campaignId)&&($('stock').value==='all'||$('stock').value===(x.quantity==null?'unknown':x.quantity>0?'yes':'no')));
      note='已排除商品 · '+s.settingsTime+' 采样，库存与价格以该时点为准';
    }else if(kind==='campaigns'){
      all=['campaignName','campaignId','status','budget',...(sd?[]:['bid','targetRoi']),'startDate'];
      rows=(sd?s.sdCampaigns:s.campaigns).map(c=>({...c,status:campaignStatus(c),bid:bid(c),budget:budget(sd?c.dailyBudget:c.dayBudget)}))
        .filter(c=>matches(c.campaignName,c.campaignId)&&($('status').value==='all'||c.status===($('status').value==='active'?'进行中':'已暂停')));
      note=(sd?s.sdTime||s.settingsTime:s.settingsTime)+' 活动设置快照 · 不随报表日期变化';
    }else{
      const fields=v.keys.filter(k=>k in v.series);
      all=['date',...fields];
      defaults=['date',...fields.slice(0,8),...fields.filter(k=>['cpc','storeA2c'].includes(k)&&!fields.slice(0,8).includes(k))];
      if(v.prev){all.push('prior',...fields.map(k=>'prev_'+k));defaults.push('prior','prev_spend','prev_revenue');}
      rows=v.dates.map((date,i)=>{
        const row={date};
        for(const k of fields)row[k]=v.series[k][i];
        if(v.prev){row.prior=v.prev.dates[i];for(const k of fields)row['prev_'+k]=v.prev.series[k][i];}
        return row;
      });
      if(v.partial)rows=rows.filter(r=>r.spend!=null||r.revenue!=null);
      note=hour?selectedRange()+' · 累计值，请勿相加':attrLabel()+'归因 · PHP'+(v.prev?' · 上期按日期顺序对齐':'');
    }
    const id=[kind,state.tab,all.join(',')].join('/'),saved=columnsByView[id];
    const columns=all.filter(k=>(saved||defaults||all).includes(k));
    if(state.sort&&columns.includes(state.sort)){
      const k=state.sort;
      rows.sort((a,b)=>{
        if(a[k]==null||b[k]==null)return Number(a[k]==null)-Number(b[k]==null);
        return (typeof a[k]==='number'?a[k]-b[k]:String(a[k]).localeCompare(String(b[k]),'zh',{numeric:true}))*(state.descending?-1:1);
      });
    }
    return {rows,columns,all,id,note};
  }
  function renderReport(){
    Object.assign(selection,{start:dates[state.first],end:dates[state.last],tab:state.tab,attr:state.attr,view:state.view});
    const kind=state.view,hour=view().mode==='hourly',items=kind==='items',campaigns=kind==='campaigns',exposed=kind==='exposed';
    const {rows,columns,all,id,note}=tableData(kind);
    labels.date=hour?'时点（累计）':'日期';
    document.querySelector('[data-view=report]').textContent=hour?'小时效果明细':'每日效果明细';
    document.querySelectorAll('[data-view]').forEach(b=>{b.setAttribute('aria-pressed',b.dataset.view===kind);b.hidden=state.tab==='sd'&&['items','exposed'].includes(b.dataset.view);});
    $('saved').hidden=!exposed;
    if(exposed)$('saved-range').value=exposedReport()?dates[state.first]+'/'+dates[state.last]:'';
    const missing=exposed&&!exposedReport();
    $('report-body').closest('table').classList.toggle('products',exposed);
    $('search-bar').hidden=kind==='report'||missing;$('stock').hidden=!items;$('status').hidden=!campaigns;
    $('search').placeholder=exposed?'搜索商品名称或 ID':items?'搜索商品、活动名称或 ID':'搜索活动名称或编号';
    $('records-note').textContent=note;
    if(exposed)$('records-note').prepend(el('span','平台默认归因','attr-tag'),'  ');
    if(exposed&&exposedReport()?.partial)$('records-note').append(el('span','部分商品明细缺失','partial-note'));
    $('row-count').textContent=missing?'未采集':rows.length+' 条记录';
    $('download').disabled=!rows.length;
    if($('choices').dataset.id!==id){
     $('choices').dataset.id=id;
     $('choices').replaceChildren();
     all.forEach((k,i)=>{
      const label=el('label'),box=el('input');box.type='checkbox';box.value=k;box.checked=columns.includes(k);box.disabled=i===0;
      box.onchange=()=>{columnsByView[id]=[...$('choices').querySelectorAll(':checked')].map(n=>n.value);if(!columnsByView[id].includes(state.sort))state.sort=null;renderReport();$('choices').querySelector('[value="'+k+'"]').focus();};
      label.append(box,document.createTextNode(title(k,exposed)));$('choices').append(label);
     });
    }
    for(const box of $('choices').querySelectorAll('input'))box.checked=columns.includes(box.value);
    $('default-cols').onclick=()=>{delete columnsByView[id];state.sort=null;renderReport();};
    const header=$('report-head'),signature=[kind,hour,columns.join(','),state.sort,state.descending].join('/');
    if(header.dataset.signature!==signature){
      const head=el('tr');
      columns.forEach(k=>{
        const th=el('th'),b=el('button',title(k,exposed)+(state.sort===k?(state.descending?' ↓':' ↑'):' ↕'),'sort');
        b.onclick=()=>{state.descending=state.sort===k?!state.descending:false;state.sort=k;state.page=1;renderReport();};th.append(b);head.append(th);
      });
      header.replaceChildren(head);
      header.dataset.signature=signature;
    }
    const pages=Math.max(1,Math.ceil(rows.length/state.size));
    state.page=Math.min(state.page,pages);
    const layout=exposed?[state.shop,selectedRange(),columns.join(',')].join('/'):'';
    if(layout!==productColumns){productRows.clear();productColumns=layout;}
    const body=rows.slice((state.page-1)*state.size,state.page*state.size).map(r=>{
      if(exposed&&productRows.has(r))return productRows.get(r);
      const tr=el('tr');
      for(const k of columns){
        const cell=el('td'),val=display(k,r[k]);
        if(k==='itemName'||k==='exposedName'){
          const box=el('div',undefined,'item'),src=ADS_DATA.images[r.itemId];
          if(src){const img=el('img');img.decoding='async';img.loading='lazy';img.referrerPolicy='no-referrer';img.src=src;img.alt='';box.append(img);}
          const name=el('span',val);
          if(k==='exposedName'&&!columns.includes('itemId')){name.className='exposed-title';name.append(el('small','ID '+r.itemId));}
          box.append(name);cell.append(box);
        }else if(k==='status')cell.append(el('span',val,'status'+(val==='进行中'?'':' paused')));
        else cell.textContent=val;
        tr.append(cell);
      }
      if(exposed)productRows.set(r,tr);
      return tr;
    });
    const tbody=$('report-body');
    if(tbody.children.length!==body.length||body.some((tr,i)=>tr!==tbody.children[i]))tbody.replaceChildren(...body);
    if(!rows.length){const tr=el('tr'),td=el('td',missing?'该区间未采集商品明细。请从上方“商品明细可查区间”选择已保存的日期。':'没有符合筛选条件的记录。','no-result');td.colSpan=columns.length;tr.append(td);$('report-body').append(tr);}
    $('page-label').textContent=state.page+' / '+pages;$('prev').disabled=state.page===1;$('next').disabled=state.page===pages;
  }
  function exportCsv(kind){
    const {rows,columns}=tableData(kind),settings=['items','campaigns'].includes(kind),v=view();
    const meta=settings?['采样时间']:['归因方式','开始日期','结束日期','数据口径',...(state.vs?['对比期间']:[])];
    const desc=settings?[state.tab==='sd'?store().sdTime||store().settingsTime:store().settingsTime]:[attrLabel(),dates[state.first],dates[state.last],v.partial?'小时累计（部分时段）':v.delta?'历史小时累计（与日报有差异）':v.verified?'历史小时累计（已核对）':v.mode==='hourly'?'平台累计时点':'日报',...(state.vs?[$('vs-range').textContent]:[])];
    const q=x=>{let val=String(x??'');if(typeof x==='string'&&/^[=+@-]/.test(val))val="'"+val;return '"'+val.replaceAll('"','""')+'"';};
    if(kind==='exposed'){
      meta.splice(0,meta.length,'归因方式','开始日期','结束日期','活动 ID','采样时间（GMT+8）','日期状态','明细覆盖');
      desc.splice(0,desc.length,'平台默认归因',dates[state.first],dates[state.last],exposedReport().campaignId,exposedReport().time,state.last===last?'未完结':'已完结',exposedReport().partial?'部分商品明细缺失':'已存快照');
    }
    const partialPeriod=!settings&&kind!=='exposed'&&state.last===last;
    if(partialPeriod){
      meta.push('汇总采样时间（GMT+8）','完成状态');
      desc.push((v.time||source(store()).today.time));
    }
    const header=['店铺','币种',...meta,...columns.map(k=>title(k,kind==='exposed')+(type(k)==='percent'?' (%)':''))];
    const csv=[header,...rows.map(r=>{
      const info=[...desc];
      if(partialPeriod){
        const partial=v.mode==='hourly'?r.date===v.dates.at(-1):r.date===today;
        if(v.mode!=='hourly'&&!partial)info[info.length-1]='';
        info.push(partial?'未完结':'已完结');
      }
      return [store().name,'PHP',...info,...columns.map(k=>typeof r[k]==='number'?Number(r[k].toFixed(6)):r[k])];
    })].map(row=>row.map(q).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8'})),a=el('a');
    a.href=url;a.download=['Lazada',state.shop,state.tab,kind,settings?today:dates[state.first]+'_'+dates[state.last]+'_'+(kind==='exposed'?'platform':state.attr)].join('-')+'.csv';
    a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);notify('已导出 '+rows.length+' 条记录。');
  }
  function resetTable(){
    state.page=1;state.sort=null;state.descending=false;
    $('search').value='';$('status').value='all';$('stock').value='all';$('columns').open=false;
  }
  function setView(k){state.view=k;resetTable();renderReport();document.querySelector('.table-wrap').scrollLeft=0;}
  function setRange(a,b){
    state.first=a;state.last=b;
    state.dailyOnly=false;
    if(a===b)state.vs=false;
    if(b===last||a<b-a+1)state.vs=false;
    $('dates').open=false;
    state.selected=state.selected.filter(k=>k in view().series);
    if(!state.selected.length)state.selected=['spend','revenue'];
    resetTable();render();
  }
  for(const s of stores){
    const b=el('button',s.name);b.type='button';b.dataset.store=s.id;
    b.onclick=()=>{
      if(state.shop===s.id)return;
      state.shop=s.id;resetTable();render();
    };
    $('shop').append(b);
  }
  for(const b of document.querySelectorAll('[data-tab]'))b.onclick=()=>{
    if(state.tab===b.dataset.tab)return;
    const sd=b.dataset.tab==='sd';
    Object.assign(state,{tab:b.dataset.tab,attr:sd?'sd':'order',vs:false,dailyOnly:false,more:false,view:'report',selected:['spend','revenue']});
    setRange(last-7,last-1);
  };
  for(const b of document.querySelectorAll('[data-view]'))b.onclick=()=>setView(b.dataset.view);
  for(const b of document.querySelectorAll('[data-days]'))b.onclick=()=>{const n=Number(b.dataset.days);setRange(last-n,n?last-1:last);};
  const hasToday=!!store().order.today;
  const maxDay=hasToday?last:last-1;
  const slot=t=>Math.floor((t+8*3600000-25*60000)/3600000);
  const calendar=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Manila'});
  const now=Date.now();
  for(const n of [0,1]){
    const b=document.querySelector('[data-days="'+n+'"]');
    const index=dates.indexOf(calendar.format(now-n*86400000));
    b.disabled=(index<0||index>maxDay)&&!(n===0&&selection.reload);
    b.title=b.disabled?'该日尚未同步':dates[index];
    b.onclick=()=>{
      if(n===0&&selection.reload&&(index<0||index>maxDay||today!==calendar.format(Date.now())||Number(store().order.today.time.slice(11,13))<(slot(Date.now())%24)&&[10,14,18,22].includes((slot(Date.now())%24)))){
        selection.start=selection.end=calendar.format(Date.now());
        selection.reload();return;
      }
      setRange(index,index);
    };
  }
  document.querySelector('[data-days="0"]').textContent='今天';
  document.querySelector('[data-days="1"]').textContent='昨天';
  const saved=$('saved-range');
  const spans=Object.keys(store().exposed).sort((a,b)=>b.slice(11).localeCompare(a.slice(11))||b.localeCompare(a));
  saved.add(new document.defaultView.Option(spans.length?'请选择已存区间':'暂无已存区间',''));
  saved.options[0].disabled=true;
  saved.disabled=!spans.length;
  for(const key of spans){
    const [start,end]=key.split('/');
    const label=start===end?start:start+' → '+end;
    saved.add(new document.defaultView.Option(label+(store().exposed[key].partial?' · 部分缺失':''),key));
  }
  saved.onchange=()=>{
    const [a,b]=saved.value.split('/').map(day=>dates.indexOf(day));
    if(a>=0&&b>=a&&b<=maxDay)setRange(a,b);
  };
  $('coverage').textContent=rangeText(0,maxDay)+' · GMT+8';
  for(const input of [$('start'),$('end')]){input.min=dates[0];input.max=dates[maxDay];}
  $('range').onclick=()=>{
    if($('dates').open)return;
    $('start').value=dates[state.first];$('end').value=dates[state.last];$('date-error').textContent='';
  };
  $('range-form').onsubmit=e=>{
    e.preventDefault();
    const a=dates.indexOf($('start').value),b=dates.indexOf($('end').value);
    if(a<0||b<a||b>maxDay){$('date-error').textContent='结束日期不能早于开始日期。';return;}
    setRange(a,b);
  };
  $('restore').onclick=()=>setRange(last-7,last-1);
  for(const type of ['pointerdown','keydown'])document.addEventListener(type,e=>{
    for(const d of document.querySelectorAll('details.picker[open]'))if(type==='pointerdown'?!d.contains(e.target):e.key==='Escape')d.open=false;
  });
  $('vs').onchange=e=>{state.vs=e.target.checked;state.page=1;state.sort=null;render();};
  $('archive').onclick=()=>{
    state.dailyOnly=!state.dailyOnly;
    state.vs=false;
    state.selected=['spend','revenue'];
    resetTable();render();
  };
  $('attribution').onchange=e=>{state.attr=e.target.value;setRange(state.first,state.last);};
  $('more').onclick=()=>{state.more=!state.more;renderMetrics();};
  $('search').oninput=$('stock').onchange=$('status').onchange=()=>{state.page=1;renderReport();};
  $('clear').onclick=()=>{resetTable();renderReport();};
  $('export').onclick=()=>exportCsv('report');$('download').onclick=()=>exportCsv(state.view);
  $('page-size').onchange=e=>{state.size=Number(e.target.value);state.page=1;renderReport();};
  $('prev').onclick=()=>{state.page--;renderReport();};$('next').onclick=()=>{state.page++;renderReport();};
  let checked=Date.now();
  const timer=selection.reload&&setInterval(()=>{
    if(document.hidden || state.view!=='report')return;
    const current=Date.now();
    if(slot(current)!==slot(checked)&&[10,14,18,22].includes(slot(current)%24)){
      if(state.first===last||!hasToday){selection.start=selection.end=calendar.format(current);selection.reload();}
    }
    checked=current;
  },60000);
  const resize=new ResizeObserver(()=>drawChart());
  resize.observe($('chart'));
  if(!selection.start&&hasToday&&today===calendar.format(now))state.first=state.last=last;
  if(selection.start){
    const a=dates.indexOf(selection.start),b=dates.indexOf(selection.end);
    if(selection.tab)Object.assign(state,{tab:selection.tab,attr:selection.attr,view:selection.view});
    if(a>=0&&b>=a&&b<=maxDay){state.first=a;state.last=b;}
    else notify('该日暂未同步，当前显示最近 7 个完整报表日');
  }
  render();
  return () => { clearInterval(timer); resize.disconnect(); clearTimeout(toastTimer); };
}
