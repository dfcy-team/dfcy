<template>
  <section class="business-page">
    <header class="page-header">
      <div class="header-copy">
        <p class="eyebrow">商品资料与编码</p>
        <h1 class="page-title">商品主数据</h1>
        <p class="page-subtitle">维护商品基本信息、分类归属和 SPU / SKU 编码。</p>
        <details class="coding-guide">
          <summary>商品 SKU 生成规则说明</summary>
          <div class="coding-guide-content">
            <p>
              新建商品时，系统根据所选分类和一位属性编码生成 SPU；属性编码未选择时按
              <code>0</code> 处理，同一分类和属性编码组合内按 <code>001–999</code> 顺序编号。
            </p>
            <p>
              新增 SKU 时，编码格式为 <code>SPU编码[-颜色编码][-规格值]</code>。可生成有颜色/无颜色、有规格/无规格四种组合；多个规格值按类目配置顺序以
              <code>×</code> 连接，空维度不生成多余分隔符。
            </p>
            <p class="coding-guide-note">SKU 编码生成后，所关联的 SPU、颜色和规格不能直接修改，如需调整请先确认商品业务影响。</p>
          </div>
        </details>
      </div>
      <div class="header-actions">
        <el-button v-if="canManage" @click="assignmentVisible = true">管理SPU负责人</el-button>
        <el-tag :type="stateTagType(state)">{{ stateLabel }}</el-tag>
        <el-button
          v-if="canManage"
          :disabled="!selectedMasterRows.length"
          @click="openBulkMasterEdit"
        >
          批量修改
        </el-button>
        <el-button
          v-if="canManage"
          :disabled="!selectedMasterRows.length"
          @click="openMoveCategory"
        >
          移动目录
        </el-button>
        <el-button v-if="canManage" type="danger" :disabled="!selectedMasterRows.length || bulkDeleteRunning" :loading="bulkDeleteRunning" data-testid="product-master-bulk-delete" @click="deleteSelectedMasters">{{ bulkDeleteRunning ? `删除中 ${bulkDeleteProcessed}/${bulkDeleteTotal}` : '批量删除' }}</el-button>
        <el-button data-testid="product-master-export" :loading="exporting" @click="exportMaster">导出数据</el-button>
        <el-button v-if="canManage" type="primary" @click="openCreate">创建商品</el-button>
      </div>
    </header>

    <el-dialog v-model="bulkDeleteResultVisible" title="批量删除结果" width="min(760px, 94vw)">
      <p>成功删除 {{ bulkDeleteSuccessCount }} 条，{{ bulkDeleteFailures.length }} 条未能删除；失败项仍保持选择。</p>
      <div class="bulk-delete-failure-list">
        <div v-for="item in bulkDeleteFailures" :key="item.row.id" class="bulk-delete-failure">
          <strong>{{ item.row.spu_code || item.row.product_name || item.row.id }}</strong>
          <span>{{ item.reason }}</span>
        </div>
      </div>
    </el-dialog>

    <SpuAssignmentDialog v-model="assignmentVisible" @saved="load" />
    <div class="workspace">
      <aside class="category-panel">
        <div class="panel-title">
          <strong>分类目录</strong>
          <el-button link @click="selectCategory(null)">全部</el-button>
        </div>
        <el-input v-model="categoryFilter" clearable placeholder="搜索分类" />
        <el-tree
          ref="categoryTreeRef"
          :data="categoryTree"
          node-key="id"
          :props="{ label: 'displayName', children: 'children' }"
          :filter-node-method="filterCategory"
          :expand-on-click-node="false"
          default-expand-all
          highlight-current
          @node-click="selectCategory"
        />
      </aside>

      <main class="content-panel">
        <el-form class="filters" @submit.prevent="search">
          <el-form-item class="filter-search" label="名称/SPU">
            <el-input
              v-model="filters.search"
              class="filter-control"
              clearable
              placeholder="输入 SPU 编码或商品名称"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item class="filter-status" label="销售状态">
            <el-select v-model="filters.sales_status" class="filter-control" clearable placeholder="全部状态">
              <el-option label="未刊登" value="not_listed" />
              <el-option label="销售中" value="on_sale" />
              <el-option label="暂停" value="paused" />
              <el-option label="停止" value="stopped" />
            </el-select>
          </el-form-item>
          <el-form-item class="filter-actions">
            <el-button type="primary" @click="search">查询</el-button>
            <el-button @click="reset">重置</el-button>
          </el-form-item>
        </el-form>

        <el-alert
          v-if="message"
          :title="message"
          :type="state === 'error' ? 'error' : 'warning'"
          show-icon
          :closable="false"
        />

        <el-table
          ref="masterTableRef"
          v-loading="loading"
          :data="rows"
          row-key="id"
          border
          class="product-master-table"
          :row-class-name="productRowClassName"
          :row-style="productRowStyle"
          empty-text="当前范围暂无商品主数据"
          @selection-change="selectedMasterRows = $event"
          @sort-change="handleSortChange"
        >
          <el-table-column type="index" label="序号" width="70" :index="(page - 1) * pageSize + 1" />
          <el-table-column v-if="canManage" type="selection" width="48" reserve-selection />
          <el-table-column prop="spu_code" label="SPU" min-width="150" sortable="custom">
            <template #default="{ row }">
              <SpuCodeDisplay :code="row.spu_code" />
            </template>
          </el-table-column>
          <el-table-column prop="product_name" label="SPU商品名称" min-width="200" sortable="custom" />
          <el-table-column label="负责人" min-width="180" show-overflow-tooltip><template #default="{row}">{{ row.owner_names?.length ? row.owner_names.join('、') : '未设置' }}</template></el-table-column>
          <el-table-column label="组长" min-width="120" show-overflow-tooltip><template #default="{row}">{{ row.leader_name || '未设置' }}</template></el-table-column>
          <el-table-column prop="legacy_spu_code" label="旧SPU" min-width="150" sortable="custom"><template #default="{ row }">{{ row.legacy_spu_code || '' }}</template></el-table-column>
          <el-table-column label="SKU" min-width="220">
            <template #default="{ row }">
              <el-popover
                v-if="skuCodes(row).length"
                :visible="skuPopoverId === row.id"
                placement="bottom-start"
                trigger="manual"
                :width="360"
                popper-class="sku-popover"
                @hide="handleSkuPopoverHide(row.id)"
              >
                <template #reference>
                  <button
                    type="button"
                    class="sku-summary"
                    aria-haspopup="dialog"
                    :aria-label="`查看 ${skuCount(row)} 个 SKU`"
                    @click.stop="toggleSkuPopover(row)"
                  >
                    <span>{{ skuPreview(row) }}</span>
                    <span v-if="skuCodes(row).length > skuPreviewLimit" class="sku-more">
                      +{{ skuCodes(row).length - skuPreviewLimit }}
                    </span>
                    <span class="sku-count">({{ skuCount(row) }})</span>
                  </button>
                </template>
                <div class="sku-details">
                  <div v-if="selectedSkuTitle" class="sku-details-subtitle">{{ selectedSkuTitle }}</div>
                  <div class="sku-details-title">共 {{ skuCodes(row).length }} 个 SKU</div>
                  <div class="sku-details-list">
                    <div v-for="code in skuCodes(row)" :key="code" class="sku-detail-row">
                      <code class="sku-detail-code">{{ code }}</code>
                      <el-button link type="primary" @click="copySku(code)">复制</el-button>
                    </div>
                  </div>
                </div>
              </el-popover>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>
          <el-table-column prop="category" label="类目" min-width="120" />
          <el-table-column label="生命周期" min-width="120">
            <template #default="{ row }">{{ productLifecycleStatusLabel(row.lifecycle_status) }}</template>
          </el-table-column>
          <el-table-column label="销售状态" min-width="110">
            <template #default="{ row }">{{ productSalesStatusLabel(row.sales_status) }}</template>
          </el-table-column>
          <el-table-column label="编码冻结" min-width="100">
            <template #default="{ row }">{{ row.is_code_frozen ? '已冻结' : '未冻结' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="156" :fixed="compactViewport ? false : 'right'">
            <template #default="{ row }">
              <div class="row-actions">
                <router-link :to="`/products/master/${row.id}`">查看</router-link>
                <el-button
                  v-if="canManage"
                  link
                  type="primary"
                  :disabled="!row.id"
                  @click="openEdit(row)"
                >
                  编辑
                </el-button>
                <el-dropdown v-if="canManage" trigger="click">
                  <el-button link type="primary" :aria-label="`${row.product_name || row.spu_code}的更多操作`">
                    更多<el-icon class="action-chevron"><ArrowDown /></el-icon>
                  </el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item :disabled="!canRecode(row)" :title="recodeDisabledReason(row)" data-testid="product-master-recode-button" @click="openRecode(row)">修改SPU编码</el-dropdown-item>
                      <el-dropdown-item :disabled="!row.id" @click="openSkuCreate(row)">生成 SKU</el-dropdown-item>
                      <el-dropdown-item :disabled="!row.id" data-testid="product-master-status-button" @click="openStatusEdit(row)">变更状态</el-dropdown-item>
                      <el-dropdown-item divided class="danger-action" :disabled="!row.id" :data-testid="`product-master-delete-${row.id}`" @click="deleteMaster(row)">删除</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
            </template>
          </el-table-column>
        </el-table>

        <footer class="pager">
          <span class="pager-summary">共 {{ total }} 条</span>
          <el-pagination
            :current-page="page"
            :page-size="pageSize"
            :page-sizes="pageSizes"
            :pager-count="compactViewport ? 5 : 7"
            :layout="compactViewport ? 'prev, pager, next' : 'sizes, prev, pager, next, jumper'"
            :total="total"
            @current-change="changePage"
            @size-change="changePageSize"
          />
        </footer>
      </main>
    </div>

    <el-dialog v-model="createOpen" title="创建商品" width="min(560px, 94vw)">
      <el-form label-position="top">
        <el-form-item label="SPU 处理方式" required>
          <el-radio-group v-model="createForm.spu_mode" data-testid="standard-spu-mode">
            <el-radio value="new">新建 SPU</el-radio>
            <el-radio value="existing">选择已有 SPU 新增 SKU</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="createForm.spu_mode === 'existing'" label="已有普通 SPU" required>
          <el-select v-model="createForm.existing_spu" filterable remote :remote-method="searchExistingSpus" :loading="existingSpuLoading" :reserve-keyword="false" @visible-change="(open) => { if (open) searchExistingSpus(existingSpuQuery); }" style="width: 100%" placeholder="搜索新/旧 SPU 编码或商品名称">
            <el-option
              v-for="item in standardSpuOptions"
              :key="item.id"
              :value="item.id"
              :label="`${item.spu_code} ${item.product_name}${item.legacy_spu_code ? ` · 旧SPU ${item.legacy_spu_code}` : ''}`"
            />
          </el-select>
          <small class="form-help">旧 SPU 仅用于搜索与识别，新 SKU 将归属当前 SPU。</small>
        </el-form-item>
        <el-form-item v-if="createForm.spu_mode === 'new'" label="商品名称" required>
          <el-input v-model="createForm.product_name" />
        </el-form-item>
        <el-form-item v-if="createForm.spu_mode === 'new'" label="末级分类" required>
          <el-tree-select
            v-model="createForm.category_node"
            :data="categoryTree"
            node-key="id"
            :props="{ label: 'name', children: 'children', disabled: categoryDisabled }"
            check-strictly
            filterable
          />
        </el-form-item>
        <el-form-item v-if="createForm.spu_mode === 'new'" label="品牌">
          <el-input v-model="createForm.brand" />
        </el-form-item>
        <el-form-item v-if="createForm.spu_mode === 'new'" label="属性编码">
          <el-select
            v-model="createForm.season_code"
            class="form-control"
            data-testid="product-attribute-code"
            filterable
            :loading="attributeLoading"
            :disabled="attributeLoading"
            placeholder="请选择属性编码（默认 0）"
          >
            <el-option label="未指定（0）" value="0" />
            <el-option
              v-for="attribute in activeAttributes"
              :key="attribute.id || attribute.code"
              :label="`${attribute.code} ${attribute.name}`"
              :value="String(attribute.code)"
            />
          </el-select>
          <small class="form-help">属性设置中维护的启用编码；未选择时按 0 处理。</small>
          <el-alert
            v-if="attributeLoadError"
            :title="attributeLoadError"
            type="warning"
            :closable="false"
            show-icon
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveProduct">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="editOpen" title="编辑商品主数据" width="min(560px, 94vw)">
      <el-form label-position="top">
        <el-form-item label="商品名称" required>
          <el-input v-model="editForm.product_name" maxlength="200" />
        </el-form-item>
        <el-form-item label="旧 SPU 编码">
          <el-input
            v-model="editForm.legacy_spu_code"
            maxlength="120"
            :disabled="!canEditLegacyCodes"
            :placeholder="canEditLegacyCodes ? '请输入旧 SPU 编码' : '仅管理员可编辑'"
            data-testid="legacy-spu-code-input"
          />
          <div v-if="!canEditLegacyCodes" class="form-help">仅平台超级管理员或租户管理员可修改</div>
        </el-form-item>
        <el-form-item label="末级分类" required>
          <el-tree-select
            v-model="editForm.category_node"
            :data="categoryTree"
            node-key="id"
            :props="{ label: 'name', children: 'children', disabled: categoryDisabled }"
            check-strictly
            filterable
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editOpen = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>

    <SkuGenerationDialog
      v-model="skuCreateOpen"
      :target="skuTarget"
      :colors="activeColors"
      :dimensions="skuDimensions"
      @generated="handleSkuGenerated"
    />

    <el-dialog v-model="bulkMasterVisible" title="批量修改商品信息" width="min(560px, 94vw)" :close-on-click-modal="false">
      <el-alert
        :title="`已选择 ${selectedMasterRows.length} 条商品主数据`"
        type="info"
        :closable="false"
        show-icon
      />
      <el-form label-position="top" class="bulk-master-form">
        <el-form-item label="SPU商品名称">
          <el-input v-model="bulkMasterForm.product_name" clearable placeholder="留空则不修改已选商品名称" />
        </el-form-item>
        <el-form-item label="商品目录">
          <el-tree-select
            v-model="bulkMasterForm.category_node"
            :data="categoryTree"
            node-key="id"
            :props="{ label: 'displayName', children: 'children', disabled: categoryDisabled }"
            check-strictly
            filterable
            clearable
            placeholder="留空则不移动目录"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="bulkMasterVisible = false">取消</el-button>
        <el-button type="primary" :loading="bulkMasterSaving" @click="saveBulkMasterEdit">保存修改</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="moveCategoryVisible" title="移动商品目录" width="min(560px, 94vw)" :close-on-click-modal="false">
      <el-alert
        :title="`将 ${selectedMasterRows.length} 条商品移动到指定末级目录`"
        type="info"
        :closable="false"
        show-icon
      />
      <el-form label-position="top" class="bulk-master-form">
        <el-form-item label="目标商品目录" required>
          <el-tree-select
            v-model="moveCategoryNode"
            :data="categoryTree"
            node-key="id"
            :props="{ label: 'displayName', children: 'children', disabled: categoryDisabled }"
            check-strictly
            filterable
            placeholder="请选择启用的末级目录"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="moveCategoryVisible = false">取消</el-button>
        <el-button type="primary" :loading="moveCategorySaving" @click="saveMoveCategory">确认移动</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="statusVisible" title="变更商品状态" width="min(460px, 94vw)" :close-on-click-modal="false">
      <el-form label-position="top">
        <el-form-item label="生命周期" required>
          <el-select v-model="statusForm.lifecycle_status" class="form-control" data-testid="product-master-lifecycle-status">
            <el-option
              v-for="option in lifecycleOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="销售状态" required>
          <el-select v-model="statusForm.sales_status" class="form-control" data-testid="product-master-sales-status">
            <el-option
              v-for="option in salesStatusOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="statusVisible = false">取消</el-button>
        <el-button type="primary" :loading="statusSaving" data-testid="product-master-save-status" @click="saveStatus">保存状态</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="recodeVisible" title="修改 SPU 编码" width="min(760px, 96vw)" :close-on-click-modal="false">
      <el-form label-position="top">
        <el-form-item label="来源 SPU（支持旧/新编码）"><el-input v-model="recodeForm.source_spu_code" data-testid="recode-source" /></el-form-item>
        <el-form-item label="商品名称"><el-input v-model="recodeForm.product_name" data-testid="recode-product-name" /></el-form-item>
        <el-form-item label="属性编码"><el-input v-model="recodeForm.attribute_code" maxlength="1" data-testid="recode-attribute" /></el-form-item>
        <el-form-item label="三位流水"><el-input v-model="recodeForm.serial_number" maxlength="3" data-testid="recode-serial" /></el-form-item>
        <el-form-item label="CSV 批量改码"><p class="form-help">CSV 列：source_spu_code,product_name,attribute_code,serial_number</p><input type="file" accept=".csv,text/csv" data-testid="recode-file" @change="loadRecodeCsv" /><el-button data-testid="recode-csv-preview" :disabled="!recodeRows.length" @click="previewRecode">预检导入数据</el-button></el-form-item>
      </el-form>
      <el-table v-if="recodeResults.length" :data="recodeResults" border size="small" data-testid="recode-results"><el-table-column prop="row_number" label="行号" /><el-table-column prop="source_spu_code" label="来源 SPU" /><el-table-column prop="target_spu_code" label="目标 SPU" /><el-table-column prop="status" label="状态" /><el-table-column label="冲突"><template #default="{ row }"><div v-if="row.conflicts?.length" v-for="(conflict, index) in row.conflicts" :key="index">{{ conflict.code }} {{ conflict.message }}（{{ conflict.field }}）</div><span v-else>无</span></template></el-table-column><el-table-column label="SKU映射"><template #default="{ row }"><div v-for="(mapping, index) in (row.sku_mappings || [])" :key="index">{{ mapping.source_sku_code }} → {{ mapping.target_sku_code }}</div></template></el-table-column></el-table>
      <el-alert v-if="recodeResults.length" :title="recodeResults.map((item) => item.conflicts?.map((c) => c.message).join('；')).filter(Boolean).join('；') || '预检通过'" :type="hasRecodeConflicts ? 'error' : 'success'" :closable="false" />
      <template #footer><el-button @click="recodeVisible = false">取消</el-button><el-button :loading="recodeBusy" data-testid="recode-preview" @click="previewRecode">预检</el-button><el-button type="primary" :loading="recodeBusy" :disabled="!recodeResults.length || hasRecodeConflicts" data-testid="recode-execute" @click="executeRecode">确认执行</el-button></template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { ArrowDown } from '@element-plus/icons-vue';
import { useCompactViewport } from '../../utils/useCompactViewport';
import {
  createProductSpu,
  fetchProductCategories,
  fetchProductCategoryBackgroundColors,
  fetchProductColors,
  fetchProductAttributes,
  fetchProductMasterList,
  exportProductMaster,
  recodeProductSpus,
  updateProductSpu,
  updateProductSpuStatus,
  deleteProductSpu,
  bulkUpdateProductSpus
} from '../../api/products';
import { useAuthStore } from '../../stores/auth';
import { apiState, collectionRows, collectionTotal, detailData, stateTagType } from '../../utils/businessResponse';
import { productLifecycleStatusLabel, productSalesStatusLabel } from '../../utils/productLabels';
import {
  buildCategoryTree,
  categoryRowClass,
  categoryRowStyle,
  mergeCategoryBackgroundColors,
} from '../../utils/productCategoryPresentation';
import { subscribeProductDictionaryCacheInvalidation } from '../../utils/productDictionaryCache';
import SpuCodeDisplay from '../../components/SpuCodeDisplay.vue';
import SkuGenerationDialog from '../../components/products/SkuGenerationDialog.vue';
import SpuAssignmentDialog from '../../components/products/SpuAssignmentDialog.vue';
const assignmentVisible = ref(false);

const auth = useAuthStore();
const compactViewport = useCompactViewport();
const canManage = computed(() => auth.hasPermission('products.master.manage'));
const canEditLegacyCodes = computed(() => Boolean(
  auth.currentUser?.is_superuser || auth.currentUser?.roles?.includes('administrator')
));
const filters = reactive({ search: '', sales_status: '', category_id: '' });
const rows = ref([]);
const categories = ref([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const pageSizes = [10, 20, 50, 100];
const loading = ref(false);
const exporting = ref(false);
const state = ref('loading');
const message = ref('');
const stateLabels = {
  loading: '加载中',
  connected: '已同步',
  fallback: '备用数据',
  mock: '演示数据',
  pending: '等待响应',
  error: '加载失败'
};
const stateLabel = computed(() => stateLabels[state.value] || '状态未知');
const categorySearch = ref('');
// Keep the established categoryFilter name as the public form contract while
// retaining the descriptive internal alias used by the tree watcher.
const categoryFilter = categorySearch;
const categoryTreeRef = ref(null);
const createOpen = ref(false);
const saving = ref(false);
const attributeLoading = ref(false);
const attributeLoadError = ref('');
let attributeRequestId = 0;
// The API keeps the legacy season_code field for compatibility. Its value is
// now the one-digit code maintained by the product attribute dictionary.
const createForm = reactive({ spu_mode: 'new', existing_spu: null, product_name: '', category_node: null, brand: '', season_code: '0' });
const editOpen = ref(false);
const editSaving = ref(false);
const editForm = reactive({ id: null, product_name: '', category_node: null, legacy_spu_code: '' });
const colors = ref([]);
const attributes = ref([]);
const skuCreateOpen = ref(false);
const skuTarget = ref(null);
const skuPreviewLimit = 2;
const skuPopoverId = ref(null);
const selectedSkuTitle = ref('');
const selectedMasterRows = ref([]);
const masterTableRef = ref(null);
const bulkDeleteRunning = ref(false);
const bulkDeleteProcessed = ref(0);
const bulkDeleteTotal = ref(0);
const bulkDeleteSuccessCount = ref(0);
const bulkDeleteFailures = ref([]);
const bulkDeleteResultVisible = ref(false);
const ordering = ref('');
const bulkMasterVisible = ref(false);
const bulkMasterSaving = ref(false);
const bulkMasterForm = reactive({ product_name: '', category_node: null });
const moveCategoryVisible = ref(false);
const moveCategorySaving = ref(false);
const moveCategoryNode = ref(null);
const statusVisible = ref(false);
const statusSaving = ref(false);
const statusForm = reactive({ id: null, lifecycle_status: 'draft', sales_status: 'not_listed' });
const recodeVisible = ref(false);
const recodeBusy = ref(false);
const recodeResults = ref([]);
const recodeRows = ref([]);
const recodeForm = reactive({ source_spu_code: '', product_name: '', attribute_code: '', serial_number: '' });
const hasRecodeConflicts = computed(() => recodeResults.value.some((item) => item.conflicts?.length));

const lifecycleOptions = [
  { value: 'draft', label: '草稿' },
  { value: 'active', label: '启用' },
  { value: 'discontinued', label: '停用' },
];
const salesStatusOptions = [
  { value: 'not_listed', label: '未刊登' },
  { value: 'on_sale', label: '销售中' },
  { value: 'paused', label: '暂停' },
  { value: 'stopped', label: '停止' },
];

const categoryTree = computed(() => buildCategoryTree(categories.value));
const productRowClassName = ({ row }) => categoryRowClass(row, categories.value);
const productRowStyle = ({ row }) => categoryRowStyle(row, categories.value);

const activeColors = computed(() => colors.value.filter((item) => item?.is_active !== false));
const activeAttributes = computed(() => attributes.value
  .filter((item) => item?.is_active !== false && /^[1-9A-Z]$/.test(String(item?.code ?? '').trim().toUpperCase()))
  .map((item) => ({ ...item, code: String(item.code).trim().toUpperCase() }))
  .sort((left, right) => left.code.localeCompare(right.code, 'en')));
const existingSpuQuery = ref('');
const searchedSpus = ref(null);
const existingSpuLoading = ref(false);
let spuSearchSequence = 0;
let spuSearchTimer;
function searchExistingSpus(query = '') {
  const selected = standardSpuOptions.value.find(item => String(item.id) === String(createForm.existing_spu));
  existingSpuQuery.value = String(query);
  const sequence = ++spuSearchSequence;
  existingSpuLoading.value = true;
  clearTimeout(spuSearchTimer);
  spuSearchTimer = setTimeout(async () => {
    const response = await fetchProductMasterList({search: String(query).trim(), page: 1, page_size: 100});
    if (sequence !== spuSearchSequence) return;
    existingSpuLoading.value = false;
    if (!response.success) { searchedSpus.value = selected ? [selected] : []; return; }
    searchedSpus.value = collectionRows(response.data);
    if (selected && !searchedSpus.value.some(item => String(item.id) === String(selected.id))) searchedSpus.value.unshift(selected);
  }, 250);
}
const standardSpuOptions = computed(() => (searchedSpus.value === null ? rows.value : searchedSpus.value).filter((item) => item.product_type !== 'bundle' && item.lifecycle_status !== 'archived'));
const skuCategory = computed(() => {
  const categoryId = skuTarget.value?.category_node;
  return categories.value.find((item) => String(item.id) === String(categoryId)) || null;
});

function sortSpecValues(values) {
  if (!Array.isArray(values)) return values;
  return values
    .map((value, index) => ({ value, index, hasHyphen: String(value).includes('-') }))
    .sort((left, right) => Number(left.hasHyphen) - Number(right.hasHyphen) || left.index - right.index)
    .map((item) => item.value);
}

const skuDimensions = computed(() => {
  const dimensions = skuCategory.value?.spec_dimensions;
  return Array.isArray(dimensions)
    ? dimensions
        .filter((item) => item && item.code)
        .map((item) => ({ ...item, values: sortSpecValues(item.values) }))
    : [];
});

watch(categorySearch, (value) => categoryTreeRef.value?.filter(value));

function filterCategory(value, data) {
  return (
    !value ||
    String(data.name || '').toLowerCase().includes(value.toLowerCase()) ||
    String(data.code || '').toLowerCase().includes(value.toLowerCase())
  );
}

function categoryDisabled(data) {
  return !isLeafCategory(data);
}

function isLeafCategory(data) {
  if (!data || data.is_active === false || Number(data.level) < 2) return false;
  const hasChildren =
    (Array.isArray(data.children) && data.children.length > 0) ||
    categories.value.some((item) => String(item.parent || '') === String(data.id));
  return !hasChildren;
}

function findCategory(categoryId) {
  return categories.value.find((item) => String(item.id) === String(categoryId)) || null;
}

function isUsableCategory(categoryId) {
  return isLeafCategory(findCategory(categoryId));
}

function normalizeSkuCodes(value) {
  if (Array.isArray(value)) return value.filter(Boolean).map((code) => String(code));
  if (typeof value === 'string') return value.split(/[、,\s]+/).filter(Boolean);
  return [];
}

function skuCodes(row) {
  return normalizeSkuCodes(row?.sku_codes);
}

function skuCount(row) {
  const count = Number(row?.sku_count);
  return Number.isFinite(count) && count >= 0 ? count : skuCodes(row).length;
}

function skuPreview(row) {
  return skuCodes(row).slice(0, skuPreviewLimit).join('、');
}

function toggleSkuPopover(row) {
  skuPopoverId.value = skuPopoverId.value === row.id ? null : row.id;
  selectedSkuTitle.value = row.spu_code || row.product_name || '';
}

function handleSkuPopoverHide(rowId) {
  if (skuPopoverId.value === rowId) skuPopoverId.value = null;
}

function handleDocumentClick(event) {
  if (event.target.closest('.sku-popover') || event.target.closest('.sku-summary')) return;
  skuPopoverId.value = null;
}

async function copySku(code) {
  const text = String(code);
  try {
    if (!navigator.clipboard?.writeText) throw new Error('Clipboard API unavailable');
    await navigator.clipboard.writeText(text);
  } catch {
    const input = document.createElement('textarea');
    input.value = text;
    input.setAttribute('readonly', '');
    input.style.position = 'fixed';
    input.style.opacity = '0';
    document.body.appendChild(input);
    input.select();
    document.execCommand('copy');
    input.remove();
  }
  ElMessage.success('SKU 已复制');
}

function selectCategory(node) {
  filters.category_id = node?.id || '';
  page.value = 1;
  return load();
}

async function load() {
  loading.value = true;
  message.value = '';
  const spus = await fetchProductMasterList({ ...filters, ordering: ordering.value || undefined, page: page.value, page_size: pageSize.value });
  if (spus.success) {
    rows.value = collectionRows(spus.data).map((spu) => {
      const codes = Array.isArray(spu.sku_codes)
        ? spu.sku_codes.filter(Boolean).map((code) => String(code))
        : normalizeSkuCodes(spu.sku_codes);
      return {
        ...spu,
        sku_codes: codes,
        sku_count: Number.isFinite(Number(spu.sku_count)) ? Number(spu.sku_count) : codes.length
      };
    });
    total.value = collectionTotal(spus.data);
    state.value = apiState(spus.data);
  } else {
    rows.value = [];
    total.value = 0;
    state.value = 'error';
    message.value = spus.message;
  }
  loading.value = false;
}

function canRecode(row) {
  return Boolean(canManage.value && row?.id && !row.is_code_frozen
    && (row.lifecycle_status || 'draft') === 'draft'
    && (row.sales_status || 'not_listed') === 'not_listed');
}

function recodeDisabledReason(row) {
  if (!row?.id) return '商品缺少有效标识';
  if (row.is_code_frozen) return '编码已冻结，不能修改';
  if ((row.lifecycle_status || 'draft') !== 'draft') return '仅草稿商品可修改编码';
  if ((row.sales_status || 'not_listed') !== 'not_listed') return '仅未刊登商品可修改编码';
  return '';
}

async function exportMaster() {
  if (exporting.value) return;
  exporting.value = true;
  try { await exportProductMaster({ ...filters }); } catch (error) { ElMessage.error(error?.message || '导出失败'); }
  finally { exporting.value = false; }
}

function openRecode(row) {
  Object.assign(recodeForm, { source_spu_code: row?.spu_code || '', product_name: row?.product_name || '', attribute_code: '', serial_number: '' });
  recodeResults.value = [];
  recodeRows.value = [];
  recodeVisible.value = true;
}

function loadRecodeCsv(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const lines = String(reader.result || '').replace(/^\uFEFF/, '').split(/\r?\n/).filter(Boolean);
    if (lines.length < 2) return ElMessage.warning('CSV 没有有效数据');
    const headers = lines[0].split(',').map((item) => item.trim().toLowerCase());
    const value = (values, name) => values[headers.indexOf(name)]?.trim() || '';
    recodeRows.value = lines.slice(1).map((line, index) => {
      const values = line.split(',');
      return { row_number: index + 2, source_spu_code: value(values, 'source_spu_code'), product_name: value(values, 'product_name'), attribute_code: value(values, 'attribute_code').toUpperCase(), serial_number: value(values, 'serial_number') };
    }).filter((row) => row.source_spu_code);
    recodeResults.value = [];
  };
  reader.readAsText(file, 'UTF-8');
}

async function previewRecode() {
  recodeBusy.value = true;
  try {
    const rows = recodeRows.value.length ? recodeRows.value : [{ ...recodeForm }];
    const response = await recodeProductSpus({ dry_run: true, atomic: true, rows });
    recodeResults.value = response.success ? (response.data?.results || []) : [{ conflicts: [{ message: response.message || '预检失败' }] }];
  } catch (error) { recodeResults.value = [{ conflicts: [{ message: error?.message || '预检失败' }] }]; }
  finally { recodeBusy.value = false; }
}

async function executeRecode() {
  recodeBusy.value = true;
  try {
    const rows = recodeRows.value.length ? recodeRows.value : [{ ...recodeForm }];
    const response = await recodeProductSpus({ dry_run: false, atomic: true, rows });
    if (response.success) { ElMessage.success('SPU 编码已修改'); recodeVisible.value = false; await load(); }
    else ElMessage.error(response.message || '执行失败');
  } catch (error) { ElMessage.error(error?.message || '执行失败'); }
  finally { recodeBusy.value = false; }
}

async function loadCategories() {
  const [response, backgroundResponse] = await Promise.all([
    fetchProductCategories({ page: 1, page_size: 500 }),
    fetchProductCategoryBackgroundColors(),
  ]);
  if (response.success || backgroundResponse.success) {
    categories.value = mergeCategoryBackgroundColors(
      response.success ? collectionRows(response.data) : [],
      backgroundResponse.success ? collectionRows(backgroundResponse.data) : [],
    );
  }
}

const stopDictionaryInvalidation = subscribeProductDictionaryCacheInvalidation(() => {
  void loadCategories();
});

async function loadColors() {
  if (!canManage.value) return;
  const response = await fetchProductColors({ page: 1, page_size: 500 });
  if (response.success) colors.value = collectionRows(response.data);
}

async function loadAttributes({ notifyOnError = false } = {}) {
  if (!canManage.value) return { success: false, data: [] };
  const requestId = ++attributeRequestId;
  attributeLoading.value = true;
  attributeLoadError.value = '';
  try {
    const response = await fetchProductAttributes({ page: 1, page_size: 500 });
    if (requestId !== attributeRequestId) return response;
    if (response.success) {
      attributes.value = collectionRows(response.data);
      return response;
    }
    attributes.value = [];
    attributeLoadError.value = response.message || '属性编码字典加载失败，请稍后重试';
    if (notifyOnError) ElMessage.error(attributeLoadError.value);
    return response;
  } catch (error) {
    if (requestId !== attributeRequestId) return { success: false, message: error?.message, data: [] };
    attributes.value = [];
    attributeLoadError.value = '属性编码字典加载失败，请稍后重试';
    if (notifyOnError) ElMessage.error(attributeLoadError.value);
    return { success: false, message: error?.message || attributeLoadError.value, data: [] };
  } finally {
    if (requestId === attributeRequestId) attributeLoading.value = false;
  }
}

function search() {
  page.value = 1;
  return load();
}

function handleSortChange({ prop, order }) {
  ordering.value = order && prop ? `${order === 'descending' ? '-' : ''}${prop}` : '';
  page.value = 1;
  load();
}

function reset() {
  filters.search = '';
  filters.sales_status = '';
  filters.category_id = '';
  categoryTreeRef.value?.setCurrentKey(null);
  return search();
}

function changePage(nextPage) {
  if (nextPage === page.value) return;
  page.value = nextPage;
  return load();
}

function changePageSize(nextPageSize) {
  if (nextPageSize === pageSize.value && page.value === 1) return;
  pageSize.value = nextPageSize;
  page.value = 1;
  return load();
}

function selectedMasterIds() {
  return selectedMasterRows.value.map((row) => row?.id).filter(Boolean);
}

function openBulkMasterEdit() {
  if (!canManage.value || !selectedMasterRows.value.length) {
    ElMessage.warning('请先勾选需要修改的商品');
    return;
  }
  Object.assign(bulkMasterForm, { product_name: '', category_node: null });
  bulkMasterVisible.value = true;
}

async function saveBulkMasterEdit() {
  if (!canManage.value || bulkMasterSaving.value) return;
  const ids = selectedMasterIds();
  const fields = {};
  if (bulkMasterForm.product_name.trim()) fields.product_name = bulkMasterForm.product_name.trim();
  if (bulkMasterForm.category_node) fields.category_node = bulkMasterForm.category_node;
  if (!ids.length || !Object.keys(fields).length) {
    ElMessage.warning('请至少填写一个修改字段并保留已勾选商品');
    return;
  }
  bulkMasterSaving.value = true;
  try {
    const response = await bulkUpdateProductSpus({ ids, fields });
    if (!response.success) {
      ElMessage.error(response.message || '批量修改商品失败');
      return;
    }
    bulkMasterVisible.value = false;
    selectedMasterRows.value = [];
    ElMessage.success(`批量修改完成，共处理 ${response.data?.updated ?? ids.length} 条商品`);
    await load();
  } finally {
    bulkMasterSaving.value = false;
  }
}

function openMoveCategory() {
  if (!canManage.value || !selectedMasterRows.value.length) {
    ElMessage.warning('请先勾选需要移动目录的商品');
    return;
  }
  moveCategoryNode.value = null;
  moveCategoryVisible.value = true;
}

async function saveMoveCategory() {
  if (!canManage.value || moveCategorySaving.value) return;
  if (!moveCategoryNode.value || !isUsableCategory(moveCategoryNode.value)) {
    ElMessage.warning('请选择启用的末级商品目录');
    return;
  }
  const ids = selectedMasterIds();
  if (!ids.length) {
    ElMessage.warning('请先勾选需要移动目录的商品');
    return;
  }
  moveCategorySaving.value = true;
  try {
    const response = await bulkUpdateProductSpus({ ids, fields: { category_node: moveCategoryNode.value }, operation: 'move_category' });
    if (!response.success) {
      ElMessage.error(response.message || '移动商品目录失败');
      return;
    }
    moveCategoryVisible.value = false;
    selectedMasterRows.value = [];
    ElMessage.success(`商品目录已移动，共处理 ${response.data?.updated ?? ids.length} 条商品`);
    await load();
  } finally {
    moveCategorySaving.value = false;
  }
}

async function openCreate() {
  if (!canManage.value) return;
  Object.assign(createForm, { spu_mode: 'new', existing_spu: null, product_name: '', category_node: null, brand: '', season_code: '0' });
  createOpen.value = true;
  // Refresh when the dialog opens so recently changed attribute settings are
  // reflected and stale/deactivated codes cannot be submitted.
  await loadAttributes({ notifyOnError: true });
}

async function saveProduct() {
  if (!canManage.value) return;
  if (createForm.spu_mode === 'existing') {
    const target = standardSpuOptions.value.find((item) => String(item.id) === String(createForm.existing_spu));
    if (!target) return ElMessage.warning('请选择已有 SPU');
    createOpen.value = false;
    openSkuCreate(target);
    return;
  }
  if (!createForm.product_name?.trim() || !isUsableCategory(createForm.category_node)) {
    return ElMessage.warning('请填写商品名称并选择末级分类');
  }
  if (attributeLoading.value) {
    return ElMessage.warning('属性编码字典加载中，请稍后重试');
  }
  const attributeCode = (String(createForm.season_code ?? '').trim().toUpperCase() || '0');
  const isKnownAttribute = attributeCode === '0'
    || activeAttributes.value.some((attribute) => attribute.code === attributeCode);
  if (!/^[0-9A-Z]$/.test(attributeCode) || !isKnownAttribute) {
    return ElMessage.warning('请选择属性设置中的启用属性编码，未选择时按 0 处理');
  }
  if (saving.value) return;
  createForm.season_code = attributeCode;
  saving.value = true;
  try {
    const response = await createProductSpu({
      brand: createForm.brand,
      season_code: createForm.season_code,
      category_node: createForm.category_node,
      product_name: createForm.product_name.trim(),
      product_type: 'standard'
    });
    if (!response.success) {
      ElMessage.error(response.message || '创建商品失败');
      return;
    }
    createOpen.value = false;
    ElMessage.success(`商品 ${detailData(response.data)?.spu_code || ''} 创建成功`);
    await load();
  } finally {
    saving.value = false;
  }
}

function openEdit(row) {
  if (!canManage.value || !row?.id) return;
  Object.assign(editForm, {
    id: row.id,
    product_name: row.product_name || '',
    category_node: row.category_node || null,
    legacy_spu_code: row.legacy_spu_code || ''
  });
  editOpen.value = true;
}

async function saveEdit() {
  if (!canManage.value || editSaving.value) return;
  if (!editForm.id || !editForm.product_name?.trim() || !isUsableCategory(editForm.category_node)) {
    ElMessage.warning('请填写商品名称并选择启用的末级分类');
    return;
  }
  editSaving.value = true;
  try {
    const payload = {
      product_name: editForm.product_name.trim(),
      category_node: editForm.category_node
    };
    if (canEditLegacyCodes.value) payload.legacy_spu_code = editForm.legacy_spu_code.trim();
    const response = await updateProductSpu(editForm.id, payload);
    if (!response.success) {
      ElMessage.error(response.message || '保存商品失败');
      return;
    }
    editOpen.value = false;
    ElMessage.success('商品主数据已更新');
    await load();
  } finally {
    editSaving.value = false;
  }
}

function openStatusEdit(row) {
  if (!canManage.value || !row?.id) return;
  Object.assign(statusForm, {
    id: row.id,
    lifecycle_status: row.lifecycle_status || 'draft',
    sales_status: row.sales_status || 'not_listed',
  });
  statusVisible.value = true;
}

async function saveStatus() {
  if (!canManage.value || !statusForm.id || statusSaving.value) return;
  if (!lifecycleOptions.some((option) => option.value === statusForm.lifecycle_status)
    || !salesStatusOptions.some((option) => option.value === statusForm.sales_status)) {
    ElMessage.warning('请选择有效的生命周期和销售状态');
    return;
  }
  statusSaving.value = true;
  try {
    const response = await updateProductSpuStatus(statusForm.id, {
      lifecycle_status: statusForm.lifecycle_status,
      sales_status: statusForm.sales_status,
    });
    if (!response.success) {
      ElMessage.error(response.message || '商品状态更新失败');
      return;
    }
    statusVisible.value = false;
    ElMessage.success('商品状态已更新');
    await load();
  } finally {
    statusSaving.value = false;
  }
}

function stateConflict(response) {
  return response?.http_status === 409 || response?.code === 'STATE_CONFLICT';
}

function referenceDescription(response) {
  const references = Array.isArray(response?.data?.references) ? response.data.references.filter(Boolean) : [];
  return references.length ? references.join('、') : '其他业务数据';
}

async function deleteMaster(row) {
  if (!canManage.value || !row?.id) return;
  try {
    await ElMessageBox.confirm(
      `确认删除商品主数据“${row.spu_code || row.product_name || row.id}”吗？删除后不可恢复。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }

  const response = await deleteProductSpu(row.id);
  if (response.success) {
    ElMessage.success('商品主数据已删除');
    await load();
    return;
  }
  if (!stateConflict(response)) {
    ElMessage.error(response.message || '商品主数据删除失败');
    return;
  }

  if (!response.data?.can_deactivate) {
    ElMessage.warning(`商品存在引用（${referenceDescription(response)}），当前只能保留并由业务流程处理。`);
    return;
  }
  try {
    await ElMessageBox.confirm(
      `该商品被以下数据引用：${referenceDescription(response)}。存在引用时不能删除，是否改为停用？`,
      '存在业务引用',
      { type: 'warning', confirmButtonText: '停用', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  const statusResponse = await updateProductSpuStatus(row.id, {
    lifecycle_status: 'discontinued',
    sales_status: 'stopped',
    reason: '删除时存在业务引用，改为停用',
  });
  if (!statusResponse.success) {
    ElMessage.error(statusResponse.message || '商品停用失败');
    return;
  }
  ElMessage.success('商品存在引用，已改为停用');
  await load();
}

async function deleteSelectedMasters() {
  if (!canManage.value || bulkDeleteRunning.value || !selectedMasterRows.value.length) return;
  const selected = [...selectedMasterRows.value];
  try {
    await ElMessageBox.confirm(`确认删除已选择的 ${selected.length} 条商品主数据吗？此操作不可恢复。`, '批量删除确认', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    });
  } catch { return; }

  bulkDeleteRunning.value = true;
  bulkDeleteProcessed.value = 0;
  bulkDeleteTotal.value = selected.length;
  const failed = [];
  let deleted = 0;
  try {
    for (const row of selected) {
      try {
        const response = await deleteProductSpu(row.id);
        if (response?.success) deleted += 1;
        else {
          const uncertain = response?.code === 'HTTP_NETWORK_ERROR' || [502, 504].includes(Number(response?.http_status));
          const references = Array.isArray(response?.data?.references) && response.data.references.some(Boolean);
          const reason = uncertain
            ? `请求结果未能确认，请刷新列表核对（${response?.message || '网络异常'}）`
            : references
              ? `存在业务引用：${referenceDescription(response)}`
              : response?.message || (stateConflict(response) ? `存在业务引用：${referenceDescription(response)}` : '删除失败');
          failed.push({ row, reason });
        }
      } catch (error) {
        failed.push({ row, reason: `请求结果未能确认，请刷新列表核对（${error?.message || '网络异常'}）` });
      } finally { bulkDeleteProcessed.value += 1; }
    }
    selectedMasterRows.value = failed.map(({ row }) => row);
    bulkDeleteFailures.value = failed;
    bulkDeleteSuccessCount.value = deleted;
    try { await load(); } catch (error) { ElMessage.error(`列表刷新失败：${error?.message || '未知错误'}`); }
    masterTableRef.value?.clearSelection();
    for (const { row } of failed) masterTableRef.value?.toggleRowSelection(row, true);
    selectedMasterRows.value = failed.map(({ row }) => row);
    if (failed.length) bulkDeleteResultVisible.value = true;
    else ElMessage.success(`已删除 ${deleted} 条商品主数据`);
  } finally { bulkDeleteRunning.value = false; }
}

function openSkuCreate(row) {
  if (!canManage.value || !row?.id) return;
  if (!isUsableCategory(row.category_node)) {
    ElMessage.warning('当前商品未绑定启用的末级分类，无法生成 SKU');
    return;
  }
  skuTarget.value = row;
  skuCreateOpen.value = true;
}

function skuGenerationErrorMessage(response) {
  const collect = (value, path = '') => {
    if (value === null || value === undefined || value === '') return [];
    if (Array.isArray(value)) return value.flatMap((item) => collect(item, path));
    if (typeof value === 'object') {
      return Object.entries(value).flatMap(([key, item]) => collect(item, path ? `${path}.${key}` : key));
    }
    const text = String(value).trim();
    return text ? [path ? `${path}：${text}` : text] : [];
  };
  const detailMessages = collect(response?.data);
  if (detailMessages.length) return [...new Set(detailMessages)].join('；');

  const message = String(response?.message || response?.error?.message || '').trim();
  const generic = /^(?:error message|sku\s*生成失败|request failed(?: with status code \d+)?|api request failed|network error)$/i;
  return message && !generic.test(message) ? message : 'SKU 生成失败，请检查商品分类、颜色和规格配置。';
}

async function handleSkuGenerated() {
  await load();
}

onMounted(async () => {
  document.addEventListener('click', handleDocumentClick, true);
  await Promise.all([loadCategories(), loadColors(), loadAttributes(), load()]);
  const query = new URLSearchParams(window.location.search);
  if (query.get('action') === 'create' && canManage.value) {
    await openCreate();
    query.delete('action');
    const search = query.toString();
    window.history.replaceState({}, '', `${window.location.pathname}${search ? `?${search}` : ''}${window.location.hash}`);
  }
});

onBeforeUnmount(() => {
  stopDictionaryInvalidation();
  document.removeEventListener('click', handleDocumentClick, true);
});
</script>

<style scoped>
.business-page {
  display: grid;
  gap: 16px;
  min-width: 0;
}
.bulk-delete-failure-list { max-height: 55vh; overflow: auto; border: 1px solid #e2e8f0; border-radius: 6px; }
.bulk-delete-failure { display: grid; grid-template-columns: minmax(140px, 220px) 1fr; gap: 12px; padding: 10px 12px; border-bottom: 1px solid #e2e8f0; }
.bulk-delete-failure:last-child { border-bottom: 0; }
.bulk-delete-failure span { overflow-wrap: anywhere; color: #b91c1c; }

.page-header,
.pager,
.panel-title,
.header-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.page-header p {
  margin: 4px 0 0;
  color: #64748b;
}

.header-copy {
  min-width: 0;
}

.page-subtitle {
  max-width: 720px;
}

.eyebrow {
  font-size: 12px;
  font-weight: 700;
  color: #0f766e !important;
}

.coding-guide {
  max-width: 760px;
  margin-top: 10px;
  border: 1px solid #d9e2ec;
  border-radius: 8px;
  background: #f8fafc;
  color: #334155;
}

.coding-guide summary {
  padding: 8px 12px;
  color: #0f766e;
  font-weight: 700;
  cursor: pointer;
}

.coding-guide summary::marker {
  color: #0f766e;
}

.coding-guide-content {
  display: grid;
  gap: 6px;
  padding: 0 12px 10px;
  font-size: 13px;
  line-height: 1.6;
}

.coding-guide-content p {
  margin: 0;
  color: #475569;
}

.coding-guide-content code {
  padding: 1px 4px;
  border-radius: 4px;
  background: #e2e8f0;
  color: #334155;
  font-size: 12px;
}

.coding-guide-note {
  color: #64748b !important;
}

.header-actions { flex-wrap: wrap; justify-content: flex-end; }
.header-actions :deep(.el-button + .el-button) { margin-left: 0; }
.page-header { align-items: flex-start; flex-wrap: wrap; }
.header-copy { flex: 1 1 380px; }
.action-chevron { margin-left: 4px; }
:global(.danger-action) { color: #dc2626; }

.workspace {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  gap: 16px;
  min-width: 0;
}

.category-panel,
.filters {
  padding: 12px;
  border: 1px solid #d9e2ec;
  border-radius: 8px;
  background: #fff;
}

.category-panel {
  display: grid;
  align-content: start;
  gap: 12px;
  min-height: 300px;
  max-height: calc(100dvh - 280px);
  overflow: auto;
}

.content-panel {
  display: grid;
  align-content: start;
  min-width: 0;
  gap: 16px;
}

.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
  margin: 0;
}

.filters :deep(.el-form-item) {
  margin: 0;
}

.filter-search {
  flex: 1 1 280px;
  min-width: 220px;
}

.filter-status {
  flex: 0 1 180px;
  min-width: 160px;
}

.filter-actions {
  display: flex;
  flex: 0 0 auto;
  gap: 8px;
}

.filter-control {
  width: 100%;
}

.filter-actions :deep(.el-form-item__content) {
  gap: 8px;
}

.row-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
}

.row-actions :deep(.el-button) {
  margin-left: 0;
  padding-inline: 0;
}

.bulk-master-form {
  margin-top: 16px;
}

.bulk-master-form :deep(.el-tree-select),
.bulk-master-form :deep(.el-select),
.bulk-master-form :deep(.el-input) {
  width: 100%;
}

.product-master-table :deep(.product-category-tone-warm > td) {
  background-color: #fff4e6 !important;
}

.product-master-table :deep(.product-category-tone-0 > td) {
  background-color: #f0f9ff !important;
}

.product-master-table :deep(.product-category-tone-1 > td) {
  background-color: #f5f3ff !important;
}

.product-master-table :deep(.product-category-tone-2 > td) {
  background-color: #f0fdf4 !important;
}

.product-master-table :deep(.product-category-tone-3 > td) {
  background-color: #fff1f2 !important;
}

.product-master-table :deep(.product-category-tone-4 > td) {
  background-color: #f0fdfa !important;
}

.product-master-table :deep(.product-category-custom > td) {
  background-color: var(--product-category-row-background) !important;
}

.form-control {
  width: 100%;
}

.form-help {
  display: block;
  margin-top: 4px;
  color: #64748b;
  font-size: 12px;
  line-height: 1.5;
}

.sku-form {
  margin-top: 16px;
}

.sku-batch-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
  color: #475569;
  font-size: 13px;
}

.sku-batch-limit {
  color: var(--el-color-danger);
}

.sku-summary {
  display: inline-flex;
  max-width: 100%;
  align-items: center;
  gap: 4px;
  padding: 0;
  overflow: hidden;
  border: 0;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.sku-summary > span:first-child {
  max-width: 155px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sku-summary:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}

.sku-more,
.sku-count {
  flex-shrink: 0;
  color: #64748b;
  font-size: 12px;
}

.muted {
  color: #94a3b8;
}

.pager {
  flex-wrap: wrap;
  color: #64748b;
  font-size: 13px;
}

.pager-summary {
  flex-shrink: 0;
  white-space: nowrap;
}

.pager :deep(.el-pagination) {
  margin-left: auto;
}

.sku-details {
  display: grid;
  gap: 8px;
  white-space: normal;
  word-break: break-word;
}

:global(.sku-popover .sku-details) {
  max-height: 220px;
  overflow-x: hidden;
  overflow-y: auto;
}

.sku-details-subtitle {
  color: #64748b;
  font-size: 13px;
}

.sku-details-title {
  color: #334155;
  font-size: 13px;
  font-weight: 700;
}

.sku-details-list {
  display: grid;
  gap: 4px;
}

.sku-detail-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  padding: 4px 0;
  border-bottom: 1px solid #eef2f7;
}

.sku-detail-code {
  min-width: 0;
  overflow-wrap: anywhere;
  white-space: normal;
  word-break: break-all;
  color: #475569;
}

@media (max-width: 900px) {
  .workspace {
    grid-template-columns: 1fr;
  }

  .category-panel {
    min-height: auto;
    max-height: 180px;
    overflow: auto;
  }
}

@media (max-width: 620px) {
  .page-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .header-copy {
    flex: 0 1 auto;
    width: 100%;
  }

  .header-actions {
    justify-content: flex-start;
  }

  .filters {
    align-items: stretch;
    flex-direction: column;
  }

  .filter-search,
  .filter-status,
  .filter-actions {
    flex: 0 1 auto;
    width: 100%;
    min-width: 0;
  }

  .filter-actions :deep(.el-button) {
    flex: 1;
  }

  .pager {
    align-items: flex-start;
    flex-direction: column;
  }

  .pager :deep(.el-pagination) {
    width: 100%;
    margin-left: 0;
    justify-content: flex-start;
    flex-wrap: wrap;
  }
}
</style>
