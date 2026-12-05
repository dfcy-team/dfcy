<template>
  <el-dialog v-model="open" :title="`${warehouse?.name || ''} · 区域仓位`" width="min(1000px, 96vw)" append-to-body destroy-on-close>
    <el-alert title="按店铺归集平台区域和仓点，包含平台返回的分拣点。店铺归属国家用于业务权限，实际节点可能位于其他国家。" type="info" :closable="false" />
    <el-tabs v-model="tab"><el-tab-pane v-if="!readOnly" label="区域仓位" name="regions" /><el-tab-pane v-if="auth.hasPermission('sales_management.view')" label="区域库存" name="stock" /></el-tabs>
    <AdminResourcePage v-if="warehouse && tab === 'stock'" :key="`stock-${warehouse.id}`" title="区域库存" entity-label="库存" :show-summary="false" :loader="loadStock" :columns="stockColumns" :form-fields="[]" search-label="商品编码">
      <template #before-filters><p>{{ snapshotAt ? `快照时间：${snapshotAt}` : '尚无完整区域库存快照' }}</p><p v-if="onHandTotal !== null">当前筛选在库合计 {{ onHandTotal }}</p><p v-if="stockTotal !== null">当前筛选可售合计 {{ stockTotal }}</p><p v-else-if="snapshotAt">可售数量尚未完整提供</p></template>
    </AdminResourcePage>
    <AdminResourcePage v-if="warehouse && tab === 'regions' && !readOnly" :key="warehouse.id" title="区域仓位" entity-label="区域仓位"
      :loader="loadRegions" :columns="columns" :form-fields="fields"
      :create-handler="canCreate ? createRegion : undefined" :edit-handler="canManage ? updateRegion : undefined"
      create-permission="masterdata.manage" manage-permission="masterdata.manage">
      <el-alert v-if="!warehouse.owner_store_id" title="请先绑定所属店铺，再维护区域仓位。" type="warning" :closable="false" />
    </AdminResourcePage>
  </el-dialog>
</template>
<script setup>
import { computed, ref, watch } from 'vue';
import AdminResourcePage from './AdminResourcePage.vue';
import { fetchPlatformWarehouseLocations, fetchPlatformWarehouseStock, createMasterData, updateMasterData } from '../api/masterData';
import { useAuthStore } from '../stores/auth';
const props = defineProps({ modelValue: Boolean, warehouse: { type: Object, default: null }, initialTab: { type: String, default: 'regions' }, readOnly: Boolean });
const emit = defineEmits(['update:modelValue']);
const auth = useAuthStore();
const tab = ref(props.initialTab);
watch(() => props.modelValue, value => { if (value) tab.value = props.initialTab; });
const snapshotAt = ref(null);
const stockTotal = ref(null);
const onHandTotal = ref(null);
let stockRequest = 0;
watch(() => props.warehouse?.id, () => { stockRequest += 1; snapshotAt.value = null; stockTotal.value = null; onHandTotal.value = null; });
const stockColumns = [
  { prop: 'source_sku', label: '商品编码', width: 180 }, { prop: 'region_name', label: '区域仓', width: 180 },
  { prop: 'region_type', label: '平台节点类型', options: [{ value: 'SORT', label: '分拣点' }] },
  { prop: 'on_hand_qty', label: '在库' }, { prop: 'available_qty', label: '可售' },
  { prop: 'reserved_qty', label: '占用' }, { prop: 'in_transit_qty', label: '在途' }, { prop: 'defective_qty', label: '残次' },
];
async function loadStock(params) {
  const requestId = ++stockRequest;
  const response = await fetchPlatformWarehouseStock(props.warehouse.id, { ...params, source_sku: params.search || '' });
  if (requestId === stockRequest && response?.success) { snapshotAt.value = response.data.snapshot_at_utc; stockTotal.value = response.data.totals?.available_qty ?? null; onHandTotal.value = response.data.totals?.on_hand_qty ?? null; }
  return response;
}
const open = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) });
const canManage = computed(() => !props.readOnly && !auth.authorizationStale && auth.hasPermission('masterdata.manage') && Boolean(props.warehouse?.owner_store_id));
const canCreate = computed(() => canManage.value && auth.hasAllDataScopeFor('masterdata.manage'));
const columns = [
  { prop: 'code', label: '区域编码', width: 150 }, { prop: 'name', label: '区域仓名称', width: 200 },
  { prop: 'external_warehouse_id', label: '平台仓库 ID', width: 180 },
  { prop: 'external_warehouse_code', label: '平台仓库代码', width: 180 },
  { prop: 'provider_location_type', label: '平台节点类型', options: [{ value: 'SORT', label: '分拣点' }] },
  { prop: 'status', label: '状态', options: [{ label: '启用', value: 'active' }, { label: '停用', value: 'inactive' }] },
];
const fields = [
  { key: 'code', label: '区域编码', required: true }, { key: 'name', label: '区域仓名称', required: true },
  { key: 'external_warehouse_id', label: '平台仓库 ID' }, { key: 'external_warehouse_code', label: '平台仓库代码' },
  { key: 'status', label: '状态', type: 'select', default: 'active', required: true,
    options: [{ label: '启用', value: 'active' }, { label: '停用', value: 'inactive' }] },
];
function loadRegions(params) { return fetchPlatformWarehouseLocations({ ...params, warehouse_id: props.warehouse.id }); }
function payload(form) {
  return { code: form.code, name: form.name, external_warehouse_id: form.external_warehouse_id || null,
    external_warehouse_code: form.external_warehouse_code || null, status: form.status,
    warehouse_id: props.warehouse.id, country_code: props.warehouse.country_code };
}
function createRegion(form) { return createMasterData('platform-warehouse-locations', payload(form)); }
function updateRegion(id, form) { return updateMasterData('platform-warehouse-locations', id, payload(form)); }
</script>
