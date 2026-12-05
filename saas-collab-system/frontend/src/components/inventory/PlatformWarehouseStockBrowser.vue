<template>
  <section>
    <h1>店铺平台仓库存</h1>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-table v-loading="loading" :data="warehouses" row-key="id">
      <el-table-column prop="owner_store_name" label="店铺" min-width="180" />
      <el-table-column prop="name" label="店铺仓" min-width="200" />
      <el-table-column prop="country_code" label="国家" width="100" />
      <el-table-column label="操作" width="140"><template #default="{ row }"><el-button link type="primary" @click="showStock(row)">区域库存</el-button></template></el-table-column>
    </el-table>
    <PlatformWarehouseRegions v-model="open" :warehouse="selected" initial-tab="stock" read-only />
  </section>
</template>
<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue';
import { fetchPlatformStockWarehouses } from '../../api/masterData';
import PlatformWarehouseRegions from '../PlatformWarehouseRegions.vue';
const warehouses = ref([]);
const loading = ref(false);
const error = ref('');
const selected = ref(null);
const open = ref(false);
let disposed = false;
function showStock(row) { selected.value = row; open.value = true; }
async function load() {
  loading.value = true;
  try {
    const rows = [];
    let page = 1;
    while (!disposed) {
      const response = await fetchPlatformStockWarehouses({ status: 'active', page, page_size: 100 });
      if (!response?.success) throw new Error(response?.message || '平台仓列表加载失败');
      rows.push(...(response.data?.results || []).filter(row => row.warehouse_type === 'platform' && row.owner_store_id));
      if (!response.data?.next) break;
      page += 1;
    }
    if (!disposed) warehouses.value = rows;
  } catch (failure) { if (!disposed) error.value = failure.message || '平台仓列表加载失败'; }
  finally { if (!disposed) loading.value = false; }
}
onMounted(load);
onBeforeUnmount(() => { disposed = true; });
</script>
