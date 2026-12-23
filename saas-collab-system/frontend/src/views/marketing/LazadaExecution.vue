<template>
  <div>
    <el-button link @click="refresh" :loading="reading">刷新站斧执行记录</el-button>
    <p v-if="historyError" role="alert">{{ historyError }}</p>
    <div v-if="tasks.length" class="history-filter">
      <el-input v-model.trim="lookup" clearable placeholder="任务号、活动 ID 或日期" style="width:240px" />
      <el-select v-model="result" clearable placeholder="全部结果" style="width:170px">
        <el-option v-for="s in statuses" :key="s" :value="s" :label="s" />
      </el-select>
      当前记录匹配 {{ matches.length }} / {{ tasks.length }} 条
    </div>
    <el-table v-if="tasks.length" :data="matches">
      <el-table-column type="expand">
        <template #default="{row}">
          <p>任务 #{{ row.id }} · {{ row.preview ? '只读预览' : '正式执行' }} · 来源 {{ row.source || '—' }} · 目标 {{ row.activity_id || '—' }}</p>
          <p>创建时间 {{ row.created_at || '—' }} · 状态 {{ row.status }} · 核对 SKU {{ row.verified ?? '—' }} · 库存差异 {{ row.differences ?? '—' }}</p>
        </template>
      </el-table-column>
      <el-table-column label="触发方式" width="100"><template #default="{row}">{{ row.scheduled ? '定时' : '手动' }}</template></el-table-column>
      <el-table-column label="飞书通知" width="145"><template #default="{row}">{{ row.notification || '—' }}</template></el-table-column>
      <el-table-column label="任务号" prop="id" width="100" />
      <el-table-column label="店铺开始时间" prop="start" min-width="165" />
      <el-table-column label="活动 ID" min-width="160">
        <template #default="{row}">{{ row.preview ? '来源 ' + row.source : row.activity_id }}</template>
      </el-table-column>
      <el-table-column label="执行结果" min-width="180">
        <template #default="{row}">{{ row.preview ? '复制预览 · ' + (previewStates[row.status] || row.status) : states[row.status] || row.status }}
          <span v-if="row.preview && row.differences"> · {{ row.differences }} 条库存差异，请重新预览</span>
          <span v-if="row.preview && row.verified"> · {{ row.verified }} SKU</span></template>
      </el-table-column>
    </el-table>
    <el-dialog v-model="open" title="站斧正式执行" width="min(780px, 94vw)" append-to-body
      :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
      <p>{{ labels[slot.action] }} · {{ slot.start }} 至 {{ slot.end }}</p>
      <p v-if="slot.activity_ids.length">目标活动 {{ slot.activity_ids[0] }}</p>
      <el-input v-model.trim="source" placeholder="输入完整来源活动 ID，新建请使用已结束活动" :disabled="busy"
        @input="plan = null; confirmed = false" />
      <el-button @click="preview" :disabled="busy || !/^[0-9]{1,24}$/.test(source)">核对商品与价格</el-button>
      <el-alert v-if="error" type="error" :title="error" :closable="false" />
      <template v-if="plan">
        <p>{{ plan.store }} · {{ plan.rows.length }} 个 SKU · 促销价 × {{ 100 - plan.discount }}% · 每个 {{ plan.stock }} 件</p>
        <el-table :data="plan.rows" max-height="250">
          <el-table-column prop="seller_sku" label="商家 SKU" />
          <el-table-column prop="sku_id" label="SKU ID" />
          <el-table-column prop="promotion" label="促销价 ₱" />
          <el-table-column prop="price" label="闪购价 ₱" />
        </el-table>
        <p>正式提交后将按时生效。编辑会移除清单以外的规格。</p>
        <el-checkbox v-if="slot.action === 'review'" v-model="confirmed">确认先激活该暂停活动，再按清单编辑</el-checkbox>
        <el-button type="primary" :loading="busy" :disabled="slot.action === 'review' && !confirmed"
          @click="enqueue">确认下发并正式执行</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

const props = defineProps({historyOnly:Boolean, storeId: {type: Number, required: true}});
const emit = defineEmits(['queued']);
const path = 'lazada/' + props.storeId + '/execution/';
const labels = {ready:'复制新建', check:'编辑待开始活动', review:'激活并编辑'};
const previewStates = {pending:'等待站斧',running:'核对中',success:'核对一致，未提交',failed:'核对未通过，未提交',cancelled:'已过期'};
const states = {pending:'等待站斧领取', running:'执行中', success:'已核实待开始', failed:'失败并已暂停',
  cancelled:'已取消', manual_required:'需人工核对，请勿重复提交'};
const open = ref(false), busy = ref(false), confirmed = ref(false), reading = ref(false);
const lookup = ref(''), result = ref('');
const statusLabel = t => (t.preview ? previewStates : states)[t.status] || t.status;
const statuses = computed(() => [...new Set(tasks.value.map(statusLabel))]);
const matches = computed(() => tasks.value.filter(t => (!result.value || statusLabel(t) === result.value)
  && [t.id,t.source,t.activity_id,t.start].some(v => String(v ?? '').includes(lookup.value))));
const slot = ref({activity_ids:[]}), source = ref(''), plan = ref(null), tasks = ref([]);
const error = ref(''), historyError = ref('');
let timer, disposed = false;
function show(row) {
  slot.value = row;
  source.value = error.value = '';
  confirmed.value = false;
  plan.value = null;
  open.value = true;
}
async function refresh() {
  if (reading.value || disposed) return;
  clearTimeout(timer);
  reading.value = true;
  historyError.value = '';
  try {
    tasks.value = (await flashRequest(path)).rows;
    if (!disposed && tasks.value.some(t => ['pending','running'].includes(t.status))) timer = setTimeout(refresh, 5000);
  } catch (e) {
    historyError.value = e.message || '读取执行记录失败';
  } finally { reading.value = false; }
}
async function preview() {
  busy.value = true;
  error.value = '';
  plan.value = null;
  confirmed.value = false;
  try {
    const result = await flashRequest(path, 'post', {op:'preview', source:source.value, start:slot.value.start});
    const s = result.slot;
    if (s.action !== slot.value.action || s.start !== slot.value.start || s.end !== slot.value.end ||
        s.activity_ids.join() !== slot.value.activity_ids.join()) throw new Error('场次已变化，请重新预览场次。');
    plan.value = result;
  } catch (e) {
    error.value = e.message || '无法核对商品';
  } finally { busy.value = false; }
}
async function enqueue() {
  const p = plan.value;
  if (busy.value || !p || (p.slot.action === 'review' && !confirmed.value)) return;
  busy.value = true;
  try {
    const task = await flashRequest(path, 'post', {op:'enqueue', ticket:p.ticket, store:p.store, source:p.source,
      start:p.slot.start, action:p.slot.action, targets:p.slot.activity_ids, count:p.rows.length,
      discount:p.discount, stock:p.stock, confirm_resume:confirmed.value});
    open.value = false;
    tasks.value = [task];
    emit('queued');
    await refresh();
  } catch (e) {
    error.value = (e.message || '下发未确认') + '，请先核对执行记录。';
    await refresh();
  } finally {
    plan.value = null;
    busy.value = false;
  }
}
onBeforeUnmount(() => { disposed = true; clearTimeout(timer); });
onMounted(() => { if (props.historyOnly) refresh(); });
defineExpose({show});
</script>
