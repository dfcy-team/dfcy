<template>
  <el-dialog :model-value="true" title="订单推广登记 · 批量登记" width="min(1180px, 96vw)"
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @update:model-value="emit('close')">
    <el-form label-position="top" :disabled="busy" @submit.prevent>
      <div class="batch-inputs">
        <el-form-item label="平台订单号">
          <el-input v-model="numbers" type="textarea" :rows="3" placeholder="粘贴订单号，每行一个，最多 500 单" @input="items = []" />
        </el-form-item>
        <el-form-item label="批次汇率 · 1 元兑换当地币">
          <el-input v-model="rate" inputmode="decimal" placeholder="例如 9.15" @input="changed = true" />
        </el-form-item>
      </div>
      <p>菲律宾默认单价 7 元，泰国 8 元，空包费 1 元。不同币种请分批登记，费用按店铺当地下单日归属。</p>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <el-table v-if="items.length" :data="items" row-key="number" max-height="410">
        <el-table-column label="订单号 / 店铺" min-width="210">
          <template #default="{ row }"><strong>{{ row.number }}</strong><br>{{ row.platform }} · {{ row.store }} · {{ row.country }}</template>
        </el-table-column>
        <el-table-column prop="expense_date" label="下单日" width="115" />
        <el-table-column prop="order_amount" :label="'实付 (' + items[0].currency + ')'" align="right" width="115" />
        <el-table-column v-for="field in fees" :key="field.key" :label="field.label" width="115">
          <template #default="{ row }"><el-input v-model="row[field.key]" :aria-label="row.number + field.label" inputmode="decimal" @input="changed = true" /></template>
        </el-table-column>
        <el-table-column v-for="field in totals" :key="field.key" :label="field.label" align="right" min-width="115">
          <template #default="{ row }">{{ changed ? '待核算' : row[field.key] }}</template>
        </el-table-column>
      </el-table>
      <div class="batch-actions">
        <span v-if="items.length">共 {{ items.length }} 单 · 确认后立即生效并标记原订单</span>
        <el-button :disabled="busy" @click="emit('close')">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="!numbers.trim() || !rate.trim()" @click="submit">
          {{ !items.length ? '匹配订单' : changed ? '重新核算' : '确认登记' }}
        </el-button>
      </div>
    </el-form>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue';
import { ElDialog } from 'element-plus';

const props = defineProps({ initialNumber: String, request: { type: Function, required: true } });
const emit = defineEmits(['close', 'saved']);
const numbers = ref(props.initialNumber || ''), rate = ref(''), items = ref([]);
const busy = ref(false), changed = ref(false), error = ref('');
const fees = [{ key: 'unit_price', label: '单价（元）' }, { key: 'empty_fee', label: '空包费（元）' }];
const totals = computed(() => [
  { key: 'fee_amount', label: '发包价（元）' },
  { key: 'cost', label: '支出 (' + items.value[0]?.currency + ')' },
  { key: 'cost_cny', label: '支出（元）' },
]);

async function submit() {
  if (busy.value) return;
  const preview = !items.value.length || changed.value;
  const orders = items.value.length
    ? items.value.map(({ number, order_id, order_amount, currency, expense_date, unit_price, empty_fee }) =>
      ({ number, order_id, order_amount, currency, expense_date, unit_price, empty_fee }))
    : numbers.value.trim().split(/[\s,，]+/).filter(Boolean).map(number => ({ number }));
  busy.value = true;
  error.value = '';
  try {
    const result = await props.request({ method: 'post', url: '/api/internal/commerce/registrations/promotion/',
      data: { preview, orders, exchange_rate: rate.value.trim() } });
    if (preview) {
      items.value = result.items;
      changed.value = false;
    } else emit('saved', result.items.length);
  } catch (e) {
    error.value = Object.values(e.fields || {}).flat().join('；') || e.message || '请求失败，请核对登记记录后重试。';
  } finally {
    busy.value = false;
  }
}
defineExpose({ busy });
</script>

<style scoped>
.batch-inputs { display: grid; grid-template-columns: 2fr 1fr; gap: 20px; }
.batch-actions { display: flex; justify-content: flex-end; align-items: center; gap: 12px; margin-top: 20px; }
.batch-actions span { margin-right: auto; }
p { color: var(--el-text-color-secondary); margin: 0 0 16px; }
@media (max-width: 640px) { .batch-inputs { grid-template-columns: 1fr; gap: 0; } .batch-actions { flex-wrap: wrap; } }
</style>
