<template>
  <section ref="screen" class="realtime-board" :aria-busy="loading || salesPending">
    <header class="board-header">
      <div><span class="eyebrow">SALES COMMAND CENTER</span><h1>实时数据大屏</h1></div>
      <div class="header-actions"><span class="period-label">{{ applied.date_from }} — {{ applied.date_to }}</span><button :disabled="loading" @click="load">刷新</button><button @click="toggleFullscreen">{{ fullscreen ? '退出全屏' : '全屏展示' }}</button></div>
    </header>
    <form class="board-filters" @submit.prevent="apply">
      <label>平台<select v-model="draft.platform" @change="selectedShopIds = []; draft.region = ''"><option value="">全部平台</option><option v-for="item in platforms" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
      <label>国家／站点<select v-model="draft.region" aria-label="国家／站点" @change="selectedShopIds = []"><option value="">全部授权国家</option><option v-for="item in countries" :key="item" :value="item">{{ countryLabel(item) }}</option></select></label>
      <div class="store-filter"><span>店铺</span><details><summary>{{ selectedShopIds.length ? `已选 ${selectedShopIds.length} 家店铺` : '全部授权店铺' }}</summary><div class="store-options"><button type="button" @click="selectedShopIds = []">清除选择（全部授权店铺）</button><label v-for="item in stores" :key="item.value"><input type="checkbox" :checked="selectedShopIds.includes(String(item.value))" @change="toggleShop(String(item.value), $event)" />{{ item.label }}</label></div></details></div>
      <div role="group" aria-label="日期范围" class="board-period">日期范围
        <el-date-picker v-model="boardPeriod" type="daterange" value-format="YYYY-MM-DD"
          format="YYYY/MM/DD" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期"
          :clearable="false" :teleported="false" popper-class="board-date-popup" style="max-width:100%;width:265px" />
      </div>
      <button class="primary" :disabled="loading && sameFilters">查看</button>
      <span class="filter-spacer" />
      <label>币种<select v-model="currency" @change="changeDisplayCurrency"><option v-if="!groups.length" value="">—</option><option v-for="code in displayCurrencyOptions" :key="code" :value="code">{{ code }}</option></select></label>
    </form>
    <div v-if="error" role="alert" class="board-notice">{{ error }}</div>
    <div v-if="filterError" class="board-notice"><span role="alert">{{ filterError }}</span> <button type="button" :disabled="filterLoading" @click="loadFilters">{{ filterLoading ? '重试中…' : '重试店铺筛选' }}</button></div>
    <div v-for="(notice, index) in notices" :key="index" class="board-notice">{{ typeof notice === 'string' ? notice : notice.message }}</div>
    <div v-if="inventoryError" class="board-notice" role="status">
      库存暂未加载。
      <button v-if="inventoryError" type="button" @click="retryInventory">重试库存</button>
    </div>
    <div v-if="!current && !error && (loading || salesPending)" class="board-grid board-frame" aria-hidden="true">
      <article class="board-panel cny-summary cny-grid"><h2>人民币汇总</h2><div class="frame-summary"><i v-for="n in 3" :key="n"/></div></article>
      <div class="kpi-grid center-kpis"><article v-for="item in metrics" :key="item.label" class="kpi"><span>{{ item.label }}</span><i/></article></div>
      <article class="board-panel trend-panel center-panel"><h2>销售趋势</h2><div class="frame-plot"/></article>
      <article v-if="applied.date_from === today() && applied.date_to === applied.date_from" class="board-panel recent-panel center-panel"><h2>近 7 日趋势（截至昨日）</h2><div class="frame-plot"/></article>
      <article class="board-panel ad-panel right-panel"><h2>广告表现</h2><i v-for="n in 6" :key="n"/></article>
      <article class="board-panel store-panel left-panel"><h2>店铺占比与全量排行</h2><i v-for="n in 10" :key="n"/></article>
      <article class="board-panel product-panel center-panel"><h2>{{ showDeclines ? '下降异常' : '商品排行 TOP 10' }}</h2><i v-for="n in 5" :key="n"/></article>
    </div>
    <template v-else-if="current">
      <div class="board-grid"><article v-if="data?.cny_summary" class="board-panel cny-summary cny-grid"><div class="panel-heading"><h2>人民币汇总</h2><span>原币明细不变 · CNY</span></div><dl><div><dt>销售额</dt><dd>{{ data.cny_summary.sales_amount == null ? '—' : `${money(data.cny_summary.sales_amount)} CNY` }}</dd></div><div><dt>广告消耗</dt><dd>{{ data.cny_summary.ad_spend == null ? '—' : `${money(data.cny_summary.ad_spend)} CNY` }}</dd></div><div><dt>汇总 ROI</dt><dd>{{ data.cny_summary.roi == null ? '—' : `${money(data.cny_summary.roi)} 倍` }}</dd></div></dl><p class="dimension-note">ROI 分子：{{ data.cny_summary.roi_sales_scope }}。参考汇率日期：{{ data.cny_summary.rate_dates.join('、') || '暂无' }}。<span v-if="data.cny_summary.ad_partial">广告数据有在途，后续同步可能更新。</span><span v-if="data.cny_summary.excluded_currencies.length">未换算币种：{{ data.cny_summary.excluded_currencies.join('、') }}</span></p></article>
      <div class="kpi-grid center-kpis">
        <article v-for="metric in metrics" :key="metric.label" class="kpi" :class="{ accent: metric.accent }"><span>{{ metric.label }}</span><strong>{{ metric.value }}<small v-if="metric.unit">{{ metric.unit }}</small></strong><p>{{ metric.description }}</p></article>
      </div>
      <div v-if="canDeclines" class="product-dimensions" role="group" aria-label="排行视图"><button :aria-pressed="!showDeclines" @click="showDeclines = false">销售贡献</button><button :aria-pressed="showDeclines" @click="showDeclines = true">下降异常</button></div>
        <article class="board-panel trend-panel center-panel"><div class="panel-heading"><h2><el-icon aria-hidden="true"><TrendCharts /></el-icon> {{ hourlyTrend ? (trendMetric === 'sales_amount' ? '小时销售' : '小时订单') : (trendMetric === 'sales_amount' ? '销售趋势' : '订单趋势') }}</h2><div class="trend-switch"><button :aria-pressed="trendMetric === 'sales_amount'" @click="trendMetric = 'sales_amount'">销售额</button><button :aria-pressed="trendMetric === 'order_count'" @click="trendMetric = 'order_count'">订单量</button></div><span>{{ trendMetric === 'sales_amount' ? currency : '单' }} · {{ hourlyTrend ? '按小时（店铺当地时间）' : '按日' }}</span></div>
          <BoardHourlyTrend v-if="hourlyTrend" :advertising="current.hourly_advertising" :current="trend" :previous="current.previous_hourly_trend || []" :metric="trendMetric" :unit="trendMetric === 'sales_amount' ? currency : '单'" /><div v-else-if="!trend.length" class="board-empty">所选日期暂无销售趋势</div>
          <div v-else class="trend-chart"><div class="chart-ceiling">{{ trendMetric === 'sales_amount' ? money(trendMax) : number(trendMax) }}</div><svg viewBox="0 0 800 220" role="img" :aria-label="(hourlyTrend ? '按小时' : '按日') + (trendMetric === 'sales_amount' ? '销售额趋势' : '订单量趋势')"><defs><linearGradient id="board-area" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#55d6be" stop-opacity=".24"/><stop offset="100%" stop-color="#55d6be" stop-opacity="0"/></linearGradient></defs><path d="M 20 20 H 780 M 20 100 H 780 M 20 200 H 780" stroke="#26354b" fill="none" stroke-dasharray="4 6"/><path :d="areaPath" fill="url(#board-area)"/><polyline :points="points" fill="none" stroke="#55d6be" stroke-width="3"/><circle v-for="(point, index) in chartPoints" :key="index" :cx="point.x" :cy="point.y" r="4" fill="#55d6be"><title>{{ trend[index].date }} · {{ trend[index][trendMetric] }} {{ trendMetric === 'sales_amount' ? currency : '单' }}</title></circle></svg><div class="chart-labels"><span>{{ hourlyTrend ? '00:00' : trend[0]?.date }}</span><span>{{ hourlyTrend ? '23:00' : trend.at(-1)?.date }}</span></div></div>
          <p v-if="current.trend_note" class="dimension-note">{{ current.trend_note }}</p><div class="trend-footer"><span>{{ trendMetric === 'sales_amount' ? '非取消销售额' : '订单总量（含取消订单）' }}</span><button v-if="canOrders" @click="drillOrders()">查看销售订单 ↗</button></div>
        </article>
        <article v-if="hourlyTrend && (!data?.history_deferred || current.recent_trend)" class="board-panel recent-panel center-panel"><div class="panel-heading"><h2><el-icon aria-hidden="true"><DataLine /></el-icon> 近 7 日趋势（截至昨日）</h2><span>{{ trendMetric === 'sales_amount' ? '销售额' : '订单量' }}</span></div><BoardRecentTrend :rows="current.recent_trend || []" :currency="currency" /><p class="dimension-note">{{ current.shipping_note || '按已拉取数据展示，有在途数据，后续同步后将更新。' }}</p></article>
        <article v-if="hourlyTrend && data?.history_deferred && !current.recent_trend" class="board-panel recent-panel center-panel" aria-busy="true"><h2>近 7 日趋势（截至昨日）</h2><div class="frame-plot"/></article>
        <article class="board-panel ad-panel right-panel"><div class="panel-heading"><h2><el-icon aria-hidden="true"><Promotion /></el-icon> 广告表现</h2><span>ROI 优先 · 同范围费率</span></div><p class="ad-collection-note" role="note">广告合计按查询业务日期汇总已入库费用。TikTok 当前 T+1 采集；未入库部分不计入当日合计，花费及 ROI 为暂估，补采后更新，不使用昨日费用补今日。</p><BoardAdvertisingPlatforms :rows="current.advertising_platforms || []" :currency="currency" /><div class="ad-focus"><div class="ad-ring roi-ring"><strong>{{ finite(current.store_roi) ? roiDisplay(current.store_roi, current.ad_spend, current.ad_reason) : '—' }}</strong><small>整店 ROI</small></div><p>{{ current.ad_rate_platform_scope || '已授权广告店铺' }}销售额 ÷ 广告消耗 <strong v-if="current.ad_status === 'estimated' || current.ad_status === 'provisional'" class="ad-estimate-badge">暂估</strong></p><span>{{ current.ad_reason || '广告与销售按同一查询范围计算' }}</span><p v-if="!finite(current.store_roi)" class="roi-explanation">{{ roiDisplay(current.store_roi, current.ad_spend, current.ad_reason) }}</p></div><p class="ad-detail">费率销售额：{{ money(current.ad_rate_sales_amount) }} {{ currency }} · {{ current.ad_rate_platform_scope || 'Shopee 授权店铺' }}</p><p v-if="current.ad_status === 'estimated' || current.ad_status === 'provisional'" class="ad-focus">暂估：有在途数据，后续同步后将更新。</p><div class="ad-detail"><span>广告消耗</span><strong>{{ adSpendValue(current.ad_spend, current.ad_reason) }} <span v-if="current.ad_spend != null">{{ currency }}</span></strong></div><div class="ad-detail"><span>广告点击量<small>已授权 Shopee 店铺 · {{ current.ad_clicks_partial ? '当前已入库，部分数据' : '当前已入库' }}</small></span><strong>{{ current.ad_clicks == null ? '暂无已入库点击数据' : number(current.ad_clicks) }}</strong></div><div class="ad-detail"><span>整店ROI <small>对应广告店铺销售额 ÷ 广告花费</small></span><strong>{{ roiDisplay(current.store_roi, current.ad_spend, current.ad_reason) }}</strong></div><button v-if="canAds && current.ad_store_ids?.length" class="text-action" @click="drillAds">查看广告明细 ↗</button></article>
        <article class="board-panel store-panel left-panel"><div class="panel-heading"><h2><el-icon aria-hidden="true"><Shop /></el-icon> 店铺占比与全量排行（{{ storeRanking.length }} 家）</h2><select v-model="storeMetric" aria-label="店铺排行指标"><option value="sales_amount">销售额</option><option value="order_count">订单量（含取消）</option><option value="units_sold">商品销量</option></select></div><div v-if="!storeRanking.length" class="board-empty">暂无店铺销售数据</div><div v-else class="store-share-layout"><div class="store-donut-area"><svg class="store-donut" viewBox="0 0 120 120" role="img" :aria-label="storeDonutLabel"><circle class="donut-track" cx="60" cy="60" r="45"/><circle v-for="slice in storeSlices" :key="slice.key" class="donut-slice" :class="{ selected: selectedStoreKey === slice.key }" cx="60" cy="60" r="45" :stroke="slice.color" :stroke-dasharray="`${slice.length} ${donutCircumference - slice.length}`" :stroke-dashoffset="-slice.offset" @mouseenter="selectedStoreKey = slice.key" @focus="selectedStoreKey = slice.key"/></svg><div class="donut-center"><strong>{{ selectedStore?.name || (storeDenominator > 0 ? (selectedStoreKey === 'other' ? '其他店铺' : '全部店铺') : '暂无占比') }}</strong><b>{{ selectedStore ? storeValue(selectedStore.row) : storeDenominator > 0 ? storeValue({ [storeMetric]: selectedStoreKey === 'other' ? storeOtherValue : storeDenominator }) : '—' }}</b><small>{{ storeMetric === 'sales_amount' ? currency : storeMetric === 'units_sold' ? '件' : '单' }}</small></div><p class="dimension-note">TOP 9 店铺占当前范围：{{ storeChartValid ? `${(storeTopSum / storeDenominator * 100).toFixed(1)}%` : '无法计算（范围包含净额调整）' }}。负值保留在排行中，不计入环图面积。</p></div><ol class="store-ranking"><li v-for="(row, index) in storeRanking" :key="row.store_id" :class="{ active: selectedStoreKey === storeSelectionKey(row, index) }" @mouseenter="selectedStoreKey = storeSelectionKey(row, index)"><div class="rank-number">{{ String(index + 1).padStart(2, '0') }}</div><button class="store-swatch" :style="{ '--slice-color': index < 9 ? storeColor(index) : '#52647c' }" :aria-label="`选择${row.store_name || '未命名店铺'}`" @focus="selectedStoreKey = storeSelectionKey(row, index)" @click="selectedStoreKey = storeSelectionKey(row, index)"></button><div class="store-detail"><div><button :disabled="!canOrders" @click="drillOrders({ store_id: row.store_id })">{{ row.store_name || '未命名店铺' }}<small class="country-label">{{ countryLabel(row.country_code) }}</small></button><strong>{{ storeValue(row) }} <span class="store-roi" :title="row.roi_reason || '暂无已拉取广告数据或无查看权限'">ROI {{ finite(row.store_roi) ? Number(row.store_roi).toFixed(2) + ' 倍' : '—' }}</span> <span class="store-share">{{ storeShare(row) }}</span></strong></div></div></li></ol></div></article>
        <BoardDeclines v-if="showDeclines &amp;&amp; canDeclines" :filters="{ ...applied, currency, metric: declinesMetric }" />
        <article v-else class="board-panel product-panel center-panel"><div class="panel-heading"><h2><el-icon aria-hidden="true"><Goods /></el-icon> 商品排行 TOP 10</h2><select v-model="skuMetric" aria-label="商品排行指标"><option value="sales_amount">销售额</option><option value="units_sold">销量</option></select><span>{{ productDimensionLabel }}</span></div><div class="product-dimensions" role="group" aria-label="商品排行维度"><button v-for="dimension in productDimensions" :key="dimension.value" :aria-pressed="productDimension === dimension.value" @click="productDimension = dimension.value">{{ dimension.label }}</button></div><p v-if="productDimension !== 'category'" class="dimension-note">{{ productDimensionNote }}</p><p v-if="productDimension !== 'category' && current.product_mapping_note" class="dimension-note">{{ current.product_mapping_note }}</p><div v-if="!skuRanking.length" class="board-empty">暂无商品销售数据</div><div v-else class="product-table" :class="{ 'spu-table': productDimension === 'product_spu' }"><table><thead><tr><th title="榜单名次、商品图片、名称、店铺和商品编码">排名／商品／店铺／编码</th><th title="当前查询范围内的销售件数">销量</th><th :title="`当前币种 ${currency} 的销售金额`">销售额 {{ currency }}</th><th v-if="productDimension.startsWith('store_')" title="销售额除以销量得出的平均成交单价">平均价 {{ currency }}</th><th v-if="productDimension !== 'store_spu' && productDimension !== 'store_sku'" title="匹配系统SKU的当前共享可售库存；未知库存保持空值">可用库存</th><th v-if="productDimension !== 'store_spu' && productDimension !== 'store_sku'" title="匹配商品的共享仓在途数量；未取得时显示未知">在途库存</th><template v-if="productDimension === 'product_spu'"><th v-for="col in spuColumns" :key="col.key" :title="col.tip">{{ col.name }}</th></template></tr></thead><tbody><tr v-for="(row, index) in skuRanking" :key="row.key || row.sku"><td><span class="product-rank">{{ index + 1 }}</span><template v-if="productDimension !== 'category'"><el-image v-if="row.platform_image_url" :src="row.platform_image_url" :preview-src-list="[row.platform_image_url]" preview-teleported fit="contain" class="board-product-image"><template #error><span class="board-image-empty">暂无图片</span></template></el-image><span v-else class="board-image-empty">暂无图片</span></template><button :disabled="!canDrillProduct(row)" @click="drillProduct(row)"><strong :title="row.name || row.code || row.sku || '未关联商品'">{{ row.name || row.code || row.sku || '未关联商品' }}</strong><small title="商品编码">编码：{{ row.code || row.sku || '未提供' }}</small><small title="所属销售店铺">店铺：{{ row.store_name || '汇总店铺' }}</small></button><div v-if="row.mapping_status === 'unmapped' && row.store_id" class="mapping-source"><small>{{ row.platform_name }} · {{ row.store_name }} · 平台商品ID {{ row.platform_product_id || '未提供' }}<template v-if="productDimension !== 'product_spu'"> · SKU {{ row.platform_variant_id || row.platform_sku || '未提供' }}</template></small><button v-if="canMapping" @click="openMapping(row)">待映射 · 补全映射 ↗</button><small v-else>待映射</small></div></td><td>{{ number(row.units_sold) }}</td><td>{{ money(row.sales_amount) }}</td><td v-if="productDimension.startsWith('store_')" :title="row.units_sold ? '销售额 ÷ 销量' : '销量不可用，平均价未知'">{{ Number(row.units_sold) > 0 && Number.isFinite(Number(row.sales_amount)) ? money(Number(row.sales_amount) / Number(row.units_sold)) : '—' }}</td><td v-if="productDimension !== 'store_spu' && productDimension !== 'store_sku'" class="inventory-quantity" :title="inventoryTitle(row)">{{ row.inventory?.available_qty == null ? '—' : number(row.inventory.available_qty) }}<small v-if="row.inventory?.available_qty == null">{{ row.mapping_reason || row.inventory?.label }}</small><small v-if="finite(row.inventory?.available_qty)">共享库存</small><small v-if="row.inventory?.partial">部分 SKU 库存未取得，当前为已取得合计</small><small v-for="part in row.inventory?.country_breakdown || []" :key="part.country">{{ countryLabel(part.country) }}：{{ number(part.available_qty) }}</small></td><td v-if="productDimension !== 'store_spu' && productDimension !== 'store_sku'" class="inventory-transit" :title="row.inventory?.in_transit_qty == null ? '在途库存未取得' : row.inventory?.transit_partial ? '部分 SKU 在途库存未取得，当前为已取得合计' : '已取得在途库存合计'">{{ row.inventory?.in_transit_qty == null ? '—' : number(row.inventory.in_transit_qty) }}<small v-if="row.inventory?.in_transit_qty == null">未取得</small><small v-else-if="row.inventory?.transit_partial">部分取得</small></td><template v-if="productDimension === 'product_spu'"><td v-for="col in spuColumns" :key="col.key" :title="col.tip">{{ spuValue(row.inventory?.spu_metrics, col) }}<small v-if="['shortage_pct', 'sellable_days'].includes(col.key) && row.inventory?.spu_metrics && row.inventory.spu_metrics.stock_known !== row.inventory.spu_metrics.stock_count">{{ col.key === 'sellable_days' && row.inventory.spu_metrics.matched_days != null ? '部分估算' : '已知' }} {{ row.inventory.spu_metrics.stock_known }}/{{ row.inventory.spu_metrics.stock_count }}</small><small v-if="col.key === 'production_qty' && row.inventory?.spu_metrics?.production_known > 0 && row.inventory.spu_metrics.production_known < row.inventory.spu_metrics.stock_count">部分合计 {{ row.inventory.spu_metrics.production_known }}/{{ row.inventory.spu_metrics.stock_count }}</small></td></template></tr></tbody></table></div></article>
      </div>
    </template>
    <div v-else-if="!loading && !salesPending && !inventoryLoading && !error" class="board-empty">所选范围暂无销售数据，请调整日期或店铺。</div>
    <p class="dimension-note">仓发统计：近 7 日已发货订单按已汇入的仓库实际发货记录展示。</p><footer class="board-footnote">销售金额采用非取消订单口径。不同币种分开展示；广告费率不代表利润回报。库存为当前已匹配仓共享快照，不表示店铺独占。{{ productDimension === 'category' ? '' : (current?.product_classification_note || data?.product_classification_note || '') }}</footer>
  </section>
</template>

<script setup lang="ts">
import { ElDatePicker } from "element-plus";
import BoardAdvertisingPlatforms from './BoardAdvertisingPlatforms.vue';
import BoardHourlyTrend from './BoardHourlyTrend.vue';
import BoardRecentTrend from './BoardRecentTrend.vue';
import { Shop, TrendCharts, Goods, DataLine, Promotion } from '@element-plus/icons-vue';
import { computed, defineAsyncComponent, onMounted, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { fetchRealtimeBoard, fetchBoardFilters } from '../../api/realtimeBoard';
import { useAuthStore } from '../../stores/auth';
import { canAccessPath } from '../../router/menu';

type Row = Record<string, any>;
const auth = useAuthStore(), router = useRouter(), route = useRoute();
const screen = ref<HTMLElement | null>(null), fullscreen = ref(false);
const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
const validIsoDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(`${value}T00:00:00Z`).toISOString().slice(0, 10) === value;
const draft = reactive({ platform: '', store_id: '', store_ids: '', region: '', date_from: today(), date_to: today() });
const boardPeriod = computed({
  get: () => [draft.date_from, draft.date_to] as [string, string],
  set: (range: [string, string] | null) => {
    if (range?.length === 2) [draft.date_from, draft.date_to] = range;
  },
});

const selectedShopIds = computed({
  get: () => (draft.store_ids || draft.store_id).split(',').filter(Boolean),
  set: (ids: string[]) => { draft.store_ids = ids.join(','); draft.store_id = ''; },
});
function toggleShop(id: string, event: Event) {
  selectedShopIds.value = (event.target as HTMLInputElement).checked
    ? [...new Set([...selectedShopIds.value, id])]
    : selectedShopIds.value.filter(value => value !== id);
}
const applied = ref({ ...draft }), data = shallowRef<Row | null>(null), currency = ref('CNY');
const declinesMetric = ref('amount');
const invalidBoardRoute = ref(false);
function restoreBoardRoute() {
  const q = route.query;
  invalidBoardRoute.value = false;
  if (q.view !== 'declines') {
    if (q.view !== undefined || Object.keys(q).length) { invalidBoardRoute.value = true; error.value = '返回的大屏筛选参数无效，请重新设置查询范围。'; return false; }
    const defaults = { platform: '', store_id: '', store_ids: '', region: '', date_from: today(), date_to: today() };
    Object.assign(draft, defaults); applied.value = { ...defaults };
    currency.value = ''; declinesMetric.value = 'amount'; showDeclines.value = false;
    trendMetric.value = 'sales_amount'; storeMetric.value = 'sales_amount'; skuMetric.value = 'sales_amount';
    productDimension.value = 'product_sku'; error.value = '';
    return true;
  }
  const keys = ['date_from','date_to','store_id','store_ids','region','platform','currency','metric'];
  if (keys.some(key => q[key] !== undefined && typeof q[key] !== 'string')) { invalidBoardRoute.value = true; error.value = '返回的大屏筛选参数无效，请重新设置查询范围。'; return false; }
  const str = (value: any) => typeof value === 'string' ? value : '';
  const from = str(q.date_from), to = str(q.date_to), store = str(q.store_id), region = str(q.region), platform = str(q.platform), cur = str(q.currency);
  const dateOk = validIsoDate(from) && validIsoDate(to) && from <= to && (to < today() || (from === to && to === today())) && (Date.parse(to) - Date.parse(from)) / 86400000 < 31;
  if (!dateOk || (store && (!/^\d{1,19}$/.test(store) || Number(store) < 1)) || (region && !/^[a-z]{2,3}$/i.test(region)) || (platform && !/^[a-z0-9_-]{1,32}$/i.test(platform)) || (cur && !/^[a-z0-9]{1,8}$/i.test(cur)) || (str(q.metric) && !['amount','percent'].includes(str(q.metric)))) { invalidBoardRoute.value = true; error.value = '返回的大屏筛选参数无效，请重新设置查询范围。'; return false; }
  Object.assign(draft, { date_from: from, date_to: to, store_id: store, store_ids: str(q.store_ids), region: region.toUpperCase(), platform: platform.toLowerCase() });
  applied.value = { ...draft }; currency.value = cur.toUpperCase(); showDeclines.value = true;
  declinesMetric.value = str(q.metric) || 'amount';
  return true;
}
const trendMetric = ref('sales_amount');
const showDeclines = ref(false);
const BoardDeclines = defineAsyncComponent(() => import('./BoardDeclines.vue'));
const canDeclines = computed(() => canAccessPath(auth.currentUser, '/sales-management/skus'));
const storeMetric = ref('sales_amount'), skuMetric = ref('sales_amount');
const selectedStoreKey = ref('');
const productDimensions = [
  { value: 'store_spu', label: '店铺SPU' }, { value: 'store_sku', label: '店铺SKU' },
  { value: 'product_spu', label: '商品SPU' }, { value: 'product_sku', label: '商品SKU' },
  { value: 'category', label: '商品分类' }
];
const productDimension = ref('product_sku');
const productDimensionLabel = computed(() => productDimensions.find(item => item.value === productDimension.value)?.label || '');
const productDimensionNote = computed(() => ({
  store_spu: '按店铺与平台商品汇总，同一商品在不同店铺分开统计。',
  store_sku: '按店铺与平台规格汇总；库存为匹配系统SKU的共享仓库存。',
  product_spu: '按系统SPU合并已映射的店铺销售；未映射数据单列。',
  product_sku: '按系统SKU合并已映射的店铺销售；未映射数据单列。',
  category: '仅展示已映射商品对应的系统分类，未映射商品不计入分类排行。'
} as Record<string, string>)[productDimension.value]);
const hourlyTrend = computed(() => current.value?.trend_granularity === 'hour');
const loading = ref(false), error = ref(''), filterError = ref(''), filterData = shallowRef<Row>({});
let controller: AbortController | null = null, timer: ReturnType<typeof setTimeout> | null = null, inventoryRetryTimer: ReturnType<typeof setTimeout> | null = null, inventoryExpiryTimer: ReturnType<typeof setTimeout> | null = null, generation = 0, alive = true;
const filterLoading = ref(false);
let filterController: AbortController | null = null;
const stockOnlyCategories = shallowRef<Row>({});
const groups = computed<Row[]>(() => {
  const salesGroups = data.value?.currency_groups || [];
  if (!data.value) return salesGroups;
  const salesCurrencies = new Set(salesGroups.map((group: Row) => group.currency));
  const stockGroups = Object.keys(stockOnlyCategories.value)
    .filter(code => !salesCurrencies.has(code))
    .map(code => ({ currency: code, inventory_only_group: true, sales_amount: 0,
      order_count: 0, valid_order_count: 0, units_sold: 0, product_rankings: {} }));
  return [...salesGroups, ...stockGroups];
});
const displayCurrencyOptions = computed<string[]>(() => data.value?.available_display_currencies || groups.value.map(group => group.currency));
function changeDisplayCurrency() {
  if (!data.value?.display_currency) return;
  ++generation;
  controller?.abort();
  loading.value = false;
  inventoryLoading.value = false;
  inventoryError.value = false;
  stopInventoryRetry(); clearInventory();
  data.value = null;
  void load();
}
const current = computed(() => groups.value.find(row => row.currency === currency.value));
const notices = computed(() => data.value?.notices || []);
const options = (values: any[]) => (values || []).map(item => typeof item === 'string' ? { value: item, label: item } : { ...item, value: item.value ?? item.id, label: item.label ?? item.name });
const platforms = computed(() => options(filterData.value.platforms));
const platformStores = computed(() => options(filterData.value.stores).filter(item => !draft.platform || !item.platform || item.platform === draft.platform));
const storeCountry = (item: Row) => String(item.country_code || item.region || '').trim().toUpperCase();
const countries = computed(() => [...new Set(platformStores.value.map(storeCountry).filter(Boolean))].sort());
const stores = computed(() => platformStores.value.filter(item => !draft.region || storeCountry(item) === draft.region));
const countryNames: Record<string, string> = { PH: '菲律宾', MY: '马来西亚', TH: '泰国', VN: '越南', SG: '新加坡', ID: '印度尼西亚', CN: '中国', TW: '中国台湾', US: '美国', GB: '英国', BR: '巴西', MX: '墨西哥', RU: '俄罗斯' };
const countryLabel = (code: string) => code ? `${countryNames[code] || code} · ${code}` : '国家未标注';
const canMapping = computed(() => canAccessPath(auth.currentUser, '/products/platform-details'));
function inventoryTitle(row: Row) {
  const stock = row.inventory;
  const warehouses = (stock?.warehouses || []).map((warehouse: Row) =>
    [warehouse.name, warehouse.available_qty == null ? '未取得' : number(warehouse.available_qty)].join(' '));
  return ['系统SKU共享库存', stock?.label, ...warehouses, stock?.coverage_reason].filter(Boolean).join(' · ');
}
function openBoardDetail(routerInstance: typeof router, target: Parameters<typeof router.resolve>[0]) {
  const url = new URL(routerInstance.resolve(target).href, window.location.href);
  if (url.origin !== window.location.origin) return;
  // Open synchronously so the new tab inherits the current session and tenant.
  const tab = window.open('about:blank', '_blank');
  if (!tab) {
    window.alert('浏览器拦截了详情页，请允许本站打开新标签页后重试。');
    return;
  }
  tab.opener = null;
  tab.location.replace(url.href);
}
function openMapping(row: Row) { if (canMapping.value) openBoardDetail(router, { path: '/products/platform-details', query: { store_id: String(row.store_id), ...(productDimension.value !== 'product_spu' && row.platform_variant_id ? { variant_id: row.platform_variant_id } : {}), search: row.platform_product_id || row.platform_sku || '' } }); }
const canOrders = computed(() => canAccessPath(auth.currentUser, '/sales-management/orders'));
const canAds = computed(() => canAccessPath(auth.currentUser, '/analytics/advertising-overview'));
const finite = (value: any) => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
const number = (value: any) => finite(value) ? Number(value).toLocaleString('zh-CN') : '—';
const money = (value: any) => finite(value) ? Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—';
const adSpendValue = (value: any, reason?: string) => value == null ? `广告花费尚未拉取${reason ? `：${reason}` : ''}` : money(value);
const roiDisplay = (value: any, spend: any, reason?: string) => finite(value) ? `${money(value)} 倍` : spend != null && Number(spend) === 0 ? '广告花费为0，无法计算ROI' : (reason || '数据拉取不全，暂无法计算');
const rate = (value: any) => finite(value) ? `${Number(value).toFixed(2)}%` : '—';
const metrics = computed(() => [
  { label: '非取消销售额', value: money(current.value?.sales_amount), unit: currency.value, description: '含运费、税费等以来源口径为准', accent: true },
  { label: '订单总量', value: number(current.value?.order_count), unit: '单', description: '当前查询范围内订单' },
  { label: '有效订单', value: number(current.value?.valid_order_count), unit: '单', description: '排除取消订单' },
  { label: '商品销量', value: number(current.value?.units_sold), unit: '件', description: '非取消订单商品件数' },
  { label: '客单价', value: Number(current.value?.valid_order_count) > 0 && finite(current.value?.sales_amount) ? money(Number(current.value?.sales_amount) / Number(current.value?.valid_order_count)) : '—', unit: currency.value, description: '非取消销售额 ÷ 有效订单数' },
  { label: '广告费率', value: rate(current.value?.ad_rate), description: current.value?.ad_reason || '广告消耗 / 非取消销售额', accent: true }
]);
const trend = computed<Row[]>(() => current.value?.trend || []);
const storeRanking = computed<Row[]>(() => current.value?.store_rankings?.[storeMetric.value === 'share' ? 'sales_amount' : storeMetric.value] || (storeMetric.value !== 'order_count' ? current.value?.store_ranking : []) || []);
const salesRanking = computed<Row[]>(() => {
  if (current.value?.product_rankings) return current.value.product_rankings[productDimension.value]?.[skuMetric.value] || [];
  if (productDimension.value !== 'product_sku') return [];
  return current.value?.sku_rankings?.[skuMetric.value] || (skuMetric.value === 'sales_amount' ? current.value?.sku_ranking : []) || [];
});
const inventoryByCurrency = shallowRef<Row>({});
const spuColumns = [
  {key:'active_daily', name:'动销日均', tip:'截至昨日近7天（北京时间），已同步非取消销量 ÷ 有销量的国家 SKU 日数，单位件'},
  {key:'weighted_days', name:'加权动销天数', tip:'近7天各国家 SKU 的动销天数按销量加权，单位天'},
  {key:'shortage_pct', name:'缺货 SKU 占比', tip:'可用库存不大于零的国家 SKU 数 ÷ 有完整库存的国家 SKU 数，未知不计入'},
  {key:'production_qty', name:'生产中库存', tip:'近24小时授权国家供应链记录中的生产未发货件数，部分记录只合计已知数量，缺失不补零'},
  {key:'sellable_days', name:'可销售天数', tip:'各国家 SKU 非负可用库存合计 ÷ 近7天已同步日均销量，部分库存时仅按库存已知的国家 SKU 及其对应销量估算，无对应销量不计算'},
];
function spuValue(metrics: Record<string, number> | undefined, col: typeof spuColumns[number]) {
  const value = metrics?.[col.key] ?? (col.key === 'sellable_days' ? metrics?.matched_days :
    col.key === 'production_qty' ? metrics?.known_production_qty : null);
  if (value == null || !Number.isFinite(value)) return '—';
  return col.key === 'production_qty' ? value.toLocaleString('zh-CN') : value.toFixed(2) + (col.key === 'shortage_pct' ? '%' : '');
}
const skuRanking = computed<Row[]>(() => {
  const dimension = current.value?.product_rankings ? productDimension.value : 'legacy';
  const inventory = inventoryByCurrency.value[currency.value]?.[dimension]?.[skuMetric.value];
  const salesRows = !inventory ? salesRanking.value : salesRanking.value.map(row => {
    const key = row.key ?? row.sku;
    const match = Object.hasOwn(inventory, key) ? inventory[key] : null;
    return match ? { ...row, inventory: match } : row;
  });
  if (dimension !== 'category') return salesRows;
  const extra = stockOnlyCategories.value[currency.value]?.[skuMetric.value] || [];
  const shown = new Set(salesRows.map(row => row.key));
  return [...salesRows, ...extra.filter((row: Row) => !shown.has(row.key))];
});
function canDrillProduct(row: Row) { return canOrders.value && Boolean(current.value?.product_rankings ? row.drill_internal_sku_id : row.sku); }
function drillProduct(row: Row) {
  if (!canDrillProduct(row)) return;
  if (current.value?.product_rankings) drillOrders({ internal_sku_id: row.drill_internal_sku_id, exclude_cancelled: 'true' });
  else drillOrders({ sku: row.sku });
}
const storeField = computed(() => storeMetric.value);
const storeDenominator = computed(() => { const value = Number(current.value?.[storeField.value]); return Number.isFinite(value) ? value : 0; });
const storeTopNine = computed(() => storeRanking.value.slice(0, 9));
const storeTopSum = computed(() => storeTopNine.value.reduce((sum, row) => sum + (Number.isFinite(Number(row[storeField.value])) ? Number(row[storeField.value]) : 0), 0));
const storeRemainder = computed(() => storeDenominator.value - storeTopSum.value);
const storeRemainderTolerance = computed(() => Number.EPSILON * Math.max(1, Math.abs(storeDenominator.value), Math.abs(storeTopSum.value)) * 10);
const storeOtherValue = computed(() => Math.abs(storeRemainder.value) <= storeRemainderTolerance.value ? 0 : storeRemainder.value);
const donutCircumference = 2 * Math.PI * 45;
const storeColor = (index: number) => ['#55d6be','#6d9ff2','#f5b65d','#d58cf0','#ef7e83','#70c6e7','#9bcf68','#f093bd','#9cacf7','#d0a56e'][index % 10];
const storeChartValid = computed(() => storeDenominator.value > 0 && storeTopSum.value > 0 && storeRemainder.value >= -storeRemainderTolerance.value && storeOtherValue.value >= 0 && !storeRanking.value.some(row => Number.isFinite(Number(row[storeField.value])) && Number(row[storeField.value]) < 0));
const storeSlices = computed(() => { let offset = 0; const entries = storeTopNine.value.map((row, index) => ({ key: String(row.store_id), value: Number(row[storeField.value]), color: storeColor(index) })).concat([{ key: 'other', value: storeOtherValue.value, color: '#52647c' }]); const positive = entries.filter(item => Number.isFinite(item.value) && item.value > 0 && storeChartValid.value); return positive.map(item => { const length = item.value / storeDenominator.value * donutCircumference; const slice = { ...item, length, offset }; offset += length; return slice; }); });
const storeSelectionKey = (row: Row, index: number) => index < 9 ? String(row.store_id) : 'other';
const selectedStore = computed(() => { const row = storeRanking.value.find(item => String(item.store_id) === selectedStoreKey.value); return row ? { name: row.store_name || '未命名店铺', row } : null; });
const storeDonutLabel = computed(() => `${storeMetric.value === 'sales_amount' ? '销售额' : storeMetric.value === 'units_sold' ? '商品销量' : '订单量'}占当前范围${storeDenominator.value > 0 ? storeDenominator.value : '不可计算'}`);
const storeValue = (row: Row) => storeMetric.value === 'sales_amount' ? `${money(row.sales_amount)} ${currency.value}` : storeMetric.value === 'units_sold' ? `${number(row.units_sold)} 件` : `${number(row.order_count)} 单`;
const storeShare = (row: Row) => storeDenominator.value > 0 && finite(row[storeField.value]) ? `${(Number(row[storeField.value]) / storeDenominator.value * 100).toFixed(2)}%` : '—';
const trendMax = computed(() => Math.max(1, ...trend.value.map(row => Number(row[trendMetric.value]) || 0)));
const chartPoints = computed(() => trend.value.map((row, index) => ({ x: hourlyTrend.value ? 20 + Number(row.date.slice(0, 2)) * 760 / 23 : trend.value.length === 1 ? 400 : 20 + index * 760 / (trend.value.length - 1), y: 200 - Math.max(0, Number(row[trendMetric.value]) || 0) * 180 / trendMax.value })));
const points = computed(() => chartPoints.value.map(p => `${p.x},${p.y}`).join(' '));
const areaPath = computed(() => chartPoints.value.length ? `M ${chartPoints.value[0].x} 200 L ${chartPoints.value.map(p => `${p.x} ${p.y}`).join(' L ')} L ${chartPoints.value.at(-1)?.x} 200 Z` : '');
function stopTimer() { if (timer) clearTimeout(timer); timer = null; }
function schedule(delay = 60000) { stopTimer(); if (alive && !document.hidden) timer = setTimeout(load, delay); }
function stopInventoryRetry() { if (inventoryRetryTimer) clearTimeout(inventoryRetryTimer); inventoryRetryTimer = null; }
function stopInventoryExpiry() { if (inventoryExpiryTimer) clearTimeout(inventoryExpiryTimer); inventoryExpiryTimer = null; }
function clearInventory() { stopInventoryExpiry(); inventoryExpiresAt = null; inventoryByCurrency.value = {}; stockOnlyCategories.value = {}; }
function clearScopeSnapshot() { stopHistoryRetry(); data.value = null; clearInventory(); salesPending.value = false; }
function scopeVersionChanged(response: Row) {
  const incoming = response?.data?.availability?.scope_version;
  if (incoming && data.value && incoming !== data.value.availability?.scope_version) {
    clearScopeSnapshot();
    return true;
  }
  return false;
}
const inventoryLoading = ref(false);
const inventoryError = ref(false);
const salesPending = ref(true);
const sameFilters = computed(() => Object.entries(draft).every(([key, value]) => applied.value[key as keyof typeof draft] === value));
let historyRetryTimer: ReturnType<typeof setTimeout> | null = null;
function stopHistoryRetry() { if (historyRetryTimer) clearTimeout(historyRetryTimer); historyRetryTimer = null; }
async function loadHistory(sequence: number, scope: Row, signal: AbortSignal) {
  try {
    const response = await fetchRealtimeBoard({ ...scope, defer_inventory: 1, trend_mode: 'only' }, signal);
    if (!alive || sequence !== generation || !data.value) return;
    if (scopeVersionChanged(response) || [401, 403].includes(response?.http_status)) {
      clearScopeSnapshot(); if (!document.hidden) void load(); return;
    }
    if (response.data?.availability?.state === 'warming') {
      stopHistoryRetry();
      historyRetryTimer = setTimeout(() => {
        historyRetryTimer = null;
        if (alive && sequence === generation && !document.hidden) void loadHistory(sequence, scope, signal);
      }, 2000);
      return;
    }
    if (!response.success) return;
    const history = new Map((response.data?.currency_groups || []).map((g: Row) => [g.currency, g]));
    data.value = { ...data.value, currency_groups: (data.value.currency_groups || []).map((g: Row) => {
      const h = history.get(g.currency) as Row | undefined;
      if (!h) return { ...g, previous_hourly_trend: [], recent_trend: [], shipping_note: undefined };
      const fields = ['previous_hourly_trend', 'recent_trend', 'shipping_note'];
      return { ...g, ...Object.fromEntries(fields.filter(k => k in h).map(k => [k, h[k]])) };
    }) };
  } catch (failure: any) {
    if (alive && sequence === generation && [401, 403].includes(failure.response?.status ?? failure.status)) clearScopeSnapshot();
    // The next normal refresh retries this section without a loading notice.
  }
}
let inventoryScope: Row = {};
let inventoryExpiresAt: number | null = null;

async function loadInventory(sequence: number, scope: Row, signal: AbortSignal) {
  inventoryScope = { ...scope };
  stopInventoryRetry();
  inventoryLoading.value = true;
  inventoryError.value = false;
  try {
    const response = await fetchRealtimeBoard({ ...scope, inventory_only: 1 }, signal, 40000);
    if (!alive || sequence !== generation) return;
    if (scopeVersionChanged(response)) {
      inventoryError.value = false;
      if (!document.hidden) void load();
      return;
    }
    if ([401, 403].includes(response?.http_status)) {
      data.value = null;
      error.value = response.message || '当前无法访问销售数据。';
      return;
    }
    if (response.data?.availability?.state === 'warming' && ![401,403].includes(response?.http_status)) {
      inventoryRetryTimer = setTimeout(() => {
        inventoryRetryTimer = null;
        if (alive && sequence === generation && !document.hidden) void loadInventory(sequence, scope, signal);
      }, 2000);
      return;
    }
    if (!response?.success) throw new Error('库存读取失败');
    if (!response.data?.inventory_only) throw new Error('库存响应格式不正确');
    const validUntil = response.data.availability?.valid_until;
    const expiresAt = validUntil ? Date.parse(validUntil) : null;
    if (expiresAt !== null && (!Number.isFinite(expiresAt) || expiresAt <= Date.now())) {
      clearInventory();
      inventoryError.value = true;
      return;
    }
    stopInventoryExpiry(); inventoryExpiresAt = expiresAt;
    inventoryByCurrency.value = response.data.inventory_by_currency || {};
    stockOnlyCategories.value = response.data.stock_only_categories || {};
    if (expiresAt !== null) inventoryExpiryTimer = setTimeout(() => {
      inventoryExpiryTimer = null;
      clearInventory();
      if (alive && !document.hidden && sequence === generation) void loadInventory(sequence, scope, signal);
    }, Math.max(0, expiresAt - Date.now()));
    if (!groups.value.some(group => group.currency === currency.value)) currency.value = groups.value[0]?.currency || '';
    if (current.value?.inventory_only_group) productDimension.value = 'category';
  } catch {
    if (alive && sequence === generation) inventoryError.value = true;
  } finally {
    if (alive && sequence === generation) inventoryLoading.value = false;
  }
}

function retryInventory() {
  if (!alive || document.hidden || loading.value || inventoryLoading.value || !controller) return;
  void loadInventory(generation, inventoryScope, controller.signal);
}

let coldPoll = 0;
async function load() {
  if (!alive || invalidBoardRoute.value || document.hidden || loading.value) return;
  stopTimer(); stopInventoryRetry(); stopHistoryRetry(); const sequence = ++generation;
  controller?.abort();
  controller = new AbortController();
  const scope = { ...applied.value, display_currency: currency.value || 'CNY' };
  inventoryLoading.value = false;
  inventoryError.value = false;
  loading.value = true;
  let nextDelay = 60000;
  try {
    const response = await fetchRealtimeBoard({ ...scope, defer_inventory: 1, ...(scope.date_from === scope.date_to ? { trend_mode: 'defer' } : {}) }, controller.signal);
    if (!alive || sequence !== generation) return;
    scopeVersionChanged(response);
    const availability = response.data?.availability;
    if (availability?.state === 'warming' && ![401,403].includes(response?.http_status)) {
      salesPending.value = true;
      error.value = '';
      // One extra early read for a cold scope. Back off on a busy worker.
      nextDelay = data.value ? 2000 : ([600, 1400, 2000][coldPoll++] ?? 3000);
      return;
    }
    if (!response?.success) {
      throw Object.assign(new Error(response?.message || '销售数据暂不可用，请稍后重试。'), {
        status: response?.http_status,
        code: response?.code,
      });
    }
    salesPending.value = false;
    coldPoll = 0;
    const previous = data.value;
    const oldGroups = new Map((previous?.currency_groups || []).map((g: Row) => [g.currency, g]));
    data.value = response.data.history_deferred ? {
      ...response.data,
      currency_groups: (response.data.currency_groups || []).map((g: Row) => {
        const old = oldGroups.get(g.currency) as Row | undefined;
        const fields = ['previous_hourly_trend', 'recent_trend', 'shipping_note'];
        return { ...Object.fromEntries(fields.filter(k => old && k in old).map(k => [k, old![k]])), ...g };
      })
    } : response.data;
    error.value = '';
    if (response.data.history_deferred) void loadHistory(sequence, scope, controller.signal);
    if (response.data?.inventory_deferred) void loadInventory(sequence, scope, controller.signal);
    if (!groups.value.some(group => group.currency === currency.value)) currency.value = groups.value[0]?.currency || '';
  } catch (failure: any) {
    if (alive && sequence === generation) {
      const status = failure.response?.status ?? failure.status;
      const timeout = failure.code === 'ECONNABORTED' || failure.code === 'ETIMEDOUT' || /timeout/i.test(failure.message || '');
      const transient = timeout || ['ERR_NETWORK', 'HTTP_NETWORK_ERROR'].includes(failure.code) || status >= 500;
      if (!transient || status === 401 || status === 403) clearScopeSnapshot();
      error.value = data.value ? '更新暂未完成，当前保留上次结果。请稍后重试。' : (timeout ? '销售数据查询超时，请稍后重试或缩小店铺范围；这不代表登录失效。' : failure.message);
    }
  } finally { if (alive && sequence === generation) { loading.value = false; schedule(nextDelay); } }
}
function apply() {
  if (!draft.date_from || !draft.date_to || draft.date_from > draft.date_to) { error.value = '请选择有效的起止日期。'; return; }
  if ((Date.parse(draft.date_to) - Date.parse(draft.date_from)) / 86400000 > 30) { error.value = '单次最多查询31天，请缩小日期范围。'; return; }
  if (sameFilters.value && !invalidBoardRoute.value && data.value) { void load(); return; }
  invalidBoardRoute.value = false; ++generation; coldPoll = 0; stopHistoryRetry(); stopInventoryRetry(); clearInventory(); controller?.abort(); loading.value = false; inventoryLoading.value = false; inventoryError.value = false; data.value = null; error.value = ''; salesPending.value = false; applied.value = { ...draft }; load();
}
function drillOrders(extra: Row = {}) { if (canOrders.value) openBoardDetail(router, { path: '/sales-management/orders', query: { ...applied.value, ...(data.value?.display_currency ? {} : { currency: currency.value }), ...(extra.sku || (extra.store_id && storeMetric.value !== 'order_count') ? { exclude_cancelled: 'true' } : {}), ...(extra.sku ? { sku_exact: 'true' } : {}), ...extra, ...((extra.store_id || !applied.value.store_ids) ? { store_ids: undefined } : {}) } }); }
function drillAds() { if (canAds.value && current.value?.ad_store_ids?.length) openBoardDetail(router, { path: '/analytics/advertising-overview', query: { ...applied.value, currency: currency.value, platform: 'shopee', store_ids: current.value.ad_store_ids.join(',') } }); }
async function toggleFullscreen() { try { if (document.fullscreenElement) await document.exitFullscreen(); else await screen.value?.requestFullscreen(); } catch { error.value = '当前浏览器暂不支持全屏，请使用浏览器全屏功能。'; } }
function syncFullscreen() { fullscreen.value = document.fullscreenElement === screen.value; }
function visibility() { if (document.hidden) { stopTimer(); stopHistoryRetry(); stopInventoryRetry(); ++generation; controller?.abort(); loading.value = false; inventoryLoading.value = false; inventoryError.value = false; } else { if (inventoryExpiresAt !== null && inventoryExpiresAt <= Date.now()) clearInventory(); load(); } }
async function loadFilters() {
  if (!alive || filterLoading.value) return;
  const request = new AbortController();
  filterController = request;
  filterLoading.value = true;
  try {
    const response = await fetchBoardFilters(request.signal);
    if (!alive) return;
    if (!response.success || !response.data || ['mock', 'degraded'].includes(response.data.api_status)) {
      throw new Error('店铺筛选数据不可用');
    }
    filterData.value = response.data;
    filterError.value = '';
  } catch {
    if (alive) filterError.value = '店铺筛选加载失败，可单独重试。';
  } finally {
    if (alive) filterLoading.value = false;
    filterController = null;
  }
}
onMounted(() => {
  document.addEventListener('visibilitychange', visibility); document.addEventListener('fullscreenchange', syncFullscreen);
  restoreBoardRoute(); if (!invalidBoardRoute.value) load(); else salesPending.value = false;
  loadFilters();
});
watch(() => [route.query.view, route.query.date_from, route.query.date_to, route.query.region, route.query.platform, route.query.store_id, route.query.store_ids, route.query.currency, route.query.metric], () => {
  ++generation; coldPoll = 0; stopHistoryRetry(); stopInventoryRetry(); clearInventory(); controller?.abort(); loading.value = false; inventoryLoading.value = false; inventoryError.value = false; data.value = null;
  if (restoreBoardRoute()) load();
});
onBeforeUnmount(() => { alive = false; filterController?.abort(); ++generation; stopTimer(); stopHistoryRetry(); stopInventoryRetry(); stopInventoryExpiry(); controller?.abort(); document.removeEventListener('visibilitychange', visibility); document.removeEventListener('fullscreenchange', syncFullscreen); });
</script>

<style scoped>
.ad-collection-note{font-size:11px;color:#d9c68d;line-height:1.6;margin:12px 0}
.store-roi{margin-left:8px;color:#66dfc8;font-size:12px;white-space:nowrap}
.store-share{margin-left:8px;color:#91a9c3;font-size:12px;white-space:nowrap}
.country-label{display:block;color:#94a6bf;font-size:10px;margin-top:4px}.ad-detail small{display:block;color:#94a6bf;font-size:10px;margin-top:4px}
.product-dimensions{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}.product-dimensions button{padding:7px 14px;font-size:12px;background:transparent}.product-dimensions button[aria-pressed="true"]{color:#66dfc8;background:#23463f;border-color:#55d6be}.dimension-note{font-size:11px;line-height:1.7;color:#94a6bf;margin:0 0 16px}
.inventory-quantity small{display:block;color:#94a6bf;font-size:10px;margin-top:4px}.inventory-cell{white-space:normal!important;min-width:150px;max-width:220px}.stock-status{font-size:11px;color:#94a6bf}.stock-available,.stock-in_stock{color:#66dfc8}.stock-low,.stock-stale{color:#f3ce8f}.stock-zero,.stock-out,.stock-out_of_stock{color:#ff9b9b}.inventory-cell details{margin-top:7px;font-size:10px;color:#a8bedb}.inventory-cell summary{cursor:pointer}.stock-detail{padding-top:6px;line-height:1.6;text-align:left;overflow-wrap:anywhere}.stock-detail p{margin:4px 0}

.trend-switch{display:flex;gap:4px;margin-left:auto}.trend-switch button{font-size:11px;padding:5px 10px;background:transparent}.trend-switch button[aria-pressed="true"]{background:#23463f;border-color:#55d6be;color:#66dfc8}
.realtime-board{--muted:#94a6bf;background:#0d1625;color:#eaf0fa;padding:28px;border-radius:12px;min-height:calc(100vh - 150px);font-family:inherit;color-scheme:dark}.realtime-board:fullscreen{overflow:auto;border-radius:0;min-height:100vh;box-sizing:border-box}.board-header,.header-actions,.board-filters,.panel-heading,.trend-footer,.ad-detail{display:flex;align-items:center;gap:14px}.board-header{justify-content:space-between;margin-bottom:24px}.eyebrow{font-size:10px;letter-spacing:3px;color:#55d6be}h1{font-size:26px;letter-spacing:2px;margin:6px 0 0}h2{font-size:15px;margin:0}.header-actions{font-size:12px;color:var(--muted)}button,select,input{font:inherit}button{cursor:pointer;border:1px solid #344359;background:#1b293d;color:#eaf0fa;border-radius:6px;padding:8px 13px}button:disabled{cursor:default;opacity:.55}button:focus-visible,select:focus-visible,input:focus-visible{outline:2px solid #55d6be;outline-offset:3px}.board-filters{flex-wrap:wrap;padding:16px 0;border-top:1px solid #26354b;border-bottom:1px solid #26354b;margin-bottom:24px}.board-filters label{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}select,input{background:#142136;color:#eaf0fa;border:1px solid #344359;border-radius:5px;padding:8px;min-width:90px;max-width:200px}.primary{background:#55d6be;border-color:#55d6be;color:#0d1625;font-weight:600}.filter-spacer{flex:1}.kpi-grid{display:grid;grid-template-columns:1.5fr repeat(4,1fr);gap:20px;margin:28px 0}.kpi{padding:2px 20px 8px 0;border-right:1px solid #26354b;min-width:0}.kpi:last-child{border:0}.kpi>span{font-size:13px;color:var(--muted)}.kpi strong{display:block;font-size:clamp(24px,2.5vw,40px);font-variant-numeric:tabular-nums;letter-spacing:-1px;margin:14px 0 10px;overflow-wrap:anywhere}.kpi small{font-size:11px;letter-spacing:0;margin-left:6px;color:var(--muted)}.kpi p{font-size:11px;color:var(--muted);line-height:1.5;margin:0}.kpi.accent strong{color:#66dfc8}.board-grid{display:grid;grid-template-columns:minmax(220px,1fr) minmax(0,2.2fr) minmax(260px,1fr);grid-auto-flow:row;gap:18px;align-items:stretch}@keyframes panel-in{from{opacity:0}to{opacity:1}}.board-panel{animation:panel-in .24s ease-out both;transition:border-color .16s,transform .16s;background:#131f31;border:1px solid #243249;border-radius:8px;padding:20px;min-width:0}.board-panel:hover,.board-panel:focus-within{border-color:#3a6072;transform:translateY(-1px)}@media(prefers-reduced-motion:reduce){.board-panel{animation:none;transition:none;transform:none}}.cny-grid,.center-kpis,.center-panel{grid-column:2}.left-panel{grid-column:1}.right-panel{grid-column:3}.store-panel,.ad-panel{grid-row:1}.center-kpis{grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0}.center-kpis .kpi{padding:2px 8px 6px 0}.center-kpis .kpi strong{font-size:clamp(18px,1.5vw,26px);margin:8px 0 5px}.roi-explanation{font-size:11px!important;line-height:1.5}.center-kpis .kpi:first-child{grid-column:auto}.store-share-layout{grid-template-columns:1fr}.store-donut-area{max-width:260px}.store-ranking{max-height:420px}.hourly-ad-panel dl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:18px 0}.hourly-ad-panel dl>div{min-width:0}.hourly-ad-panel dt{font-size:11px;color:var(--muted)}.hourly-ad-panel dd{margin:6px 0 0;font-size:16px;font-weight:650;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.hourly-ad-rows{max-height:220px;overflow:auto}.hourly-ad-rows>div{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;border-top:1px solid #26354b;padding:10px 0;font-size:12px}.hourly-ad-rows>div strong{color:#55d6be}.panel-heading{justify-content:space-between;margin-bottom:22px}.panel-heading>span{font-size:11px;color:var(--muted)}.trend-chart svg{display:block;width:100%;height:clamp(180px,18vw,260px)}.hourly-chart{min-width:0}.trend-panel :deep(.hourly-chart svg){display:block;width:100%;height:245px;max-height:245px;min-height:0}.cny-summary dl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:4px 0 12px}.cny-summary dl>div{padding:12px 16px;background:#0f1a2a;border:1px solid #26354b;border-radius:6px;min-width:0}.cny-summary dt{font-size:12px;color:var(--muted)}.cny-summary dd{margin:8px 0 0;font-size:clamp(16px,1.4vw,22px);font-weight:650;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.chart-ceiling,.chart-labels{font-size:11px;color:var(--muted)}.chart-labels{display:flex;justify-content:space-between}.trend-footer{justify-content:space-between;border-top:1px solid #26354b;margin-top:20px;padding-top:14px;font-size:12px;color:#55d6be}.trend-footer button,.text-action{background:none;border:0;padding:0;color:#9ebcf6;font-size:12px}.ad-focus{text-align:center}.ad-ring{width:142px;height:142px;border-radius:50%;border:9px solid #28384f;box-shadow:inset 0 0 0 1px #3e826f;display:grid;place-items:center;margin:4px auto 18px}.ad-ring strong{font-size:30px;color:#55d6be}.roi-ring{display:flex;flex-direction:column;justify-content:center;gap:4px}.roi-ring strong{font-size:26px;max-width:100%;overflow-wrap:anywhere}.roi-ring small{font-size:10px;color:var(--muted)}.ad-panel .ad-detail strong{font-variant-numeric:tabular-nums}.panel-heading h2 .el-icon{color:#55d6be;vertical-align:-2px}.inventory-transit small{display:block;color:var(--muted);font-size:10px;margin-top:4px}.ad-focus p{font-size:12px;color:var(--muted)}.ad-focus>span{display:block;color:#b4c2d6;font-size:11px;line-height:1.6;min-height:36px}.ad-detail{justify-content:space-between;border-top:1px solid #26354b;padding-top:15px;font-size:12px;margin:20px 0 12px}.ad-detail>span{color:var(--muted)}.product-panel{grid-column:2}.store-ranking{list-style:none;padding:0;margin:0;max-height:460px;overflow:auto}.store-ranking li{display:flex;gap:12px;margin:18px 0}.rank-number{font-size:12px;color:#7392b9;padding-top:3px}.store-detail{flex:1;min-width:0}.store-detail>div:first-child{display:flex;justify-content:space-between;gap:12px;font-size:12px}.store-detail button{padding:0;border:0;background:none;text-align:left;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}.store-detail button:disabled,.product-table button:disabled{opacity:1}.rank-track{height:4px;background:#243249;border-radius:3px;margin-top:10px}.rank-track span{display:block;height:100%;background:linear-gradient(90deg,#3b78ba,#55d6be);border-radius:3px}.product-table{max-width:100%;overflow:auto}.product-table table{min-width:720px}table{width:100%;border-collapse:collapse;font-size:12px}th{color:var(--muted);font-weight:400;text-align:left;padding-bottom:14px}td{padding:13px 0;border-top:1px solid #26354b}td:not(:first-child),th:not(:first-child){text-align:right;white-space:nowrap;padding-left:18px}td:first-child{display:flex;gap:12px;align-items:center}.product-rank{color:#7392b9;min-width:16px}.board-product-image{width:40px;height:40px;flex:none}.board-image-empty{font-size:10px;color:#94a6bf;min-width:40px}.product-table button{padding:0;border:0;background:none;text-align:left;min-width:0}.product-table strong{display:block;font-size:12px;max-width:420px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:500}.product-table small{display:block;color:var(--muted);font-size:10px;margin-top:5px}.board-notice{padding:12px 15px;border:1px solid #726044;background:#332c21;color:#f5d8a1;border-radius:6px;font-size:12px;margin-bottom:14px}.board-empty{padding:60px 20px;text-align:center;color:var(--muted);font-size:13px}.board-footnote{color:#7f94af;font-size:11px;line-height:1.7;margin-top:22px}@media(max-width:1100px){.board-grid{grid-template-columns:minmax(190px,1fr) minmax(0,2fr) minmax(230px,1fr)}.kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.header-actions .period-label{display:none}}@media(max-width:1024px){.board-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.cny-grid,.center-kpis,.center-panel{grid-column:1 / -1}.left-panel,.right-panel{grid-column:auto}.cny-summary dl{grid-template-columns:1fr 1fr}}@media(max-width:700px){.realtime-board{padding:16px}.board-header{align-items:flex-start}h1{font-size:21px}.header-actions{gap:6px}.header-actions button{padding:7px}.kpi-grid{grid-template-columns:1fr 1fr}.board-grid{grid-template-columns:1fr}.cny-grid,.center-kpis,.center-panel,.left-panel,.right-panel{grid-column:1}.board-filters label{flex:1;justify-content:space-between}.board-filters label input,.board-filters label select{min-width:100px}.product-table strong{max-width:160px}.panel-heading{flex-wrap:wrap}}
.board-frame i{display:block;height:12px;border-radius:4px;background:#263850;margin:19px 0;width:78%}
.board-frame i:nth-child(odd){width:58%}
.board-frame h2,.recent-panel[aria-busy] h2{margin:0 0 14px;font-size:16px}
.board-frame .kpi i{height:22px;margin:10px 0 18px}
.frame-summary{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.frame-plot{height:clamp(150px,20vw,245px);background:repeating-linear-gradient(transparent 0,transparent 39px,#293b51 39px,#293b51 40px);border-bottom:1px solid #34485f}
</style>

<style scoped>
.store-share{margin-left:8px;color:#91a9c3;font-size:12px;white-space:nowrap}.recent-bars>div{display:flex;align-items:center;gap:16px;margin:12px 0;font-size:12px}.recent-bars progress{flex:1;min-width:30px;accent-color:#40c5e9}.recent-bars strong{min-width:80px;text-align:right}.store-share-layout{display:grid;grid-template-columns:minmax(220px,.85fr) minmax(300px,1.15fr);gap:28px;align-items:center}.store-donut-area{position:relative;max-width:340px;margin:auto;text-align:center}.store-donut{display:block;width:min(100%,260px);margin:auto;transform:rotate(-90deg);overflow:visible}.donut-track,.donut-slice{fill:none;stroke-width:16}.donut-track{stroke:#243249}.donut-slice{transition:opacity .15s,stroke-width .15s;cursor:pointer}.donut-slice:hover,.donut-slice.selected{stroke-width:20}.donut-center{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);width:54%;display:grid;gap:5px;pointer-events:none}.donut-center strong,.donut-center b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.donut-center strong{font-size:12px}.donut-center b{font-size:14px;color:#55d6be}.donut-center small{font-size:10px;color:var(--muted)}.store-donut-area .dimension-note{font-size:10px;line-height:1.5}.store-ranking{list-style:none;padding:0;margin:0}.store-ranking li{display:flex;gap:12px;align-items:flex-start;margin:12px 0;padding:4px;border-radius:5px}.store-ranking li.active{background:#1b293d}.rank-number{font-size:12px;color:#7392b9;padding-top:3px;min-width:20px}.store-swatch{width:12px;height:12px;flex:none;border:0;border-radius:50%;background:var(--slice-color);padding:0;margin-top:3px}.other-swatch{background:#52647c}.other-store-row .store-detail span{color:var(--muted);font-size:12px}@media(max-width:700px){.store-share-layout{grid-template-columns:1fr;gap:12px}.store-donut{width:min(100%,220px)}}
</style>
<style scoped>
.store-share{margin-left:8px;color:#91a9c3;font-size:12px;white-space:nowrap}
@media(min-width:1401px){
 .store-panel{grid-row:1 / span 6!important;align-self:start}
 .ad-panel{grid-row:1 / span 4!important;align-self:start}
 .hourly-ad-panel{grid-row:5 / span 2!important;align-self:start}
 .center-kpis{align-self:start;align-items:start;grid-auto-rows:min-content}
 .store-panel .store-share-layout{display:flex;flex-direction:column;align-items:stretch;gap:16px}
 .store-panel .store-donut-area{width:100%;max-width:260px}
 .store-panel .store-ranking{width:100%;max-height:560px}
 .store-detail>div:first-child{flex-wrap:wrap}
}
</style>
<style scoped>
.store-share{margin-left:8px;color:#91a9c3;font-size:12px;white-space:nowrap}
@media(max-width:1400px){.store-panel .store-share-layout{display:flex;flex-direction:column;align-items:stretch}.store-ranking{width:100%}.store-detail>div:first-child{flex-wrap:wrap}}
@media(max-width:1024px){.board-grid{display:flex!important;flex-direction:column}.board-grid>*{width:100%;box-sizing:border-box;min-width:0}.center-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.store-panel{order:1}.ad-panel,.hourly-ad-panel{order:2}.store-panel .store-donut-area{max-width:260px;width:100%}.product-table{max-width:100%}}
</style>

<style scoped>
.store-share{margin-left:8px;color:#91a9c3;font-size:12px;white-space:nowrap}
.realtime-board .product-table table{min-width:0;table-layout:fixed}
.realtime-board .product-table th:first-child{width:36%}
.realtime-board .product-table th,.realtime-board .product-table td{white-space:normal;padding-inline:4px;overflow-wrap:anywhere}
.realtime-board .product-table td:first-child{display:table-cell}
.realtime-board .product-table .inventory-cell{min-width:0}
.realtime-board .product-table strong{max-width:100%}
</style>

<style scoped>
.store-filter { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.store-filter details { position: relative; }
.store-filter summary { cursor: pointer; padding: 8px; border: 1px solid #344359; border-radius: 5px; background: #142136; }
.store-options { position: absolute; z-index: 20; width: 230px; max-height: 320px; overflow: auto; padding: 8px; background: #142136; border: 1px solid #344359; border-radius: 5px; }
.store-options label { justify-content: flex-start; padding: 5px 0; cursor: pointer; }
.store-options label input { min-width: auto; }
</style>

<style scoped>
.realtime-board .spu-table table{min-width:980px}
.realtime-board .spu-table th:first-child{width:230px}
.realtime-board .spu-table td:not(:first-child){font-variant-numeric:tabular-nums;white-space:nowrap}
.realtime-board .spu-table small{white-space:normal;overflow-wrap:anywhere}
.realtime-board .spu-table td:first-child,.realtime-board .spu-table th:first-child{position:sticky;left:0;background:#142136;z-index:1}
.realtime-board .spu-table button{width:100%;text-align:left}
.board-period{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted);min-width:0;max-width:100%}
@media(max-width:700px){
 .realtime-board .spu-table th:first-child{width:138px}
 .realtime-board .board-filters .board-period{flex:1 0 100%;flex-wrap:wrap;width:100%}.board-period :deep(.el-date-editor){flex:0 0 auto;min-width:235px;height:34px!important;width:100%!important}
 .board-period :deep(.board-date-popup .el-date-range-picker){width:min(330px,94vw);max-height:65vh;overflow-y:auto}
 .board-period :deep(.board-date-popup .el-date-range-picker__content){width:100%;float:none;padding:8px}
 .board-period :deep(.board-date-popup .el-picker-panel__body){min-width:0;display:block}
}
</style>

<style scoped>
.realtime-board .product-table td:first-child > .product-rank:has(+ button) {
  width: 20px;
  margin-right: 6px;
  vertical-align: top;
  font-size: 12px;
  line-height: 18px;
  font-variant-numeric: tabular-nums;
}
.realtime-board .product-table td:first-child > .product-rank + button {
  display: inline-block;
  width: calc(100% - 27px);
  vertical-align: top;
  text-align: left;
}
.realtime-board .product-table td:first-child > .product-rank + button > strong {
  line-height: 18px;
}
</style>
