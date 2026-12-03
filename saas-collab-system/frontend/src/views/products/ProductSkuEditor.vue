<template>
  <section class="sku-editor" v-loading="loading">
    <header class="editor-head">
      <div class="head-main">
        <el-button text @click="goBack">← 返回商品明细</el-button>
        <div>
          <div class="eyebrow">单个 SKU 编辑</div>
          <h1>{{ form.sku_code || '商品明细' }}</h1>
        </div>
        <el-tag :type="form.is_active ? 'success' : 'info'">{{ form.is_active ? '在售' : '停用' }}</el-tag>
      </div>
      <div class="head-actions">
        <el-button @click="reload">取消修改</el-button>
        <el-button v-if="canManageAliases" @click="openIdentityEditor">修正商品身份</el-button>
        <el-button type="primary" :loading="saving" :disabled="imageUploading" @click="save">保存</el-button>
      </div>
    </header>

    <div class="editor-layout">
      <aside class="anchor-nav">
        <strong>编辑目录</strong>
        <a v-for="item in anchors" :key="item.id" :href="`#${item.id}`">{{ item.label }}</a>
      </aside>

      <main class="editor-main">
        <el-alert title="编码、所属SPU、颜色和规格请通过修正商品身份调整；库存来自仓库同步，仅供查看。" type="info" :closable="false" show-icon />

        <section id="basic" class="editor-card">
          <div class="section-title"><h2>基本信息</h2><span>维护 SKU 名称、图片和销售状态</span></div>
          <div class="basic-grid">
            <div class="image-box" @click="previewVisible = Boolean(form.image_url)">
              <el-image v-if="form.image_url" :src="imageSrc(form.image_url)" fit="contain" />
              <span v-else>暂无图片</span>
              <small>{{ form.image_url ? '点击放大' : '填写图片链接后预览' }}</small>
            </div>
            <el-form label-position="top" class="form-grid">
              <el-form-item label="SKU 商品名称" class="span-2"><el-input v-model="form.product_name" maxlength="200" show-word-limit /></el-form-item>
              <el-form-item label="新 SKU 编码"><el-input v-model="form.sku_code" disabled /></el-form-item>
              <el-form-item label="旧 SKU 编码">
                <el-input
                  v-model="form.legacy_sku_code"
                  maxlength="160"
                  :disabled="!canEditLegacyCodes"
                  :placeholder="canEditLegacyCodes ? '请输入旧 SKU 编码' : '需要商品编辑权限'"
                  data-testid="legacy-sku-code-input"
                />
                <div class="field-hint">{{ canEditLegacyCodes ? '此处直接编辑旧 SKU 编码；编码、所属SPU、颜色和规格的受控变更请使用“修正商品身份”。' : '需要商品编辑权限。' }}</div>
              </el-form-item>
              <el-form-item label="新 SPU 编码"><el-input :model-value="form.spu_code || '-'" disabled /></el-form-item>
              <el-form-item label="旧 SPU 编码"><el-input :model-value="form.legacy_spu_code || '未填写'" disabled /></el-form-item>
              <el-form-item label="颜色编码"><el-input :model-value="form.color_code || '-'" disabled /></el-form-item>
              <el-form-item label="规格"><div><div v-for="(value, key) in (form.spec_values || {})" :key="key">{{ dimensionName(key) }}：{{ value }}</div><span v-if="!Object.keys(form.spec_values || {}).length">{{ form.specification || '-' }}</span></div></el-form-item>
              <el-form-item label="计量单位"><el-input v-model="form.unit" placeholder="如：件" /></el-form-item>
              <el-form-item label="销售状态"><el-switch v-model="form.is_active" active-text="在售" inactive-text="停用" /></el-form-item>
              <el-form-item label="图片链接" class="span-2"><el-input v-model="form.image_url" placeholder="https://... 或 /media/product-images/..." /></el-form-item>
              <el-form-item label="本地图片" class="span-2"><input type="file" accept="image/*" :disabled="imageUploading || saving" @change="uploadLocalImage" /><span v-if="imageUploading">正在上传…</span></el-form-item>
            </el-form>
          </div>
        </section>

        <section v-if="canViewAliases" id="aliases" class="editor-card">
          <div class="section-title"><h2>历史 SKU 别名</h2><span>当前内部码：{{ form.sku_code || '—' }}；报表来源码单独保留</span></div>
          <el-table :data="aliasRows" empty-text="暂无历史别名">
            <el-table-column prop="alias_code" label="来源旧码" min-width="150" />
            <el-table-column prop="effective_from" label="生效日期" width="130" />
            <el-table-column prop="effective_to" label="结束日期" width="130"><template #default="{ row }">{{ row.effective_to || '持续生效' }}</template></el-table-column>
            <el-table-column prop="source" label="来源" width="100"><template #default="{ row }">{{ row.source === 'recode' ? '改码' : '手动' }}</template></el-table-column>
            <el-table-column prop="reason" label="原因" min-width="180" show-overflow-tooltip />
            <el-table-column prop="version_no" label="版本" width="80" />
            <el-table-column v-if="canManageAliases" label="操作" width="120"><template #default="{ row }"><el-button v-if="!row.effective_to" link type="primary" @click="openCloseAlias(row)">结束生效期</el-button></template></el-table-column>
          </el-table>
          <el-form v-if="canManageAliases" inline class="alias-form" @submit.prevent="addAlias">
            <el-form-item label="旧 SKU"><el-input v-model.trim="aliasForm.alias_code" maxlength="160" /></el-form-item>
            <el-form-item label="生效日期"><el-date-picker v-model="aliasForm.effective_from" type="date" value-format="YYYY-MM-DD" /></el-form-item>
            <el-form-item label="原因"><el-input v-model.trim="aliasForm.reason" maxlength="400" /></el-form-item>
            <el-button type="primary" :loading="aliasSaving" @click="addAlias">添加别名</el-button>
          </el-form>
          <el-dialog v-model="closeAliasOpen" title="结束别名生效期" width="440px">
            <el-form label-position="top"><el-form-item label="结束日期"><el-date-picker v-model="closeForm.effective_to" type="date" value-format="YYYY-MM-DD" /></el-form-item><el-form-item label="原因"><el-input v-model.trim="closeForm.reason" maxlength="400" /></el-form-item></el-form>
            <template #footer><el-button @click="closeAliasOpen = false">取消</el-button><el-button type="primary" :loading="aliasSaving" @click="closeAlias">确认结束</el-button></template>
          </el-dialog>
        </section>

        <section id="price" class="editor-card">
          <div class="section-title"><h2>价格信息</h2><span>维护参考成本价</span></div>
          <el-form label-position="top" class="compact-grid">
            <el-form-item label="参考成本价"><el-input-number v-model="form.purchase_price" :min="0" :precision="4" controls-position="right" /></el-form-item>
          </el-form>
        </section>

        <section id="attributes" class="editor-card">
          <div class="section-title"><h2>商品属性</h2><span>补充商品说明与报关信息</span></div>
          <el-form label-position="top" class="form-grid">
            <el-form-item label="产地国家"><el-input v-model="form.origin_country" /></el-form-item>
            <el-form-item label="HS 编码"><el-input v-model="form.hs_code" /></el-form-item>
            <el-form-item label="材质"><el-input v-model="form.material" /></el-form-item>
            <el-form-item label="卖点" class="span-2"><el-input v-model="form.selling_points" type="textarea" :rows="2" /></el-form-item>
            <el-form-item label="商品描述" class="span-2"><el-input v-model="form.product_description" type="textarea" :rows="4" /></el-form-item>
          </el-form>
        </section>

        <section id="other" class="editor-card">
          <div class="section-title"><h2>其他信息</h2><span>普通 SKU 的附加设置</span></div>
          <el-form label-position="top" class="compact-grid">
            <el-form-item label="库存类型">
              <el-select v-model="form.inventory_type" clearable placeholder="请选择">
                <el-option label="实体商品" value="physical" />
                <el-option label="虚拟商品" value="virtual" />
              </el-select>
            </el-form-item>
          </el-form>
        </section>

        <section id="package" class="editor-card">
          <div class="section-title"><h2>重量信息</h2><span>尺寸统一使用厘米，重量使用克</span></div>
          <el-form label-position="top" class="measure-grid">
            <el-form-item label="包装重量 (g)"><el-input-number v-model="form.package_weight" :min="0" :precision="3" /></el-form-item>
            <el-form-item label="长 (cm)"><el-input-number v-model="form.package_length_cm" :min="0" :precision="3" /></el-form-item>
            <el-form-item label="宽 (cm)"><el-input-number v-model="form.package_width_cm" :min="0" :precision="3" /></el-form-item>
            <el-form-item label="高 (cm)"><el-input-number v-model="form.package_height_cm" :min="0" :precision="3" /></el-form-item>
            <el-form-item label="包装体积 (m³)"><el-input-number v-model="form.package_volume" :min="0" :precision="6" /></el-form-item>
            <el-button class="volume-button" @click="calculateVolume">按长宽高计算体积</el-button>
          </el-form>
        </section>

        <section id="mapping" class="editor-card">
          <div class="section-title"><h2>店铺 SKU 匹配</h2><span>展示各店铺与当前内部 SKU 的对应关系</span></div>
          <el-table :data="platformRows" empty-text="暂无平台 SKU 映射">
            <el-table-column prop="platform_name" label="平台" width="120" />
            <el-table-column prop="store_name" label="店铺" min-width="150" />
            <el-table-column prop="title" label="平台商品" min-width="210" show-overflow-tooltip />
            <el-table-column prop="platform_product_id" label="Item ID" min-width="140" />
            <el-table-column prop="variant" label="属性" min-width="140" show-overflow-tooltip />
            <el-table-column prop="platform_sku" label="平台 SKU" min-width="150" />
            <el-table-column label="映射状态" width="110"><template #default="{ row }"><el-tag size="small" :type="row.mapping ? 'success' : 'info'">{{ row.mapping ? '已映射' : '待确认' }}</el-tag></template></el-table-column>
          </el-table>
        </section>

        <section id="inventory" class="editor-card">
          <div class="section-title"><h2>仓库与库存</h2><span>仓库同步库存，只读展示</span></div>
          <el-table :data="warehouseRows" empty-text="暂无仓库库存记录">
            <el-table-column prop="warehouse_name" label="仓库" min-width="160" />
            <el-table-column prop="warehouse_code" label="仓库编码" width="130" />
            <el-table-column prop="source_sku" label="仓库 SKU" min-width="150" />
            <el-table-column prop="on_hand_qty" label="在库数量" width="110" align="right" />
            <el-table-column prop="reserved_qty" label="已锁" width="90" align="right" />
            <el-table-column prop="available_qty" label="可用库存" width="110" align="right" />
            <el-table-column prop="snapshot_at_utc" label="库存更新时间" min-width="180" />
          </el-table>
        </section>

        <section id="history" class="editor-card">
          <div class="section-title"><h2>修改记录</h2><span>追踪当前 SKU 的操作历史</span></div>
          <el-table :data="auditRows" empty-text="暂无修改记录">
            <el-table-column prop="created_at" label="时间" min-width="180" />
            <el-table-column prop="operator_name" label="操作人" width="130" />
            <el-table-column prop="action" label="操作" width="140" />
            <el-table-column prop="module" label="模块" min-width="140" />
          </el-table>
        </section>
      </main>
    </div>

    <el-dialog v-model="identityOpen" title="受控修正 SKU 身份" width="560px" :close-on-click-modal="false">
      <el-alert title="将按商品编码规则生成新 SKU；历史订单和组合成分关联保持不变。" type="warning" :closable="false" />
      <el-form label-position="top" class="identity-form">
        <el-form-item label="所属 SPU"><el-select v-model="identityForm.spu_id" filterable><el-option v-for="item in identitySpus" :key="item.id" :label="`${item.spu_code} ${item.product_name || ''}`" :value="item.id" /></el-select></el-form-item>
        <el-form-item label="颜色"><el-select v-model="identityForm.color_code" filterable clearable><el-option v-for="color in identityColors" :key="color.code" :label="`${color.code} ${color.name}`" :value="color.code" /><el-option v-if="identityForm.color_code && !identityColors.some(color => color.code === identityForm.color_code)" :label="`历史值：${identityForm.color_code}（不在当前字典）`" :value="identityForm.color_code" /></el-select></el-form-item>
        <el-form-item v-for="dimension in selectedDimensions" :key="dimension.code" :label="dimension.name || dimension.code"><el-select v-model="identityForm.spec_values[dimension.code]" filterable clearable :placeholder="dimensionOptions(dimension).length ? '请选择' : '字典暂无选项，可保留已有值'"><el-option v-for="option in dimensionOptions(dimension)" :key="option" :label="option" :value="option" /><el-option v-if="identityForm.spec_values[dimension.code] && !dimensionOptions(dimension).includes(identityForm.spec_values[dimension.code])" :label="`历史值：${identityForm.spec_values[dimension.code]}（不在当前字典）`" :value="identityForm.spec_values[dimension.code]" /></el-select></el-form-item>
        <div v-if="!selectedDimensions.length && Object.keys(identityForm.spec_values).length">当前 SPU 无规格维度，保留的历史规格：<span v-for="(value, key) in identityForm.spec_values" :key="key">{{ dimensionName(key) }}：{{ value }} </span></div>
        <el-form-item label="旧 SKU 编码"><el-input v-model="identityForm.legacy_sku_code" maxlength="160" /></el-form-item>
      </el-form>
      <div v-if="identityPreview" class="identity-preview"><div>当前：{{ identityPreview.before.sku_code }}</div><div>生成：{{ identityPreview.after.sku_code }}</div><div>所属 SPU：{{ identityPreview.after.spu_code }}</div><div v-for="conflict in identityPreview.conflicts" :key="conflict">冲突：{{ conflict }}</div></div>
      <template #footer><el-button @click="identityOpen = false">取消</el-button><el-button :loading="identityLoading" @click="previewIdentity">预览</el-button><el-button type="primary" :disabled="!identityPreview || identityPreview.conflicts?.length" :loading="identityLoading" @click="confirmIdentity">确认修正</el-button></template>
    </el-dialog>
    <el-image-viewer v-if="previewVisible" :url-list="[imageSrc(form.image_url)]" @close="previewVisible = false" />
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { formatApiError } from '../../api/request';
import { uploadProductSkuImage, fetchProductSku, updateProductSku, updateProductSkuStatus, fetchProductSkuAliases, createProductSkuAlias, closeProductSkuAlias, fetchProductSkuIdentityOptions, previewProductSkuIdentity, confirmProductSkuIdentity } from '../../api/products';
import { fetchPlatformProductDetails, fetchWarehouseSkus } from '../../api/platformProductDetails';
import { fetchOperationLogs } from '../../api/audit';
import { apiBaseUrl } from '../../api/baseUrl';
import { collectionRows, detailData } from '../../utils/businessResponse';
import { useAuthStore } from '../../stores/auth';
import { filterSpecValuesForDimensions, specDimensionLabel } from '../../utils/skuIdentity';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const loading = ref(false);
const saving = ref(false);
const previewVisible = ref(false);
const identityOpen = ref(false), identityLoading = ref(false), identityPreview = ref(null);
const identitySpus = ref([]), identityColors = ref([]);
const identityForm = reactive({ spu_id: null, color_code: '', spec_values: {}, legacy_sku_code: '' });
const selectedDimensions = computed(() => identitySpus.value.find(item => item.id === identityForm.spu_id)?.spec_dimensions || []);
function dimensionOptions(dimension) { return Array.isArray(dimension.values) ? dimension.values : []; }
function dimensionName(code) { return specDimensionLabel(code, selectedDimensions.value); }
let identityReady = false;
watch(() => identityForm.spu_id, (id, old) => { if (identityReady && old && id !== old) identityForm.spec_values = filterSpecValuesForDimensions(identityForm.spec_values, identitySpus.value.find(item => item.id === id)?.spec_dimensions || []); });
watch(identityForm, () => { identityPreview.value = null; }, { deep: true });
const platformRows = ref([]);
const warehouseRows = ref([]);
const auditRows = ref([]);
const aliasRows = ref([]);
const aliasSaving = ref(false), closeAliasOpen = ref(false), closingAlias = ref(null);
const aliasForm = reactive({ alias_code: '', effective_from: '', reason: '' });
const closeForm = reactive({ effective_to: '', reason: '' });
const originalActive = ref(true);
const canManageAliases = computed(() => Boolean(auth.currentUser?.is_superuser || auth.hasPermission?.('products.master.manage')));
const canViewAliases = computed(() => Boolean(auth.currentUser?.is_superuser || auth.hasPermission?.('products.master.view') || canManageAliases.value));
const canEditLegacyCodes = computed(() => Boolean(auth.currentUser?.is_superuser || auth.hasPermission?.('products.master.manage') || auth.hasPermission?.('products.bundle.manage')));
const form = reactive({});
const anchors = [
  { id: 'basic', label: '基本信息' }, { id: 'price', label: '价格信息' },
  { id: 'attributes', label: '商品属性' }, { id: 'other', label: '其他信息' }, { id: 'package', label: '重量信息' },
  { id: 'mapping', label: '店铺 SKU 匹配' }, { id: 'inventory', label: '仓库与库存' },
  { id: 'aliases', label: '历史 SKU 别名' },
  { id: 'history', label: '修改记录' },
];
const variantText = computed(() => [form.color_code, form.specification].filter(Boolean).join(' / ') || '-');
const rowsOf = (response) => collectionRows(response?.data);
const imageSrc = (url) => !url || /^https?:/i.test(url) ? url : `${apiBaseUrl}${url}`;
function aliasError(response) {
  const detail = response?.data && typeof response.data === 'object' ? Object.entries(response.data).map(([key, value]) => `${key}: ${Array.isArray(value) ? value.join('、') : value}`).join('；') : '';
  return [response?.message || formatApiError(response), detail].filter(Boolean).join('（') + (detail ? '）' : '');
}
const goBack = () => router.push('/products/details');

const imageUploading = ref(false);
async function uploadLocalImage(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  imageUploading.value = true;
  try {
    const response = await uploadProductSkuImage(route.params.id, file);
    const imageUrl = detailData(response.data)?.image_url;
    if (!response.success || !imageUrl) throw new Error(response.message || '图片上传失败');
    form.image_url = imageUrl;
    ElMessage.success('图片已上传');
  } catch (error) { ElMessage.error(error?.message || '图片上传失败'); }
  finally { imageUploading.value = false; event.target.value = ''; }
}

async function reload() {
  loading.value = true;
  const skuResponse = await fetchProductSku(route.params.id);
  if (!skuResponse.success) {
    ElMessage.error(skuResponse.message || '商品明细加载失败'); loading.value = false; return;
  }
  const sku = detailData(skuResponse.data) || skuResponse.data || {};
  Object.assign(form, sku);
  originalActive.value = Boolean(sku.is_active);
  const code = sku.sku_code || '';
  const [platform, warehouse, audit, aliases] = await Promise.allSettled([
    fetchPlatformProductDetails({ internal_sku_id: route.params.id, page: 1, page_size: 100 }),
    fetchWarehouseSkus({ search: code, page: 1, page_size: 100 }),
    fetchOperationLogs({ object_type: 'ProductSKU', object_id: String(route.params.id), page: 1, page_size: 50 }),
    canViewAliases.value ? fetchProductSkuAliases(route.params.id) : Promise.resolve(null),
  ]);
  platformRows.value = platform.status === 'fulfilled' ? rowsOf(platform.value).filter(row => Number(row.internal_sku) === Number(route.params.id) || row.internal_sku_code === code) : [];
  warehouseRows.value = warehouse.status === 'fulfilled' ? rowsOf(warehouse.value).filter(row => Number(row.internal_sku_id) === Number(route.params.id) || row.internal_sku_code === code) : [];
  auditRows.value = audit.status === 'fulfilled' ? rowsOf(audit.value) : [];
  aliasRows.value = aliases.status === 'fulfilled' && aliases.value?.success ? (aliases.value.data?.items || []) : [];
  loading.value = false;
}

async function openIdentityEditor() {
  identityPreview.value = null;
  identityReady = false;
  const response = await fetchProductSkuIdentityOptions(route.params.id, { include_dictionaries: true });
  if (!response.success || !response.data?.spus) { ElMessage.error(response.message || '身份字典加载失败'); return; }
  identitySpus.value = response.data.spus; identityColors.value = response.data.colors || [];
  Object.assign(identityForm, { spu_id: form.spu, color_code: form.color_code || '', spec_values: { ...(form.spec_values || {}) }, legacy_sku_code: form.legacy_sku_code || form.sku_code || '' }); identityReady = true;
  identityOpen.value = true;
}
function identityPayload() {
  return { spu_id: identityForm.spu_id, color_code: identityForm.color_code, spec_values: { ...identityForm.spec_values }, legacy_sku_code: identityForm.legacy_sku_code };
}
async function previewIdentity() {
  try {
    identityLoading.value = true;
    const response = await previewProductSkuIdentity(route.params.id, identityPayload());
    if (!response.success) throw new Error(response.message || '预览失败');
    identityPreview.value = response.data;
  } catch (error) { ElMessage.error(error.message || '预览失败'); }
  finally { identityLoading.value = false; }
}
async function confirmIdentity() {
  if (!identityPreview.value) return;
  identityLoading.value = true;
  const response = await confirmProductSkuIdentity(route.params.id, { ...identityPayload(), updated_at: identityPreview.value.updated_at, before: identityPreview.value.before, preview_token: identityPreview.value.preview_token });
  identityLoading.value = false;
  if (!response.success) { ElMessage.error(response.message || '确认失败，请重新预览'); identityPreview.value = null; return; }
  identityOpen.value = false; ElMessage.success('SKU 身份已修正'); await reload();
}

async function addAlias() {
  if (!canManageAliases.value) return;
  if (!aliasForm.alias_code || !aliasForm.effective_from || !aliasForm.reason) { ElMessage.error('请填写旧 SKU、生效日期和原因'); return; }
  aliasSaving.value = true;
  const response = await createProductSkuAlias(route.params.id, { ...aliasForm });
  aliasSaving.value = false;
  if (!response?.success) { ElMessage.error(aliasError(response) || '添加别名失败'); return; }
  ElMessage.success('SKU 别名已添加'); Object.assign(aliasForm, { alias_code: '', effective_from: '', reason: '' }); await reload();
}
function openCloseAlias(row) { closingAlias.value = row; Object.assign(closeForm, { effective_to: '', reason: '' }); closeAliasOpen.value = true; }
async function closeAlias() {
  if (!canManageAliases.value || !closingAlias.value) return;
  if (!closeForm.effective_to || !closeForm.reason) { ElMessage.error('请填写结束日期和原因'); return; }
  if (closingAlias.value.effective_from && closeForm.effective_to < closingAlias.value.effective_from) { ElMessage.error('结束日期不能早于生效日期'); return; }
  aliasSaving.value = true;
  const response = await closeProductSkuAlias(route.params.id, closingAlias.value.id, { ...closeForm, version_no: closingAlias.value.version_no });
  aliasSaving.value = false;
  if (!response?.success) { ElMessage.error(aliasError(response) || '结束别名失败'); return; }
  closeAliasOpen.value = false; ElMessage.success('别名生效期已结束'); await reload();
}

function calculateVolume() {
  const volume = Number(form.package_length_cm || 0) * Number(form.package_width_cm || 0) * Number(form.package_height_cm || 0) / 1000000;
  form.package_volume = Number(volume.toFixed(6));
}

async function save() {
  saving.value = true;
  const fields = ['product_name', 'purchase_price', 'unit', 'image_url', 'package_weight', 'package_volume', 'package_length_cm', 'package_width_cm', 'package_height_cm', 'origin_country', 'hs_code', 'material', 'inventory_type', 'selling_points', 'product_description'];
  const numericFields = new Set(['purchase_price', 'package_weight', 'package_volume', 'package_length_cm', 'package_width_cm', 'package_height_cm']);
  const payload = Object.fromEntries(fields.map(key => [key, numericFields.has(key) && form[key] === '' ? null : (form[key] ?? '')]));
  if (canEditLegacyCodes.value) payload.legacy_sku_code = String(form.legacy_sku_code || '').trim();
  const update = await updateProductSku(route.params.id, payload);
  if (!update.success) { ElMessage.error(update.message || '保存失败'); saving.value = false; return; }
  if (Boolean(form.is_active) !== originalActive.value) {
    const status = await updateProductSkuStatus(route.params.id, { is_active: Boolean(form.is_active) });
    if (!status.success) { ElMessage.error(status.message || '商品信息已保存，但状态修改失败'); saving.value = false; return; }
  }
  ElMessage.success('商品明细已保存');
  saving.value = false;
  await reload();
}

onMounted(reload);
</script>

<style scoped>
.sku-editor { min-height: calc(100vh - 64px); background: #f4f6f9; color: #1f2937; }
.editor-head { position: sticky; top: 0; z-index: 12; display: flex; justify-content: space-between; align-items: center; gap: 24px; padding: 16px 24px; background: #fff; border-bottom: 1px solid #e5e7eb; box-shadow: 0 2px 8px rgb(15 23 42 / 5%); }
.head-main,.head-actions { display: flex; align-items: center; gap: 14px; }.head-main h1 { margin: 2px 0 0; font-size: 21px; }.eyebrow { color: #64748b; font-size: 12px; }
.editor-layout { display: grid; grid-template-columns: 180px minmax(0, 1fr); gap: 20px; max-width: 1440px; margin: 0 auto; padding: 22px 24px 60px; }
.anchor-nav { position: sticky; top: 100px; align-self: start; display: flex; flex-direction: column; padding: 16px; background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; }
.anchor-nav strong { margin-bottom: 10px; }.anchor-nav a { padding: 9px 8px; color: #475569; text-decoration: none; border-left: 2px solid transparent; }.anchor-nav a:hover { color: #2563eb; border-left-color: #2563eb; background: #eff6ff; }
.editor-main { min-width: 0; display: flex; flex-direction: column; gap: 16px; }.editor-card { scroll-margin-top: 96px; padding: 22px 24px; background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; }
.section-title { display: flex; align-items: baseline; gap: 14px; margin-bottom: 18px; }.section-title h2 { margin: 0; font-size: 18px; }.section-title span { color: #64748b; font-size: 13px; }
.basic-grid { display: grid; grid-template-columns: 180px 1fr; gap: 24px; }.image-box { height: 210px; display: flex; flex-direction: column; justify-content: center; align-items: center; gap: 8px; cursor: pointer; color: #94a3b8; border: 1px dashed #cbd5e1; border-radius: 8px; background: #f8fafc; }.image-box .el-image { width: 100%; height: 170px; }.image-box small { font-size: 12px; }
.form-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 0 18px; }.span-2 { grid-column: span 2; }.compact-grid { max-width: 360px; }.measure-grid { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 0 18px; }.volume-button { align-self: center; justify-self: start; }
.field-hint { margin-top: 6px; color: #909399; font-size: 12px; }
@media (max-width: 1100px) { .editor-layout { grid-template-columns: 1fr; }.anchor-nav { position: static; flex-direction: row; flex-wrap: wrap; }.basic-grid { grid-template-columns: 1fr; }.image-box { width: 180px; }.measure-grid { grid-template-columns: 1fr 1fr; } }
</style>
