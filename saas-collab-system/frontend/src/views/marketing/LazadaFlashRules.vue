<template>
  <el-collapse v-model="panels" @change="open">
    <el-collapse-item title="店铺规则与场次预览" name="rules">
      <p>每日按店铺当地时间 00、06、12、18 点开场，每场 6 小时，支持跨日。保存规则和预览均不会修改平台活动。</p>
      <el-form v-if="rule" label-position="top" :disabled="busy">
        <el-alert v-if="rule.run_state==='deleted'" title="重新添加后默认停用，需在店铺运行中手动启用。" type="info" :closable="false" />
        <div class="fields">
          <el-form-item label="闪购折扣（%）">
            <el-input-number  :model-value="100-rule.discount_percent" @update:model-value="n=>rule.discount_percent=n?100-n:null" :min="1" :max="99" :precision="0" :disabled="!canEdit" />
          </el-form-item>
          <el-form-item label="每个 SKU 活动库存（件）">
            <el-input-number v-model="rule.stock" :min="1" :max="999999" :precision="0" :disabled="!canEdit" />
          </el-form-item>
          <el-form-item label="每次开启时段数">
            <el-input-number v-model="rule.run_count" :min="1" :max="28" :precision="0" :disabled="!canEdit" />
          </el-form-item>
        </div>
        <p v-if="valid">闪购价为促销价的 {{ 100 - rule.discount_percent }}%，可用库存少于 {{ rule.stock }} 件的 SKU 将被排除。</p>
        <p v-else>请填写折扣、库存和每次开启时段数。</p>
        <div class="actions">
          <el-button v-if="canEdit" type="primary" :disabled="!valid || (!dirty && rule.version > 0 && rule.run_state!=='deleted')" @click="save">保存规则</el-button>
          <el-date-picker v-model="day" type="date" value-format="YYYY-MM-DD" placeholder="留空查最近空档" @change="slots = []" />
          <el-button :disabled="dirty" @click="preview">{{ day ? '预览指定日期' : '查找下一场' }}</el-button>
          <el-button v-if="canPreview" :disabled="dirty || !valid" @click="emit('preview')">站斧预览（不提交）</el-button>
          <span v-if="dirty">请先保存修改再预览</span>
          <span v-else-if="!rule.version">当前使用默认规则</span>
        </div>
      </el-form>
      <p v-if="busy">正在读取或保存数据…</p>
      <p v-if="error" role="alert">{{ error }} <el-button link :disabled="busy" @click="reload">重新加载规则</el-button></p>
      <p v-else-if="saved && !dirty" role="status">规则已保存</p>
      <el-table v-if="slots.length && !dirty" :data="slots">
        <el-table-column prop="start" label="开始时间" min-width="175" />
        <el-table-column prop="end" label="结束时间" min-width="175" />
        <el-table-column label="场次建议" min-width="160">
          <template #default="{row}">{{ row.recommended && row.action==='ready' ? '最近空档 · 建议补建' : actions[row.action] }}</template>
        </el-table-column>
        <el-table-column label="相关活动 ID" min-width="175">
          <template #default="{row}">{{ row.activity_ids.join('、') || '—' }}</template>
        </el-table-column>
        <el-table-column v-if="canExecute" label="正式操作" width="140">
          <template #default="{row}">
            <el-button v-if="['ready','check','review'].includes(row.action)" link type="primary"
              @click="execution.show(row)">核对并执行</el-button>
          </template>
        </el-table-column>
      </el-table>
      <LazadaExecution v-if="canExecute" ref="execution" :store-id="storeId" @queued="slots = []" />
    </el-collapse-item>
  </el-collapse>
</template>

<script setup>
import LazadaExecution from './LazadaExecution.vue';
import { computed, ref, onMounted } from 'vue';
import { useAuthStore } from '../../stores/auth';
import { flashRequest } from '../../api/lazadaFlash';

const emit = defineEmits(['saved','preview']);
const props = defineProps({ expanded:Boolean, canPreview:Boolean, storeId: { type: Number, required: true } });
const panels=ref(props.expanded ? ['rules'] : []);
onMounted(()=>{ if (props.expanded) reload(); });
const auth = useAuthStore();
const execution = ref(null);
const canExecute = computed(() => auth.hasPermission('marketing.flash_sales.execute'));
const canEdit = computed(() => auth.hasPermission('marketing.flash_sales.configure'));
const actions = { ready: '可补建', past: '已到开始时间，跳过', conflict: '时段冲突，需核对',
  review: '已暂停，恢复前需确认', check: '已排期，核对配置', skip: '进行中，跳过' };
const rule = ref(null), original = ref(''), slots = ref([]), day = ref('');
const busy = ref(false), error = ref(''), saved = ref(false);
const dirty = computed(() => rule.value && JSON.stringify(rule.value) !== original.value);
const valid = computed(() => rule.value?.hours.length && (rule.value.run_count===undefined || (rule.value.run_count>=1 && rule.value.run_count<=28)) && rule.value.stock && rule.value.discount_percent);
const path = 'lazada/' + props.storeId + '/';

function open(names) {
  if (names.includes('rules') && !rule.value) reload();
}
async function run(task) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  saved.value = false;
  slots.value = [];
  try { await task(); }
  catch (e) { error.value = e.message || '请求失败，请重试'; }
  finally { busy.value = false; }
}
function setRule(data) {
  rule.value = data;
  original.value = JSON.stringify(data);
}
function reload() {
  return run(async () => setRule(await flashRequest(path + 'rules/')));
}
function save() {
  return run(async () => {
    setRule(await flashRequest(path + 'rules/', 'put', {...rule.value,hours:[0,6,12,18]}));
    saved.value = true;
    emit('saved');
  });
}
function preview() {
  return run(async () => {
    slots.value = [];
    const data = await flashRequest(path + 'slots/', 'get', undefined, day.value ? { day: day.value } : {});
    if (data.version !== rule.value.version) throw new Error('规则已更新，请重新加载。');
    slots.value = data.slots;
  });
}
</script>

<style scoped>
.fields, .actions { display: flex; flex-wrap: wrap; gap: 8px 20px; align-items: center; }
.actions { margin: 14px 0; }
p, .actions span { color: var(--el-text-color-regular); }
[role=alert] { color: var(--el-color-danger); }
.el-collapse { margin-bottom: 18px; }
</style>
