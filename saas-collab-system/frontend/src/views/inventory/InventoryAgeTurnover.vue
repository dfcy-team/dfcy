<script setup>
import { computed, watch, nextTick, onMounted, onBeforeUnmount, reactive, ref } from 'vue';
import { getActivePinia } from 'pinia';
import InventoryAgeChart from './InventoryAgeChart.vue';
import { fetchInventoryAgeTurnover, exportInventoryAgeTurnover } from '../../api/inventoryAgeTurnover';

const columnKeys=['identity','warehouse','on_hand','available','stock_cost','purchase_transit_qty','purchase_production_qty','average_days','oldest_days','over180_units','unknown_units','turnover','forecast','status'];
const columnLabels=['商品 / SKU','国家 · 仓库','在手','可售','货值成本','采购在途中数量','采购生产中数量（国家）','平均库龄','最长库龄','长库龄数量','未知数量','历史周转','预计可售天数','状态'];
const hiddenColumns=ref([]),columnsOpen=ref(false);
function preferenceKey(){const u=getActivePinia()?.state.value.auth?.currentUser;const tenant=u?.tenant_id??u?.tenant?.id??u?.tenant;return u?.id&&tenant?`inventory-age-columns:${tenant}:${u.id}`:null}
watch(()=>preferenceKey(),key=>{hiddenColumns.value=[];try{if(key){const saved=JSON.parse(localStorage.getItem(key)||'[]');if(Array.isArray(saved))hiddenColumns.value=saved.filter(k=>columnKeys.includes(k)&&k!=='identity')}}catch{}},{immediate:true});
const shown=k=>!hiddenColumns.value.includes(k),visibleCount=computed(()=>columnKeys.filter(shown).length);
function saveColumns(){try{const key=preferenceKey();if(key)localStorage.setItem(key,JSON.stringify(hiddenColumns.value))}catch{}}
function resetColumns(){hiddenColumns.value=[];saveColumns()}
const ageChart=ref(null);
const filters = reactive({ country_code: '', warehouse_id: '', spu_search: '', search: '', days: 30, risk: 'all', age_min: '', age_max: '', turnover_min: '', sort: 'sku_code', direction: 'asc' });
const rows = ref([]), summary = ref({}), options = ref({ countries: [], warehouses: [] }), total = ref(0), page = ref(1), pageSize = ref(20);
const asOf = ref(''), dataAsOf = ref(''), generatedAt = ref(''), refresh = ref({ status: 'stale', stale: true, scheduled_every_minutes: 60 }), notice = ref(''), scope = ref({}), loading = ref(false), exporting = ref(false), error = ref(''), excludedOpen = ref(false), expanded = ref([]);
const warehouses = computed(() => options.value.warehouses?.filter(w => !filters.country_code || w.country_code === filters.country_code) || []);
let sequence = 0, pollTimer = null, disposed = false, loadedFilterSignature = '';
const calculating = ref(false);
const loadedParams = ref(null), metricDialog = ref(null);
const warningConfig=ref({age_warning_days:180,turnover_warning_days:90,signature:''});
const metricCards = computed(()=>[{key:'on_hand',label:'实物库存',tone:''},{key:'over180_units',label:`库龄超${warningConfig.value.age_warning_days}天`,tone:'red'},{key:'slow_units',label:`周转超${warningConfig.value.turnover_warning_days}天`,tone:'amber'},{key:'unknown_units',label:'库龄未知',tone:'muted'}]);
const drill = reactive({open:false,metric:'',label:'',query:{},generatedAt:'',expectedUnits:0,rows:[],page:1,pageSize:20,total:0,totalUnits:0,unevaluated:0,loading:false,exporting:false,error:'',snapshotChanged:false,expanded:[]});
let drillSequence=0, drillOpener=null;
const drillContext = computed(() => {
  const q=drill.query,labels={country_code:'国家',warehouse_id:'仓库',search:'SKU/商品',spu_search:'SPU',risk:'风险',age_min:'平均库龄≥',age_max:'平均库龄≤',turnover_min:'周转≥'};
  const display=(key,v)=>key==='warehouse_id'?options.value.warehouses.find(w=>w.id===Number(v))?.name || v:key==='risk'?({slow_old:'库龄长且周转慢',no_sales:'有库存无销售',unknown:'库龄未记录'}[v] || v):key==='country_code'?options.value.countries.find(c=>c.code===v)?.name || v:v;
  return [`历史窗口：近${q.days || 30}天`,...Object.entries(labels).filter(([k])=>q[k]!==undefined && q[k]!=='' && !(k==='risk'&&q[k]==='all')).map(([k,label])=>`${label}：${display(k,q[k])}`)].join(' · ');
});
const params = () => Object.fromEntries(Object.entries({ ...filters, page: page.value, page_size: pageSize.value }).filter(([, value]) => value !== '' && value != null));
const filterSignature = () => JSON.stringify({ country_code: filters.country_code, warehouse_id: filters.warehouse_id, search: filters.search, spu_search: filters.spu_search, days: filters.days, risk: filters.risk, age_min: filters.age_min, age_max: filters.age_max, turnover_min: filters.turnover_min, sort: filters.sort, direction: filters.direction });
const dateTime = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '未知';
const refreshLabel = computed(() => ({ fresh: '数据已更新', refreshing: '后台正在更新，当前显示最近成功结果', stale: '等待自动更新', failed: '自动更新失败，当前显示最近成功结果' }[refresh.value.status] || '等待自动更新'));
function value(v, suffix = '') { return v === null || v === undefined || v === '' ? '—' : `${Number(v).toLocaleString()}${suffix}`; }
function status(row) {
  if (row.age?.status === 'unknown') return '库龄未知';
  if (row.turnover?.status === 'no_sales') return '有库存无销售';
  if ((row.age?.oldest_days ?? 0) > warningConfig.value.age_warning_days && (row.turnover?.days ?? 0) > warningConfig.value.turnover_warning_days) return '长库龄·慢周转';
  if (row.age?.status === 'partial') return '部分匹配';
  if (row.turnover?.status === 'partial') return '部分记录';
  if (row.age?.stock_stale) return '库存待更新';
  if ((row.turnover?.days ?? 0) > warningConfig.value.turnover_warning_days) return '周转偏慢';
  return row.turnover?.status === 'insufficient_data' ? '—' : '正常';
}
async function load(nextPage = 1, attempt = 0) {
  clearTimeout(pollTimer);
  const id = ++sequence; page.value = nextPage; loading.value = true; error.value = '';
  const requestedSignature = filterSignature();
  const requestedParams = { ...params() };
  try {
    const response = await fetchInventoryAgeTurnover(params());
    if (id !== sequence) return;
    if (!response || response.success === false) throw new Error(response?.message || '库存分析读取失败');
    const data = response.data?.data ?? response.data ?? {};
    ageChart.value=data.age_chart||null;
    if (data.pending) {
      if (attempt >= 119) throw new Error('报表仍在计算，请稍后重试。');
      calculating.value = true;
      if (loadedFilterSignature !== requestedSignature) { rows.value = []; summary.value = {}; total.value = 0; loadedFilterSignature = ''; }
      pollTimer = setTimeout(() => { if (!disposed) load(nextPage, attempt + 1); }, 3000);
      return;
    }
    calculating.value = false;
    rows.value = data.rows || []; summary.value = data.summary || {}; total.value = data.total ?? 0;
    loadedFilterSignature = requestedSignature;
    loadedParams.value = requestedParams;
    page.value = data.page ?? nextPage; pageSize.value = data.page_size ?? pageSize.value;
    warningConfig.value=data.warning_config || {age_warning_days:180,turnover_warning_days:90,signature:''};
    options.value = data.options || options.value; dataAsOf.value = data.data_as_of || ''; asOf.value = data.as_of || ''; generatedAt.value = data.generated_at || ''; refresh.value = data.refresh || { status: 'fresh', stale: false, scheduled_every_minutes: 60 }; notice.value = data.notice || notice.value; scope.value = data.scope || scope.value;
    if (refresh.value.status === 'refreshing' && attempt < 119) pollTimer = setTimeout(() => { if (!disposed) load(nextPage, attempt + 1); }, 3000);
    else if (refresh.value.status === 'refreshing') error.value = '报表仍在后台更新；当前显示最近成功结果。';
  } catch (e) { if (id === sequence) { calculating.value = false; refresh.value = { ...refresh.value, stale: true }; error.value = `${e.message || '库存分析读取失败'}${rows.value.length ? (loadedFilterSignature === requestedSignature ? '；当前保留最近成功结果。' : '；当前显示的是其他筛选条件下的上次成功结果。') : ''}`; } }
  finally { if (id === sequence) loading.value = false; }
}
function search() { load(1); }
function reset() { Object.assign(filters, { country_code: '', warehouse_id: '', spu_search: '', search: '', days: 30, risk: 'all', age_min: '', age_max: '', turnover_min: '', sort: 'sku_code', direction: 'asc' }); search(); }
async function exportReport() {
  exporting.value = true; error.value = '';
  try {
    const exportParams = { ...params(), export: 'csv',visible_columns:columnKeys.filter(shown).join(','),expected_config_signature:warningConfig.value.signature };
    let blob = null;
    for (let attempt = 0; attempt < 120; attempt++) {
      const result = await exportInventoryAgeTurnover(exportParams);
      if (result?.success === false) throw new Error(result.message || '报表导出失败');
      const candidate = result instanceof Blob ? result : result?.blob instanceof Blob ? result.blob : result?.data instanceof Blob ? result.data : null;
      if (!candidate) throw new Error('导出响应未包含文件');
      if (candidate.type.includes('json')) {
        const response = JSON.parse(await candidate.text());
        if (!response.data?.pending) throw new Error(response.message || '报表导出未完成');
        await new Promise(resolve => setTimeout(resolve, 3000));
        if (disposed) return;
        continue;
      }
      blob = candidate; break;
    }
    if (!blob) throw new Error('报表仍在计算，请稍后导出。');
    const url = URL.createObjectURL(blob), a = document.createElement('a'); a.href = url; a.download = '库龄与周转报表.csv'; a.click(); URL.revokeObjectURL(url);
  } catch (e) { error.value = e.message || '报表导出失败'; }
  finally { exporting.value = false; }
}
function toggle(key) { expanded.value = expanded.value.includes(key) ? expanded.value.filter(x => x !== key) : [...expanded.value, key]; }
function detail(row) { return expanded.value.includes(row.key); }
function excluded(sku) { return sku?.sku_code || sku?.legacy_sku_code || sku?.product_name || '—'; }
async function openMetric(card,event) {
  if (!loadedParams.value || !generatedAt.value) return;
  drillOpener=event?.currentTarget || document.activeElement;
  Object.assign(drill,{open:true,metric:card.key,label:card.label,query:{...loadedParams.value,...(card.bucket?{age_bucket:card.bucket}:{})},generatedAt:generatedAt.value,configSignature:warningConfig.value.signature,ageWarningDays:warningConfig.value.age_warning_days,expectedUnits:Number(card.units ?? summary.value[card.key] ?? 0),rows:[],page:1,pageSize:20,total:0,totalUnits:0,unevaluated:0,error:'',snapshotChanged:false,exporting:false,expanded:[]});
  await nextTick();
  if (disposed || !drill.open) return;
  if (typeof metricDialog.value?.showModal==='function') metricDialog.value.showModal();
  else metricDialog.value?.setAttribute('open','');
  loadMetric(1);
}
function closeMetric() {
  if (!drill.open) return;
  drill.open=false;drill.exporting=false;drillSequence++;
  if (typeof metricDialog.value?.close==='function') metricDialog.value.close();
  else metricDialog.value?.removeAttribute('open');
  drillOpener?.focus();
}
const metricParams = () => ({...drill.query,page:drill.page,page_size:drill.pageSize,drilldown_metric:drill.metric,expected_generated_at:drill.generatedAt,expected_config_signature:drill.configSignature});
const snapshotConflict = result => result?.http_status===409 || ['HTTP_409','REPORT_SNAPSHOT_CHANGED'].includes(result?.code);
function refreshFromMetric() {closeMetric();load(page.value);}
async function loadMetric(nextPage=1) {
  const id=++drillSequence;drill.page=nextPage;drill.loading=true;drill.error='';drill.snapshotChanged=false;drill.rows=[];
  try {
    const response=await fetchInventoryAgeTurnover(metricParams());
    if (!drill.open || id!==drillSequence || disposed) return;
    if (snapshotConflict(response)) throw new Error('报表已更新，请刷新主报表后重新查看明细。');
    if (!response || response.success===false) throw new Error(response?.message || '明细读取失败');
    const data=response.data?.data ?? response.data ?? {};
    if (data.pending || !data.drilldown) throw new Error('本次计算快照暂不可用，请刷新主报表后重新查看。');
    if ((data.warning_config && data.warning_config.signature!==drill.configSignature) || data.generated_at!==drill.generatedAt || Number(data.drilldown.total_units)!==drill.expectedUnits) throw new Error('汇总结果已更新，请刷新主报表后重新查看明细。');
    drill.valueRmb=data.drilldown.value_rmb;
    drill.rows=data.rows || [];drill.total=data.total ?? 0;drill.totalUnits=Number(data.drilldown.total_units);drill.unevaluated=data.drilldown.unevaluated_rows || 0;drill.expanded=[];
  } catch(e) {if(id===drillSequence && drill.open) {drill.error=e.message || '明细读取失败';drill.snapshotChanged=drill.error.includes('刷新主报表');}}
  finally {if(id===drillSequence) drill.loading=false;}
}
async function exportMetric() {
  drill.exporting=true;drill.error='';const id=drillSequence;
  try {
    const result=await exportInventoryAgeTurnover({...metricParams(),export:'csv',visible_columns:columnKeys.filter(shown).join(',')});
    if (!drill.open || disposed || id!==drillSequence) return;
    if (snapshotConflict(result)) throw new Error('数据已更新，请刷新主报表后重新导出明细。');
    if (result?.success===false) throw new Error(result.message || '明细导出失败');
    const blob=result instanceof Blob?result:result?.blob instanceof Blob?result.blob:result?.data instanceof Blob?result.data:null;
    if (!blob) throw new Error('导出响应未包含文件');
    if (blob.type.includes('json')) {const response=JSON.parse(await blob.text());throw new Error(response.message || '请刷新主报表后重新导出明细。');}
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=`${drill.label}明细.csv`;a.click();URL.revokeObjectURL(url);
  } catch(e) {if (drill.open && id===drillSequence) {drill.error=e.message || '明细导出失败';drill.snapshotChanged=drill.error.includes('刷新主报表');}}
  finally {if(id===drillSequence)drill.exporting=false;}
}
function metricBatches(row) {
 const ranges={'0_30':[0,30],'31_60':[31,60],'61_90':[61,90],'91_120':[91,120],over120:[121,Infinity]},bucket=drill.query.age_bucket;
 return (row.age?.batches || []).filter(b=>{
  if(bucket)return !!ranges[bucket] && b.age_days>=ranges[bucket][0] && b.age_days<=ranges[bucket][1];
  return drill.metric!=='over180_units' || (b.age_days>drill.ageWarningDays && b.remaining_units>0);
 });
}
function toggleMetric(key) {drill.expanded=drill.expanded.includes(key)?drill.expanded.filter(k=>k!==key):[...drill.expanded,key];}
onMounted(() => load());
onBeforeUnmount(() => { disposed = true; sequence++;drillSequence++; clearTimeout(pollTimer); });
</script>

<template>
  <main class="age-turnover">
    <header class="heading"><div><h1>库龄与周转分析</h1><p>一张报表，查看库存存放时间与销售周转效率。</p></div><button @click="exportReport" :disabled="exporting || calculating || loading">{{ exporting ? '导出中…' : '导出报表' }}</button></header>
    <div class="kpis">
      <button v-for="card in metricCards" :key="card.key" type="button" class="kpi-card" :class="card.tone" :aria-label="`查看${card.label}明细`" :disabled="loading || calculating || !loadedParams || !generatedAt" @click="openMetric(card,$event)"><span>{{ card.label }}</span><strong>{{ value(summary[card.key], ' 件') }}</strong><small>查看明细 ›</small></button>
    </div>
    <p class="note" role="status"><span class="refresh-dot" :class="refresh.status"></span>{{ refreshLabel }} · 每{{ refresh.scheduled_every_minutes || 60 }}分钟自动计算 · 库存快照截至 {{ dateTime(dataAsOf) }} · 计算基准 {{ dateTime(asOf) }} · 计算完成 {{ dateTime(generatedAt) }}<span v-if="refresh.last_failed_at"> · 上次更新失败 {{ dateTime(refresh.last_failed_at) }}</span></p>
    <p class="note">ⓘ 库龄按入库单据/确认收货日期估算，周转采用国家口径。</p><details v-if="notice" class="note"><summary>统计口径与数据说明</summary>{{ notice }}</details>
    <InventoryAgeChart v-if="ageChart" :data="ageChart" @select="(b,event)=>openMetric({key:'',bucket:b.key,label:b.label,units:b.units},event)"/>
    <form class="filters" @submit.prevent="search">
      <label>国家<select v-model="filters.country_code"><option value="">全部</option><option v-for="c in options.countries" :key="c.code" :value="c.code">{{ c.name }}</option></select></label>
      <label>仓库<select v-model="filters.warehouse_id"><option value="">全部</option><option v-for="w in warehouses" :key="w.id" :value="w.id">{{ w.name }}</option></select></label>
      <label>SPU<input v-model.trim="filters.spu_search" placeholder="新SPU或旧SPU" /></label>
      <label>SKU / 商品<input v-model.trim="filters.search" placeholder="商品名、旧SKU或新SKU" /></label>
      <label>库龄≥<input v-model="filters.age_min" type="number" min="0" class="numeric-filter" /></label><label>库龄≤<input v-model="filters.age_max" type="number" min="0" class="numeric-filter" /></label>
      <label>周转≥<input v-model="filters.turnover_min" type="number" min="0" class="numeric-filter" /></label>
      <label>排序<select v-model="filters.sort"><option value="sku_code">SKU</option><option value="spu_code">SPU</option><option value="on_hand">在手库存</option><option value="average_days">平均库龄</option><option value="turnover_days">周转天数</option></select></label><label>顺序<select v-model="filters.direction"><option value="asc">升序</option><option value="desc">降序</option></select></label>
      <label>风险<select v-model="filters.risk"><option value="all">全部</option><option value="slow_old">长库龄慢周转</option><option value="no_sales">有库存无销售</option><option value="unknown">库龄未记录</option></select></label>
      <button type="submit" :disabled="loading">查询</button><button type="button" @click="reset">重置</button>
    </form>
    <nav class="controls"><div><button :class="{ active: filters.risk === 'all' }" @click="filters.risk='all'; search()">全部商品</button><button :class="{ active: filters.risk === 'slow_old' }" @click="filters.risk='slow_old'; search()">库龄长且周转慢</button><button :class="{ active: filters.risk === 'no_sales' }" @click="filters.risk='no_sales'; search()">有库存无销售</button><button :class="{ active: filters.risk === 'unknown' }" @click="filters.risk='unknown'; search()">库龄未记录</button></div><div>历史统计窗口 <button :class="{ active: filters.days===30 }" @click="filters.days=30; search()">近30天</button><button :class="{ active: filters.days===90 }" @click="filters.days=90; search()">近90天</button><small>（仅影响历史周转，不影响加权预计可售）</small></div></nav>
    <p v-if="error" role="alert" class="error">{{ error }} <button @click="load(page)">重试</button></p>
    <section class="report"><button @click="columnsOpen=!columnsOpen">显示字段</button><div v-if="columnsOpen" class="column-settings"><label v-for="(k,i) in columnKeys.slice(1)" :key="k"><input type="checkbox" :checked="shown(k)" @change="hiddenColumns=shown(k)?[...hiddenColumns,k]:hiddenColumns.filter(v=>v!==k);saveColumns()"/>{{ columnLabels[i+1] }}</label><button @click="resetColumns">恢复默认</button><p>商品/SKU固定显示；采购生产中为国家口径，不跨仓相加。导出跟随当前显示字段，商品/SKU固定显示。</p></div><h2>库龄与周转明细 <small>库龄：仓库口径 · 周转：国家口径</small></h2>
      <div v-if="loading || calculating" class="state">{{ calculating ? '报表首次计算中，页面会自动更新…' : '正在读取库存分析…' }}</div><div v-else-if="!error && !rows.length" class="state">暂无符合条件的库存记录</div>
      <table v-else><thead><tr><th v-if="shown('identity')">商品 / SKU</th><th v-if="shown('warehouse')">国家 · 仓库</th><th v-if="shown('on_hand')">在手</th><th v-if="shown('available')">可售</th><th v-if="shown('stock_cost')">货值成本</th><th v-if="shown('purchase_transit_qty')">采购在途中数量</th><th v-if="shown('purchase_production_qty')">采购生产中数量（国家）</th><th v-if="shown('average_days')">平均库龄</th><th v-if="shown('oldest_days')">最长库龄</th><th v-if="shown('over180_units')">超{{ warningConfig.age_warning_days }}天</th><th v-if="shown('unknown_units')">未知数量</th><th v-if="shown('turnover')">历史周转（{{ filters.days }}天）</th><th v-if="shown('forecast')">预计可售天数</th><th v-if="shown('status')">状态</th></tr></thead><tbody><template v-for="r in rows" :key="r.key"><tr><td v-if="shown('identity')"><button class="disclosure" @click="toggle(r.key)">{{ detail(r) ? '⌄' : '›' }}</button><img v-if="r.image_url" :src="r.image_url" alt="" /><b>{{ r.product_name || '—' }}</b><small>{{ r.spu_code || r.legacy_spu_code ? `SPU: ${r.spu_code || r.legacy_spu_code} · ` : '' }}{{ r.legacy_sku_code || '—' }} / {{ r.sku_code || '—' }}</small></td><td v-if="shown('warehouse')">{{ r.country_code || '—' }} · {{ r.warehouse_name || '—' }}</td><td v-if="shown('on_hand')">{{ value(r.on_hand) }}</td><td v-if="shown('available')">{{ value(r.available) }}</td><td v-if="shown('stock_cost')">{{ r.stock_cost?.amount == null ? '—' : `${r.stock_cost.currency} ${value(r.stock_cost.amount)}` }}</td><td v-if="shown('purchase_transit_qty')">{{ r.purchase_transit_qty == null ? '—' : value(r.purchase_transit_qty,'件') }}</td><td v-if="shown('purchase_production_qty')" title="已确认采购未发货余量，无仓库归属，非实时制造进度">{{ value(r.purchase_production_qty,'件（国家）') }}</td><td v-if="shown('average_days')">{{ r.age?.average_days == null ? '—' : `估算${value(r.age.average_days, '天')}` }}</td><td v-if="shown('oldest_days')">{{ r.age?.oldest_days == null ? '—' : `估算${value(r.age.oldest_days, '天')}` }}</td><td v-if="shown('over180_units')">{{ value(r.age?.over180_units, '件') }}</td><td v-if="shown('unknown_units')">{{ value(r.age?.unknown_units, '件') }}</td><td v-if="shown('turnover')">{{ r.turnover?.status === 'no_sales' ? '净销量≤0' : !['available', 'partial'].includes(r.turnover?.status) ? '—' : value(r.turnover.days, '天') }}</td><td v-if="shown('forecast')">{{ r.forecast?.status === 'available' ? value(r.forecast.days, '天') : r.forecast?.status === 'no_sales' ? '净销量≤0' : '—' }}</td><td v-if="shown('status')"><span class="badge">{{ status(r) }}</span></td></tr>
      <tr v-if="detail(r)" class="detail"><td :colspan="visibleCount"><div class="detail-grid"><section><h3>入库批次（估算）</h3><table><thead><tr><th>入库日期</th><th>推算剩余</th><th>库龄</th></tr></thead><tbody><tr v-for="batch in r.age?.batches || []" :key="batch.inbound_id"><td>入库单 {{ batch.inbound_number || batch.inbound_id }} · {{ batch.inbound_date || '—' }} {{ batch.date_source ? `(${batch.date_source})` : '' }}</td><td>{{ value(batch.remaining_units, '件') }}</td><td>{{ batch.age_days == null ? '—' : `估算${value(batch.age_days, '天')}` }}</td></tr><tr v-if="!r.age?.batches?.length"><td colspan="3">暂无可展示批次</td></tr></tbody></table><p>平均库龄 {{ r.age?.average_days == null ? '—' : `估算${value(r.age.average_days, '天')}` }}；入库日期待核验。</p></section><section><h3>销售与周转依据（国家口径）</h3><p v-if="r.turnover?.issues?.length" class="quality-warning">历史周转：{{ r.turnover.issues.join('；') }}</p><p v-if="r.forecast?.issues?.length" class="quality-warning">预计可售：{{ r.forecast.issues.join('；') }}</p><p>历史周转：期间平均库存 {{ value(r.turnover?.average_inventory, '件') }} ÷ 实际平均日净销量 {{ value(r.turnover?.daily_sales, '件/天') }} <b>→ {{ r.turnover?.status === 'no_sales' ? '净销量≤0，暂不可计算天数' : r.turnover?.days == null ? '—' : `${value(r.turnover.days, '天')}` }}</b></p><p>预计可售：当前可售库存 {{ value(r.forecast?.available_inventory, '件') }} ÷ 加权日均销量 {{ value(r.forecast?.weighted_daily_sales, '件/天') }} = {{ r.forecast?.days == null ? '—' : value(r.forecast.days, '天') }} <b>；预计窗口销量 7/15/30天 {{ r.forecast?.windows ? `${value(r.forecast.windows['7'], ' / ')}${value(r.forecast.windows['15'], ' / ')}${value(r.forecast.windows['30'], '件')}` : '—' }}</b></p><p>销量按已有销售与退货记录计算，无记录按0，净退货保留负值。加权日均销量 = 近7日净销量÷7×50% + 近15日净销量÷15×30% + 近30日净销量÷30×20%；多仓分子与分母均为国家口径。</p></section></div></td></tr></template></tbody></table>
      <footer><button @click="excludedOpen=!excludedOpen">排除清单（{{ value(summary.excluded_skus?.length ?? summary.excluded_units) }}）</button><span>已排除 {{ value(summary.excluded_units, '件') }}</span><span class="spacer"></span><span>共 {{ value(total) }} 条</span><select v-model.number="pageSize" @change="load(1)"><option :value="20">20条/页</option><option :value="50">50条/页</option><option :value="100">100条/页</option></select><button :disabled="page<=1 || loading" @click="load(page-1)">‹</button><span>第 {{ total > 0 ? page : 0 }} / {{ Math.ceil(total / pageSize) }} 页</span><button :disabled="page*pageSize>=total || loading" @click="load(page+1)">›</button></footer>
      <aside v-if="excludedOpen" class="excluded"><h3>排除清单</h3><p v-if="!summary.excluded_skus?.length">暂无排除 SKU 明细</p><ul><li v-for="(s,i) in summary.excluded_skus || []" :key="s.sku_id || i">{{ excluded(s) }} · {{ value(s.units, '件') }}</li></ul></aside>
    </section><p class="note">ⓘ 预计可售采用7/15/30天加权日均销量；未知库龄不计入平均值。国家周转不可按仓库相加。</p>
    <dialog ref="metricDialog" class="metric-dialog" aria-labelledby="metric-title" @cancel.prevent="closeMetric" @close="closeMetric">
      <template v-if="drill.open">
        <header><div><h2 id="metric-title">{{ drill.label }}明细</h2><p>{{ drillContext }}</p><p>计算完成 {{ dateTime(drill.generatedAt) }}</p></div><button type="button" aria-label="关闭明细" @click="closeMetric">关闭</button></header>
        <div class="metric-summary"><span v-if="drill.query.age_bucket">区间已知成本货值 {{ drill.valueRmb==null ? '—' : `¥${value(drill.valueRmb)}` }}</span><strong>卡片数量 {{ value(drill.expectedUnits, ' 件') }}</strong><span v-if="!drill.loading && !drill.error">明细合计 {{ value(drill.totalUnits, ' 件') }} · {{ value(drill.total) }} 条仓库 SKU</span><button type="button" :disabled="drill.loading || !!drill.error || drill.exporting" @click="exportMetric">{{ drill.exporting ? '导出中…' : '导出明细' }}</button></div>
        <p class="note">本项数量为该仓库 SKU 对当前卡片的贡献数量；库龄为先进先出估算，周转采用国家口径。</p>
        <p v-if="drill.metric==='slow_units' && drill.unevaluated" class="quality-warning">另有 {{ value(drill.unevaluated) }} 条记录因周转数据不足未参与判断；0 件不代表全部库存周转正常。</p>
        <p v-if="drill.error" role="alert" class="error">{{ drill.error }} <button v-if="drill.snapshotChanged" type="button" @click="refreshFromMetric">刷新主报表</button><button v-else type="button" @click="loadMetric(drill.page)">重试</button></p>
        <div v-if="drill.loading" class="state">正在读取穿透明细…</div>
        <div v-else-if="!drill.error && !drill.rows.length" class="state">暂无符合该指标的明细</div>
        <div v-else-if="!drill.error" class="metric-table"><table><thead><tr><th>商品 / 新旧 SKU</th><th>国家 · 仓库</th><th>本项数量</th><th v-if="drill.query.age_bucket">区间货值（人民币）</th><th>在手库存</th><th>平均库龄</th><th>最长库龄</th><th>历史周转</th></tr></thead><tbody><template v-for="r in drill.rows" :key="r.key"><tr><td><button class="disclosure" :aria-label="`查看${r.sku_code}匹配依据`" :aria-expanded="drill.expanded.includes(r.key)" @click="toggleMetric(r.key)">{{ drill.expanded.includes(r.key) ? '⌄' : '›' }}</button><b>{{ r.product_name || '—' }}</b><small>{{ r.spu_code || r.legacy_spu_code ? `SPU: ${r.spu_code || r.legacy_spu_code} · ` : '' }}{{ r.legacy_sku_code || '—' }} / {{ r.sku_code || '—' }}</small></td><td>{{ r.country_code || '—' }} · {{ r.warehouse_name || '—' }}</td><td><strong>{{ value(r.contribution_units, '件') }}</strong></td><td v-if="drill.query.age_bucket">{{ r.contribution_value_rmb==null ? '—' : `¥${value(r.contribution_value_rmb)}` }}</td><td>{{ value(r.on_hand, '件') }}</td><td>{{ r.age?.average_days==null ? '—' : `估算${value(r.age.average_days,'天')}` }}</td><td>{{ r.age?.oldest_days==null ? '—' : `估算${value(r.age.oldest_days,'天')}` }}</td><td>{{ ['available','partial'].includes(r.turnover?.status) ? value(r.turnover.days,'天') : r.turnover?.status==='no_sales' ? '净销量≤0' : '—' }}</td></tr>
        <tr v-if="drill.expanded.includes(r.key)" class="detail"><td :colspan="drill.query.age_bucket ? 8 : 7"><template v-if="drill.metric==='unknown_units' || drill.query.age_bucket==='unknown'"><p>在手 {{ value(r.on_hand,'件') }}；库龄未知 {{ value(r.age?.unknown_units,'件') }}。未能匹配可靠的采购入库日期（收货未匹配或单据日期无法解析），不计入平均库龄，请核对原入库单与库存归属。</p></template><template v-else-if="drill.metric==='slow_units'"><p>国家期间平均库存 {{ value(r.turnover?.average_inventory,'件') }} ÷ 实际日均净销量 {{ value(r.turnover?.daily_sales,'件/天') }}；本仓计入 {{ value(r.contribution_units,'件') }}，周转天数不跨仓相加。</p></template><template v-else><p v-if="drill.metric==='over180_units'">仅展示库龄严格大于{{ drill.ageWarningDays }}天、推算剩余大于0的批次。</p><ul><li v-for="(batch,index) in metricBatches(r)" :key="index">入库单 {{ batch.inbound_number || batch.inbound_id }} · {{ batch.inbound_date || '日期未知' }} · 推算剩余 {{ value(batch.remaining_units,'件') }} · {{ value(batch.age_days,'天') }} {{ batch.date_source || '' }}</li></ul><p v-if="!metricBatches(r).length">暂无可展示的匹配批次。</p><p v-if="drill.metric==='on_hand'">其中库龄未知 {{ value(r.age?.unknown_units,'件') }}。</p></template></td></tr></template></tbody></table></div>
        <footer><span>合计针对全部穿透结果，非仅当前页。</span><select v-model.number="drill.pageSize" aria-label="明细每页条数" :disabled="drill.loading || drill.exporting" @change="loadMetric(1)"><option :value="20">20条/页</option><option :value="50">50条/页</option><option :value="100">100条/页</option></select><button :disabled="drill.page<=1 || drill.loading || drill.exporting" @click="loadMetric(drill.page-1)">上一页</button><span>第 {{ drill.total > 0 ? drill.page : 0 }} / {{ Math.ceil(drill.total / drill.pageSize) }} 页</span><button :disabled="drill.page*drill.pageSize>=drill.total || drill.loading || drill.exporting" @click="loadMetric(drill.page+1)">下一页</button></footer>
      </template>
    </dialog>
  </main>
</template>

<style scoped>
.age-turnover{padding:18px;background:#f4f7fc;color:#17243a}.heading,.controls,.filters,.report footer{display:flex;align-items:center;justify-content:space-between;gap:10px}.heading h1{margin:0;font-size:25px}.heading p,.note{color:#58677d;margin:6px 0 12px}.heading button,.filters button,.controls button,.report footer button{border:1px solid #cbd6e6;border-radius:7px;background:white;padding:8px 14px;color:#185ee8;cursor:pointer}.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.kpis article{padding:14px 20px;background:#eaf3ff;border-radius:10px;display:grid;gap:8px}.kpis strong{font-size:25px;color:#155bdc}.kpis .red{background:#fff0ef}.kpis .red strong{color:#d92828}.kpis .amber{background:#fff5e6}.kpis .amber strong{color:#ae5e00}.kpis .muted{background:#edf1f6}.filters{flex-wrap:wrap;background:white;padding:12px;border-radius:8px}.filters label{display:flex;align-items:center;gap:6px}.filters input,.filters select,.report select{max-width:200px;padding:7px;border:1px solid #ccd5e2;border-radius:6px}.filters .numeric-filter{width:82px}.controls{margin:12px 0;flex-wrap:wrap}.controls div{display:flex;align-items:center;gap:5px}.controls .active{background:#1261ec;color:white}.controls small{color:#68778d}.report{background:white;padding:14px;border-radius:10px;overflow:auto}.report h2{font-size:19px}.report h2 small{font-size:13px;color:#62718a;margin-left:10px}table{width:100%;border-collapse:collapse;font-size:13px}th,td{border:1px solid #dce4ef;padding:8px;text-align:center}th{background:#edf2f9;white-space:nowrap}td:first-child{text-align:left;min-width:200px}td img{width:34px;height:34px;object-fit:cover;vertical-align:middle;margin:0 6px}td small{display:block;color:#66758b;margin-left:26px}.disclosure{border:0;background:transparent;font-size:20px;color:#1764ee;cursor:pointer}.quality-warning{color:#a65a00;background:#fff7e8;padding:8px;border-radius:6px}.badge{background:#fff0d4;color:#9c6000;padding:5px 8px;border-radius:16px;white-space:nowrap}.detail td{background:#f8faff}.detail-grid{display:grid;grid-template-columns:1fr 1.3fr;gap:20px;text-align:left}.detail-grid section{padding:8px}.detail-grid h3{margin:4px 0 10px;border-left:4px solid #1764ee;padding-left:8px}.detail-grid p{line-height:1.8}.report footer{justify-content:flex-start;padding:12px 0}.spacer{flex:1}.state{text-align:center;padding:32px;color:#6c788b}.error{color:#bb2424;padding:10px;background:#fff0ef}.excluded{padding:10px;background:#f7faff}.excluded li{padding:4px}.note{font-size:13px}.refresh-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#16864a;margin-right:7px}.refresh-dot.refreshing{background:#d58a12;animation:pulse 1.3s infinite}.refresh-dot.stale,.refresh-dot.failed{background:#bf3a31}@keyframes pulse{50%{opacity:.35}}
</style>
<style scoped>
.kpis .kpi-card{padding:14px 20px;background:#eaf3ff;border:1px solid transparent;border-radius:10px;display:grid;gap:8px;text-align:left;font:inherit;cursor:pointer}.kpis .kpi-card small{color:#49678e}.kpis .kpi-card:hover:not(:disabled){border-color:#91b4ee;box-shadow:0 3px 12px #1a4b8b12}.kpis .kpi-card:focus-visible{outline:3px solid #558ee9;outline-offset:2px}.kpis .kpi-card:disabled{cursor:default;opacity:.8}.kpis .kpi-card.red{background:#fff0ef}.kpis .kpi-card.amber{background:#fff5e6}.kpis .kpi-card.muted{background:#edf1f6}.metric-dialog{width:1180px;max-width:calc(100vw - 40px);max-height:85vh;border:0;border-radius:14px;padding:20px;color:#17243a;box-sizing:border-box}.metric-dialog::backdrop{background:#17243a80}.metric-dialog header,.metric-summary,.metric-dialog footer{display:flex;align-items:center;gap:12px;justify-content:space-between}.metric-dialog h2{margin:0 0 8px;font-size:21px}.metric-dialog header p{margin:4px 0;font-size:13px;color:#62718a}.metric-dialog button,.metric-dialog select{border:1px solid #cbd6e6;border-radius:6px;background:white;padding:7px 12px;color:#185ee8;cursor:pointer}.metric-dialog button:disabled{opacity:.5;cursor:default}.metric-dialog .disclosure{padding:0 6px;border:0}.metric-summary{margin:16px 0;padding:12px;background:#edf4ff;border-radius:8px;flex-wrap:wrap}.metric-summary strong,.metric-table td>strong{color:#185ee8}.metric-table{overflow:auto;max-height:48vh}.metric-table table{min-width:920px}.metric-table .detail td{white-space:normal;line-height:1.7}.metric-dialog footer{justify-content:flex-end;margin-top:14px;flex-wrap:wrap}.metric-dialog footer>span:first-child{margin-right:auto;font-size:12px;color:#66758b}
</style>
