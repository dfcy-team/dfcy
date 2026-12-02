<template>
  <el-dialog :model-value="modelValue" title="历史出库补采（只读）" width="760px" @close="$emit('update:modelValue', false)">
    <el-alert type="info" :closable="false" title="扫描耗尽不代表全月补齐；成功仅表示该轮完成。此面板仅读取任务配置、游标和运行记录。" />
    <el-button :loading="loading" @click="load">刷新</el-button>
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <template v-if="data">
      <p>任务 #{{ data.job.id }} · {{ data.window.start_date }} 至 {{ data.window.end_date }}（{{ data.window.timezone }}）</p>
      <p>执行策略：{{ data.execution_mode === 'night' ? '夜间' : '全天' }} · 状态：{{ data.is_enabled ? '启用' : '停用' }}</p>
      <p>单轮上限：{{ data.order_limit }} 单 / {{ data.budget_seconds }} 秒 · 扫描游标：{{ data.discovery.last_pk ?? '—' }}</p>
      <p>扫描耗尽：{{ String(data.discovery.scan_exhausted) }} · 权限阻断：{{ data.discovery.blocked_in_pass ?? '—' }}</p>
      <el-table :data="data.runs" size="small">
        <el-table-column prop="id" label="运行" /><el-table-column prop="status" label="状态" />
        <el-table-column prop="started_at" label="开始（UTC）" /><el-table-column prop="fetched_count" label="处理" />
        <el-table-column prop="failed_count" label="失败" /><el-table-column prop="error_code" label="错误" />
      </el-table>
    </template>
  </el-dialog>
</template>
<script setup>
import { ref, watch, onUnmounted } from 'vue';
import { fetchHistorySyncBatches } from '../api/integrations';
const props = defineProps({ modelValue: Boolean, job: Object });
defineEmits(['update:modelValue']);
const data = ref(null), error = ref(''), loading = ref(false);
let sequence = 0;
async function load() {
  const current = ++sequence; data.value = null; error.value = ''; loading.value = false;
  if (!props.modelValue || !props.job?.id) return;
  loading.value = true;
  try {
    const response = await fetchHistorySyncBatches({ sync_job_id: props.job.id, view: 'warehouse_history' });
    if (current !== sequence || !props.modelValue) return;
    if (!response?.success || response.data?.kind !== 'warehouse_history') throw new Error(response?.message || '读取失败');
    data.value = response.data;
  } catch (e) { if (current === sequence) error.value = e.message || '读取失败'; }
  finally { if (current === sequence) loading.value = false; }
}
watch(() => [props.modelValue, props.job?.id], load, { immediate: true });
onUnmounted(() => { sequence++; });
</script>
