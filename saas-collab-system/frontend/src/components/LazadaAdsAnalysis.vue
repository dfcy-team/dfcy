<template>
  <section v-if="!legacy" class="analysis">
    <div class="store-filter" role="group" aria-label="店铺">
      <span class="store-label">店铺</span>
      <div class="store-options">
        <button v-for="shop in shops" :key="shop.id" type="button" :aria-pressed="selected===shop.id"
          @click="switchShop(shop.id)">{{ shop.name }}</button>
      </div>
    </div>
    <div class="controls">
      <strong>菲律宾站 · PHP</strong>
      <el-button :loading="busy" @click="load">刷新已存数据</el-button>
      <span v-if="report">{{ syncLabel(report) }}</span>
      <el-button link type="primary" @click="legacy=true">原花费日报与手动采集</el-button>
    </div>
    <el-alert v-if="warning" type="warning" :title="warning" :closable="false" />
    <el-skeleton v-if="busy" animated :rows="6" />
    <iframe v-else-if="report" title="Lazada 广告分析" :srcdoc="layout" @load="show" />
    <el-empty v-else description="当前店铺暂无已保存的广告分析数据" />
  </section>
  <template v-else>
    <el-button link type="primary" @click="legacy=false">返回广告分析</el-button>
    <LazadaAdvertisingReport />
  </template>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { fetchLazadaAdvertising } from '../api/advertising';
import LazadaAdvertisingReport from './LazadaAdvertisingReport.vue';
import html from './lazadaAds/report.html?raw';
import css from './lazadaAds/report.css?raw';
import { mountReport } from './lazadaAds/report';

const layout = '<!doctype html><html lang="zh-CN"><head><style>'+css+'</style></head><body>'+html+'</body></html>';
const selected = ref(), shops = ref([]), report = shallowRef(null), busy = ref(false), warning = ref(''), legacy = ref(false);
let epoch = 0, dispose;
const selection = {};
function switchShop(id) {
  if (selected.value === id) return;
  selected.value = id;
  load();
}
function syncLabel(report) {
  const parts = [report.source === 'snapshot' ? '历史验证快照' : '平台同步', report.sync?.status, '日报截至 '+report.days.at(-1)];
  if (report.sync?.daily && report.source !== 'snapshot') parts.push('日报入库 '+report.sync.daily);
  const time = report.stores[0].order.today?.time;
  if (time) parts.push('盘中快照 '+time);
  return parts.filter(Boolean).join(' · ')+'（GMT+8）';
}
function show(event) {
  const frame = event.target;
  if (!frame.isConnected || !report.value) return;
  const doc = frame.contentDocument;
  const stop = mountReport(doc, report.value, selection);
  const size = new ResizeObserver(() => { frame.style.height = Math.ceil(doc.body.getBoundingClientRect().height + 28) + 'px'; });
  size.observe(doc.body);
  dispose = () => { stop(); size.disconnect(); };
}
async function load() {
  const current = ++epoch;
  dispose?.();
  busy.value = true;
  warning.value = '';
  report.value = null;
  try {
    if (!shops.value.length) {
      const list = await fetchLazadaAdvertising({ lazada_analysis: true });
      if (epoch !== current) return;
      if (!list.success) throw new Error();
      shops.value = list.data.stores;
      const requested = Number(new URLSearchParams(window.location.search).get('store_id'));
      selected.value = shops.value.find(s => s.id === requested)?.id ?? shops.value[0]?.id;
    }
    if (!selected.value) return;
    const result = await fetchLazadaAdvertising({ lazada_analysis: true, store_id: selected.value });
    if (epoch !== current) return;
    if (!result.success) throw new Error();
    report.value = result.data.report;
    warning.value = result.data.warning;
  } catch {
    if (epoch === current) warning.value = '无法加载广告报表，请检查登录状态和店铺权限。';
  } finally {
    if (epoch === current) busy.value = false;
  }
}
watch(legacy, () => dispose?.());
onMounted(load);
onBeforeUnmount(() => { epoch++; dispose?.(); });
</script>

<style scoped>
.analysis { padding: 12px; }
.controls { display:flex; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:12px; }
.store-filter{display:flex;align-items:baseline;gap:16px;margin-bottom:12px;padding:16px 18px;background:var(--el-fill-color-light);border:1px solid var(--el-border-color-lighter);border-radius:10px;font-size:13px}.store-label{flex-shrink:0;font-weight:600;color:var(--el-text-color-primary);padding:8px 0}.store-options{display:flex;flex-wrap:wrap;gap:8px;min-width:0}.store-options button{border:1px solid transparent;border-radius:6px;background:var(--el-bg-color);color:var(--el-text-color-regular);font:inherit;line-height:20px;padding:7px 12px;cursor:pointer;overflow-wrap:anywhere;text-align:left;max-width:100%;transition:background-color .15s,border-color .15s,color .15s}.store-options button:hover{color:var(--el-color-primary);border-color:var(--el-color-primary-light-7);background:var(--el-color-primary-light-9)}.store-options button[aria-pressed=true]{color:var(--el-color-primary);border-color:var(--el-color-primary-light-5);background:var(--el-color-primary-light-9);font-weight:600}
.controls span { color:var(--el-text-color-secondary); font-size:13px; }
iframe { width:100%; min-height:480px; display:block; border:none; }
</style>
