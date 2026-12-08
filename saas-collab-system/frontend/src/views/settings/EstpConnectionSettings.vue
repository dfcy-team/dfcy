<template>
  <el-form label-position="top" class="config-form" @submit.prevent>
    <el-alert v-if="message" :title="message" :type="messageType" :closable="false" />
    <el-form-item label="ESTP API 基础地址">
      <el-input v-model.trim="baseUrl" autocomplete="off" />
    </el-form-item>
    <el-form-item label="ESTP Token">
      <el-input v-model="token" type="password" autocomplete="new-password"
        :placeholder="configured ? '已托管，留空保留现有 Token' : '首次保存需要填写 Token'" />
    </el-form-item>
    <p>保存地址和 Token 后，可提交正式下单准入审批。任务同步关闭。</p>
    <el-button native-type="button" :loading="busy" @click="load">刷新</el-button>
    <el-button native-type="button" type="primary" :disabled="!loaded" :loading="busy" @click="save">保存 ESTP 接入</el-button>
    <el-divider />
    <el-form-item label="ESTP 正式仓库 StockId"><el-input v-model.trim="stockId" /></el-form-item>
    <el-form-item label="ESTP 正式国家 CountryId"><el-input v-model.trim="countryId" /></el-form-item>
    <el-form-item label="变更原因"><el-input v-model.trim="reason" maxlength="240" /></el-form-item>
    <el-button native-type="button" :disabled="!configured || busy || !stockId || !countryId || reason.length < 5"
      :loading="busy" @click="submitApproval">提交正式下单审批</el-button>
  </el-form>
</template>

<script setup>
import { onMounted, ref } from 'vue';
import { requestApi } from '../../api/request';

const props = defineProps({ warehouseId: { type: Number, required: true } });
const baseUrl = ref('');
const token = ref('');
const version = ref(0);
const configured = ref(false);
const loaded = ref(false);
const busy = ref(false);
const message = ref('');
const messageType = ref('warning');
const stockId = ref('');
const countryId = ref('');
const reason = ref('');

async function update(method, data) {
  busy.value = true;
  message.value = '';
  try {
    const response = await requestApi({ method, url: `/api/internal/integrations/warehouses/${props.warehouseId}/estp-access/`, data, noMockFallback: true });
    if (!response.success) {
      messageType.value = 'warning';
      message.value = '无法读取或保存 ESTP 配置，请检查权限、地址、Token 或当前配置版本。';
      return;
    }
    const state = response.data;
    baseUrl.value = state.base_url;
    version.value = state.version;
    configured.value = state.token_configured;
    loaded.value = true;
    if (method === 'post') {
      token.value = '';
      messageType.value = 'success';
      message.value = 'ESTP 配置已保存，正式下单仍受逐仓映射、统一合同审批和运行开关控制。';
    }
  } catch {
    messageType.value = 'warning';
    message.value = 'ESTP 配置请求未完成，请刷新状态后再操作。';
    if (method === 'get') loaded.value = false;
  } finally {
    busy.value = false;
  }
}

function load() {
  return update('get');
}

function save() {
  return update('post', {
    base_url: baseUrl.value,
    ...(token.value ? { token: token.value } : {}),
    version: version.value,
    idempotency_key: crypto.randomUUID(),
  });
}

async function submitApproval() {
  busy.value = true;
  try {
    const response = await requestApi({
      method: 'post',
      url: `/api/internal/integrations/warehouses/${props.warehouseId}/estp-production/submit/`,
      data: { stock_id: stockId.value, country_id: countryId.value, reason: reason.value },
      noMockFallback: true,
    });
    messageType.value = response.success ? 'success' : 'warning';
    message.value = response.success ? `已提交待审批版本 #${response.data.version_id}` : '提交失败，请核对正式地址、仓库参数和审批权限。';
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>
