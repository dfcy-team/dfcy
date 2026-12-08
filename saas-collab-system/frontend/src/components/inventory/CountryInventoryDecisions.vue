<template>
  <AppPage :title="pageTitle" eyebrow="库存决策" subtitle="按国家复核库存、销量窗口与供应进度；缺失数据会单独标明。" :capability="error ? 'degraded' : 'connected'">
    <section v-if="mode === 'operations'" class="operations-summary" aria-label="当前查询经营指标">
      <article v-for="metric in operationMetrics" :key="metric.label" class="operations-metric"><div><el-icon><component :is="metric.icon" /></el-icon><span>{{ metric.label }}</span></div><strong>{{ operationMetricValue(metric.value) }}</strong><small>{{ metric.note }}</small></article>
      <p>当前条件共 {{ countLabel }} 个 SKU，顶部统计全部查询结果；状态筛选仅筛选当前页。</p><div v-if="summaryLoading" role="status">经营汇总读取中</div><div v-else-if="summaryError" role="alert">{{ summaryError }} <el-button link @click="loadSummary(true)">重试汇总</el-button></div>
    </section>
    <div v-if="mode === 'replenishment'" class="state-tabs" role="tablist" aria-label="补货建议状态">
      <el-button v-for="tab in replenishmentTabs" :key="tab.value" :type="decisionState === tab.value ? 'primary' : 'default'" @click="setDecisionState(tab.value)">{{ tab.label }}<span v-if="summary[tab.count] !== undefined">（{{ summary[tab.count] }}）</span></el-button>
    </div>
    <div v-if="mode === 'assessment'" class="state-tabs" role="tablist" aria-label="评估状态">
      <el-button v-for="tab in assessmentTabs" :key="tab.value" :type="decisionState === tab.value ? 'primary' : 'default'" @click="setDecisionState(tab.value)">{{ tab.label }}<span v-if="summary[tab.count] !== undefined">（{{ summary[tab.count] }}）</span></el-button>
    </div>
    <el-alert v-if="notice && (mode !== 'operations' || awaitingQuery || queryBuilding)" :title="notice" type="info" :closable="false" />
    <el-alert v-if="mode === 'operations'" title="展示当前已同步数据；暂无数据不代表 0。预计可售天数按已同步销量估算，供备货参考。" type="info" :closable="false" />
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-button v-if="error && countryId" :disabled="loading || saving || previewing || evaluating" @click="load()">重试当前查询</el-button>
    <div class="filters">
      <el-select v-model="countryId" filterable placeholder="选择国家" aria-label="国家" :disabled="(loading && mode !== 'operations') || saving || previewing || evaluating" @change="countryChanged">
        <el-option v-for="country in countries" :key="country.id" :label="`${country.name} (${country.country_code || '—'})`" :value="country.id" />
      </el-select>
      <el-cascader v-if="mode === 'operations'" v-model="categoryId" :options="categories" :props="categoryProps" clearable filterable :placeholder="categories.length ? '全部类目' : '类目（先查询国家）'" aria-label="类目" :disabled="loading || saving || previewing || evaluating" />
      <el-select v-if="mode === 'operations'" v-model="abcGrade" aria-label="ABC 等级" placeholder="全部等级" clearable
        :disabled="loading || saving || previewing || evaluating" @change="applyFilters">
        <el-option v-for="(label, grade) in abcGrades" :key="grade" :label="label" :value="grade" />
      </el-select>
      <el-input v-model="search" clearable placeholder="搜索名称 / 规格 / 新旧 SKU" aria-label="搜索名称 / 规格 / 新旧 SKU" :disabled="loading || saving || previewing || evaluating" @keyup.enter="applyFilters" />
      <el-select v-model="windowDays" aria-label="销量窗口" :disabled="loading || saving || previewing || evaluating" @change="mode !== 'operations' && applyFilters()"><el-option v-for="days in [7, 15, 30]" :key="days" :label="`${days} 日销量`" :value="days" /></el-select>
      <label v-if="mode === 'operations'" for="inventory-target-days">备货目标（天）</label>
      <el-input-number id="inventory-target-days" v-model="targetDays" :min="1" :max="365" :precision="0" aria-label="备货目标天数" :disabled="loading || saving || previewing || evaluating" />
      <el-select v-if="mode === 'operations'" v-model="operationsFilter" clearable placeholder="全部经营状态" aria-label="经营状态（仅当前页筛选）"><el-option label="销量待核实" value="sales:unknown"/><el-option label="近窗口零销量" value="sales:no_sales"/><el-option label="有成交观察中" value="sales:observed_sales"/><el-option label="当前无可售" value="inventory:out"/><el-option label="现货低覆盖" value="inventory:low"/><el-option label="现货超目标" value="inventory:over"/><el-option label="库存待核实" value="inventory:unknown"/></el-select>
      <span>本次查询：备货目标 {{ displayedTargetDays }} 天 · 近 {{ displayedWindowDays }} 天销量</span>
      <el-button v-if="mode === 'pending' || decisionState === 'pending'" :disabled="loading || queryBuilding || saving || previewing || evaluating || !countryId" @click="load({ forceRefresh: true })">重新校验数据</el-button>
      <el-button type="primary" :loading="loading" :disabled="saving || previewing || evaluating || !countryId" @click="applyFilters">查询</el-button>
    </div>
    <InventoryAbcStatus v-if="mode === 'operations' && countryId" :country-id="countryId" />
    <div class="table-scroll">
      <el-table ref="tableRef" :data="displayRows" v-loading="loading" row-key="sku_id" stripe @selection-change="selectionChanged" @expand-change="expandedChanged" :empty-text="error ? '查询未完成，请重试；当前不能判断是否有库存' : queryBuilding ? '正在后台核对数据，请稍候…' : loading ? '正在读取经营汇总…' : mode === 'operations' && awaitingQuery ? '请选择国家并点击查询' : countryId ? '当前筛选无匹配 SKU' : '请选择国家并查询经营汇总'">
        <el-table-column v-if="(canWrite || canEvaluate) && ['replenishment', 'assessment'].includes(mode) && decisionState !== 'pending'" type="selection" width="48" :selectable="row => !queryBuilding && (canEvaluate || (Number.isInteger(row.suggested_quantity) && row.suggested_quantity > 0 && row.inventory_complete))" />
        <el-table-column type="expand"><template #default="{row}">
          <div class="detail">
            <div class="product"><DocumentProductImageV2 :image-path="safeImage(row.image_preview_url)" :alt="`${row.sku || ''} 商品图片`"/><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/><span>{{ row.product_name || '商品名称待核对' }}</span></div>
            <h4>仓库库存</h4><div v-for="warehouse in row.warehouses || []" :key="warehouse.id" class="detail-row"><strong>{{ warehouse.name }}</strong><span>可用：{{ display(warehouse.available_qty) }}</span><span>快照（北京时间）：{{ sourceTime(warehouse.snapshot_at) }}</span><span v-if="warehouse.issues?.length" class="issue">{{ warehouse.issues.map(issueLabel).join('、') }}</span></div>
            <h4>供应进度（互斥阶段）</h4><el-alert v-if="row.pipeline?.authorized === false" title="当前账号没有供应汇总读取权限；各供应量为空，补货建议不可用。" type="warning" :closable="false"/><div class="stage-grid"><span v-for="stage in pipelineStages" :key="stage.key">{{ stage.label }}：{{ display(row.pipeline?.[stage.key]) }}</span></div>
            <p>WMS 在途库存：{{ display(row.wms_in_transit_stock) }}（仅观察，不计入供应合计）</p><p>有效到货：{{ display(row.pipeline?.effective_incoming) }}　开放运营需求：{{ display(row.pipeline?.open_operating_demand) }}（已从测算扣除）　未知 ETA：{{ display(row.pipeline?.unknown_eta) }}</p>
            <h4>销量窗口</h4><div class="sales-grid"><div v-for="window in row.sales_windows || []" :key="window.days"><strong>{{ window.days }} 日（{{ window.start_date }} 至 {{ window.end_date }}）</strong><span>销量：{{ display(window.units) }}；日均：{{ display(window.daily_units) }}；覆盖：{{ window.coverage_complete ? '完整' : '待核对' }}</span><span>已采集完成退款：{{ display(window.refund_units) }}；金额：{{ currencyAmounts(window.amount_by_currency) }}</span><span v-if="window.refund_amount_by_currency">退款金额：{{ currencyAmounts(window.refund_amount_by_currency) }}</span></div></div>
            <template v-if="mode === 'operations'"><h4>数据说明（供技术排查）</h4><p>{{ notice }}</p><p>{{ row.operations?.action || '数据待核实，暂不判断' }}</p><ul><li v-for="(evidence, index) in row.operations?.evidence || []" :key="index">{{ evidence }}</li></ul><p>历史可售天数完整：{{ row.operations?.availability_history_complete ? '是' : '尚未证实' }}；观察口径：{{ row.operations?.observation_basis === 'calendar_days' ? '自然日' : '待核实' }}</p></template>
            <p>数据问题：{{ row.issues?.length ? row.issues.map(issueLabel).join('、') : '暂无' }}</p><p>库龄：{{ row.stock_age?.status === 'unavailable' ? (row.stock_age.notice || '待核对') : display(row.stock_age?.status) }}</p><p>库存账本：<a v-if="row.cost_ledger_url" :href="row.cost_ledger_url">查看成本账本</a><span v-else>待核对</span></p>
          </div>
        </template></el-table-column>
        <el-table-column label="SKU / 商品" min-width="280"><template #default="{row}"><div class="product"><DocumentProductImageV2 :image-path="safeImage(row.image_preview_url)" :alt="`${row.sku} 商品图片`"/><div><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/><small>{{ row.product_name || '商品名称待核对' }}<span v-if="row.platform_mapping_status === 'unlinked'"> · 未关联平台商品</span></small></div></div></template></el-table-column>
        <el-table-column label="ABC 等级" width="240">
          <template #default="{ row }"><InventoryAbcBadges :row="row" entity-type="sku" /></template>
        </el-table-column>
        <el-table-column v-if="mode === 'operations'" label="最近同步可售库存" min-width="150">
          <template #default="{row}">
            {{ display(syncedStock(row)) }}
            <small v-if="row.available_stock == null && syncedStock(row) != null">库存待更新 · {{ sourceTime(row.data_at) }}</small>
          </template>
        </el-table-column>
        <el-table-column v-if="mode === 'operations'" :label="`近 ${displayedWindowDays} 天销量 / 预计可售天数`" min-width="190"><template #default="{row}">{{ display(row.mapped_only ? row.mapped_sales_units : salesFor(row, displayedWindowDays)?.units) }} 件<small>预计可售：{{ row.operations?.observed_coverage_days == null ? '暂无数据' : `${row.operations.observed_coverage_days} 天` }}</small></template></el-table-column>
        <el-table-column v-if="mode === 'operations'" label="销售表现 / 库存风险" min-width="210"><template #default="{row}"><div class="operation-tags"><el-tag :type="salesTag(row.operations?.sales_status)">{{ row.stock_sales_reason ? '有库存无销售 · 未关联平台商品' : Number(row.mapped_sales_units) > 0 ? '有销售' : row.mapped_sales_units === 0 ? '暂无销售记录' : '暂无销量数据' }}</el-tag><el-tag :type="inventoryTag(row.operations?.inventory_status)">{{ ({out:'暂无可售库存',low:'库存偏少',over:'库存偏多',sufficient:'库存充足',observed:'已有库存数据'})[row.operations?.inventory_status] || '暂无库存判断' }}</el-tag></div><small>销量窗口 {{ displayedWindowDays }} 天 · 自然日</small></template></el-table-column>
        <el-table-column v-if="mode === 'operations'" label="供应进度" min-width="140"><template #default="{row}">{{ row.pipeline?.effective_incoming == null ? '暂无到货计划' : `已确认到货计划 ${row.pipeline.effective_incoming}` }}<small v-if="row.pipeline?.unknown_eta">到货日期待确认：{{ row.pipeline.unknown_eta }}</small></template></el-table-column>
        <el-table-column v-if="mode === 'operations'" label="建议动作" min-width="230"><template #default="{row}">{{ ({out:'关注补货',low:'安排补货，确认到货时间',over:'放缓采购，关注销售'})[row.operations?.inventory_status] || '查看库存与到货计划' }}<el-button link type="primary" @click="viewEvidence(row)">查看详情</el-button></template></el-table-column>
        <el-table-column v-if="isPendingView" label="待核对原因" min-width="230"><template #default="{row}"><span class="issue">{{ (row.blocking_issues || row.issues || []).map(issueLabel).join('、') || '请核对数据来源' }}</span></template></el-table-column>
        <el-table-column v-if="mode !== 'operations'" label="可用库存" min-width="105"><template #default="{row}">{{ display(row.available_stock) }}</template></el-table-column>
        <el-table-column v-if="mode !== 'operations'" :label="`近 ${windowDays} 日销量`" min-width="120"><template #default="{row}">{{ display(salesFor(row, windowDays)?.units) }}<small v-if="salesFor(row, windowDays)?.coverage_complete === false" class="issue">采集覆盖待核对</small></template></el-table-column>
        <el-table-column v-if="!isPendingView && mode !== 'operations'" label="日均 / 覆盖" min-width="130"><template #default="{row}">{{ display(row.daily_sales) }} / {{ display(row.coverage_days) }} 日</template></el-table-column>
        <el-table-column v-if="mode !== 'operations'" label="建议数量" min-width="105"><template #default="{row}">{{ display(row.suggested_quantity) }}</template></el-table-column>
        <el-table-column v-if="!isPendingView && mode !== 'operations'" label="补货状态" width="110"><template #default="{row}"><el-tag :type="row.replenishment_status === 'needed' ? 'warning' : row.replenishment_status === 'sufficient' ? 'success' : 'info'">{{ replenishmentLabel(row.replenishment_status) }}</el-tag></template></el-table-column>
        <el-table-column v-if="!isPendingView && mode !== 'operations'" label="评估状态" width="110"><template #default="{row}"><el-tag :type="row.evaluation_status === 'risk' ? 'danger' : row.evaluation_status === 'normal' ? 'success' : 'warning'">{{ evaluationLabel(row.evaluation_status) }}</el-tag></template></el-table-column>
        <el-table-column v-if="mode !== 'operations'" label="依据状态 / 时间" min-width="170"><template #default="{row}"><div>{{ row.decision_state === 'pending' ? '数据待核对' : '数据校验通过，订货前需人工复核' }}</div><small>计算：{{ sourceTime(row.computed_at || row.evaluated_at) }}；数据：{{ sourceTime(row.data_at) }}</small></template></el-table-column>
        <el-table-column v-if="!isPendingView && mode !== 'operations'" label="复核依据" min-width="200"><template #default="{row}"><small class="issue">{{ (row.blocking_issues || row.issues || []).map(issueLabel).join('、') || (row.suggestion_formula || '暂无阻断问题') }}</small><small v-if="row.rule_versions">规则版本：{{ Array.isArray(row.rule_versions) ? row.rule_versions.map(ruleLabel).join('；') : row.rule_versions }}</small><el-button v-if="mode !== 'replenishment'" link :disabled="loading || auth.authorizationStale" @click="load({ forceRefresh: true })">重新校验</el-button></template></el-table-column>
        <el-table-column v-if="mode === 'pending' || decisionState === 'pending'" label="处理入口" min-width="180"><template #default="{row}"><div>影响：库存预警、补货建议</div><el-button v-for="link in maintenanceLinks(row)" :key="link.path" link type="primary" @click="router.push(link.path)">{{ link.label }}</el-button></template></el-table-column>
      </el-table>
    </div>
    <el-pagination class="pagination" layout="total, prev, pager, next" :total="total" :current-page="page" :page-size="20" :disabled="loading || saving || previewing || evaluating" @current-change="changePage" />
    <div v-if="['replenishment', 'assessment'].includes(mode) && decisionState !== 'pending' && (canWrite || canEvaluate)" class="selection-actions"><span>已选 {{ selectedRows.length }} 个 SKU</span><el-button v-if="canEvaluate" :loading="evaluating" :disabled="saving || loading || previewing || !selectedRows.length || auth.authorizationStale" @click="evaluateAlerts">生成库存预警</el-button><el-button v-if="canWrite && mode === 'replenishment'" type="primary" :disabled="saving || evaluating || !selectedRows.length || !permissions.can_preview || selectedRows.some(row => !row.inventory_complete || !Number.isInteger(row.suggested_quantity) || row.suggested_quantity <= 0)" :loading="previewing" @click="preview">预览并复核</el-button></div>
    <el-dialog v-model="reviewOpen" title="复核运营订货草稿" width="min(900px, 96vw)" append-to-body class="sc2-scroll-dialog" :close-on-click-modal="!saving" :close-on-press-escape="!saving" :before-close="closeReview">
      <el-alert title="预览结果仅供人工复核；确认后只创建运营订货草稿，不会提交给采购。" type="warning" :closable="false" />
      <el-form label-position="top" :disabled="saving">
        <div class="form-grid"><el-form-item label="来源"><el-select v-model="sourceKind"><el-option label="周期建议" value="cycle"/><el-option label="季节建议" value="season"/></el-select></el-form-item><el-form-item label="订单日期"><el-input :model-value="businessToday()" disabled /></el-form-item><el-form-item label="版本说明"><el-input v-model="planRevision" placeholder="例如：Q4 第 1 版" /></el-form-item>
          <el-form-item label="活动或季节"><el-input v-model="campaign" placeholder="活动或季节名称" /></el-form-item><el-form-item label="需求开始日期"><el-date-picker v-model="demandStart" type="date" value-format="YYYY-MM-DD" /></el-form-item><el-form-item label="需求结束日期"><el-date-picker v-model="demandEnd" type="date" value-format="YYYY-MM-DD" /></el-form-item></div>
        <el-form-item label="人工复核说明"><el-input v-model="notes" type="textarea" :rows="3" maxlength="2000" show-word-limit placeholder="说明调整依据或确认依据" /></el-form-item>
      </el-form>
      <el-alert v-if="reviewError" :title="reviewError" type="error" :closable="false" />
      <div v-if="previewData" class="table-scroll"><el-table :data="reviewLines" border><el-table-column prop="sku" label="SKU" min-width="130"/><el-table-column prop="suggested_quantity" label="系统建议" width="100"/><el-table-column label="复核订货数量" width="180"><template #default="{row}"><el-input-number v-model="row.quantity" :min="1" :precision="0" :controls="false" :disabled="saving || !canWrite" /></template></el-table-column><el-table-column label="复核问题" min-width="180"><template #default="{row}">{{ row.issues?.map(issueLabel).join('、') || '请核对' }}</template></el-table-column></el-table></div>
      <template #footer><el-button :disabled="saving" @click="closeReview">返回</el-button><el-button type="primary" :loading="saving" :disabled="!canWrite || !permissions.can_create || !validReview" @click="createDraft">创建运营订货草稿</el-button></template>
    </el-dialog>
  </AppPage>
</template>

<script setup>
import InventoryAbcBadges from './InventoryAbcBadges';
import InventoryAbcStatus from './InventoryAbcStatus.vue';
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { CircleCheck, Warning, CircleClose, QuestionFilled } from '@element-plus/icons-vue';
import AppPage from '../AppPage.vue';
import DocumentSkuV2 from '../supply-chain/DocumentSkuV2.vue';
import DocumentProductImageV2 from '../supply-chain/DocumentProductImageV2.vue';
import { useAuthStore } from '../../stores/auth';
import { canAccessPath } from '../../router/menu';
import * as api from '../../api/inventoryDecisions';
import '../../styles/supplyCollaboration.css';

const props = defineProps({ mode: { type: String, default: 'summary' }, impact: { type: String, default: 'alerts' } });
const auth = useAuthStore(), router = useRouter();
const pageTitle = computed(() => props.mode === 'operations' ? '库存经营' : props.mode === 'replenishment' ? '补货建议' : props.mode === 'pending' ? '待核对数据' : props.mode === 'assessment' ? '库存评估状态' : '国家 SKU 经营汇总');
const canWrite = computed(() => auth.isInternal && !auth.authorizationStale && auth.hasPermission('sales_management.operating_orders.manage'));
const appliedWindowDays = ref(30);
const appliedTargetDays = ref(60);
const displayedWindowDays = computed(() => props.mode === 'operations' ? appliedWindowDays.value : windowDays.value);
const displayedTargetDays = computed(() => props.mode === 'operations' ? appliedTargetDays.value : targetDays.value);
const operationsFilter = ref('');
function syncedStock(row) {
  if (row.available_stock != null) return row.available_stock;
  const warehouses = row.warehouses || [];
  if (!warehouses.length || warehouses.some(item => item.last_synced_qty == null)) return null;
  return warehouses.reduce((total, item) => total + Number(item.last_synced_qty), 0);
}
const operationMetrics = computed(() => {
  const all = summary.value?.scope === 'all_filtered' ? summary.value : {};
  return [
    { label: '有货 SKU', value: all.stocked, note: '最近同步可售数量大于 0', icon: CircleCheck },
    { label: '有销售 SKU', value: all.sold, note: `近 ${displayedWindowDays.value} 天有成交`, icon: CircleClose },
    { label: '无可售库存 SKU', value: all.zero_stock, note: '最近同步可售数量为 0', icon: Warning },
    { label: '库存数量待确认', value: all.unknown_stock, note: '尚无可用的同步数量', icon: QuestionFilled }
  ];
});
const operationMetricValue = value => !countryId.value || awaitingQuery.value ? '未查询' : summaryLoading.value ? '读取中' : summaryError.value || successfulSummaryKey !== currentOperationScope() || summary.value?.scope !== 'all_filtered' || value == null ? '结果未确认' : Number(value).toLocaleString('zh-CN');
const countLabel = computed(() => !countryId.value || awaitingQuery.value ? '未查询' : loading.value ? '读取中' : error.value ? '结果未确认' : total.value);
const displayRows = computed(() => { if (props.mode !== 'operations' || !operationsFilter.value) return rows.value; const [field, status] = operationsFilter.value.split(':'); return rows.value.filter(row => (row.operations?.[field === 'sales' ? 'sales_status' : 'inventory_status'] || 'unknown') === status); });
const inventoryCount = status => rows.value.filter(row => (row.operations?.inventory_status || 'unknown') === status).length;
const salesTag = status => ({ unknown: 'info', no_sales: 'warning', observed_sales: 'success' }[status] || 'info');
const inventoryTag = status => ({ unknown: 'info', out: 'danger', low: 'warning', over: 'warning', sufficient: 'success' }[status] || 'info');
function viewEvidence(row) { tableRef.value?.toggleRowExpansion?.(row, true); }
const abcGrade = ref('');
const abcGrades = { A: 'A 类', B: 'B 类', C: 'C 类', new: '新品', no_sales: '无销量', unavailable: '暂无分级' };
const rows = ref([]), countries = ref([]), categories = ref([]), categoryId = ref(null), countryId = ref(null), search = ref(''), windowDays = ref(30), targetDays = ref(60), page = ref(1), total = ref(0), loading = ref(false), error = ref(''), notice = ref(''), permissions = ref({ can_preview: false, can_create: false }), selectedRows = ref([]), expanded = ref(new Set()), tableRef = ref(null), summary = ref({}), decisionState = ref(props.mode === 'replenishment' ? 'positive' : props.mode === 'pending' ? 'pending' : props.mode === 'assessment' ? 'not_evaluated' : 'all');
const replenishmentTabs = [{ value: 'positive', label: '有补货建议', count: 'positive' }, { value: 'ready', label: '全部可计算', count: 'ready' }, { value: 'pending', label: '待核对数据', count: 'pending' }];
const assessmentTabs = [{ value: 'all', label: '全部', count: 'total' }, { value: 'normal', label: '正常', count: 'normal' }, { value: 'risk', label: '风险', count: 'risk' }, { value: 'not_evaluated', label: '未评估', count: 'not_evaluated' }, { value: 'no_rules', label: '无规则', count: 'no_rules' }];
const isPendingView = computed(() => props.mode === 'pending' || decisionState.value === 'pending');
const evaluating = ref(false), queryBuilding = ref(false);
const canEvaluate = computed(() => auth.isInternal && !auth.authorizationStale && auth.hasPermission('alerts.evaluate') && permissions.value.can_evaluate);
const previewing = ref(false), saving = ref(false), reviewOpen = ref(false), reviewError = ref(''), previewData = ref(null), reviewLines = ref([]), sourceKind = ref('cycle'), planRevision = ref(''), campaign = ref(''), demandStart = ref(null), demandEnd = ref(null), notes = ref('');
const pipelineStages = [{ key: 'production_unshipped', label: '生产未发' }, { key: 'awaiting_dispatch', label: '待发运' }, { key: 'transporting', label: '运输中' }, { key: 'arrived_unchecked', label: '到仓待检' }, { key: 'received_awaiting_wms', label: '已收未入 WMS' }, { key: 'wms_received', label: '已对账收货（累计）' }, { key: 'excess_shipped', label: '超额发运' }, { key: 'additional_shipped', label: '追加发运' }];
const validReview = computed(() => !!notes.value.trim() && !!planRevision.value.trim() && reviewLines.value.length > 0 && reviewLines.value.every(line => Number.isInteger(Number(line.quantity)) && Number(line.quantity) > 0));
const awaitingQuery = ref(true);
const summaryLoading = ref(false), summaryError = ref('');
const categoryProps = { checkStrictly: true, emitPath: false, value: 'id', label: 'name', children: 'children' };
let requestSequence = 0, summarySequence = 0, buildPollTimer = null, activeQueryFingerprint = '', successfulSummaryKey = '', summaryResolvedAt = 0, acceptedOperationsParams = null, summaryPendingKey = '', summaryPendingPromise = null;
watch(() => auth.authorizationStale, stale => {
  if (!stale) return;
  ++summarySequence; summaryPendingKey = ''; summaryPendingPromise = null; summary.value = {}; successfulSummaryKey = ''; summaryLoading.value = false; summaryError.value = '授权信息已过期，请刷新权限后再查看。';
  ++requestSequence; rows.value = []; total.value = 0; selectedRows.value = [];
  loading.value = false;
  queryBuilding.value = false;
  if (buildPollTimer) clearTimeout(buildPollTimer);
  error.value = '授权信息已过期，请刷新权限后再查看。';
});
const issueLabels = {missing_inventory_snapshot:'缺少库存快照',available_quantity_unverified:'数量来源字段待核对',inventory_source_incomplete:'库存同步未完整成功',stale_inventory_snapshot:'库存快照超过24小时',ambiguous_inventory_aliases:'新旧编码库存来源有歧义',unmapped_inventory:'存在未映射库存',unmapped_sales_lines:'存在未映射销售商品',availability_history_unproven:'历史可售天数未证实，暂不判定滞销',zero_sales_coverage_unknown:'零销量且采集覆盖待核实',collection_coverage_unproven:'销量采集覆盖尚未证实',no_sales_facts:'无可验证销量',source_or_rules_changed:'数据或规则已更新，等待重新评估',no_active_rules:'暂无已启用且生效的规则',bundle_composition_unverified:'组合商品组成待核对',supply_summary_not_authorized:'缺少供应汇总读取权限',warehouse_supply_scope_incomplete:'授权仓范围内供应量不完整',unassigned_warehouse_supply:'供应量目的仓未指定',unknown_eta:'部分供应无预计到仓日期，未计入按期到货',overdue_eta:'存在逾期预计到仓',wms_receipt_overlap_unresolved:'WMS已收货与在途可能重复，请对账',wms_allocation_requires_review:'WMS关联需重新核对',local_receipt_quantity_difference:'实收与发货数量有差异',invalid_store_timezone:'店铺时区未正确配置',unfinished_store_day:'销售周期尚未结束',no_authorized_sales_store:'暂无可读取的销售店铺',refunds_not_deducted:'退款已单列，未扣减销量'};
const issueLabel = code => issueLabels[code] || code;
const ruleLabel = rule => `${rule.rule_code} v${rule.version}（${rule.threshold?.average_daily_sales !== undefined ? '日均销量阈值 ' + rule.threshold.average_daily_sales : '覆盖天数阈值 ' + (rule.threshold?.coverage_days ?? '待核对')}）`;
function maintenanceLinks(row) {
  const issues = row.blocking_issues || row.issues || [];
  const links = [];
  if (issues.some(code => /inventory|sales|coverage|quantity/.test(code))) links.push({ path: '/integrations/sync-jobs', label: '查看同步任务' });
  if (issues.some(code => /unmapped|alias|composition/.test(code))) links.push({ path: '/products/platform-details', label: '核对商品对应关系' });
  if (issues.some(code => /timezone|sales_store/.test(code))) links.push({ path: '/master-data/stores', label: '核对店铺档案' });
  if (issues.some(code => /supply|warehouse|receipt|allocation/.test(code))) links.push({ path: '/supply-chain/logistics', label: '核对供应进度' });
  return links.filter(link => !auth.authorizationStale && canAccessPath(auth.currentUser, link.path));
}
const replenishmentLabel = value => ({ needed: '需要补货', sufficient: '库存充足', pending: '待核对' }[value] || '待核对');
const evaluationLabel = value => ({ risk: '风险', normal: '正常', pending: '待核对', not_evaluated: '未评估', no_rules: '无规则' }[value] || '待核对');
function setDecisionState(value) { if (decisionState.value === value) return; decisionState.value = value; applyFilters(); }
async function evaluateAlerts() {
  if (!canEvaluate.value || evaluating.value || previewing.value || saving.value || loading.value || !countryId.value || !selectedRows.value.length) return;
  evaluating.value = true;
  try {
    const response = await api.evaluateCountryInventoryAlerts({country_id:countryId.value,sku_ids:selectedRows.value.map(row=>row.sku_id),window_days:windowDays.value,target_days:targetDays.value});
    if (!response?.success) { error.value = failed(response); return; }
    const result=response.data;
    ElMessage.success(`已生成 ${result.created} 条，更新 ${result.updated} 条，关闭 ${result.closed || 0} 条；${result.skipped?.length||0} 个 SKU 因数据或授权待核对跳过。启用规则 ${result.rule_count} 条。`);
    await load();
  } catch(e) {error.value=e?.message||'库存预警评估失败。';} finally {evaluating.value=false;}
}
const sourceTime = value => { if(!value)return '待核对'; const date=new Date(value); return Number.isNaN(date.getTime())?'待核对':new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(date); };
const display = value => value === null || value === undefined || value === '' ? (props.mode === 'operations' ? '暂无数据' : '待核对') : value;
const salesFor = (row, days) => row.sales_windows?.find(item => Number(item.days) === Number(days));
const currencyAmounts = values => values && Object.keys(values).length ? Object.entries(values).map(([currency, amount]) => `${currency} ${amount}`).join('；') : '待核对';
const safeImage = value => typeof value === 'string' && /^\/api\/internal\/commerce\/[^?#]*\/image\/$/.test(value) ? value : '';
function businessToday() { const parts = new Intl.DateTimeFormat('en', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date()); return `${parts.find(x => x.type === 'year').value}-${parts.find(x => x.type === 'month').value}-${parts.find(x => x.type === 'day').value}`; }
function businessDateOffset(date, days) { const [y,m,d] = date.split('-').map(Number); const value = new Date(Date.UTC(y,m-1,d + days)); return `${value.getUTCFullYear()}-${String(value.getUTCMonth()+1).padStart(2,'0')}-${String(value.getUTCDate()).padStart(2,'0')}`; }
const failed = response => response?.data?.detail || response?.message || '请求失败，请检查网络后重试。';
const readFailure = value => value?.code === 'ECONNABORTED' || /timeout/i.test(value?.message || '') ? '经营汇总读取超时，结果尚未确认。请稍后重试或缩小 SKU 搜索范围。' : failed(value);
function operationScopeKey(params) { const { offset, limit, read_projection, refresh, ...scope } = params; return JSON.stringify({ ...scope, authorized_user: auth.currentUser?.id || null, authorization_version: auth.currentUser?.authorization_version || null, authorization_stale: auth.authorizationStale }); }
function currentOperationScope() { return operationScopeKey({ country_id: countryId.value, search: search.value.trim(), target_days: targetDays.value, window_days: windowDays.value, mapped_only: true, ...(categoryId.value ? { category_id: Number(categoryId.value) } : {}), ...(abcGrade.value ? { abc_grade: abcGrade.value } : {}) }); }
function loadSummary(force = false) {
  if (props.mode !== 'operations' || !countryId.value || awaitingQuery.value || !acceptedOperationsParams) return Promise.resolve();
  if (operationScopeKey(acceptedOperationsParams) !== currentOperationScope()) { if (force) summaryError.value = '筛选条件已变更，请先查询列表后再读取汇总。'; return Promise.resolve(); }
  const params = { ...acceptedOperationsParams, read_projection: 'summary' };
  const key = operationScopeKey(params);
  if (!force && summaryPendingKey === key && summaryPendingPromise) return summaryPendingPromise;
  if (!force && successfulSummaryKey === key && Date.now() - summaryResolvedAt < 60000) return Promise.resolve();
  if (force) successfulSummaryKey = '';
  const seq = ++summarySequence; summaryLoading.value = true; summaryError.value = ''; summary.value = {};
  summaryPendingKey = key;
  summaryPendingPromise = (async () => {
    try {
      const response = await (props.mode === 'operations' ? operationsPublicRequest(params) : api.fetchCountryInventoryDecisions(params));
      if (seq !== summarySequence || key !== currentOperationScope()) return;
      if (!response?.success || response.data?.summary_state === 'failed') throw new Error(readFailure(response));
      summary.value = response.data?.summary || {}; successfulSummaryKey = key; summaryResolvedAt = Date.now();
    } catch (e) { if (seq === summarySequence && key === currentOperationScope()) summaryError.value = readFailure(e); }
    finally {
      if (seq === summarySequence) { summaryLoading.value = false; summaryPendingKey = ''; summaryPendingPromise = null; }
    }
  })();
  return summaryPendingPromise;
}
async function load({ optionsOnly = false, forceRefresh = false } = {}) {
  if (buildPollTimer) { clearTimeout(buildPollTimer); buildPollTimer = null; }
  const seq = ++requestSequence; queryBuilding.value = false; const expandedIds = new Set(expanded.value); loading.value = true; error.value = ''; if (props.mode !== 'operations') { rows.value=[]; total.value=0; } else { rows.value = []; if (countryId.value && !optionsOnly) awaitingQuery.value = false; const nextScope = currentOperationScope(); const scopeChanged = successfulSummaryKey !== nextScope; const cacheExpired = successfulSummaryKey === nextScope && Date.now() - summaryResolvedAt >= 60000; if (forceRefresh || scopeChanged || cacheExpired) { successfulSummaryKey = ''; summary.value = {}; summaryError.value = ''; if (summaryPendingKey !== nextScope || forceRefresh) { ++summarySequence; summaryPendingKey = ''; summaryPendingPromise = null; summaryLoading.value = false; } } } selectedRows.value=[];
  try {
    const params = optionsOnly || !countryId.value ? { search: search.value.trim(), limit: 20, offset: 0, target_days: targetDays.value, window_days: windowDays.value, ...(props.mode === 'operations' ? {} : { decision_state: decisionState.value }) } : { country_id: countryId.value, search: search.value.trim(), limit: 20, offset: (page.value - 1) * 20, target_days: targetDays.value, window_days: windowDays.value, ...(props.mode === 'operations' ? {} : { decision_state: decisionState.value }) };
    if (props.mode === 'operations') { params.mapped_only = true; params.read_projection = 'list'; if (countryId.value && !optionsOnly && categoryId.value) params.category_id = Number(categoryId.value); }
    if (props.mode === 'operations' && params.country_id && abcGrade.value) params.abc_grade = abcGrade.value;
    if (forceRefresh) params.refresh = true;
    activeQueryFingerprint = JSON.stringify({ country_id: params.country_id || null, abc_grade: params.abc_grade || '', search: params.search, target_days: params.target_days, window_days: params.window_days, ...(props.mode === 'operations' ? { category_id: params.category_id || null } : { decision_state: params.decision_state }), offset: params.offset || 0 });
    const response = await (props.mode === 'operations' ? operationsPublicRequest(params) : api.fetchCountryInventoryDecisions(params));
    if (seq !== requestSequence) return;
    if (auth.authorizationStale) throw new Error('授权信息已过期，请刷新权限后再查看。');
    if (!response?.success) { error.value = props.mode === 'operations' ? readFailure(response).replace(/^经营汇总/, '库存列表') : readFailure(response); return; }
    const data = response.data || {}; countries.value = data.countries || []; if (props.mode === 'operations') categories.value = data.categories || []; else summary.value = data.summary || {};
    if (data.query_state === 'building') {
      queryBuilding.value = true;
      rows.value = data.results || []; total.value = Number(data.count || 0);
      permissions.value = data.permissions || { can_preview: false, can_create: false };
      notice.value = `${data.notice || '正在生成库存决策快照'}${data.processed_count !== undefined ? `（已处理 ${data.processed_count} 个 SKU）` : ''}，正在等待结果…`;
      const fingerprint = activeQueryFingerprint;
      buildPollTimer = setTimeout(() => { buildPollTimer = null; if (activeQueryFingerprint === fingerprint && fingerprint === queryFingerprint()) load(); }, 3000);
      return;
    }
    if (data.query_state === 'failed') { rows.value = []; total.value = 0; error.value = data.notice || '库存决策快照生成失败，请重试。'; return; }
    if (props.mode === 'operations') { appliedWindowDays.value = Number(params.window_days); appliedTargetDays.value = Number(params.target_days); }
    if (!params.country_id) { rows.value = []; total.value = 0; if (props.mode === 'operations') awaitingQuery.value = true; }
    else { awaitingQuery.value = false; rows.value = data.results || []; total.value = Number(data.count || 0); await nextTick(); if(seq!==requestSequence)return; for (const row of rows.value) tableRef.value?.toggleRowExpansion?.(row, expandedIds.has(row.sku_id)); }
    permissions.value = data.permissions || { can_preview: false, can_create: false }; notice.value = data.notice || '';
    selectedRows.value = selectedRows.value.filter(old => rows.value.some(row => row.sku_id === old.sku_id));
    if (props.mode === 'operations' && params.country_id) { acceptedOperationsParams = { ...params }; loading.value = false; void loadSummary(forceRefresh); }
  } catch (e) { if (seq === requestSequence) error.value = props.mode === 'operations' ? readFailure(e).replace(/^经营汇总/, '库存列表') : readFailure(e); }
  finally { if (seq === requestSequence) loading.value = false; }
}
function countryChanged() { page.value = 1; selectedRows.value = []; expanded.value.clear(); categoryId.value = null; categories.value = []; if (props.mode === 'operations') { awaitingQuery.value = true; ++requestSequence; activeQueryFingerprint = ''; if (buildPollTimer) clearTimeout(buildPollTimer); buildPollTimer = null; loading.value = false; queryBuilding.value = false; rows.value = []; total.value = 0; summary.value = {}; successfulSummaryKey = ''; ++summarySequence; summaryPendingKey = ''; summaryPendingPromise = null; summaryLoading.value = false; summaryError.value = ''; notice.value = countryId.value ? '请点击查询读取该国家库存。' : ''; error.value = ''; return; } load(); }
function applyFilters() { if (props.mode === 'operations') operationsResetTokens(); page.value = 1; selectedRows.value = []; load(); }
function changePage(value) { page.value = value; selectedRows.value = []; load(); }
function selectionChanged(selection) { selectedRows.value = selection; }
function expandedChanged(row, rowsExpanded) { expanded.value = new Set(rowsExpanded.map(row => row.sku_id)); }
async function preview() {
  if (!canWrite.value || !permissions.value.can_preview || previewing.value || saving.value || evaluating.value || !countryId.value || !selectedRows.value.length) return;
  previewing.value = true; reviewError.value = '';
  const today = businessToday(), salesEnd = businessDateOffset(today, -1), salesStart = businessDateOffset(salesEnd, -(Number(windowDays.value) - 1));
  const payload = { country_id: countryId.value, sku_ids: selectedRows.value.map(row => row.sku_id), sales_start: salesStart, sales_end: salesEnd, target_stock_sales_ratio: Number((Number(targetDays.value) / Number(windowDays.value)).toFixed(4)), include_in_transit: true, sales_window_days: Number(windowDays.value), target_days: Number(targetDays.value) };
  const fingerprint = JSON.stringify(payload);
  if (!previewPending || previewPending.fingerprint !== fingerprint) previewPending = { fingerprint, key: api.createIdempotencyKey() };
  try {
    const response = await api.previewCountryOperatingOrder(payload, previewPending.key);
    if (!canWrite.value) return;
    if (!response?.success) { error.value = `${failed(response)}${!response?.http_status || response.http_status >= 500 ? ' 可用相同内容安全重试。' : ''}`; if (response?.http_status && response.http_status < 500) previewPending = null; return; }
    previewPending = null;
    previewData.value = response.data; reviewLines.value = (response.data?.lines || []).map(line => ({ ...line, quantity: Number.isInteger(line.suggested_quantity) && line.suggested_quantity > 0 ? line.suggested_quantity : null }));
    const previewIds = reviewLines.value.map(line => line.sku_id);
    const selectedIds = payload.sku_ids;
    if (!reviewLines.value.length || new Set(previewIds).size !== selectedIds.length || selectedIds.some(id => !previewIds.includes(id)) || reviewLines.value.some(line => !Number.isInteger(line.quantity) || line.quantity <= 0)) { reviewError.value = '预览建议不完整或数量无效；请返回核对库存和销量后再操作。'; error.value=reviewError.value; return; }
    reviewOpen.value = true;
  } catch (e) { error.value = e?.message || '预览失败，请重试。'; }
  finally { previewing.value = false; }
}
function closeReview(done) { if (saving.value) return; reviewOpen.value = false; previewData.value = null; reviewLines.value = []; if (typeof done === 'function') done(); }
async function createDraft() {
  if (!canWrite.value || !permissions.value.can_create || saving.value || !validReview.value || !previewData.value?.preview_token) return;
  saving.value = true; reviewError.value = '';
  const payload = { country_id: countryId.value, source_kind: sourceKind.value, order_date: businessToday(), notes: notes.value.trim(), lines: reviewLines.value.map(line => ({ sku_id: line.sku_id, quantity: Number(line.quantity) })), preview_token: previewData.value.preview_token, campaign: campaign.value.trim(), demand_start: demandStart.value || null, demand_end: demandEnd.value || null, plan_revision: planRevision.value.trim() };
  const fingerprint = JSON.stringify(payload);
  if (!createPending || createPending.fingerprint !== fingerprint) createPending = { fingerprint, key: api.createIdempotencyKey() };
  try {
    const response = await api.createCountryOperatingOrder(payload, createPending.key);
    if (!canWrite.value) { reviewError.value = '授权状态已变化，已停止创建。'; return; }
    if (!response?.success) { reviewError.value = `${failed(response)}${!response?.http_status || response.http_status >= 500 ? ' 可用相同内容安全重试。' : ''}`; if (response?.http_status && response.http_status < 500) createPending = null; return; }
    createPending = null; reviewOpen.value = false; ElMessage.success('运营订货草稿已创建。'); await router.push('/sales-management/operating-orders');
  } catch (e) { reviewError.value = `${e?.message || '网络异常'}，结果未确认，可用相同内容安全重试。`; }
  finally { saving.value = false; }
}
let createPending = null;
let previewPending = null;
function queryFingerprint() { return JSON.stringify({ country_id: countryId.value || null, abc_grade: props.mode === 'operations' ? abcGrade.value || '' : '', search: search.value.trim(), target_days: targetDays.value, window_days: windowDays.value, ...(props.mode === 'operations' ? { category_id: categoryId.value || null } : { decision_state: decisionState.value }), offset: (page.value - 1) * 20 }); }
onMounted(() => { const query = router.currentRoute?.value?.query || {}; countryId.value = query.country_id ? Number(query.country_id) : null; search.value = String(query.search || query.sku || ''); load({ optionsOnly: !countryId.value || props.mode === 'operations' }); });
watch(() => [auth.currentUser?.id, auth.currentUser?.authorization_version], () => { if (props.mode !== 'operations') return; ++requestSequence; ++summarySequence; summaryPendingKey = ''; summaryPendingPromise = null; acceptedOperationsParams = null; rows.value = []; total.value = 0; awaitingQuery.value = true; loading.value = false; summary.value = {}; successfulSummaryKey = ''; summaryLoading.value = false; summaryError.value = ''; });
onUnmounted(() => { ++summarySequence; summaryPendingKey = ''; summaryPendingPromise = null; ++requestSequence; activeQueryFingerprint = ''; if (buildPollTimer) clearTimeout(buildPollTimer); });
const operationsPublicTokens=new Map(),operationsPublicRequests=new Map();
let operationsPublicEpoch=0,operationsPublicIdentity='';
function operationsResetTokens(){operationsPublicTokens.clear();operationsPublicRequests.clear();operationsPublicEpoch++;}
async function operationsPublicRequest(params){

 const identity=JSON.stringify([auth.currentUser?.id,auth.currentUser?.authorization_version,auth.authorizationStale,sessionStorage.getItem('saas-collab.active-membership.v1')||'']);
 if(identity!==operationsPublicIdentity){operationsPublicIdentity=identity;operationsResetTokens();}
 const query={...params};
 const key=JSON.stringify(Object.keys(query).filter(k=>!['offset','limit','read_projection','refresh','inventory_token'].includes(k)).sort().map(k=>[k,query[k]]));
 const epoch=operationsPublicEpoch,requestId=(operationsPublicRequests.get(key)||0)+1;operationsPublicRequests.set(key,requestId);
 if(query.country_id&&query.mapped_only&&operationsPublicTokens.has(key))query.inventory_token=operationsPublicTokens.get(key);
 const response=await api.fetchCountryInventoryDecisions(query);
 const source=response?.data?.inventory_source;
 if(response?.success&&source?.inventory_token&&epoch===operationsPublicEpoch&&operationsPublicRequests.get(key)===requestId)operationsPublicTokens.set(key,source.inventory_token);
 return response;
}


</script>

<style scoped>
.operations-summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:0 0 14px}.operations-metric{display:grid;gap:8px;padding:14px 16px;background:#fff;border:1px solid #e5e7eb;border-radius:8px;color:#344054}.operations-metric>div{display:flex;align-items:center;gap:8px}.operations-metric .el-icon{color:#526581}.operations-metric strong{font-size:23px}.operations-metric small,.operations-summary>p{color:#667085}.operations-summary>p{grid-column:1/-1;margin:0}.operation-tags{display:flex;gap:6px;flex-wrap:wrap}.state-tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.filters,.selection-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:12px 0 18px}.filters>.el-select{width:220px}.filters>.el-input{width:min(300px,100%)}.filters>span{color:#64748b}.table-scroll{width:100%;overflow-x:auto}.detail{padding:12px 22px;line-height:1.7}.detail h4{margin:14px 0 6px}.product,.detail-row,.stage-grid,.sales-grid{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.detail-row,.stage-grid span,.sales-grid>div{padding:7px 10px;background:#f8fafc;border-radius:6px}.sales-grid>div{display:flex;flex-direction:column;min-width:230px}.product>span{overflow-wrap:anywhere}.issue{color:#b42318}.pagination{margin-top:14px}.selection-actions{justify-content:flex-end}.form-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0 14px}.form-grid :deep(.el-select),.form-grid :deep(.el-date-editor),.form-grid :deep(.el-input){width:100%}.filters :deep(.el-input-number){width:140px}@media(max-width:700px){.filters>.el-select,.filters>.el-input{width:100%}.form-grid{grid-template-columns:1fr}.operations-summary{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>

<style scoped>
.product{display:flex;flex-wrap:nowrap;align-items:center;gap:12px}.product :deep(.document-product-image),.detail-row :deep(.document-product-image){width:72px;min-width:72px;max-width:72px;flex:0 0 72px}.product :deep(.thumbnail),.detail-row :deep(.thumbnail){width:64px!important;height:64px!important}.product :deep(.el-image__inner),.detail-row :deep(.el-image__inner){width:64px;height:64px;object-fit:contain}
</style>
