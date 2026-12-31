<template>
  <section class="plans" aria-label="批量登记任务">
    <h3>跨页登记与任务回执</h3>
    <p>仅选可登记的新明细。待核、已有费用、草稿和差额不进入任务。</p>
    <div class="tools">
      <el-select v-model="ids" multiple collapse-tags aria-label="选择跨页账单" placeholder="选择一份或多份账单" :disabled="locked">
        <el-option v-for="file in available" :key="file.id" :label="file.file_name" :value="file.id" />
      </el-select>
      <el-select v-model="kind" aria-label="跨页费用范围" placeholder="全部可登记行" :disabled="locked">
        <el-option label="全部可登记行" value="" /><el-option label="订单处理费" value="order" /><el-option label="其他费用" value="other" />
      </el-select>
      <el-button :disabled="locked || !ids.length" @click="preview">预览跨页范围</el-button>
      <el-button :disabled="locked" @click="refresh">刷新任务</el-button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <section v-if="plan" aria-label="核对冻结范围">
      <p v-for="file in plan.files" :key="file.id">
        {{ file.name }} · 版本 {{ file.version }} · {{ file.selected }} 行 / {{ money(file.amount) }} 元 · {{ file.batches }} 批
        · 排除 {{ file.excluded }} 行（含待核 {{ file.pending }} 行）· 差额 {{ file.difference }} 元
        <strong v-if="file.cross_rows?.length"> · 跨仓收费 {{ file.cross_rows.length }} 行（提示，不拦截）</strong>
      </p>
      <strong>共 {{ plan.selected }} 行 / {{ money(plan.amount) }} 元，按文件分 {{ plan.batches }} 批，每批最多 500 行。</strong>
      <div class="tools">
        <el-checkbox v-model="checked" :disabled="locked">已核对所列文件、版本、金额和工作表覆盖</el-checkbox>
        <el-button type="primary" :disabled="!checked || locked" @click="submit(plan, 'plan_start')">确认并交后台登记</el-button>
      </div>
    </section>
    <article v-for="item in tasks" :key="item.id">
      <strong>{{ states[item.state] }} · 已办 {{ item.done }} / {{ item.selected }} 行 · {{ money(item.done_amount) }} 元</strong>
      <p>{{ item.files.map(f => f.name).join('、') }}</p>
      <p v-if="item.failure" role="alert">{{ item.failure }}</p>
      <details>
        <summary>查看成功回执（{{ item.receipts.length }} / {{ item.batches }} 批）</summary>
        <div v-for="batch in item.receipts" :key="batch.number">
          第 {{ batch.number }} 批 · {{ item.files.find(f => f.id === batch.upload_id)?.name }} · {{ money(batch.amount) }} 元 · {{ batch.completed_at }}
        </div>
      </details>
      <el-button v-if="['stalled','failed'].includes(item.state)" :disabled="locked" @click="submit(item, 'plan_resume')">
        从第 {{ item.next }} 批续办
      </el-button>
    </article>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { warehouseMoney as money } from '../utils/warehouseMoney';

const props = defineProps({ files:Array, disabled:Boolean, api:Function, url:String });
const emit = defineEmits(['updated','preview']);
const states = {queued:'后台处理中', stalled:'等待核实', failed:'未完成', completed:'全部完成'};
const ids = ref([]), kind = ref(''), plan = ref(null), checked = ref(false), tasks = ref([]);
const error = ref(''), busy = ref(false), locked = computed(() => props.disabled || busy.value);
const available = computed(() => props.files.filter(f => f.summary?.actual_v15 && ['ready','completed'].includes(f.status)));
const selected = computed(() => available.value.filter(f => ids.value.includes(f.id)).map(f => ({id:f.id, version:f.version, kind:kind.value})));
const selection = computed(() => JSON.stringify(selected.value));
watch(plan, value => emit('preview', value?.files || []));
watch(selection, () => { plan.value = null; checked.value = false; });
let timer, disposed = false;
async function run(fn) {
  if (locked.value) return;
  busy.value = true; error.value = '';
  try { await fn(); } catch (e) { error.value = e.message || '请刷新任务，核对回执。'; }
  finally { busy.value = false; }
}
async function preview() {
  await run(async () => {
    checked.value = false; plan.value = null;
    const original = selection.value;
    const result = await props.api({url:props.url, method:'post', data:{operation:'plan_preview', files:selected.value}});
    if (original === selection.value) plan.value = result;
  });
}
async function read() {
  const result = await props.api({url:props.url, params:{plans:'1'}});
  if (disposed) return;
  const changed = tasks.value.some(old => result.results.some(p => p.id === old.id && p.done !== old.done));
  tasks.value = result.results;
  if (changed) emit('updated');
  schedule();
}
function schedule() {
  clearTimeout(timer);
  if (!disposed && tasks.value.some(t => t.state === 'queued')) timer = setTimeout(refresh, 4000);
}
async function refresh() {
  if (locked.value) { schedule(); return; }
  await run(read);
}
async function submit(item, operation) {
  if (operation === 'plan_start' && (!checked.value || item !== plan.value)) return;
  await run(async () => {
    const result = await props.api({url:props.url, method:'post', data:{operation, plan:item.id, coverage_confirmed:true}});
    tasks.value = [result, ...tasks.value.filter(t => t.id !== result.id)];
    plan.value = null; checked.value = false; ids.value = [];
    schedule();
    await read();
  });
}
onMounted(refresh);
watch(() => props.disabled, value => { if (!value && !tasks.value.length) refresh(); });
onUnmounted(() => { disposed = true; clearTimeout(timer); });
</script>

<style scoped>
.plans { margin-top: 20px; border-top: 1px solid #dde4ed; overflow-wrap: anywhere; }
.tools { display: flex; gap: 10px; flex-wrap: wrap; margin: 12px 0; }
.tools .el-select { width: min(300px, 100%); }
article { padding: 12px 0; border-bottom: 1px solid #dde4ed; }
summary { cursor: pointer; }
[role="alert"] { color: #a53626; }
</style>
