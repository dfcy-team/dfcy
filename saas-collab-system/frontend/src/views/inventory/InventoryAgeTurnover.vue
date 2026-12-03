<script setup>
import { computed, onMounted, onBeforeUnmount, reactive, ref } from 'vue';
import { fetchInventoryAgeTurnover, exportInventoryAgeTurnover } from '../../api/inventoryAgeTurnover';

const filters = reactive({ country_code: '', warehouse_id: '', search: '', days: 30, risk: 'all', age_min: '', age_max: '', turnover_min: '', sort: 'sku_code', direction: 'asc' });
const rows = ref([]), summary = ref({}), options = ref({ countries: [], warehouses: [] }), total = ref(0), page = ref(1), pageSize = ref(20);
const asOf = ref(''), dataAsOf = ref(''), generatedAt = ref(''), refresh = ref({ status: 'stale', stale: true, scheduled_every_minutes: 60 }), notice = ref(''), scope = ref({}), loading = ref(false), exporting = ref(false), error = ref(''), excludedOpen = ref(false), expanded = ref([]);
const warehouses = computed(() => options.value.warehouses?.filter(w => !filters.country_code || w.country_code === filters.country_code) || []);
let sequence = 0, pollTimer = null, disposed = false, loadedFilterSignature = '';
const calculating = ref(false);
const params = () => Object.fromEntries(Object.entries({ ...filters, page: page.value, page_size: pageSize.value }).filter(([, value]) => value !== '' && value != null));
const filterSignature = () => JSON.stringify({ country_code: filters.country_code, warehouse_id: filters.warehouse_id, search: filters.search, days: filters.days, risk: filters.risk, age_min: filters.age_min, age_max: filters.age_max, turnover_min: filters.turnover_min, sort: filters.sort, direction: filters.direction });
const dateTime = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '未知';
const refreshLabel = computed(() => ({ fresh: '数据已更新', refreshing: '后台正在更新，当前显示最近成功结果', stale: '等待自动更新', failed: '自动更新失败，当前显示最近成功结果' }[refresh.value.status] || '等待自动更新'));
function value(v, suffix = '') { return v === null || v === undefined || v === '' ? '—' : `${Number(v).toLocaleString()}${suffix}`; }
function status(row) {
  if (row.age?.status === 'unknown') return '库龄未知';
  if (row.turnover?.status === 'no_sales') return '有库存无销售';
  if ((row.age?.oldest_days ?? 0) > 180 && (row.turnover?.days ?? 0) >= 90) return '长库龄·慢周转';
  if (row.age?.status === 'partial') return '部分匹配';
  if (row.age?.stock_stale) return '库存待更新';
  if ((row.turnover?.days ?? 0) > 90) return '周转偏慢';
  return row.turnover?.status === 'insufficient_data' ? '数据不足' : '正常';
}
async function load(nextPage = 1, attempt = 0) {
  clearTimeout(pollTimer);
  const id = ++sequence; page.value = nextPage; loading.value = true; error.value = '';
  const requestedSignature = filterSignature();
  try {
    const response = await fetchInventoryAgeTurnover(params());
    if (id !== sequence) return;
    if (!response || response.success === false) throw new Error(response?.message || '库存分析读取失败');
    const data = response.data?.data ?? response.data ?? {};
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
    page.value = data.page ?? nextPage; pageSize.value = data.page_size ?? pageSize.value;
    options.value = data.options || options.value; dataAsOf.value = data.data_as_of || ''; asOf.value = data.as_of || ''; generatedAt.value = data.generated_at || ''; refresh.value = data.refresh || { status: 'fresh', stale: false, scheduled_every_minutes: 60 }; notice.value = data.notice || notice.value; scope.value = data.scope || scope.value;
    if (refresh.value.status === 'refreshing' && attempt < 119) pollTimer = setTimeout(() => { if (!disposed) load(nextPage, attempt + 1); }, 3000);
    else if (refresh.value.status === 'refreshing') error.value = '报表仍在后台更新；当前显示最近成功结果。';
  } catch (e) { if (id === sequence) { calculating.value = false; refresh.value = { ...refresh.value, stale: true }; error.value = `${e.message || '库存分析读取失败'}${rows.value.length ? (loadedFilterSignature === requestedSignature ? '；当前保留最近成功结果。' : '；当前显示的是其他筛选条件下的上次成功结果。') : ''}`; } }
  finally { if (id === sequence) loading.value = false; }
}
function search() { load(1); }
function reset() { Object.assign(filters, { country_code: '', warehouse_id: '', search: '', days: 30, risk: 'all', age_min: '', age_max: '', turnover_min: '', sort: 'sku_code', direction: 'asc' }); search(); }
async function exportReport() {
  exporting.value = true; error.value = '';
  try {
    const exportParams = { ...params(), export: 'csv' };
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
onMounted(() => load());
onBeforeUnmount(() => { disposed = true; sequence++; clearTimeout(pollTimer); });
</script>

<template>
  <main class="age-turnover">
    <header class="heading"><div><h1>库龄与周转分析</h1><p>一张报表，查看库存存放时间与销售周转效率。</p></div><button @click="exportReport" :disabled="exporting || calculating || loading">{{ exporting ? '导出中…' : '导出报表' }}</button></header>
    <div class="kpis">
      <article><span>实物库存</span><strong>{{ value(summary.on_hand, ' 件') }}</strong></article>
      <article class="red"><span>库龄超180天</span><strong>{{ value(summary.over180_units, ' 件') }}</strong></article>
      <article class="amber"><span>周转超90天</span><strong>{{ value(summary.slow_units, ' 件') }}</strong></article>
      <article class="muted"><span>库龄未知</span><strong>{{ value(summary.unknown_units, ' 件') }}</strong></article>
    </div>
    <p class="note" role="status"><span class="refresh-dot" :class="refresh.status"></span>{{ refreshLabel }} · 每{{ refresh.scheduled_every_minutes || 60 }}分钟自动计算 · 库存快照截至 {{ dateTime(dataAsOf) }} · 计算基准 {{ dateTime(asOf) }} · 计算完成 {{ dateTime(generatedAt) }}<span v-if="refresh.last_failed_at"> · 上次更新失败 {{ dateTime(refresh.last_failed_at) }}</span></p>
    <p class="note">ⓘ 库龄按采购入库日期估算，周转采用国家口径。</p><details v-if="notice" class="note"><summary>统计口径与数据说明</summary>{{ notice }}</details>
    <form class="filters" @submit.prevent="search">
      <label>国家<select v-model="filters.country_code"><option value="">全部</option><option v-for="c in options.countries" :key="c.code" :value="c.code">{{ c.name }}</option></select></label>
      <label>仓库<select v-model="filters.warehouse_id"><option value="">全部</option><option v-for="w in warehouses" :key="w.id" :value="w.id">{{ w.name }}</option></select></label>
      <label>SKU / 商品<input v-model.trim="filters.search" placeholder="商品名、旧SKU或新SKU" /></label>
      <label>库龄≥<input v-model="filters.age_min" type="number" min="0" class="numeric-filter" /></label><label>库龄≤<input v-model="filters.age_max" type="number" min="0" class="numeric-filter" /></label>
      <label>周转≥<input v-model="filters.turnover_min" type="number" min="0" class="numeric-filter" /></label>
      <label>排序<select v-model="filters.sort"><option value="sku_code">SKU</option><option value="on_hand">在手库存</option><option value="average_days">平均库龄</option><option value="turnover_days">周转天数</option></select></label><label>顺序<select v-model="filters.direction"><option value="asc">升序</option><option value="desc">降序</option></select></label>
      <label>风险<select v-model="filters.risk"><option value="all">全部</option><option value="slow_old">长库龄慢周转</option><option value="no_sales">有库存无销售</option><option value="unknown">库龄待核对</option></select></label>
      <button type="submit" :disabled="loading">查询</button><button type="button" @click="reset">重置</button>
    </form>
    <nav class="controls"><div><button :class="{ active: filters.risk === 'all' }" @click="filters.risk='all'; search()">全部商品</button><button :class="{ active: filters.risk === 'slow_old' }" @click="filters.risk='slow_old'; search()">库龄长且周转慢</button><button :class="{ active: filters.risk === 'no_sales' }" @click="filters.risk='no_sales'; search()">有库存无销售</button><button :class="{ active: filters.risk === 'unknown' }" @click="filters.risk='unknown'; search()">库龄待核对</button></div><div>历史统计窗口 <button :class="{ active: filters.days===30 }" @click="filters.days=30; search()">近30天</button><button :class="{ active: filters.days===90 }" @click="filters.days=90; search()">近90天</button><small>（仅影响历史周转，不影响加权预计可售）</small></div></nav>
    <p v-if="error" role="alert" class="error">{{ error }} <button @click="load(page)">重试</button></p>
    <section class="report"><h2>库龄与周转明细 <small>库龄：仓库口径 · 周转：国家口径</small></h2>
      <div v-if="loading || calculating" class="state">{{ calculating ? '报表首次计算中，页面会自动更新…' : '正在读取库存分析…' }}</div><div v-else-if="!error && !rows.length" class="state">暂无符合条件的库存记录</div>
      <table v-else><thead><tr><th>商品 / SKU</th><th>国家 · 仓库</th><th>在手</th><th>可售</th><th>平均库龄</th><th>最长库龄</th><th>超180天</th><th>未知数量</th><th>历史周转（{{ filters.days }}天）</th><th>预计可售天数</th><th>状态</th></tr></thead><tbody><template v-for="r in rows" :key="r.key"><tr><td><button class="disclosure" @click="toggle(r.key)">{{ detail(r) ? '⌄' : '›' }}</button><img v-if="r.image_url" :src="r.image_url" alt="" /><b>{{ r.product_name || '—' }}</b><small>{{ r.legacy_sku_code || '—' }} / {{ r.sku_code || '—' }}</small></td><td>{{ r.country_code || '—' }} · {{ r.warehouse_name || '—' }}</td><td>{{ value(r.on_hand) }}</td><td>{{ value(r.available) }}</td><td>{{ r.age?.average_days == null ? '—' : `估算${value(r.age.average_days, '天')}` }}</td><td>{{ r.age?.oldest_days == null ? '—' : `估算${value(r.age.oldest_days, '天')}` }}</td><td>{{ value(r.age?.over180_units, '件') }}</td><td>{{ value(r.age?.unknown_units, '件') }}</td><td>{{ r.turnover?.status === 'no_sales' ? '期间无销售' : r.turnover?.status !== 'available' ? '数据不足' : value(r.turnover.days, '天') }}</td><td>{{ r.forecast?.status === 'available' ? value(r.forecast.days, '天') : r.forecast?.status === 'no_sales' ? '期间无销售' : '数据不足' }}</td><td><span class="badge">{{ status(r) }}</span></td></tr>
      <tr v-if="detail(r)" class="detail"><td colspan="11"><div class="detail-grid"><section><h3>入库批次（估算）</h3><table><thead><tr><th>入库日期</th><th>推算剩余</th><th>库龄</th></tr></thead><tbody><tr v-for="batch in r.age?.batches || []" :key="batch.inbound_id"><td>{{ batch.inbound_date || '—' }} {{ batch.date_source ? `(${batch.date_source})` : '' }}</td><td>{{ value(batch.remaining_units, '件') }}</td><td>{{ batch.age_days == null ? '—' : `估算${value(batch.age_days, '天')}` }}</td></tr><tr v-if="!r.age?.batches?.length"><td colspan="3">暂无可展示批次</td></tr></tbody></table><p>平均库龄 {{ r.age?.average_days == null ? '—' : `估算${value(r.age.average_days, '天')}` }}；入库日期待核验。</p></section><section><h3>销售与周转依据（国家口径）</h3><p v-if="r.turnover?.issues?.length" class="quality-warning">历史周转：{{ r.turnover.issues.join('；') }}</p><p v-if="r.forecast?.issues?.length" class="quality-warning">预计可售：{{ r.forecast.issues.join('；') }}</p><p>历史周转：期间平均库存 {{ value(r.turnover?.average_inventory, '件') }} ÷ 实际平均日净销量 {{ value(r.turnover?.daily_sales, '件/天') }} <b>→ {{ r.turnover?.days == null ? '数据不足' : `${value(r.turnover.days, '天')}` }}</b></p><p>预计可售：当前可售库存 {{ value(r.forecast?.available_inventory, '件') }} ÷ 加权日均销量 {{ value(r.forecast?.weighted_daily_sales, '件/天') }} = {{ r.forecast?.days == null ? '—' : value(r.forecast.days, '天') }} <b>；预计窗口销量 7/15/30天 {{ r.forecast?.windows ? `${value(r.forecast.windows['7'], ' / ')}${value(r.forecast.windows['15'], ' / ')}${value(r.forecast.windows['30'], '件')}` : '—' }}</b></p><p>加权日均销量 = 近7日净销量÷7×50% + 近15日净销量÷15×30% + 近30日净销量÷30×20%；多仓分子与分母均为国家口径。</p></section></div></td></tr></template></tbody></table>
      <footer><button @click="excludedOpen=!excludedOpen">排除清单（{{ value(summary.excluded_skus?.length ?? summary.excluded_units) }}）</button><span>已排除 {{ value(summary.excluded_units, '件') }}</span><span class="spacer"></span><span>共 {{ value(total) }} 条</span><select v-model.number="pageSize" @change="load(1)"><option :value="20">20条/页</option><option :value="50">50条/页</option><option :value="100">100条/页</option></select><button :disabled="page<=1 || loading" @click="load(page-1)">‹</button><span>{{ page }}</span><button :disabled="page*pageSize>=total || loading" @click="load(page+1)">›</button></footer>
      <aside v-if="excludedOpen" class="excluded"><h3>排除清单</h3><p v-if="!summary.excluded_skus?.length">暂无排除 SKU 明细</p><ul><li v-for="(s,i) in summary.excluded_skus || []" :key="s.sku_id || i">{{ excluded(s) }} · {{ value(s.units, '件') }}</li></ul></aside>
    </section><p class="note">ⓘ 预计可售采用7/15/30天加权日均销量；未知库龄不计入平均值。国家周转不可按仓库相加。</p>
  </main>
</template>

<style scoped>
.age-turnover{padding:18px;background:#f4f7fc;color:#17243a}.heading,.controls,.filters,.report footer{display:flex;align-items:center;justify-content:space-between;gap:10px}.heading h1{margin:0;font-size:25px}.heading p,.note{color:#58677d;margin:6px 0 12px}.heading button,.filters button,.controls button,.report footer button{border:1px solid #cbd6e6;border-radius:7px;background:white;padding:8px 14px;color:#185ee8;cursor:pointer}.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.kpis article{padding:14px 20px;background:#eaf3ff;border-radius:10px;display:grid;gap:8px}.kpis strong{font-size:25px;color:#155bdc}.kpis .red{background:#fff0ef}.kpis .red strong{color:#d92828}.kpis .amber{background:#fff5e6}.kpis .amber strong{color:#ae5e00}.kpis .muted{background:#edf1f6}.filters{flex-wrap:wrap;background:white;padding:12px;border-radius:8px}.filters label{display:flex;align-items:center;gap:6px}.filters input,.filters select,.report select{max-width:200px;padding:7px;border:1px solid #ccd5e2;border-radius:6px}.filters .numeric-filter{width:82px}.controls{margin:12px 0;flex-wrap:wrap}.controls div{display:flex;align-items:center;gap:5px}.controls .active{background:#1261ec;color:white}.controls small{color:#68778d}.report{background:white;padding:14px;border-radius:10px;overflow:auto}.report h2{font-size:19px}.report h2 small{font-size:13px;color:#62718a;margin-left:10px}table{width:100%;border-collapse:collapse;font-size:13px}th,td{border:1px solid #dce4ef;padding:8px;text-align:center}th{background:#edf2f9;white-space:nowrap}td:first-child{text-align:left;min-width:200px}td img{width:34px;height:34px;object-fit:cover;vertical-align:middle;margin:0 6px}td small{display:block;color:#66758b;margin-left:26px}.disclosure{border:0;background:transparent;font-size:20px;color:#1764ee;cursor:pointer}.quality-warning{color:#a65a00;background:#fff7e8;padding:8px;border-radius:6px}.badge{background:#fff0d4;color:#9c6000;padding:5px 8px;border-radius:16px;white-space:nowrap}.detail td{background:#f8faff}.detail-grid{display:grid;grid-template-columns:1fr 1.3fr;gap:20px;text-align:left}.detail-grid section{padding:8px}.detail-grid h3{margin:4px 0 10px;border-left:4px solid #1764ee;padding-left:8px}.detail-grid p{line-height:1.8}.report footer{justify-content:flex-start;padding:12px 0}.spacer{flex:1}.state{text-align:center;padding:32px;color:#6c788b}.error{color:#bb2424;padding:10px;background:#fff0ef}.excluded{padding:10px;background:#f7faff}.excluded li{padding:4px}.note{font-size:13px}.refresh-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#16864a;margin-right:7px}.refresh-dot.refreshing{background:#d58a12;animation:pulse 1.3s infinite}.refresh-dot.stale,.refresh-dot.failed{background:#bf3a31}@keyframes pulse{50%{opacity:.35}}
</style>
