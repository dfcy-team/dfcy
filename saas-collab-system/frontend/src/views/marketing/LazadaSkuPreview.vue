<template>
  <el-dialog v-model="open" :title="'SKU 预览 · ' + activity" width="min(960px, 94vw)">
    <p v-if="slot">店铺当地时间 · {{ slot.start }} 至 {{ slot.end }} · 复制预览</p>
    <p v-if="loading">正在读取活动和商品库存…</p>
    <el-alert v-else-if="error" type="error" :title="error" :closable="false" />
    <template v-else-if="data">
      <p>按已保存规则计算，当前促销价 × {{ 100 - data.discount }}%，每个 SKU {{ data.stock }} 件。仅预览，未提交。</p>
      <p>共 {{ data.rows.length }} 个 SKU，可用 {{ data.eligible }} 个，排除 {{ data.rows.length - data.eligible }} 个。</p>
      <div class="filters">
        <el-input v-model.trim="query" clearable placeholder="商品编号 / SKU 编号 / 商家 SKU" />
        <el-select v-model="scope" aria-label="参加状态">
          <el-option label="全部规格" value="all" /><el-option label="可参加" value="ready" /><el-option label="已排除" value="excluded" />
        </el-select>
      </div>
      <el-table :data="filtered" max-height="420">
        <el-table-column prop="item_id" label="商品编号" min-width="125" />
        <el-table-column prop="seller_sku" label="商家 SKU" min-width="160" />
        <el-table-column prop="sku_id" label="SKU ID" min-width="140" />
        <el-table-column prop="available" label="可用库存" width="95" />
        <el-table-column prop="promotion" label="促销价 ₱" width="105" />
        <el-table-column prop="price" label="闪购价 ₱" width="105" />
        <el-table-column prop="quantity" label="活动库存" width="95" />
        <el-table-column label="结果" min-width="160">
          <template #default="{row}">{{ row.reason || '可用' }}</template>
        </el-table-column>
      </el-table>
      <p v-if="slot">只核对复制页的价格和库存，核对后自动关闭，不会提交或激活。</p>
      <p v-if="slot && !bound">该店铺未绑定可用的站斧执行端，仅显示 API 预览。</p>
      <el-button v-if="slot && bound" type="primary" :loading="sending" :disabled="!data.eligible || !data.snapshot"
        @click="queueDraft">站斧复制核对（不提交）</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

const props = defineProps({ bound: Boolean, storeId: {type: Number, required: true} });
const open = ref(false), loading = ref(false), activity = ref(''), error = ref(''), data = ref(null);
const emit = defineEmits(['queued']);
const query = ref(''), scope = ref('all'), slot = ref(null), sending = ref(false);
const filtered = computed(() => (data.value?.rows || []).filter(r =>
  (scope.value === 'all' || (scope.value === 'excluded') === Boolean(r.reason))
  && [r.item_id, r.sku_id, r.seller_sku].some(v => String(v || '').toLowerCase().includes(query.value.toLowerCase()))));
let generation = 0;
async function queueDraft() {
  if (!props.bound || sending.value || !slot.value || !data.value?.snapshot) return;
  const turn = generation;
  sending.value = true;
  try {
    await flashRequest('lazada/' + props.storeId + '/execution/', 'post', {
      op:'draft', source:activity.value, start:slot.value.start, snapshot:data.value.snapshot,
    });
    if (turn === generation) { open.value = false; emit('queued'); }
  } catch (e) {
    if (turn === generation) error.value = (e.message || '预览任务未确认') + '，请先查看执行记录。';
  } finally { sending.value = false; }
}
async function show(id, target = null, version) {
  query.value = '';
  scope.value = 'all';
  slot.value = target;
  const turn = ++generation;
  activity.value = id;
  open.value = loading.value = true;
  error.value = '';
  data.value = null;
  try {
    const result = await flashRequest('lazada/' + props.storeId + '/sku-preview/', 'get', undefined, {activity_id: id});
    if (target && version !== result.version) throw new Error('规则已变化，请重新预览。');
    if (turn === generation) data.value = result;
  } catch (e) {
    if (turn === generation) error.value = e.message || '预览失败';
  } finally {
    if (turn === generation) loading.value = false;
  }
}
defineExpose({show});
</script>

<style scoped>
.filters { display:flex; gap:12px; margin:12px 0; }
.el-select { width:160px; }
</style>
