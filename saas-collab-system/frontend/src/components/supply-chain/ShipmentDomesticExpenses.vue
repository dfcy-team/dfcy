<script setup>
import { ElMessageBox } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { requestApi } from '../../api/request';
import { createIdempotencyKey } from '../../api/supplyChainV2';
import PaymentLedgerV2 from './PaymentLedgerV2.vue';

const props = defineProps({ shipment: Object, editable: Boolean, disabled: Boolean, hideSave: Boolean, transportDefaults: Object });
const emit = defineEmits(['updated']);
const groups = ref([]), lines = ref([]), suppliers = ref([]), carriers = ref([]);
const legacyFee = ref(null), legacyAction = ref(''), legacyGroupId = ref([]);
const correctionReason = ref(''), historicalCorrection = ref(null);
const loaded = ref(false), baseline = ref('');
const dirty = computed(() => loaded.value && (JSON.stringify(lines.value) !== baseline.value || !!legacyAction.value));
function advanceVersion(previous, next) { if (version.value === previous) version.value = next; }
const loading = ref(false), saving = ref(false), error = ref(''), version = ref(0);
const ledgerOpen = ref(false), ledgerGroup = ref(null);
let generation = 0;
let pending = null;
const url = computed(() => `/api/internal/supply-chain/v2/supplier-shipments/${props.shipment.id}/domestic-expenses/`);
function failureMessage(response) {
  const detail = response?.data?.detail ?? response?.detail;
  const flatten = value => typeof value === 'string' ? value : Array.isArray(value)
    ? value.map(flatten).filter(Boolean).join('；') : value && typeof value === 'object'
      ? Object.entries(value).map(([key, item]) => `${key}：${flatten(item)}`).join('；') : '';
  return flatten(detail) || flatten(response?.data?.errors) || response?.message || '费用操作失败，请稍后重试';
}
function operationError(e) {
  if (e?.response?.data) return failureMessage(e.response.data);
  if (e?.code === 'ECONNABORTED' || /timeout|timed out/i.test(e?.message || '')) return '请求超时，保存结果待确认；请保留输入并重试';
  return e?.message || '费用操作失败，请稍后重试';
}
function unwrap(response) {
  if (!response?.success) throw new Error(failureMessage(response));
  return response.data;
}
function assign(data) {
  legacyFee.value = data.legacy_fee || null;
  historicalCorrection.value = data.historical_fee_correction || null;
  legacyAction.value = '';
  correctionReason.value = '';
  legacyGroupId.value = [];
  groups.value = data.groups || [];
  lines.value = (data.lines || []).map(line => ({ ...line }));
  suppliers.value = data.suppliers || [];
  carriers.value = data.carriers || [];
  version.value = data.version;
  baseline.value = JSON.stringify(lines.value);
}
async function load() {
  if (dirty.value) { error.value = '存在未保存费用，请先保存后刷新付款汇总'; return false; }
  const token = ++generation;
  loading.value = true;
  error.value = '';
  try {
    const data = unwrap(await requestApi({ method: 'get', url: url.value }));
    if (token === generation) { assign(data); loaded.value = true; }
  } catch (e) {
    if (token === generation) error.value = operationError(e);
  } finally {
    if (token === generation) loading.value = false;
  }
}
function add(name = '国内运费') {
  const defaults = props.transportDefaults || props.shipment;
  lines.value.push({ name, amount: '', currency: 'CNY',
    payee_type: defaults.domestic_freight_settlement_mode !== 'company_direct' ? 'supplier' : 'carrier',
    payee_id: defaults.domestic_freight_settlement_mode !== 'company_direct'
      ? props.shipment.supplier_id : defaults.domestic_carrier_id,
    include_in_cost: true, method: 'volume', notes: '' });
}
async function save() {
  if (loading.value || !loaded.value) { error.value = '费用尚未成功加载，请关闭重开后重试'; return false; }
  if (!dirty.value) return true;
  if (lines.value.some(row => !row.name?.trim() || !Number.isFinite(Number(row.amount)) || (legacyAction.value === 'replace' ? Number(row.amount) < 0 : Number(row.amount) <= 0) || (Number(row.amount) > 0 && !row.payee_id))) { error.value = '请填写费用名称、大于零的金额及收款单位'; return false; }
  if (saving.value || props.disabled || !props.editable) return false;
  const body = { expected_version: version.value, lines: lines.value };
  if (Number(legacyFee.value?.amount) > 0 && lines.value.length) {
    if (!legacyAction.value) { error.value = '请选择更正/替换历史费用或另增费用'; return false; }
    body.legacy_action = legacyAction.value;
    if (legacyAction.value === 'replace') {
      if (!correctionReason.value.trim()) { error.value = '请填写历史费用更正原因'; return false; }
      if (!legacyFee.value.can_replace) { error.value = legacyFee.value.blocked_reason; return false; }
      const total = lines.value.reduce((sum, row) => sum + Number(row.amount), 0);
      try { await ElMessageBox.confirm(`历史费用 ${legacyFee.value.amount} → ${total.toFixed(4)} ${legacyFee.value.currency}；已付 ${legacyFee.value.paid_amount}；剩余 ${total.toFixed(4)}。已计成本需复算后生成新成本版本。更正原因：${correctionReason.value.trim()}`, '确认历史费用更正', { type: 'warning' }); } catch { return false; }
      body.legacy_correction = true;
      body.legacy_correction_reason = correctionReason.value.trim();
      body.legacy_correction_confirmed = true;
      body.legacy_expected_version = legacyFee.value.version;
      body.legacy_replacement_amount = lines.value.reduce((sum, row) => sum + Number(row.amount), 0).toFixed(4);
    }
  }
  return submit(body);
}
async function replaceExisting() {
  if (saving.value || loading.value || !loaded.value || props.disabled || !props.editable) return false;
  const selected = groups.value.filter(row => legacyGroupId.value.includes(row.id));
  const amount = selected.reduce((sum, row) => sum + Math.round(Number(row.amount) * 10000), 0);
  if (!selected.length || selected.some(row => row.currency !== legacyFee.value.currency) || amount !== Math.round(Number(legacyFee.value.amount) * 10000)) {
    error.value = '请选择同币种且合计等于历史金额的人工费用记录'; return false;
  }
  if (dirty.value) { error.value = '请先保存明细修改，再替换历史费用'; return false; }
  return submit({ expected_version: version.value,
    legacy_action: 'replace', legacy_group_ids: selected.map(row => row.id),
    legacy_expected_version: legacyFee.value.version, legacy_replacement_amount: (amount / 10000).toFixed(4) });
}
async function submit(body) {
  const signature = JSON.stringify(body);
  if (pending?.signature !== signature) pending = { signature, key: createIdempotencyKey() };
  saving.value = true;
  error.value = '';
  try {
    const data = unwrap(await requestApi({ method: 'put', url: url.value, data: body,
      headers: { 'Idempotency-Key': pending.key } }));
    assign(data);
    emit('updated', { version: data.version });
    pending = null;
    return true;
  } catch (e) { error.value = operationError(e); return false; }
  finally { saving.value = false; }
}
function payeeName(row) { return (row.payee_type === 'supplier' ? suppliers.value : carriers.value).find(p => p.id === row.payee_id)?.name || '待选择收款单位'; }
function payments(group) {
  ledgerGroup.value = group;
  ledgerOpen.value = true;
}
watch(() => props.shipment.id, () => { pending = null; loaded.value = false; lines.value = []; load(); }, { immediate: true });
defineExpose({ save, dirty, load, advanceVersion });
</script>

<template>
  <section v-loading="loading" class="shipment-expenses">
    <h3>国内运输费用明细</h3>
    <el-alert v-if="error" :title="error" type="error" :closable="false"/>
    <p v-if="historicalCorrection">历史费用已更正，原值保留在历史修订中；已计入成本的单据需复算后生成新的成本版本。</p>
    <div v-if="legacyFee && Number(legacyFee.amount) > 0" class="legacy-resolution">
      <p>历史费用：{{ legacyFee.amount }} {{ legacyFee.currency || '币种待核对' }}；请人工确认与本次费用的关系。</p>
      <el-radio-group v-if="editable" v-model="legacyAction" :disabled="saving || disabled">
        <el-radio value="replace" label="replace" :disabled="!legacyFee.can_replace">更正/替换历史费用</el-radio>
        <el-radio value="additional" label="additional">另增费用（保留历史费用）</el-radio>
      </el-radio-group>
      <div v-if="editable && groups.length" class="expense-actions">
        <el-select v-model="legacyGroupId" multiple placeholder="选择已维护的同笔人工费用" :disabled="saving || disabled">
          <el-option v-for="group in groups" :key="group.id" :value="group.id" :label="`${group.payee_name} · ${group.amount} ${group.currency}（记录 ${group.id}）`"/>
        </el-select>
        <el-button :disabled="saving || disabled || !legacyGroupId.length || !legacyFee.can_replace" :loading="saving" @click="replaceExisting">以此人工记录替换历史费用</el-button>
      </div>
      <small>替换保留人工记录的原金额及付款记录；另增费用将同时保留历史费用。请按实际业务选择。</small>
      <el-input v-if="legacyAction === 'replace'" v-model="correctionReason" placeholder="请输入历史费用更正原因（金额0表示取消错误费用）" :disabled="saving || disabled" maxlength="2000"/>
      <small v-if="legacyFee.blocked_reason">{{ legacyFee.blocked_reason }}</small>
    </div>
    <el-table :data="lines" border empty-text="暂无我司承担费用；需要付款时添加费用">
      <el-table-column label="费用项目" min-width="150"><template #default="{row}">
        <el-input v-model="row.name" :disabled="!editable || saving || disabled" placeholder="运费 / 装卸费 / 提货费"/>
      </template></el-table-column>
      <el-table-column label="金额 / 币种" min-width="180"><template #default="{row}">
        <el-input v-model="row.amount" :disabled="!editable || saving || disabled" placeholder="0.0000"/>
        <details><summary>更多设置</summary><el-input v-model="row.currency" maxlength="3" :disabled="!editable || saving || disabled" placeholder="CNY"/></details>
      </template></el-table-column>
      <el-table-column label="收款单位" min-width="210"><template #default="{row}">
        <el-select v-model="row.payee_type" :disabled="!editable || saving || disabled" @change="row.payee_id = null">
          <el-option label="供应商" value="supplier"/><el-option label="承运商" value="carrier"/>
        </el-select>
        <el-select v-model="row.payee_id" filterable :disabled="!editable || saving || disabled" placeholder="选择收款单位">
          <el-option v-for="party in row.payee_type === 'supplier' ? suppliers : carriers" :key="party.id" :value="party.id" :label="party.name"/>
        </el-select>
      </template></el-table-column>
      <el-table-column label="成本分摊" min-width="150"><template #default="{row}">
        <el-checkbox v-model="row.include_in_cost" :disabled="!editable || saving || disabled">计入本发货单成本</el-checkbox>
        <details v-if="row.include_in_cost"><summary>分摊设置</summary><el-select v-model="row.method" :disabled="!editable || saving || disabled">
          <el-option label="按数量" value="quantity"/><el-option label="按体积" value="volume"/>
          <el-option label="按重量" value="weight"/>
        </el-select></details>
      </template></el-table-column>
      <el-table-column label="备注" min-width="150"><template #default="{row}">
        <el-input v-model="row.notes" :disabled="!editable || saving || disabled"/><small>付款给 {{ payeeName(row) }}；{{ row.include_in_cost ? '成本计入当前发货单' : '不计入商品成本' }}</small>
      </template></el-table-column>
      <el-table-column v-if="editable" label="操作" width="75"><template #default="{$index}">
        <el-button link type="danger" :disabled="saving || disabled" @click="lines.splice($index, 1)">删除</el-button>
      </template></el-table-column>
    </el-table>
    <div v-if="editable" class="expense-actions">
      <el-button :disabled="saving || disabled" @click="add('其他费用')">＋其他费用</el-button>
      <el-button v-for="name in ['国内运费','装卸费','提货费']" :key="name" :disabled="saving || disabled" @click="add(name)">＋{{name}}</el-button>
      <el-button v-if="!hideSave" type="primary" :loading="saving" :disabled="disabled" @click="save">保存费用</el-button>
    </div>
    <el-table v-if="groups.length" :data="groups" border>
      <el-table-column prop="payee_name" label="收款单位" min-width="160"/>
      <el-table-column prop="currency" label="币种" width="85"/>
      <el-table-column prop="amount" label="应付金额" min-width="110"/>
      <el-table-column prop="requested_amount" label="申请中" min-width="110"/>
      <el-table-column prop="paid_amount" label="已付款" min-width="110"/>
      <el-table-column prop="remaining_amount" label="待付款" min-width="110"/>
      <el-table-column label="付款" width="130"><template #default="{row}">
        <el-button link type="primary" @click="payments(row)">申请 / 查看付款</el-button>
      </template></el-table-column>
    </el-table>
    <el-dialog v-model="ledgerOpen" title="国内运输费用付款" append-to-body width="min(1100px, 96vw)" @closed="load">
      <PaymentLedgerV2 v-if="ledgerOpen && ledgerGroup" kind="domestic_expense" :id="ledgerGroup.id" :disabled="disabled"/>
    </el-dialog>
  </section>
</template>

<style scoped>
.shipment-expenses { margin: 16px 0; padding: 16px; border: 1px solid #dce4ef; border-radius: 6px; }
.shipment-expenses h3 { margin: 0 0 12px; font-size: 15px; }
.expense-actions { display: flex; gap: 10px; margin: 12px 0; }
</style>
