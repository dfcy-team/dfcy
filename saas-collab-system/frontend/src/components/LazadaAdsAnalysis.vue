<template>
  <section v-if="!legacy" class="analysis">
    <div class="controls">
      <strong>菲律宾站 · PHP</strong>
      <el-select v-model="selected" placeholder="选择店铺" @change="load">
        <el-option v-for="shop in shops" :key="shop.id" :value="shop.id" :label="shop.name" />
      </el-select>
      <el-button :loading="busy" @click="load">刷新已存数据</el-button>
      <span v-if="report">{{ report.source === 'snapshot' ? '历史验证快照' : '平台同步' }} · 日报截至 {{ report.days.at(-1) }}</span>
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
function show(event) {
  const frame = event.target;
  if (!frame.isConnected || !report.value) return;
  const doc = frame.contentDocument;
  const stop = mountReport(doc, report.value);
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
      shops.value = list.data.stores;
      selected.value = shops.value[0]?.id;
    }
    if (!selected.value) return;
    const result = await fetchLazadaAdvertising({ lazada_analysis: true, store_id: selected.value });
    if (epoch !== current) return;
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
.controls .el-select { width:230px; }
.controls span { color:var(--el-text-color-secondary); font-size:13px; }
iframe { width:100%; min-height:480px; display:block; border:none; }
</style>
