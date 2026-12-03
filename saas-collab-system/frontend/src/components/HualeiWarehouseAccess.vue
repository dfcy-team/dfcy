<template>
  <section aria-label="华磊 WMS 接入">
    <el-alert :title="statusLabel" :type="state.status === 'verified' ? 'success' : 'info'" :closable="false"
      description="配置并保存华磊仓库凭据后，可单独进行库存只读校验；保存不会开始同步。" />
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-form label-position="top" @submit.prevent="save">
      <el-form-item label="合作方编码" required><el-input v-model="form.partner_code" :disabled="busy || !canManage" /></el-form-item>
      <el-form-item label="API 密钥" :required="!state.key_configured"><el-input v-model="form.api_key" type="password" autocomplete="new-password" :disabled="busy || !canManage" :placeholder="state.key_configured ? '密钥已保存，留空则保留' : '填写华磊提供的密钥'" /></el-form-item>
      <el-form-item label="外部仓库编码" required><el-input v-model="form.external_warehouse_code" :disabled="busy || !canManage" /></el-form-item>
      <el-button v-if="canManage" native-type="submit" type="primary" :loading="busy" :disabled="busy || !ready">保存配置</el-button>
    </el-form>
    <p>接口地址由系统固定配置。首期仅支持俄罗斯仓库的库存只读，不会读取订单或写入仓库数据。</p>
    <el-button v-if="canCheck && canManage" :loading="busy" :disabled="busy || !state.key_configured || !(state.warehouse_code || state.external_warehouse_code)" @click="check">校验已绑定仓库</el-button>
    <el-descriptions v-if="state.last_verified_at || state.message" :column="1" border>
      <el-descriptions-item label="校验结果">{{ state.message || statusLabel }}</el-descriptions-item>
      <el-descriptions-item v-if="state.inventory_count != null" label="库存记录数">{{ state.inventory_count }}</el-descriptions-item>
      <el-descriptions-item v-if="state.last_verified_at" label="最近校验时间">{{ state.last_verified_at }}</el-descriptions-item>
    </el-descriptions>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { requestApi } from '../api/request';

const props = defineProps({ warehouseId: { type: Number, required: true }, canManage: Boolean, canCheck: Boolean });
const emit = defineEmits(['changed']);
const state = ref({}), error = ref(''), busy = ref(false);
const form = reactive({ partner_code: '', api_key: '', external_warehouse_code: '' });
let generation = 0;
const ready = computed(() => form.partner_code.trim() && form.external_warehouse_code.trim() && (state.value.key_configured || form.api_key.trim()));
const statusLabel = computed(() => (state.value.status === 'verified' || state.value.verified) ? '华磊仓库校验已完成' : state.value.key_configured ? '配置已保存，可显式校验' : '尚未配置华磊仓库');

async function request(method, suffix = '', data) {
  const current = ++generation; busy.value = true; error.value = '';
  try {
    const response = await requestApi({ method, url: `/api/internal/integrations/warehouses/${props.warehouseId}/hualei-access/${suffix}`, ...(data ? { data } : {}), noMockFallback: true });
    if (!response?.success) throw new Error(response?.message || response?.data?.detail || '华磊仓库请求失败');
    if (current !== generation) return;
    state.value = response.data || {};
    form.partner_code = state.value.partner_code || '';
    form.external_warehouse_code = state.value.external_warehouse_code || state.value.warehouse_code || '';
    if (method === 'post') emit('changed');
  } catch (e) { if (current === generation) error.value = e.message || '华磊仓库请求失败'; }
  finally { if (current === generation) { busy.value = false; form.api_key = ''; } }
}
function save() {
  if (!busy.value && props.canManage && ready.value) request('post', '', { ...form, version: state.value.version || 0, idempotency_key: crypto.randomUUID() });
}
function check() {
  if (!busy.value && props.canCheck && props.canManage && (state.value.warehouse_code || state.value.external_warehouse_code)) request('post', 'check/', {});
}
watch(() => props.warehouseId, () => { state.value = {}; form.partner_code = ''; form.api_key = ''; form.external_warehouse_code = ''; request('get'); }, { immediate: true });
onBeforeUnmount(() => { generation++; form.api_key = ''; });
</script>

<style scoped>
section { display: grid; gap: 14px; }
p { line-height: 1.6; color: var(--el-text-color-secondary); }
</style>
