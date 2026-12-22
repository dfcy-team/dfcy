<template>
  <section class="lazada-flash">
    <el-button link @click="$emit('back')">← 返回平台活动</el-button>
    <h1>Lazada 店内闪购</h1>
    <div class="controls">
      <el-select v-model="storeId" filterable placeholder="选择店铺" aria-label="选择店铺" @change="load(1)">
        <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="[s.code, s.name].filter(Boolean).join(' · ')" />
      </el-select>
      <el-button :loading="busy" @click="storeId ? load(page) : loadStores()">刷新</el-button>
      <span v-if="storeId">店铺时间 · {{ stores.find(s => s.id === storeId)?.timezone }}</span>
    </div>
    <LazadaFlashRules v-if="storeId" :key="storeId" :store-id="storeId" />
    <LazadaSkuPreview v-if="storeId" :key="'preview-' + storeId" ref="skuPreview" :store-id="storeId" />
    <LazadaFlashChecks v-if="storeId" :key="'checks-' + storeId" ref="checks" :store-id="storeId" />
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-empty v-else-if="!busy && !stores.length" description="暂无可查看的 Lazada 店铺" />
    <template v-else>
      <el-table :data="rows" :empty-text="busy ? '正在读取闪购…' : '暂无闪购活动'">
        <el-table-column prop="id" label="活动 ID" min-width="170" />
        <el-table-column prop="start" label="开始时间" min-width="175" />
        <el-table-column prop="end" label="结束时间" min-width="175" />
        <el-table-column prop="sku_count" label="SKU 数量" width="110" align="right" />
        <el-table-column label="状态" width="120" align="center">
          <template #default="{ row }">
            <el-tag :type="types[row.status] || 'info'">{{ labels[row.status] || row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="auth.hasPermission('marketing.flash_sales.execute')" label="只读核对" width="200">
          <template #default="{ row }">
            <el-button link type="primary" @click="skuPreview.show(row.id)">SKU 预览</el-button>
            <el-button link type="primary" :disabled="checks?.pending(row.id)" @click="checks?.enqueue(row.id)">
              {{ checks?.pending(row.id) ? '核对中' : '站斧核对' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > 10" layout="total, prev, pager, next" :total="total" :current-page="page"
        :page-size="10" :disabled="busy" @current-change="load" />
    </template>
  </section>
</template>

<script setup>
import { useAuthStore } from '../../stores/auth';
import LazadaSkuPreview from './LazadaSkuPreview.vue';
import LazadaFlashChecks from './LazadaFlashChecks.vue';
import LazadaFlashRules from './LazadaFlashRules.vue';
import { onMounted, ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

defineEmits(['back']);
const auth = useAuthStore();
const skuPreview = ref(null);
const checks = ref(null);
const labels = { NOT_START: '未开始', ONGOING: '进行中', SUSPEND: '已暂停', FINISH: '已结束' };
const types = { NOT_START: 'primary', ONGOING: 'success', SUSPEND: 'warning' };
const stores = ref([]), storeId = ref(null), rows = ref([]), total = ref(0);
const busy = ref(false), error = ref(''), page = ref(1);
let generation = 0;

async function loadStores() {
  busy.value = true;
  error.value = '';
  try {
    stores.value = (await flashRequest('lazada/')).stores;
    if (stores.value.length) {
      storeId.value = stores.value[0].id;
      await load(1);
    }
  } catch (e) {
    error.value = e.message || '读取店铺失败';
  } finally {
    if (!generation) busy.value = false;
  }
}

async function load(next) {
  const turn = ++generation;
  busy.value = true;
  rows.value = [];
  error.value = '';
  page.value = next;
  try {
    const data = await flashRequest('lazada/', 'get', undefined, { store_id: storeId.value, page: next });
    if (turn !== generation) return;
    rows.value = data.rows;
    total.value = data.total;
  } catch (e) {
    if (turn === generation) error.value = e.message || '读取闪购失败';
  } finally {
    if (turn === generation) busy.value = false;
  }
}
onMounted(loadStores);
</script>

<style scoped>
.lazada-flash { padding: 20px 24px; }
h1 { margin: 16px 0; font-size: 22px; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 18px; }
.controls span { color: var(--el-text-color-regular); font-size: 13px; }
.el-select { width: min(100%, 320px); }
.el-pagination { margin-top: 16px; justify-content: flex-end; }
</style>
