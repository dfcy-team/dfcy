<template>
  <el-card header="ESTP 易速菲" shadow="never">
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <el-descriptions v-else-if="status" :column="2" border>
      <el-descriptions-item label="运行模式">正式接入</el-descriptions-item>
      <el-descriptions-item label="生产准入">
        <el-tag :type="status.approved_warehouse_count ? 'success' : 'warning'">
          {{ status.approved_warehouse_count ? '已有仓库审批' : '尚无已批准仓库' }}
        </el-tag>
      </el-descriptions-item>
      <el-descriptions-item v-if="mode === 'config'" label="ESTP 正式接口" :span="2">{{ status.formal_base_url }}</el-descriptions-item>
      <el-descriptions-item label="地址配置">{{status.formal_address_configured ? '已保存':'未保存'}}</el-descriptions-item><el-descriptions-item label="Token">{{status.token_configured ? '已托管':'未配置'}}</el-descriptions-item><el-descriptions-item label="仓库审批">{{status.approved_warehouse_count}} / {{status.bound_warehouse_count}}</el-descriptions-item><el-descriptions-item label="正式下单">{{status.production_order_enabled ? '已开启':'关闭'}}</el-descriptions-item>
      <el-descriptions-item label="任务同步">关闭</el-descriptions-item>
    </el-descriptions>
    <el-button :loading="loading" @click="load">检查 ESTP 状态</el-button>
  </el-card>
</template>

<script setup>
import { onMounted, ref } from 'vue';
import { requestApi } from '../../api/request';

defineProps({ mode: { type: String, required: true } });
const loading = ref(false);
const status = ref(null);
const error = ref('');

async function load() {
  loading.value = true;
  error.value = '';
  try {
    const response = await requestApi({
      method: 'get',
      url: '/api/internal/integrations/warehouse-api/estp/status/',
      noMockFallback: true,
    });
    status.value = response.success ? response.data : null;
    if (!status.value) error.value = '无法读取 ESTP 状态，请检查仓库 API 查看权限或稍后重试。';
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>
