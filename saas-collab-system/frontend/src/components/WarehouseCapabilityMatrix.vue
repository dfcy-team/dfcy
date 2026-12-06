<template>
  <el-alert title="仓库只读开关来自共享接入配置审批；本页检查不会刷新令牌或启用同步任务。" type="info" :closable="false" show-icon />
  <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
  <label>授权记录<select v-model="status" aria-label="仓库授权记录" @change="changeStatus"><option value="active">当前有效授权</option><option value="">全部授权（含历史）</option><option value="revoked">已撤销授权</option><option value="expired">已过期授权</option><option value="pending">待授权</option><option value="error">异常授权</option></select></label>
  <el-table v-loading="loading" :data="rows" row-key="id" border stripe empty-text="当前权限范围内没有符合条件的仓库授权">
    <el-table-column label="平台" min-width="180"><template #default="{ row }">{{ row.platform_name || '未关联平台' }}<small v-if="row.platform_code">（{{ row.platform_code }}）</small></template></el-table-column>
    <el-table-column label="仓库" min-width="180"><template #default="{ row }">{{ row.warehouse_name || '未命名' }}（{{ row.warehouse_code }}）</template></el-table-column>
    <el-table-column label="接入配置" min-width="180"><template #default="{ row }">{{ row.config_name || '未提供' }}</template></el-table-column>
    <el-table-column label="授权状态" width="110"><template #default="{ row }">{{ statusLabels[row.status] || row.status }}</template></el-table-column>
    <el-table-column label="服务商仓库编码" min-width="150"><template #default="{ row }">{{ row.external_warehouse_code || '未提供' }}</template></el-table-column>
    <el-table-column label="读取" width="120"><template #default="{ row }">{{ row.read_enabled ? '开启（配置审批）' : '关闭（配置审批）' }}</template></el-table-column>
    <el-table-column label="写入" width="90"><template #default>关闭</template></el-table-column>
    <el-table-column label="连接检查" width="130"><template #default="{ row }">{{ labels[row.validation_status] || '未检查' }}</template></el-table-column>
    <el-table-column label="最近检查（UTC）" min-width="170"><template #default="{ row }">{{ row.last_verified_at || '未检查' }}</template></el-table-column>
    <el-table-column label="令牌到期（UTC）" min-width="170"><template #default="{ row }">{{ row.provider === 'best_ecapi' ? '签名认证，无 OAuth 到期时间' : row.oauth_expires_at || '未记录' }}</template></el-table-column>
    <el-table-column label="操作" min-width="230"><template #default="{ row }">
      <el-button v-if="row.provider === 'best_ecapi'" @click="router.push('/master-data/warehouses')">到仓库档案验证百世</el-button>
      <el-button v-else :disabled="!canCheck || !row.read_enabled || row.status !== 'active' || !row.oauth_token_available || Boolean(checking)" :loading="checking === row.id" @click="check(row)">只读检查</el-button>
      <el-button @click="router.push({ path: '/integrations/configs', query: { config_id: row.integration_config_id } })">查看接入配置</el-button>
    </template></el-table-column>
  </el-table>
  <el-pagination v-model:current-page="page" :total="total" :page-size="20" layout="total, prev, pager, next" @current-change="load" />
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import { useAuthStore } from '../stores/auth';
import { fetchWarehouseAuthorizations, checkJifengWarehouse } from '../api/integrations';

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const rows = ref([]);
const page = ref(1);
const total = ref(0);
const status = ref('active');
let loadVersion = 0;
const loading = ref(false);
const checking = ref(null);
const error = ref('');
const labels = { incomplete: '待补充', pending: '未检查当前令牌', verified: '检查通过', failed: '检查失败' };
const statusLabels = { active: '有效', pending: '待授权', disabled: '已停用', revoked: '已撤销', expired: '已过期', error: '异常' };
const canCheck = computed(() => auth.hasPermission('integrations.run_live_readonly'));

async function load() {
  const version = ++loadVersion;
  loading.value = true;
  rows.value = [];
  total.value = 0;
  error.value = '';
  try {
    const response = await fetchWarehouseAuthorizations({ page: page.value, page_size: 20, ...(status.value ? { status: status.value } : {}), ...(route.query.warehouse_id ? { warehouse_id: route.query.warehouse_id } : {}) });
    if (version !== loadVersion) return;
    if (!response?.success) throw new Error(response?.message || '读取仓库授权失败');
    rows.value = response.data?.results || [];
    total.value = Number(response.data?.count || 0);
  } catch (reason) { if (version === loadVersion) { rows.value = []; total.value = 0; error.value = reason?.message || '读取仓库授权失败'; } }
  finally { if (version === loadVersion) loading.value = false; }
}
function changeStatus() { page.value = 1; load(); }
async function check(row) {
  if (!canCheck.value || !row.read_enabled || row.status !== 'active' || checking.value) return;
  try { await ElMessageBox.confirm('调用绑定仓库的一页库存只读接口（1 条）。不刷新令牌，不启用任务。是否继续？', '确认只读检查', { type: 'warning' }); } catch { return; }
  checking.value = row.id;
  try {
    const response = await checkJifengWarehouse(row.id);
    if (!response?.success) throw new Error(response?.message || '只读检查失败');
    ElMessage.success('仓库只读检查通过，任务启停状态未改变。');
  } catch (reason) { ElMessage.error(reason?.message || '只读检查失败'); }
  finally { checking.value = null; await load(); }
}
onMounted(load);
watch(() => route.query.warehouse_id, () => { page.value = 1; load(); });
defineExpose({ load });
</script>
