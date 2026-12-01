<template>
  <section class="ads-analysis">
    <h1>Shopee 广告投放分析</h1>
    <div class="toolbar">
      <el-select v-model="storeId" aria-label="店铺" placeholder="选择店铺" @change="load"><el-option v-for="s in stores" :key="s.store_id" :value="s.store_id" :label="s.store__name" /></el-select>
      <el-date-picker v-model="period" class="ads-period" popper-class="shopee-ads-calendar" :shortcuts="dateShortcuts" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始日期" end-placeholder="结束日期" aria-label="报表日期范围" />
      <el-button :loading="loading" @click="load">查询</el-button>
      <span class="muted">本地已同步真实报表 · {{ currency || '币种未知' }} · {{ timezone || '时区未知' }}</span>
    </div>
    <el-tabs v-model="tab"><el-tab-pane v-for="t in tabs" :key="t[0]" :label="t[1]" :name="t[0]" /></el-tabs>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-skeleton v-if="loading" :rows="6" animated />
    <template v-else-if="!error">
      <div class="section-title"><h2>效果</h2><div><el-button :disabled="!exportRows.length" @click="exportCsv">导出数据</el-button><el-button v-if="['product','shop'].includes(tab)" @click="more=!more">{{ more?'收起指标':'更多指标' }}</el-button></div></div>
      <div class="metric-grid" :class="{live:tab==='live',affiliate:tab==='affiliate',meta:tab==='meta'}">
        <button v-for="m in visibleMetrics" :key="m[0]" class="metric" :disabled="effect[m[0]]==null" :aria-pressed="selected.includes(m[0])" :style="{borderTopColor:selected.includes(m[0])?colors[selected.indexOf(m[0])]:'transparent'}" @click="toggle(m[0])">
          <span>{{ m[1] }}</span><strong>{{ format(m[0],effect[m[0]]) }}</strong><small v-if="metricWarnings[m[0]]" class="metric-warning">{{ metricWarnings[m[0]] }}</small>
        </button>
      </div>
      <p class="muted" role="status">{{ notice }}</p>
      <template v-if="tab!=='affiliate'">
      <div v-if="points.length" class="legend"><button v-for="(key,i) in selected" :key="key" @click="toggle(key)"><i :style="{background:colors[i]}" />{{ name(key) }}</button></div>
      <div v-if="points.length" ref="plot" class="plot" @pointermove="hover" @pointerleave="hoverIndex=null">
        <svg viewBox="0 0 1000 220" preserveAspectRatio="none" role="img" aria-label="广告效果趋势，点击卡片选择指标，最多四项">
          <line v-for="y in [0,49,98,147,195]" :key="y" x1="0" x2="1000" :y1="y" :y2="y" class="grid" />
          <path v-for="(key,i) in selected" :key="key" :d="smoothPath(points.map(p=>p[key]))" fill="none" :stroke="colors[i]" stroke-width="1.6" vector-effect="non-scaling-stroke" />
          <template v-if="hoverIndex!=null || points.length===1">
            <line :x1="pointX" :x2="pointX" y1="0" y2="195" class="guide" />
            <circle v-for="(key,i) in selected.filter(k=>points[hoverIndex??0][k]!=null)" :key="key" :cx="pointX" :cy="pointY(key)" r="3" :fill="colors[selected.indexOf(key)]" />
          </template>
        </svg>
        <div class="ticks"><span v-for="p in ticks" :key="p.x">{{ p.x }}</span></div>
        <div v-if="hoverIndex!=null" class="tooltip" :style="{left:Math.min(70,hoverIndex/Math.max(1,points.length-1)*80)+'%'}"><div>{{ points[hoverIndex].x }}</div><p v-for="(key,i) in selected" :key="key"><i :style="{background:colors[i]}" />{{ name(key) }} <b>{{ format(key,points[hoverIndex][key]) }}</b></p></div>
      </div>
      <p v-else class="trend-empty muted">当前范围未获取可核对的趋势数据</p>
      <p class="muted">{{ trendNotice }} 纵轴按各指标峰值缩放，悬停查看原值；缺失值留空。</p>
      <details v-if="points.length"><summary>查看图表原始数值</summary><el-table :data="points"><el-table-column prop="x" label="日期／小时" /><el-table-column v-for="key in selected" :key="key" :label="name(key)"><template #default="{row}">{{ format(key,row[key]) }}</template></el-table-column></el-table></details>
      </template>
      <div class="section-title"><h2>{{ tabs.find(t=>t[0]===tab)?.[1] }}列表</h2><div><span class="muted">筛选仅影响列表</span> <el-button v-if="tab==='product'" :disabled="!filteredRows.length" @click="exportDetails">导出明细</el-button></div></div>
      <template v-if="tab==='product'">
        <el-radio-group v-model="subtab"><el-radio-button value="single">广告组与单品广告</el-radio-button><el-radio-button value="gms">商店全站推广</el-radio-button></el-radio-group>
        <div v-if="subtab==='gms'" class="gms-summary"><strong>全店推（GMS）</strong><span v-for="key in ['impression','broad_gmv','expense','broad_roas']" :key="key">{{ name(key) }}：{{ format(key,gmsTotal[key]) }}</span></div>
        <div class="toolbar"><el-select v-model="status" placeholder="全部状态" aria-label="广告状态" :disabled="subtab==='gms'"><el-option label="全部状态" value="" /><el-option v-for="s in statuses" :key="s" :label="s" :value="s" /></el-select><el-input v-model="search" clearable placeholder="搜索广告名称、商品或编号" /><el-button @click="search='';status=''">重置</el-button><el-popover trigger="click" width="400"><template #reference><el-button>选择指标</el-button></template><el-checkbox-group v-model="columns"><el-checkbox v-for="m in metrics.slice(0,8)" :key="m[0]" :value="m[0]">{{ m[1] }}</el-checkbox></el-checkbox-group></el-popover></div>
        <el-table :data="pageRows" empty-text="当前范围未获取广告明细" stripe @sort-change="sortChanged">
          <el-table-column label="广告信息" min-width="280" fixed><template #default="{row}"><strong>{{ row.title }}</strong><div class="muted">{{ row.id }}</div><div class="muted">{{ row.status || '状态未获取' }} · 预算 {{ row.budget==null?'—':Number(row.budget)===0?'无限制':money(row.budget) }} · 目标 ROAS {{ row.target??'—' }}</div></template></el-table-column>
          <el-table-column v-for="key in columns" :key="key" :prop="key" :label="name(key)" min-width="130" sortable="custom"><template #default="{row}">{{ format(key,row[key]) }}</template></el-table-column>
        </el-table><el-pagination v-model:current-page="page" :page-size="20" :total="filteredRows.length" layout="total, prev, pager, next" />
      </template>
      <el-empty v-else :description="tab==='shop'?'Shop+ 专用广告列表尚未获取，差额汇总无法拆成每条广告':'当前本地接口未提供该类别专用报表'" />
    </template>
  </section>
</template>
<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, reactive } from 'vue';
import { useRoute } from 'vue-router';
import { ElMessage } from 'element-plus';
import { fetchAdvertisingPerformance } from '../api/advertising';
import { metrics, additive, fact, ratios, sum, difference, smoothPath } from '../utils/shopeeAdsAnalysis';
const route=useRoute(), tabs=[['product','商品广告'],['shop','Shop+ 广告'],['live','直播广告'],['affiliate','联盟广告'],['meta','Meta 广告']];
const colors=['#347ffc','#ff714d','#6477a2','#11a9ad'];
const stores=ref([]),storeId=ref(null),period=ref(null),tab=ref('product'),subtab=ref('single'),more=ref(false),loading=ref(false),error=ref(''),records=ref({});
const selectedByTab=reactive(Object.fromEntries(tabs.map(([key])=>[key,['impression','broad_roas']])));
const selected=computed({get:()=>selectedByTab[tab.value],set:value=>{selectedByTab[tab.value]=value;}});
const search=ref(''),status=ref(''),columns=ref(['expense','broad_gmv','broad_roas','impression','clicks']),page=ref(1),sort=ref({}),hoverIndex=ref(null),plot=ref(null);
let version=0;
const known= computed(()=>['product','shop'].includes(tab.value));
const currency=computed(()=>{const currencies=[...new Set(Object.values(records.value).flat().map(r=>r.currency).filter(Boolean))];return currencies.length===1?currencies[0]:'';});
const timezone=computed(()=>[...new Set(Object.values(records.value).flat().map(r=>r.report_timezone).filter(Boolean))].join(' / '));
const name=k=>[...metrics,...affiliateMetrics].find(m=>m[0]===k)?.[1]||({sov:'广告曝光占有率',views:'观看次数'}[k]||k);
function money(value){if(value==null)return '—';if(!currency.value)return Number(value).toLocaleString('zh-CN',{minimumFractionDigits:2})+'（币种未知）';return new Intl.NumberFormat('zh-CN',{style:'currency',currency:currency.value,currencyDisplay:'narrowSymbol'}).format(Number(value));}
function format(k,v){if(v==null||!Number.isFinite(Number(v)))return '—';const type=[...metrics,...affiliateMetrics].find(m=>m[0]===k)?.[2];return type==='money'?money(v):type==='percent'?(v*100).toFixed(2)+'%':Number(v).toLocaleString('zh-CN',{minimumFractionDigits:type==='ratio'?2:0,maximumFractionDigits:type==='ratio'?2:0});}
const affiliateMetrics=[metrics[5],metrics[3],metrics[4],['buyers','买家','count'],metrics[6],['commission','预计佣金总额','money'],['affiliate_roi','投资产出比','ratio'],['views','浏览量','count'],metrics[1],metrics[2]];
const visibleMetrics=computed(()=>tab.value==='shop'?[['sov','广告曝光占有率'],...metrics.slice(0,8).filter(m=>m[0]!=='broad_roas'),...(more.value?[metrics[7]]:[])]:tab.value==='live'?[['views','观看次数'],metrics[3],['ctr','转化率'],metrics[5],metrics[6],metrics[7]]:tab.value==='affiliate'?affiliateMetrics:tab.value==='meta'?[metrics[5],metrics[7],metrics[6],metrics[3],metrics[0],metrics[1]]:metrics.slice(0,more.value?12:8));
function siteDate(date){return new Intl.DateTimeFormat('en-CA',{timeZone:timezone.value?.split(' / ')[0]||'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(date);}
const dateShortcuts=[['今天',1],['昨天',0],['过去7天',7],['过去30天',30],['过去3个月',90]].map(([text,days])=>({text,value:()=>{const today=siteDate(new Date()),end=new Date(today+'T12:00:00'),start=new Date(end);if(days===0){start.setDate(start.getDate()-1);end.setDate(end.getDate()-1);}else if(days===90){start.setMonth(start.getMonth()-3);start.setDate(start.getDate()+1);}else start.setDate(start.getDate()-days+1);return [start,end];}}));
function toggle(k){if(selected.value.includes(k))selected.value=selected.value.filter(x=>x!==k);else if(selected.value.length<4)selected.value.push(k);else ElMessage.warning('一次仅可选择 4 项指标');hoverIndex.value=null;}
async function fetchAll(kind,params,run){let rows=[],count=null;for(let i=1;i<=10000;i++){const r=await fetchAdvertisingPerformance({...params,kind,page:i,page_size:100});if(run!==version)return [];if(!r.success)throw Error(r.message||'查询失败');if(count==null)count=r.data.count;else if(count!==r.data.count)throw Error('查询过程中数据发生变化，请重新查询');rows.push(...r.data.results);if(rows.length>=count){if(rows.length!==count||new Set(rows.map(x=>x.id)).size!==count)throw Error('分页数据不完整，请重试');return rows;}if(!r.data.results.length)throw Error('分页提前结束，未汇总部分数据');}throw Error('数据范围过大，请缩小日期范围');}
async function load(){const run=++version;loading.value=true;error.value='';records.value={};hoverIndex.value=null;try{if(!storeId.value||!period.value?.length)throw Error('请选择店铺和报表日期');const dimensions=Object.fromEntries(['currency','region','country','storecountry','store_ids'].filter(k=>route.query[k]).map(k=>[k,String(route.query[k])]));const params={...dimensions,platform:'shopee',store_id:storeId.value,period_start:period.value[0],period_end:period.value[1]};const kinds=['shop_daily','campaign','campaign_daily','gms_campaign','gms_item',...(period.value[0]===period.value[1]?['shop_hourly','campaign_hourly']:[])];const result={};for(const kind of kinds){result[kind]=await fetchAll(kind,params,run);if(run!==version)return;}records.value=result;page.value=1;}catch(e){if(run===version)error.value=e.message||'查询失败';}finally{if(run===version)loading.value=false;}}
const gmsTotal=computed(()=>sum((records.value.gms_campaign||[]).map(fact)));
// A missing GMS report cannot establish that the store has no GMS activity.
const productDaily=computed(()=>{const d=records.value,days=d.shop_daily||[],campaigns=d.campaign||[],facts=d.campaign_daily||[],gms=d.gms_campaign||[];if(!currency.value||!days.length||!campaigns.length||!gms.length)return {};const settings=new Set(campaigns.map(r=>r.campaign_id)),gmsIds=new Set(gms.map(r=>r.campaign_id));const expectedDays=Math.round((Date.parse(period.value[1])-Date.parse(period.value[0]))/86400000)+1;if(days.length!==expectedDays||new Set(days.map(r=>r.report_date)).size!==days.length)return {};for(const day of days)for(const id of settings){if(!gmsIds.has(id)&&!facts.some(r=>r.report_date===day.report_date&&r.campaign_id===id))return {};}const single=facts.filter(r=>!gmsIds.has(r.campaign_id));return sum([...single,...gms].map(fact));});
const effect=computed(()=>!known.value?{}:tab.value==='product'?productDaily.value:difference(sum((records.value.shop_daily||[]).map(fact)),productDaily.value));
const metricWarnings=computed(()=>{
 if(tab.value!=='shop')return {};
 const all=sum((records.value.shop_daily||[]).map(fact)),warnings={};
 for(const k of additive){if(all[k]==null||productDaily.value[k]==null)continue;const delta=Math.round((all[k]-productDaily.value[k])*100)/100;if(delta<0)warnings[k]='来源差额 '+format(k,delta)+'，待核对';}
 if(warnings.expense||warnings.broad_gmv)warnings.broad_roas='依赖指标异常，无法计算';
 if(warnings.impression||warnings.clicks)warnings.ctr='依赖指标异常，无法计算';
 return warnings;
});
const notice=computed(()=>Object.keys(metricWarnings.value).length?'Shop+ 各指标分别核对；'+additive.filter(k=>metricWarnings.value[k]).map(k=>name(k)+'：'+metricWarnings.value[k]).join('；')+'。其余可核对指标正常展示，异常值不按零计算。':!known.value?'该类别专用报表未获取，缺失字段不按零显示。':!Object.keys(effect.value).length?'当前本地报表不足以核对完整商品广告范围，汇总暂不展示；下方保留已获取明细。':tab.value==='shop'?'Shop+＝同店铺、同日期、同币种的全店 CPC 汇总－商品广告效果；比例重新计算。':'商品广告＝单品日报合计＋GMS 区间汇总，同一 GMS 活动只计一次。预算与状态为最近配置快照。');
const points=computed(()=>{if(!known.value||!Object.keys(effect.value).length)return [];const d=records.value;if(period.value?.[0]!==period.value?.[1]){
 const gms=d.gms_campaign||[],gmsIds=new Set(gms.map(r=>r.campaign_id));
 const zeroGms=gms.length&&gms.every(r=>additive.every(k=>fact(r)[k]===0));
 const dates=(d.shop_daily||[]).map(r=>r.report_date).sort();
 return dates.map(date=>{const dayFacts=(d.campaign_daily||[]).filter(r=>r.report_date===date),required=new Set((d.campaign||[]).map(r=>r.campaign_id));
 const hasGmsDaily=[...gmsIds].every(id=>dayFacts.some(r=>r.campaign_id===id));
 const complete=[...required].every(id=>dayFacts.some(r=>r.campaign_id===id));
 const product=(zeroGms||hasGmsDaily)&&complete?sum(dayFacts.map(fact)):{};
 const shop=(d.shop_daily||[]).find(r=>r.report_date===date);
 return {...(tab.value==='product'?product:difference(fact(shop),product)),x:date};});
 }const required=new Set([...(d.campaign||[]).map(r=>r.campaign_id),...(d.gms_campaign||[]).map(r=>r.campaign_id)]);const hourly=d.campaign_hourly||[];const all=d.shop_hourly||[];let result=[];for(let h=0;h<24;h++){const rows=hourly.filter(r=>Number(r.data.hour)===h);if(!required.size||rows.length!==required.size||new Set(rows.map(r=>r.campaign_id)).size!==required.size||[...required].some(id=>!rows.some(r=>r.campaign_id===id)))return [];const product=sum(rows.map(fact));const a=all.filter(r=>Number(r.data.hour)===h);const value=tab.value==='product'?product:a.length===1?difference(fact(a[0]),product):{};if(!Object.keys(value).length)return [];result.push({...value,x:String(h).padStart(2,'0')+':00'});}return result;});
const trendNotice=computed(()=>{if(period.value?.[0]!==period.value?.[1])return '按本地日报生成日趋势；GMS 区间全零时可确定各日均为零，其他区间不能按日拆分时留空。';if(!points.value.length)return '当前未获取完整且同口径的 24 小时报表。';const diff=(sum(points.value).expense??0)-(effect.value.expense??0);return Math.abs(diff)>.005?`小时花费合计与日报相差 ${money(diff)}，保留 API 原值。`:'小时趋势来自本地已同步的活动报表。';});
const ticks=computed(()=>points.value.filter((p,i)=>i%Math.max(1,Math.ceil(points.value.length/8))===0||i===points.value.length-1));
const pointX=computed(()=>points.value.length===1?500:(hoverIndex.value??0)/Math.max(1,points.value.length-1)*1000);
function pointY(k){const max=Math.max(0,...points.value.map(p=>p[k]||0));return 195*(1-(max?points.value[hoverIndex.value??0][k]/max:0));}
function hover(e){const r=plot.value.getBoundingClientRect();hoverIndex.value=Math.max(0,Math.min(points.value.length-1,Math.round((e.clientX-r.left)/r.width*(points.value.length-1))));}
const settings=computed(()=>new Map((records.value.campaign||[]).map(r=>[r.campaign_id,r.data])));
const tableRows=computed(()=>{if(subtab.value==='gms')return(records.value.gms_item||[]).map(r=>({...fact(r),id:r.data.item_id,title:'商品 '+r.data.item_id}));const grouped=new Map([...(records.value.campaign||[]).map(r=>[r.campaign_id,[]])]);for(const r of records.value.campaign_daily||[]){const id=r.campaign_id;if(!grouped.has(id))grouped.set(id,[]);grouped.get(id).push(fact(r));}return [...grouped].map(([id,rows])=>{const s=settings.value.get(id)||{};return {...sum(rows),id,title:s.ad_name||'广告 '+id,status:s.campaign_status,budget:s.campaign_budget,target:s.roas_target,itemIds:[...(s.item_id_list||[]),...rows.flatMap(r=>r.item_id_list||[])].map(String),itemNames:[s.item_name,...rows.map(r=>r.item_name)].filter(Boolean)};});});
const statuses=computed(()=>[...new Set(tableRows.value.map(r=>r.status).filter(Boolean))]);
const filteredRows=computed(()=>{let rows=tableRows.value.filter(r=>(!status.value||r.status===status.value)&&(!search.value||[r.title,r.id,...(r.itemIds||[]),...(r.itemNames||[])].join(' ').toLowerCase().includes(search.value.toLowerCase())));if(sort.value.prop)rows=rows.slice().sort((a,b)=>{const av=a[sort.value.prop],bv=b[sort.value.prop];if(av==null)return bv==null?0:1;if(bv==null)return -1;return (av-bv)*(sort.value.order==='ascending'?1:-1);});return rows;});
const pageRows=computed(()=>filteredRows.value.slice((page.value-1)*20,page.value*20));
function sortChanged(v){sort.value=v;page.value=1;}
watch([search,status,subtab],()=>{page.value=1;});
watch(period,()=>{version++;records.value={};loading.value=false;error.value='日期已改变，请点击查询加载该范围的报表。';},{flush:'sync'});watch(tab,()=>{hoverIndex.value=null;});
const exportRows=computed(()=>!known.value||!Object.keys(effect.value).length?[]:[{...effect.value,x:period.value?.join(' 至 '),scope:tab.value+' 日汇总'},...points.value.map(r=>({...r,scope:tab.value+(period.value?.[0]===period.value?.[1]?' 小时报':' 日趋势')}))]);
function csvCell(value){let text=String(value??'');if(/^[=+@\-\t\r]/.test(text))text="'"+text;return '"'+text.replaceAll('"','""')+'"';}
function downloadCsv(header,rows,suffix){const csv='\ufeff'+[header,...rows].map(r=>r.map(csvCell).join(',')).join('\r\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`Shopee-${tab.value}-${storeId.value}-${period.value[0]}-${suffix}.csv`;a.hidden=true;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function exportCsv(){downloadCsv(['店铺','日期／小时','口径','币种','时区',...metrics.slice(0,8).map(m=>m[1])],exportRows.value.map(r=>[storeId.value,r.x,r.scope,currency.value,timezone.value,...metrics.slice(0,8).map(m=>r[m[0]]??'')]),'效果');}
function exportDetails(){downloadCsv(['店铺','开始日期','结束日期','类别','广告／商品编号','名称','状态（最近快照）','预算（最近快照）','目标ROAS（最近快照）','币种','时区',...columns.value.map(name)],filteredRows.value.map(r=>[storeId.value,...period.value,subtab.value,r.id,r.title,r.status,r.budget,r.target,currency.value,timezone.value,...columns.value.map(k=>r[k]??'')]),'明细');}

onMounted(async()=>{loading.value=true;const run=++version;try{const r=await fetchAdvertisingPerformance({platform:'shopee',kind:'shop_daily',page:1,page_size:1});if(run!==version)return;if(!r.success)throw Error(r.message);stores.value=r.data.stores||[];storeId.value=Number(route.query.store_id)||r.data.results[0]?.store_id||stores.value[0]?.store_id;const day=r.data.results[0]?.report_date;period.value=route.query.period_start&&route.query.period_end?[String(route.query.period_start),String(route.query.period_end)]:day?[day,day]:null;if(storeId.value&&period.value)await load();else error.value='本地尚无可用店铺日报，请先同步真实报表。';}catch(e){error.value=e.message||'初始化失败';}finally{loading.value=false;}});
onBeforeUnmount(()=>{version++;});
</script>
<style scoped>
.ads-analysis{padding:24px;background:var(--el-bg-color);color:var(--el-text-color-primary)}h1{font-size:20px;margin:0 0 20px}h2{font-size:18px;margin:0}.toolbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:20px 0}.toolbar .el-select{width:220px}.toolbar .el-input{width:340px}.muted{font-size:12px;color:var(--el-text-color-secondary);line-height:1.7}.section-title{display:flex;align-items:center;justify-content:space-between;margin:24px 0 16px;gap:12px}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}.metric-grid.live{grid-template-columns:repeat(3,minmax(0,1fr))}.metric{border:1px solid var(--el-border-color);border-top:3px solid transparent;border-radius:3px;background:var(--el-bg-color);color:inherit;padding:16px;text-align:left;cursor:pointer}.metric:disabled{cursor:default}.metric[aria-pressed=true]{box-shadow:0 2px 5px #0001}.metric span{display:block;font-size:13px}.metric strong{display:block;font-size:23px;margin-top:8px}.legend{display:flex;justify-content:flex-end;gap:20px;margin:28px 0 18px;flex-wrap:wrap}.legend button{background:none;border:0;color:inherit;cursor:pointer}.legend i,.tooltip i{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:7px}.plot{position:relative;height:240px}.plot svg{width:100%;height:220px;overflow:visible}.grid{stroke:var(--el-border-color-lighter);stroke-width:1;vector-effect:non-scaling-stroke}.guide{stroke:var(--el-border-color);stroke-dasharray:3 3;vector-effect:non-scaling-stroke}.ticks{display:flex;justify-content:space-between;font-size:11px;color:var(--el-text-color-secondary)}.tooltip{position:absolute;top:30px;background:var(--el-bg-color-overlay);box-shadow:var(--el-box-shadow-light);border-radius:3px;padding:12px;min-width:190px;pointer-events:none;font-size:12px}.tooltip p{display:flex;align-items:center;gap:6px}.tooltip b{margin-left:auto}.gms-summary{display:flex;gap:24px;flex-wrap:wrap;background:var(--el-fill-color-light);padding:24px;margin:24px 0}.el-pagination{margin-top:20px}summary{font-size:12px;cursor:pointer}@media(max-width:700px){.ads-analysis{padding:12px}.metric-grid,.metric-grid.live{grid-template-columns:repeat(2,minmax(0,1fr))}.toolbar .el-input{width:100%}.section-title{flex-wrap:wrap}.tooltip{min-width:140px}.metric strong{font-size:20px}}

.toolbar :deep(.ads-period){flex:none;width:320px;max-width:100%}
.ads-analysis :deep(.el-tabs__item.is-active),.ads-analysis :deep(.el-tabs__item:hover){color:#ee4d2d}
.ads-analysis :deep(.el-tabs__active-bar){background:#ee4d2d}
.ads-analysis :deep(.el-radio-button.is-active .el-radio-button__inner){background:var(--el-color-warning-light-9);border-color:#ee4d2d;color:#ee4d2d;box-shadow:-1px 0 0 0 #ee4d2d}
.metric-grid.affiliate{grid-template-columns:repeat(5,minmax(0,1fr))}
.metric-grid.meta{grid-template-columns:repeat(6,minmax(0,1fr))}
.trend-empty{padding:18px 0;margin:0}
:global(.shopee-ads-calendar .el-picker-panel__sidebar){width:110px}
@media(max-width:1100px){.metric-grid.meta,.metric-grid.affiliate{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:700px){
.metric-grid.meta,.metric-grid.affiliate{grid-template-columns:repeat(2,minmax(0,1fr))}
.toolbar :deep(.ads-period){width:100%;min-width:0}
:global(.shopee-ads-calendar){position:fixed!important;top:16px!important;left:12px!important;transform:none!important;width:calc(100vw - 24px)!important;max-width:390px}
:global(.shopee-ads-calendar .el-popper__arrow){display:none}
:global(.shopee-ads-calendar .el-date-range-picker){width:100%!important;max-height:calc(100dvh - 32px);overflow-y:auto;overflow-x:hidden}
:global(.shopee-ads-calendar .el-picker-panel__body-wrapper){width:100%}
:global(.shopee-ads-calendar .el-picker-panel__sidebar){position:static;width:100%;display:flex;flex-wrap:wrap;border:0;padding:6px;box-sizing:border-box}
:global(.shopee-ads-calendar .el-picker-panel__shortcut){width:auto;padding:8px}
:global(.shopee-ads-calendar .el-picker-panel__body){display:block!important;margin-left:0!important;min-width:0!important}
:global(.shopee-ads-calendar .el-picker-panel__content){display:block!important;width:100%!important;float:none;padding:10px;box-sizing:border-box;margin:0;border:0}
}
.metric-warning{display:block;margin-top:8px;font-size:12px;color:var(--el-color-warning-dark-2);line-height:1.5}
</style>
