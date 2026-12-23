<template>
  <section class="declines" :aria-busy="loading">
    <div class="heading"><h2>商品链接下降 TOP 10</h2><label>排序<select v-model="metric" aria-label="下降排序"><option value="amount">下降金额</option><option value="percent">下降比例</option></select></label><button :disabled="loading || !eligible" @click="load">刷新下降排行</button></div>
    <p class="note">选中今天时自动比较昨日与前日。金额为非取消订单商品行金额，已排除虚拟商品。</p>
    <p v-if="!eligible" role="status">请选择今天单日或已结束的日期范围。</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else-if="loading">正在读取下降排行…</p>
    <template v-else-if="data">
      <p class="note">观察期 {{ data.filters?.date_from }} — {{ data.filters?.date_to }} · 对比期 {{ data.filters?.previous_from }} — {{ data.filters?.previous_to }} · {{ filters.currency }}</p>
      <p v-for="notice in data.notices || []" :key="notice" class="note">{{ notice }}</p>
      <p v-if="!data.rows?.length">暂无满足比较条件的下降商品。</p>
      <div v-else class="table-scroll"><table><thead><tr><th>店铺／商品链接</th><th>销量（本期 / 前期）</th><th>本期金额</th><th>前期金额</th><th>下降金额</th><th>变化比例</th><th>原因详情</th></tr></thead><tbody>
        <tr v-for="row in data.rows" :key="`${row.store_id}:${row.source_currency}:${row.product_id}`"><td><img v-if="row.platform_image_url" :src="row.platform_image_url" width="38" height="38" loading="lazy" referrerpolicy="no-referrer" style="float:left;margin-right:10px;border-radius:5px;object-fit:contain" alt="" @error="hideImage"><strong>{{ row.product_name || row.product_id }}</strong><small>{{ row.store_name }} · {{ row.country === 'RU' ? '俄罗斯 · RU' : row.country }} · {{ row.product_id }} · 原币 {{ row.source_currency }}</small></td><td>{{ row.units }} / {{ row.previous_units }}</td><td>{{ money(row.sales_amount) }}</td><td>{{ money(row.previous_sales_amount) }}</td><td>{{ money(row.decline_amount) }}</td><td>{{ money(row.change_percent) }}%<small v-if="row.diagnosis" style="color:#ffab91">昨日降幅超 30%</small></td><td><button @click="openSelected(row)">查看依据</button><button v-if="canDrill" @click="drill(row)">工作台精确核查</button></td></tr>
      </tbody></table></div>
      <section v-if="selected" class="reason" aria-label="下降原因详情"><div class="heading"><h3>{{ selected.product_name || selected.product_id }}</h3><button @click="closeDetails()">关闭详情</button></div>
        <p>{{ selected.store_name }} · {{ selected.country === 'RU' ? '俄罗斯 · RU' : selected.country }} · {{ filters.currency }} · {{ data.filters?.date_from }} — {{ data.filters?.date_to }}</p>
        <p v-if="selected.diagnosis">{{ selected.diagnosis.title }}</p><p v-else>当前仅展示周期下降事实，未触发昨日单日下降超过30%的诊断规则。</p>
        <p>本期 {{ money(selected.sales_amount) }}，前期 {{ money(selected.previous_sales_amount) }}，变化 {{ money(selected.change_percent) }}%。</p>
        <p>商品销量 {{ selected.units }} 件，前期 {{ selected.previous_units }} 件，变化 {{ selected.units - selected.previous_units }} 件。本期下单 {{ selected.order_count }} 单。</p>
        <p v-if="pending" role="status">正在查询库存和店铺广告…</p>
        <p v-else-if="detailError">{{ detailError }}</p>
        <template v-else-if="facts">
          <p v-if="facts.closing_stock?.length">两期末日可用库存（店铺当地时间）<br>
            <span v-for="point in facts.closing_stock" :key="point.day">{{ point.day }} · {{ point.qty == null ? '暂无有效记录' : point.qty + ' 件' }}{{ point.partial && point.qty != null ? '（部分已知）' : '' }}<br></span>
            <small>按关联 SKU 和授权仓库汇总当日最后记录，仅反映采集时点，不能据此判断全天缺货。</small>
          </p>
          <p>当前可用库存 {{ facts.stock == null ? '暂无有效数据' : facts.stock + ' 件' }}{{ facts.stock_partial && facts.stock != null ? '（部分已知）' : '' }} · 两期销售关联的已映射 SKU，按站点共享仓汇总，仅限 24 小时内快照。</p>
          <p>本期整店广告花费 {{ facts.spend == null ? '暂无可见数据' : money(facts.spend) + ' ' + filters.currency }} · 整店 ROI {{ facts.roi == null ? '暂无可计算数据' : money(facts.roi) + ' 倍' }}</p>
          <template v-if="facts.item_ads">
            <p v-if="!facts.item_ads.length">本期暂无可见的 Shopee 商品广告数据。</p>
            <p v-for="ad in facts.item_ads" :key="ad.campaign">
              Shopee 商品广告 · 计划 {{ ad.campaign }} · 曝光 {{ ad.impression ?? '暂无' }} 次 · 点击 {{ ad.clicks ?? '暂无' }} 次
              · 花费 {{ ad.expense == null ? '暂无' : money(ad.expense) + ' ' + filters.currency }}
              · 直接订单 {{ ad.direct_order ?? '暂无' }} 单 · 直接转化率 {{ ad.direct_cr == null ? '暂无' : money(ad.direct_cr) + '%' }}
              · 直接 ROI {{ ad.direct_roi == null ? '暂无' : money(ad.direct_roi) + ' 倍' }}
            </p>
          </template>
          <p v-if="facts.traffic">TikTok 本期商品流量 · 曝光人数 {{ facts.traffic.reach ?? '暂无数据' }} · 点击人数 {{ facts.traffic.clicks ?? '暂无数据' }} · 点击下单率 {{ facts.traffic.rate == null ? '暂无数据' : money(Number(facts.traffic.rate) * 100) + '%' }}</p>
          <small v-else-if="'traffic' in facts">本期暂无可见的 TikTok 商品流量数据。</small>
          <small>广告按原币对应的整店已入库数据估算，可能有在途数据。当前库存和整店广告仅作参考，无法据此确定下降原因。</small>
        </template>
        <small>仍需核查商品访客 UV、访客转化率、促销和价格变化。</small>
      </section>
    </template>
  </section>
</template>
<script setup lang="ts">
import { computed, nextTick, ref, watch, onBeforeUnmount } from 'vue';
import { useRouter } from 'vue-router';
import { useAuthStore } from '../../stores/auth';
import { canAccessPath } from '../../router/menu';
import { fetchBoardDeclines } from '../../api/realtimeBoard';
type Row = Record<string, any>;
const props = defineProps<{ filters: Row }>();
const router = useRouter(), auth = useAuthStore();
const canDrill = computed(() => canAccessPath(auth.currentUser, '/sales-management/skus') && canAccessPath(auth.currentUser, '/sales-management/overview'));
const metric = ref(props.filters.metric === 'percent' ? 'percent' : 'amount'), data = ref<Row | null>(null), selected = ref<Row | null>(null), loading = ref(false), error = ref('');
let generation = 0, alive = true, controller: AbortController | null = null;
const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
const eligible = computed(() => Boolean(props.filters.currency && props.filters.date_from && props.filters.date_to && (props.filters.date_to < today() || (props.filters.date_to === today() && props.filters.date_from === today()))));
const money = (value: any) => value == null || value === '' || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
function drill(row: Row) {
  if (!canDrill.value || !row.store_id || !row.product_id || !row.currency) return;
  router.push({ path: '/sales-management/overview', query: {
    view: 'operations', date_from: data.value?.filters.date_from, date_to: data.value?.filters.date_to,
    platform: props.filters.platform || '', region: props.filters.region || '', store_id: String(row.store_id),
    currency: row.source_currency, product_id: String(row.product_id), return_view: 'declines',
    return_date_from: props.filters.date_from, return_date_to: props.filters.date_to,
    return_platform: props.filters.platform || '', return_region: props.filters.region || '',
    return_store_id: props.filters.store_id || '', ...(props.filters.store_ids ? { return_store_ids: props.filters.store_ids } : {}), return_currency: props.filters.currency || '', return_metric: metric.value
  } });
}
const facts = ref<Row | null>(null), pending = ref(false), detailError = ref('');
let details: AbortController | null = null;
function hideImage(event: Event) { (event.target as HTMLImageElement).hidden = true; }
function closeDetails() {
  details?.abort(); details = null; selected.value = null; facts.value = null; pending.value = false; detailError.value = '';
}
async function openSelected(row: Row) {
  closeDetails(); selected.value = row; pending.value = true;
  const ac = new AbortController(); details = ac;
  await nextTick();
  if (details !== ac) return;
  document.querySelector('.declines .reason')?.scrollIntoView({block:'nearest'});
  try {
    const result = await fetchBoardDeclines({ ...props.filters, date_from:data.value?.filters.date_from, date_to:data.value?.filters.date_to,
      store_ids: undefined, store_id: String(row.store_id), metric:metric.value, evidence_product:row.product_id, source_currency:row.source_currency }, ac.signal);
    if (details !== ac) return;
    facts.value = result?.data?.rows?.[0]?.evidence;
    if (!facts.value) detailError.value = '暂无补充依据，请刷新排行后重试。';
  } catch { if (details === ac) detailError.value = '库存或广告查询暂不可用，请稍后重试。'; }
  finally { if (details === ac) pending.value = false; }
}
async function load() {
  const id = ++generation; controller?.abort(); data.value = null; closeDetails(); error.value = ''; loading.value = false;
  if (!eligible.value || !alive) return;
  controller = new AbortController(); loading.value = true;
  try {
    const signal = controller.signal;
    const query = { ...props.filters, metric: metric.value };
    const response = await fetchBoardDeclines(query, signal).catch(async failure => {
      if (failure?.code !== 'ECONNABORTED' && !/timeout/i.test(failure?.message || '')) throw failure;
      await new Promise(resolve => setTimeout(resolve, 1200));
      if (signal.aborted || !alive || id !== generation) throw failure;
      return fetchBoardDeclines(query, signal);
    });
    if (!alive || id !== generation) return;
    if (!response?.success) throw new Error(response?.message || '下降排行暂不可用');
    data.value = response.data;
  } catch (failure: any) { if (alive && id === generation) error.value = /timeout/i.test(failure?.message || '') ? '下降排行查询超时，请点击“刷新下降排行”重试。' : failure?.message || '下降排行暂不可用'; }
  finally { if (alive && id === generation) loading.value = false; }
}
watch(() => JSON.stringify([props.filters, metric.value]), load, { immediate: true });
watch(() => props.filters.metric, value => { if (value === 'amount' || value === 'percent') metric.value = value; });
onBeforeUnmount(() => { alive = false; closeDetails(); ++generation; controller?.abort(); });
</script>
<style scoped>
.declines{grid-column:1 / -1;border:1px solid #344359;border-radius:8px;background:#131f31;padding:20px;min-width:0}.heading{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.heading h2,.heading h3{margin:0;margin-right:auto;font-size:16px}.heading label{display:flex;gap:8px;align-items:center;font-size:12px}button,select{background:#1b293d;color:#eaf0fa;border:1px solid #344359;border-radius:5px;padding:7px 10px;cursor:pointer}button:disabled{opacity:.5;cursor:default}button:focus-visible,select:focus-visible{outline:2px solid #55d6be;outline-offset:3px}.note,small{font-size:11px;color:#a8bedb;line-height:1.7}.table-scroll{overflow:auto}table{width:100%;border-collapse:collapse;font-size:12px}th,td{padding:12px;border-top:1px solid #344359;text-align:right;white-space:nowrap}td:first-child,th:first-child{text-align:left}strong{display:block;max-width:320px;overflow:hidden;text-overflow:ellipsis}small{display:block}th{font-weight:400;color:#a8bedb}.reason{padding:18px;margin-top:18px;border:1px solid #506277;border-radius:6px;font-size:13px;line-height:1.7}@media(max-width:700px){.declines{padding:14px}strong{max-width:180px}}
</style>
