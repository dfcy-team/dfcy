<template>
  <el-collapse v-model="opened">
    <el-collapse-item title="站斧核对记录" name="checks">
      <div class="intro">
        <span>核对活动状态和 SKU 数量，不修改活动。显示最近 20 条，等待领取时请确认执行端在线。</span>
        <el-button :loading="loading" @click="refresh">刷新记录</el-button>
      </div>
      <el-alert v-if="error" type="error" :title="error" :closable="false" />
      <el-table :data="rows" empty-text="暂无核对记录">
        <el-table-column label="下发时间" min-width="170">
          <template #default="{row}">{{ new Date(row.created_at).toLocaleString('zh-CN') }}</template>
        </el-table-column>
        <el-table-column prop="activity_id" label="活动 ID" min-width="165" />
        <el-table-column label="下发时 API 数据" min-width="145">
          <template #default="{row}">{{ status[row.expected_status] || row.expected_status }} · {{ row.expected_count }} SKU</template>
        </el-table-column>
        <el-table-column label="站斧读取结果" min-width="145">
          <template #default="{row}">{{ row.actual_status ? (status[row.actual_status] || row.actual_status) + ' · ' + row.actual_count + ' SKU' : '—' }}</template>
        </el-table-column>
        <el-table-column label="核对结果" min-width="110">
          <template #default="{row}">
            <el-tag :type="row.matched ? 'success' : pendingStates.has(row.status) ? 'info' : 'warning'">
              {{ row.status === 'success' ? (row.matched ? '一致' : '不一致') : labels[row.status] || row.status }}
            </el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-collapse-item>
  </el-collapse>
</template>

<script setup>
import { onBeforeUnmount, ref, watch } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

const props = defineProps({ storeId: {type: Number, required: true} });
const path = 'lazada/' + props.storeId + '/checks/';
const rows = ref([]), opened = ref([]), error = ref(''), loading = ref(false);
const sending = ref(new Set());
const labels = {pending: '等待领取', claimed: '已领取', running: '核对中', retrying: '等待重试',
  manual_required: '需人工检查', failed: '核对失败', cancelled: '已取消'};
const pendingStates = new Set(['pending', 'claimed', 'running', 'retrying']);
const status = {NOT_START: '未开始', ONGOING: '进行中', SUSPEND: '已暂停', FINISH: '已结束'};
let timer, generation = 0, disposed = false;

function pending(id) {
  return sending.value.has(id) || rows.value.some(row => row.activity_id === id && pendingStates.has(row.status));
}
function stop() {
  clearTimeout(timer);
  generation++;
  loading.value = false;
}
async function refresh() {
  stop();
  const turn = generation;
  loading.value = true;
  error.value = '';
  try {
    const data = await flashRequest(path);
    if (turn !== generation) return;
    rows.value = data.rows;
    if (data.rows.some(row => pendingStates.has(row.status))) timer = setTimeout(refresh, 5000);
  } catch (e) {
    if (turn === generation) error.value = e.message || '读取核对记录失败';
  } finally {
    if (turn === generation) loading.value = false;
  }
}
async function enqueue(id) {
  if (pending(id)) return;
  sending.value.add(id);
  stop();
  error.value = '';
  try {
    await flashRequest(path, 'post', {activity_id: id});
    if (disposed) return;
    if (opened.value.includes('checks')) await refresh();
    else opened.value = ['checks'];
  } catch (e) {
    error.value = e.message || '下发失败，请刷新记录后核对';
    opened.value = ['checks'];
  } finally {
    sending.value.delete(id);
  }
}
watch(opened, names => {
  if (!names.includes('checks')) stop();
  else if (!error.value) refresh();
});
onBeforeUnmount(() => { disposed = true; stop(); });
defineExpose({enqueue, pending});
</script>

<style scoped>
.el-collapse { margin-bottom: 18px; }
.intro { display: flex; align-items: center; justify-content: space-between; gap: 12px; color: var(--el-text-color-regular); }
</style>
