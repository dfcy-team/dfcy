<template>
  <el-dialog v-model="open" :title="'SKU 预览 · ' + activity" width="min(960px, 94vw)">
    <p v-if="loading">正在读取活动和商品库存…</p>
    <el-alert v-else-if="error" type="error" :title="error" :closable="false" />
    <template v-else-if="data">
      <p>按已保存规则计算，当前促销价 × {{ 100 - data.discount }}%，每个 SKU {{ data.stock }} 件。仅预览，未提交。</p>
      <p>共 {{ data.rows.length }} 个 SKU，可用 {{ data.eligible }} 个，排除 {{ data.rows.length - data.eligible }} 个。</p>
      <el-table :data="data.rows" max-height="420">
        <el-table-column prop="seller_sku" label="商家 SKU" min-width="160" />
        <el-table-column prop="sku_id" label="SKU ID" min-width="140" />
        <el-table-column prop="available" label="可用库存" width="95" />
        <el-table-column prop="promotion" label="促销价 ₱" width="105" />
        <el-table-column prop="price" label="闪购价 ₱" width="105" />
        <el-table-column label="结果" min-width="160">
          <template #default="{row}">{{ row.reason || '可用' }}</template>
        </el-table-column>
      </el-table>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

const props = defineProps({ storeId: {type: Number, required: true} });
const open = ref(false), loading = ref(false), activity = ref(''), error = ref(''), data = ref(null);
let generation = 0;
async function show(id) {
  const turn = ++generation;
  activity.value = id;
  open.value = loading.value = true;
  error.value = '';
  data.value = null;
  try {
    const result = await flashRequest('lazada/' + props.storeId + '/sku-preview/', 'get', undefined, {activity_id: id});
    if (turn === generation) data.value = result;
  } catch (e) {
    if (turn === generation) error.value = e.message || '预览失败';
  } finally {
    if (turn === generation) loading.value = false;
  }
}
defineExpose({show});
</script>
