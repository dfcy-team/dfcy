<template>
  <div class="hourly-chart">
    <div class="legend"><span class="yesterday">■ 昨日每小时</span><span class="today">■ 今日每小时</span><span>━ 今日累计（右轴）</span>
      <template v-if="adMode">
        <button type="button" class="spend" :aria-pressed="showSpend" @click="showSpend = !showSpend">广告花费</button>
        <button type="button" class="roi" :aria-pressed="showRoi" @click="showRoi = !showRoi">小时 ROI</button>
      </template>
    </div>
    <svg @pointermove="moveTooltip" @pointerleave="hovered = null" :viewBox="roiVisible ? '0 0 800 330' : '0 0 800 250'" role="img" :aria-label="metric === 'sales_amount' ? '今日昨日小时销售额与今日累计' : '今日昨日小时订单量与今日累计'">
      <text x="20" y="15">{{ format(maximum) }} {{ unit }}</text><text x="780" y="15" text-anchor="end">{{ format(total) }} {{ unit }}</text>
      <path d="M20 30H780 M20 120H780 M20 210H780" stroke="#344359" stroke-dasharray="4 6"/>
      <rect v-for="row in previous" :key="'p'+row.date" :x="x(row.date)-10" :y="y(row[metric])" width="9" :height="210-y(row[metric])" fill="#edc650"><title>昨日 {{ row.date }}：{{ format(row[metric]) }} {{ unit }}</title></rect>
      <rect v-for="row in current" :key="'c'+row.date" :x="x(row.date)+1" :y="y(row[metric])" width="9" :height="210-y(row[metric])" fill="#40c5e9"><title>今日 {{ row.date }}：{{ format(row[metric]) }} {{ unit }}</title></rect>
      <polyline :points="line" stroke="#fff" stroke-width="2" fill="none"/>
      <circle v-for="point in cumulative" :key="point.date" :cx="x(point.date)" :cy="210-point.value/total*180" r="3" fill="white"><title>{{ point.date }} 今日累计：{{ format(point.value) }} {{ unit }}</title></circle>
      <g v-if="adMode && showSpend" class="expense-curve" stroke="#ffab51" fill="#ffab51">
        <path :d="curve('expense')" stroke-width="2.5" fill="none"/>
        <circle v-for="p in spendPoints" :key="p.hour" :cx="x(String(p.hour))" :cy="y(p.expense)" r="3"/>
      </g>
      <g v-if="roiVisible" class="roi-curve" stroke="#c19aff" fill="#c19aff">
        <path d="M20 248H780 M20 290H780" stroke="#41506a" stroke-dasharray="4 5"/>
        <text x="20" y="236" stroke="none" style="fill:#d5baff">小时 ROI · {{ roiPoints.length ? '0 – ' + fixed(roiMax) + ' 倍' : '暂无可计算数据' }}</text>
        <path :d="curve('roi')" stroke-width="2.5" fill="none"/>
        <circle v-for="p in roiPoints" :key="p.hour" :cx="x(String(p.hour))" :cy="roiY(p.roi)" r="3"/>
      </g>
      <text v-for="hour in [0,4,8,12,16,20,23]" :key="hour" :x="x(String(hour))" :y="axisY" text-anchor="middle">{{ String(hour).padStart(2,'0') }}:00</text>
      <rect v-for="hour in 24" :key="'hit'+hour" :x="x(String(hour-1))-16" y="30" width="32" :height="roiVisible ? 260 : 180" fill="transparent" tabindex="0" :aria-label="hourLabel(hour-1)" @pointerenter="showTooltip(hour-1, $event)" @focus="showTooltip(hour-1, $event)" @blur="hovered = null" />

      <g v-if="hovered != null" class="chart-crosshair" pointer-events="none" aria-hidden="true">
        <path :d="`M${x(String(hovered))} 30 V${roiVisible ? 290 : 210} M20 ${focusY} H780`" stroke="#65e2d1" stroke-width="1" stroke-dasharray="4 3" />
        <rect x="0" :y="focusY-10" width="76" height="20" rx="3" fill="#24495a" />
        <text x="4" :y="focusY+4" fill="white">{{ focusRoi ? fixed(roiMax * (290-focusY)/42) + ' 倍' : format(maximum * (210-focusY)/180) }}</text>
        <rect v-if="!focusRoi" x="724" :y="focusY-10" width="76" height="20" rx="3" fill="#24495a" />
        <text v-if="!focusRoi" x="796" :y="focusY+4" text-anchor="end" fill="white">{{ format(total * (210-focusY)/180) }}</text>
        <rect :x="x(String(hovered))-29" :y="axisY-13" width="58" height="21" rx="3" fill="#24495a" />
        <text :x="x(String(hovered))" :y="axisY+2" text-anchor="middle" fill="white">{{ String(hovered).padStart(2,'0') + ':00' }}</text>
      </g>
    </svg>
    <div v-if="hovered != null" class="chart-tooltip" :style="tooltipPosition" role="tooltip">{{ hourLabel(hovered) }}</div>
    <p v-if="adMode && (showSpend || showRoi)" class="ad-note">
      {{ spendPoints.length ? '暂估 · 仅统计已入库的 Shopee 小时花费，ROI 按同店同小时销售额计算。' : '暂无已入库的 Shopee 小时花费。' }}
      TikTok 日报不分摊到小时，缺失时段留空。
    </p>
    <p>柱形为当小时已拉取数据；白线为今日已拉取累计。空缺时段不代表零成交，未来时段不绘制。</p>
  </div>
</template>
<script setup lang="ts">
import { computed, ref, watch } from 'vue';
type Row = Record<string, any>;
const props = defineProps<{ current: Row[], previous: Row[], metric: string, unit: string, advertising?: Row | null }>();
const showSpend = ref(false);
const showRoi = ref(false);
const adMode = computed(() => props.metric === 'sales_amount' && !!props.advertising);
const roiVisible = computed(() => adMode.value && showRoi.value);
const axisY = computed(() => roiVisible.value ? 315 : 235);
const fixed = (value: number) => value.toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
function measured(value: unknown) {
  return (typeof value === 'number' || (typeof value === 'string' && value.trim())) &&
    Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) : null;
}
const observations = computed(() => {
  const hours = new Map<number, Row>();
  for (const row of props.advertising?.hours || []) {
    const expense = measured(row.expense);
    const sales = measured(row.matched_sales_amount);
    if (!Number.isInteger(row.hour) || row.hour < 0 || row.hour > 23 || expense == null) continue;
    hours.set(row.hour, {hour: row.hour, expense, sales,
      roi: expense > 0 && sales != null ? sales / expense : null,
      rate: sales != null && sales > 0 ? expense / sales * 100 : null});
  }
  return hours;
});
const spendPoints = computed(() => [...observations.value.values()].sort((a,b) => a.hour-b.hour));
const roiPoints = computed(() => spendPoints.value.filter(p => p.roi != null));
const roiMax = computed(() => Math.max(1, ...roiPoints.value.map(p => p.roi)));
const roiY = (value: number) => 290 - 42 * value / roiMax.value;
function curve(field: 'expense' | 'roi') {
  const points = field === 'roi' ? roiPoints.value : spendPoints.value;
  return points.map((p,i) => {
    const command = i && points[i-1].hour === p.hour-1 ? 'L' : 'M';
    return command + x(String(p.hour)) + ' ' + (field === 'roi' ? roiY(p.roi) : y(p.expense));
  }).join(' ');
}
const hovered = ref<number | null>(null);
const focusY = ref(120);
const focusRoi = computed(() => roiVisible.value && focusY.value >= 248);
const tooltipPosition = ref({ left: '12px', top: '12px' });
function moveTooltip(event: PointerEvent) {
  const target = event.currentTarget as SVGElement | null;
  const svg = target?.tagName?.toLowerCase() === 'svg' ? target : target?.ownerSVGElement;
  const bounds = svg?.getBoundingClientRect();
  if (bounds && bounds.height > 0) {
    const pos = (event.clientY - bounds.top) / bounds.height * (roiVisible.value ? 330 : 250);
    focusY.value = roiVisible.value && pos >= 248 ? Math.min(290, pos) : Math.max(30, Math.min(210, pos));
  }
  const width = Math.min(320, window.innerWidth - 24);
  const left = event.clientX + 16 + width <= window.innerWidth - 12
    ? event.clientX + 16 : event.clientX - width - 16;
  const height = adMode.value ? 232 : 120;
  const top = event.clientY + 16 + height <= window.innerHeight - 12
    ? event.clientY + 16 : event.clientY - height - 16;
  tooltipPosition.value = {
    left: Math.max(12, left) + 'px',
    top: Math.max(12, top) + 'px',
  };
}
function showTooltip(index: number, event: PointerEvent | FocusEvent) {
  hovered.value = index;
  if ('clientX' in event) moveTooltip(event as PointerEvent);
  else {
    const bounds = (event.currentTarget as Element).getBoundingClientRect();
    moveTooltip({ clientX: bounds.left + bounds.width / 2, clientY: bounds.top } as PointerEvent);
  }
}

watch(() => [props.current, props.previous, props.metric, props.unit, props.advertising, showRoi.value, showSpend.value], () => { hovered.value = null; });
function hourLabel(hour: number) {
  const date = String(hour).padStart(2, '0') + ':00';
  const today = props.current.find(row => Number(row.date.slice(0, 2)) === hour);
  const yesterday = props.previous.find(row => Number(row.date.slice(0, 2)) === hour);
  const sum = cumulative.value.find(row => Number(row.date.slice(0, 2)) === hour);
  const metricName = props.metric === 'sales_amount' ? '销售额' : '订单量';
  const value = (v: unknown) => v == null ? '暂无已拉取数据' :
    (props.metric === 'sales_amount' ? fixed(Number(v)) : format(Number(v))) + ' ' + props.unit;
  const summary = date + ' · 今日' + metricName + ' ' + value(today?.[props.metric]) +
    ' · 昨日' + metricName + ' ' + value(yesterday?.[props.metric]) + ' · 今日累计 ' + value(sum?.value);
  if (!adMode.value) return summary;
  const point = observations.value.get(hour);
  if (!point) return summary + '\n广告花费 · 暂无小时数据';
  const amount = (v: number | null) => v == null ? '暂无数据' : fixed(v) + ' ' + props.unit;
  return [summary, 'Shopee 暂估 · 广告花费 ' + amount(point.expense),
    '同范围销售额 ' + amount(point.sales),
    '小时 ROI ' + (point.roi == null ? '不可计算' : fixed(point.roi) + ' 倍') +
    ' · 广告费率 ' + (point.rate == null ? '不可计算' : fixed(point.rate) + '%')].join('\n');
}
const maximum = computed(() => Math.max(1,...(adMode.value && showSpend.value ? spendPoints.value.map(p => p.expense) : []),...[...props.current,...props.previous].map(r=>Number(r[props.metric])||0)));
const cumulative = computed(() => { let sum=0; return [...props.current].sort((a,b)=>a.date.localeCompare(b.date)).map(r=>({date:r.date,value:sum+=Number(r[props.metric])||0})); });
const total = computed(()=>Math.max(1,cumulative.value.at(-1)?.value||0));
const x=(date:string)=>30+Number(date.slice(0,2))*740/23;
const y=(value:any)=>210-Math.max(0,Number(value)||0)/maximum.value*180;
const format=(value:any)=>Number(value).toLocaleString('zh-CN',{maximumFractionDigits:2});
const line=computed(()=>cumulative.value.map(p=>`${x(p.date)},${210-p.value/total.value*180}`).join(' '));
</script>
<style scoped>
.chart-tooltip{position:fixed;z-index:10000;pointer-events:none;box-sizing:border-box;width:320px;max-width:calc(100vw - 24px);box-shadow:0 6px 24px #0006;padding:8px 10px;background:#1b293d;border:1px solid #3a6072;border-radius:5px;color:#eaf0fa;font-size:12px;line-height:1.7;white-space:pre-line;max-height:calc(100vh - 24px);overflow:auto}

.hourly-chart svg{display:block;width:100%;height:auto}.hourly-chart text{fill:#a4b6cb;font-size:11px}.legend{display:flex;align-items:center;flex-wrap:wrap;gap:6px 14px;justify-content:center;font-size:12px;color:white}.yesterday{color:#edc650}.today{color:#40c5e9}p{font-size:11px;color:#9caec3}
.legend button{font:inherit;border:1px solid currentColor;border-radius:5px;background:transparent;padding:4px 8px;cursor:pointer}
.legend button::before{content:"＋ ";font-weight:bold}.legend button[aria-pressed=true]::before{content:"━ "}
.legend button[aria-pressed=true]{background:#ffffff12}.legend button:focus-visible{outline:2px solid white;outline-offset:2px}
.spend{color:#ffab51}.roi{color:#c19aff}.ad-note{color:#c5d3e3}
</style>
