<template>
  <section class="sample-page">
    <header class="page-hero">
      <div>
        <span>FULFILLMENT DESK</span>
        <h1>送样履约</h1>
        <p>跟踪建联达人从待发样到内容交付的完整履约过程。</p>
      </div>
    </header>

    <div class="metrics">
      <div><span>记录总数（筛选范围）</span><strong>{{ displayValue(total) }}</strong></div>
      <div><span>已进入履约（当前页）</span><strong>{{ displayValue(fulfilledCount) }}</strong></div>
      <div><span>待发样（当前页）</span><strong>{{ displayValue(pendingCount) }}</strong></div>
      <div><span>异常/取消（当前页）</span><strong>{{ displayValue(exceptionCount) }}</strong></div>
    </div>

    <el-card class="workspace-card" shadow="never">
      <div class="toolbar">
        <div class="toolbar-row toolbar-filters">
        <el-input v-model="filters.search" :disabled="orderNumbers.length > 0 || creatorHandles.length > 0" clearable placeholder="搜索达人/送样编号/建联编号/产品/订单" @keyup.enter="applyFilters" />
        <el-button :type="creatorHandles.length ? 'primary' : 'default'" plain @click="openCreatorSearch">批量达人账号</el-button>
        <el-button :type="orderNumbers.length ? 'primary' : 'default'" plain @click="openOrderSearch">批量订单号{{ orderNumbers.length ? '（' + orderNumbers.length + '）' : '' }}</el-button>
        <el-select v-model="filters.store" multiple collapse-tags collapse-tags-tooltip clearable filterable placeholder="全部店铺" :loading="filterOptionsLoading" @visible-change="retryFilterOptions" @change="applyFilters">
          <el-option v-for="store in filterStoreOptions" :key="store.id" :label="store.name" :value="store.id" />
        </el-select>
        <el-select v-model="filters.status" multiple collapse-tags collapse-tags-tooltip clearable placeholder="全部状态" @change="applyFilters">
          <el-option v-for="(label, value) in FULFILLMENT_FILTER_STATUS_LABELS" :key="value" :label="label" :value="value" />
        </el-select>
        <el-select v-model="filters.owner" multiple collapse-tags collapse-tags-tooltip clearable filterable placeholder="全部送样负责人" @change="applyFilters">
          <el-option v-for="owner in ownerOptions" :key="owner.id" :label="owner.full_name || owner.username" :value="owner.id" />
        </el-select>
        <el-date-picker v-model="filters.createdDateFrom" type="date" value-format="YYYY-MM-DD" placeholder="创建日期起" aria-label="创建日期起" />
        <el-date-picker v-model="filters.createdDateTo" type="date" value-format="YYYY-MM-DD" placeholder="创建日期止" aria-label="创建日期止" />
        <el-select v-model="filters.ordering" class="sort-select" aria-label="送样履约排序" placeholder="排序" @change="applyFilters">
          <el-option label="创建时间：最新优先" value="-created_at" />
          <el-option label="创建时间：最早优先" value="created_at" />
          <el-option label="送样结案时间：最新优先" value="-finalized_at" />
          <el-option label="送样结案时间：最早优先" value="finalized_at" />
          <el-option label="建联日期：最新优先" value="-outreach_at" />
          <el-option label="建联日期：最早优先" value="outreach_at" />
          <el-option label="截止时间：最新优先" value="-video_deadline_at" />
          <el-option label="截止时间：最早优先" value="video_deadline_at" />
          <el-option label="建联编号：升序" value="outreach_task_no" />
          <el-option label="建联编号：降序" value="-outreach_task_no" />
          <el-option label="类型流水号：升序" value="type_no" />
          <el-option label="类型流水号：降序" value="-type_no" />
          <el-option label="达人：升序" value="influencer_name" />
          <el-option label="达人：降序" value="-influencer_name" />
          <el-option label="店铺：升序" value="store_name" />
          <el-option label="店铺：降序" value="-store_name" />
          <el-option label="首项 SKU：升序" value="sku" />
          <el-option label="首项 SKU：降序" value="-sku" />
          <el-option label="SKU 总数量：升序" value="sku_quantity" />
          <el-option label="SKU 总数量：降序" value="-sku_quantity" />
          <el-option label="商品 ID：升序" value="external_product_id" />
          <el-option label="商品 ID：降序" value="-external_product_id" />
          <el-option label="样品订单：升序" value="sample_order_no" />
          <el-option label="样品订单：降序" value="-sample_order_no" />
          <el-option label="商品成本：升序" value="calculated_cost" />
          <el-option label="商品成本：降序" value="-calculated_cost" />
          <el-option label="状态：升序" value="status" />
          <el-option label="状态：降序" value="-status" />
          <el-option label="送样负责人：升序" value="owner_name" />
          <el-option label="送样负责人：降序" value="-owner_name" />
          <el-option label="视频匹配数：升序" value="video_match_count" />
          <el-option label="视频匹配数：降序" value="-video_match_count" />
          <el-option label="备注：升序" value="notes" />
          <el-option label="备注：降序" value="-notes" />
          <el-option label="送样编号：升序" value="fulfillment_no" />
          <el-option label="送样编号：降序" value="-fulfillment_no" />
          <el-option label="建联任务名称：升序" value="outreach_task__task_name" />
          <el-option label="建联任务名称：降序" value="-outreach_task__task_name" />
          <el-option label="建联优先级：高到低（独立送样最后）" value="-priority" />
          <el-option label="建联优先级：低到高（独立送样最后）" value="priority" />
        </el-select>
        </div>
        <div class="toolbar-row toolbar-actions">
        <el-checkbox v-model="filters.includeDeleted" @change="applyFilters">显示已删除</el-checkbox>
        <el-button type="primary" @click="applyFilters">查询</el-button>
        <el-button @click="resetFilters">重置</el-button>
        <el-button type="primary" :disabled="!canManage" @click="openCreate">新增送样</el-button>
        <el-button v-if="canManage" @click="openImport">导入送样</el-button>
        <el-button v-if="canManage" :disabled="loading || listFailed || batchCompleting || batchBlocking || !selectedSamples.length" :loading="batchCompleting" @click="completeSelectedSamples">批量标记已完成{{ selectedSamples.length ? `（${selectedSamples.length}）` : '' }}</el-button>
        <el-button v-if="canBlacklist" plain type="danger" :disabled="loading || listFailed || batchCompleting || batchBlocking || !selectedSamples.length" :loading="batchBlocking" @click="blacklistSelectedSamples">批量拉黑{{ selectedSamples.length ? '（' + selectedSamples.length + '）' : '' }}</el-button>
        </div>
      </div>

      <el-dialog v-model="creatorSearchVisible" title="批量查询达人账号" width="min(520px, 94vw)" append-to-body>
        <p>按 TikTok 用户名精确查询，支持 @ 前缀、换行或逗号分隔。替换订单号列表，保留其他筛选条件。</p>
        <el-input v-model="creatorDraft" type="textarea" :rows="7" placeholder="每行一个 TikTok 账号，最多 100 个" />
        <template #footer>
          <el-button @click="creatorSearchVisible = false">取消</el-button>
          <el-button type="primary" @click="applyCreatorSearch">查询达人</el-button>
        </template>
      </el-dialog>
      <div v-if="creatorHandles.length" class="order-summary">
        <strong>已筛选 {{ creatorHandles.length }} 个达人账号</strong>
        <el-button link type="primary" @click="creatorHandles = []; applyFilters()">清除达人筛选</el-button>
        <details v-if="!loading && !listFailed && unmatchedCreators.length">
          <summary>当前条件下未命中 {{ unmatchedCreators.length }} 个</summary>{{ unmatchedCreators.join('、') }}
        </details>
      </div>
      <el-dialog v-model="orderSearchVisible" title="批量查询样品订单号" width="min(520px, 94vw)" append-to-body>
        <p>仅精确匹配样品订单号。可从 Excel 粘贴，用换行、空格或逗号分隔。保留其他筛选条件。</p>
        <el-input v-model="orderDraft" type="textarea" :rows="7" placeholder="每行一个订单号，最多 100 个" />
        <p class="field-hint">去重后 {{ parsedOrders.length }} 个，请使用原始文本，不要使用科学计数法。</p>
        <template #footer>
          <el-button @click="orderSearchVisible = false">取消</el-button>
          <el-button type="primary" :disabled="!parsedOrders.length" @click="applyOrderSearch">查询订单</el-button>
        </template>
      </el-dialog>
      <div v-if="orderNumbers.length" class="order-summary">
        <strong>仅按样品订单号匹配</strong>
        <span v-if="!loading && !listFailed">命中 {{ orderNumbers.length - unmatchedOrders.length }} / {{ orderNumbers.length }} 个订单号，共 {{ total }} 条送样</span>
        <el-button link type="primary" @click="clearOrderSearch">清除订单号</el-button>
        <details v-if="!loading && !listFailed && unmatchedOrders.length"><summary>当前条件下未命中 {{ unmatchedOrders.length }} 个</summary>{{ unmatchedOrders.join('、') }}</details>
      </div>
      <p class="field-hint">时间均为北京时间（UTC+8）。</p>
      <el-table ref="sampleTable" class="sample-grid" table-layout="auto" scrollbar-always-on :default-sort="{ prop: 'created_at', order: 'descending' }" @sort-change="onSampleSort" v-loading="loading" :data="rows" row-key="id" @row-click="openDetail" @selection-change="selectedSamples = $event">
        <template #empty>
          <span v-if="loading">查询中…</span>
          <span v-else-if="listFailed">送样列表加载失败，请重新查询</span>
          <template v-else-if="filters.status.length">
            当前条件下没有「{{ filters.status.map(key => FULFILLMENT_FILTER_STATUS_LABELS[key]).join('、') }}」的送样记录
            <el-button v-if="filters.status.length === 1 && filters.status[0] === 'delivered'"
              type="primary" link @click="showCompleted">切换到已完成</el-button>
          </template>
          <span v-else>暂无送样履约</span>
        </template>
        <el-table-column v-if="canManage" type="selection" width="44" :selectable="canCompleteSample" />
        <el-table-column prop="fulfillment_no" sortable="custom" label="送样 / 建联编号" width="175">
          <template #default="{ row }">
            <b>{{ displayValue(row.fulfillment_no) }}</b>
            <small v-if="hasValue(row.outreach_task_no)">建联 {{ row.outreach_task_no }}</small>
            <small v-if="hasValue(row.outreach_task_name)">{{ row.outreach_task_name }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="创建时间" width="165">
          <template #default="{ row }">{{ formatTaskDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="priority" sortable="custom" label="建联优先级" width="140">
          <template #default="{ row }">{{ statusLabel(OUTREACH_PRIORITY_LABELS, row.outreach_task_priority) }}</template>
        </el-table-column>
        <el-table-column prop="type_no" sortable="custom" label="类型流水号" width="125">
          <template #default="{ row }">{{ displayValue(row.type_no) }}</template>
        </el-table-column>
        <el-table-column prop="influencer_name" sortable="custom" label="达人" width="150">
          <template #default="{ row }">
            <b>{{ displayValue(sampleInfluencerName(row)) }}</b>
            <small v-if="hasValue(row.influencer)">ID {{ row.influencer }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="store_name" sortable="custom" label="店铺" width="150">
          <template #default="{ row }">
            <div>{{ displayValue(row.store_name || row.store) }}</div>
            <small v-if="row.cost_share_stores?.length" class="share-summary" :title="shareNames(row)">
              分摊：{{ row.cost_share_stores[0].name }}{{ row.cost_share_stores.length > 1 ? ' 等' + row.cost_share_stores.length + '家关联店' : '' }}
            </small>
          </template>
        </el-table-column>
        <el-table-column prop="sku" sortable="custom" label="产品 / SKU / 数量" width="220">
          <template #default="{ row }">
            <template v-if="row.items?.length">
              <div v-for="(item, index) in (expandedSkuRows[row.id] ? row.items : row.items.slice(0, 1))" :key="item.id || index" class="sku-match">
                <small>{{ displayValue(item.requested_sku || item.matched_sku_code) }} × {{ displayValue(item.quantity) }}</small>
                <small>仓库：{{ displayValue(item.warehouse_name || item.warehouse_code) }}</small>
                <div>
                  <el-tag size="small" :type="matchTagType(item.cost_match_status)">{{ statusLabel(COST_MATCH_STATUS_LABELS, item.cost_match_status) }}</el-tag>
                </div>
              </div>
              <el-button
                v-if="row.items.length > 1" link type="primary"
                :aria-expanded="Boolean(expandedSkuRows[row.id])"
                @click.stop="expandedSkuRows[row.id] = !expandedSkuRows[row.id]"
              >{{ expandedSkuRows[row.id] ? '收起' : `+${row.items.length - 1} 项 SKU` }}</el-button>
            </template>
            <small v-else>数量 {{ displayValue(row.sku_quantity) }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="external_product_id" sortable="custom" label="商品 ID" width="155">
          <template #default="{ row }">{{ displayValue(sampleProductIds(row).join('、')) }}</template>
        </el-table-column>
        <el-table-column prop="sample_order_no" sortable="custom" label="样品订单" width="135">
          <template #default="{ row }">{{ displayValue(row.sample_order_no) }}</template>
        </el-table-column>
        <el-table-column prop="calculated_cost" sortable="custom" label="商品成本" width="125">
          <template #default="{ row }">
            <b>{{ displayValue(row.calculated_cost) }}</b>
            <small>{{ costMatchLabel(row) }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="status" sortable="custom" label="状态" width="110">
          <template #default="{ row }">
            <el-tag>{{ statusLabel(FULFILLMENT_STATUS_LABELS, row.status) }}</el-tag>
            <small v-if="completionEvidenceLabel(row.completion_evidence)">{{ completionEvidenceLabel(row.completion_evidence) }}</small>
            <small v-if="publishedEvidenceNotice(row)">视频证据待关联</small>
          </template>
        </el-table-column>
        <el-table-column prop="owner_name" sortable="custom" label="送样负责人" width="150">
          <template #default="{ row }">{{ displayValue(row.owner_name || row.owner) }}</template>
        </el-table-column>
        <el-table-column prop="video_deadline_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="截止 / 视频匹配" width="170">
          <template #default="{ row }">
            <small>截止 {{ formatTaskDateTime(row.video_deadline_at) }}</small>
            <small v-if="row.video_match_count">匹配 {{ row.video_match_count }} 条</small>
          </template>
        </el-table-column>
        <el-table-column prop="notes" sortable="custom" label="备注" width="160">
          <template #default="{ row }">{{ displayValue(row.notes) }}</template>
        </el-table-column>
        <el-table-column prop="outreach_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="建联日期" width="155">
          <template #default="{ row }">{{ formatTaskDateTime(outreachDate(row)) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="250" fixed="right">
          <template #default="{ row }">
            <el-button link @click.stop="openDetail(row)">详情</el-button>
            <el-button v-if="canManage && !row.is_deleted" link @click.stop="openEdit(row)">编辑</el-button>
            <el-button v-if="canReassignCreator(row)" link type="primary" @click.stop="openCreatorReplacement(row)">更换达人</el-button>
            <el-button v-if="canManage && !row.is_deleted" link type="danger" @click.stop="removeSample(row)">删除</el-button>
            <el-button v-if="canManage && row.is_deleted" link type="primary" @click.stop="restoreSample(row)">恢复</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total" v-model:current-page="page" v-model:page-size="pageSize" :total="total" layout="total, sizes, prev, pager, next" :page-sizes="[25, 50, 100, 200]" @size-change="onPageSizeChange" @current-change="load" />
    </el-card>

    <el-dialog v-model="replacementVisible" title="更换达人" width="min(500px, 94vw)" :close-on-click-modal="false" :close-on-press-escape="!replacingCreator" :show-close="!replacingCreator">
      <p>当前：{{ replacementSample?.influencer_handle || replacementSample?.influencer_name || '未知达人' }}（{{ replacementSample?.fulfillment_no }}）</p>
      <p>请选择正确的达人档案。只更换达人，不修改订单、SKU、成本或状态。</p>
      <el-select
        v-model="replacementCreatorId"
        aria-label="替换达人"
        style="width: 100%"
        filterable remote clearable
        placeholder="输入达人账号或昵称，选择已有档案"
        :remote-method="searchReplacementCreators"
        :loading="replacementLoading"
        :disabled="replacingCreator"
      >
        <el-option v-for="creator in replacementOptions" :key="creator.id" :label="influencerLabel(creator)" :value="creator.id" />
      </el-select>
      <template #footer>
        <el-button :disabled="replacingCreator" @click="replacementVisible = false">取消</el-button>
        <el-button type="primary" :loading="replacingCreator" :disabled="!replacementCreatorId" @click="saveCreatorReplacement">确认更换</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="visible" class="sample-dialog" width="min(900px, 94vw)" @closed="discardDraft">
      <template #header>
        <div class="dialog-heading">
          <span>送样履约</span>
          <h2>{{ editingSample ? '编辑送样记录' : '新增送样记录' }}</h2>
        </div>
      </template>
      <el-form class="sample-form" label-position="top">
        <div class="form-grid">
          <el-form-item label="送样编号">
            <el-input v-model="form.fulfillment_no" :readonly="!editingSample" maxlength="80" placeholder="保存时自动生成 YPDD 编号" />
          </el-form-item>
          <el-form-item label="类型流水号">
            <el-input v-model="form.type_no" :readonly="!editingSample" maxlength="80" placeholder="按类型自动生成，例如 DRJL0005、YYJL0002" />
          </el-form-item>
          <el-form-item v-if="editingSample?.outreach_task" label="关联建联任务编号" class="form-span-2">
            <el-input :model-value="displayValue(editingSample.outreach_task_no)" readonly />
            <small class="field-hint">在“建联任务”中修改任务编号，关联送样会同步显示新编号；不会改变原任务关联。</small>
          </el-form-item>
          <el-form-item label="送样类型" required class="form-span-2">
            <el-select v-model="form.link_type" placeholder="请选择送样类型">
              <el-option v-for="(label, value) in selectableLinkTypes" :key="value" :label="`${label}（${value}）`" :value="value" />
            </el-select>
            <small v-if="editingSample" class="field-hint">修改类型不改变 YPDD 送样编号、建联关系或负责人；未手工指定新流水号时，按新类型自动分配类型流水号。</small>
            <small v-else class="field-hint">送样编号统一按 YPDD 递增；类型流水号由系统按类型自动生成，各类型独立，不需要选择建联任务。</small>
          </el-form-item>
          <el-form-item v-if="editingSample" label="送样时间（北京时间）">
            <el-input v-model="form.sample_sent_at" type="datetime-local" step="1" />
            <small class="field-hint">仅修正送样时间，不修改创建时间、发货时间或视频截止时间。</small>
          </el-form-item>
          <el-form-item v-else label="送样日期">
            <el-input :model-value="todayLabel" readonly />
          </el-form-item>
          <el-form-item label="达人昵称" required>
            <el-select
              v-model="form.influencer"
              filterable
              remote
              allow-create
              default-first-option
              reserve-keyword
              :remote-method="searchInfluencers"
              :loading="influencerLoading"
              :disabled="!!editingSample"
              @change="resolveSelectedInfluencer"
              placeholder="选择或输入达人昵称"
            >
              <el-option v-for="influencer in influencerOptions" :key="influencer.id" :label="influencerLabel(influencer)" :value="influencer.id" />
            </el-select>
            <small class="field-hint">仅输入昵称会创建身份待补全的启用档案；昵称不等于平台账号，平台数字 ID 需核实后补录。</small>
            <el-alert v-if="selectedInfluencer?.is_blacklisted" class="blacklist-alert" type="error" :closable="false" title="该达人在黑名单中，不能保存送样。" />
            <el-alert v-else-if="duplicateSampleWarning" class="blacklist-alert" type="warning" :closable="false" :title="duplicateSampleWarning" />
          </el-form-item>
          <el-form-item label="系统档案 ID">
            <el-input :model-value="displayValue(selectedInfluencer?.id)" readonly />
          </el-form-item>
          <el-form-item label="店铺" required>
            <el-select v-if="!inheritedTask && !productStoreLocked" v-model="form.store" filterable placeholder="输入商品 ID 自动匹配，或手动选择" @change="selectProductStore">
              <el-option v-for="store in productStoreOptions" :key="store.id" :label="`${store.name}（${store.country_code || '未配置国家'}）`" :value="store.id" />
            </el-select>
            <el-input v-else :model-value="inheritedTask ? displayValue(inheritedTask.store_name || inheritedTask.store) : matchedStoreName" readonly />
            <small v-if="productStoreLocked && !inheritedTask" class="field-hint">店铺、国家由商品 ID 匹配，不可手动修改；更换商品 ID 后重新匹配。</small>
          </el-form-item>
          <el-form-item v-if="editingSample" class="form-span-2" label="关联分摊店铺">
            <el-select v-model="shareIds" multiple filterable clearable :disabled="!shareOptionsReady"
              placeholder="可多选其他店铺，如 Shopee、TikTok；不分摊则留空">
              <el-option v-for="shop in shareOptions" :key="shop.id" :value="shop.id" :label="shareLabel(shop)" />
            </el-select>
            <small v-if="!shareOptionsReady" class="field-hint">未读取到可选店铺，请重新打开编辑。原关联保持不变。</small>
            <small v-else class="field-hint">上方店铺为主店铺，已另选 {{ shareIds.length + fixedShares.length }} 家。仅记录关联，不计算金额。</small>
            <small v-if="fixedShares.length" class="field-hint">只读保留：{{ fixedShares.map(shareLabel).join('、') }}</small>
          </el-form-item>
          <el-form-item label="样品订单">
            <el-input v-model="form.sample_order_no" placeholder="可填写样品订单号" />
          </el-form-item>
          <el-form-item label="产品 ID" required>
            <el-input v-model="form.external_product_id" :readonly="!!inheritedTask && !canFillMissingProduct"
              :placeholder="canFillMissingProduct ? '输入原店铺的商品 ID' : '输入商品 ID 自动匹配店铺'" @change="lookupProductById" />
            <small v-if="canFillMissingProduct" class="field-hint">只补录缺失商品 ID，不更换店铺。</small>
            <small class="field-hint">同一订单有多个商品时，请在下方 SKU 行分别填写商品 ID。</small>
          </el-form-item>
          <el-form-item label="国家"><el-input :model-value="productContext?.country_code || selectedStore?.country_code || '选择店铺后自动填写'" readonly /></el-form-item>
          <el-form-item label="商品匹配"><span>{{ productLookupHint || form.product_name_snapshot || '选择店铺并填写商品 ID 后自动匹配' }}</span></el-form-item>
          <el-form-item label="状态">
            <el-select v-model="form.status" :disabled="!editingSample" :placeholder="editingSample ? `系统当前：${statusLabel(FULFILLMENT_STATUS_LABELS, editingSample.status)}` : '系统自动判断'">
              <el-option v-for="(label, value) in editableStatusOptions" :key="value" :label="label" :value="value" />
            </el-select>
          </el-form-item>
          <el-form-item label="快捷备注标签">
            <el-select v-model="form.quick_tags" multiple filterable allow-create default-first-option placeholder="输入后回车添加标签">
              <el-option v-for="tag in quickTagOptions" :key="tag" :label="tag" :value="tag" />
            </el-select>
          </el-form-item>
          <el-form-item label="SKU 与数量" class="form-span-2">
            <div class="sku-editor">
              <el-alert
                v-if="inheritedTask?.sku_prefix"
                class="fulfillment-note"
                type="info"
                :closable="false"
                :title="`任务 SKU 前缀：${inheritedTask.sku_prefix}。请填写实际送样 SKU。`"
              />
              <div class="sku-header linked-product-grid"><span>国家</span><span>明细商品 ID</span><span>SKU</span><span>仓库（与店铺同国）</span><span>数量</span><span /></div>
              <div v-for="(item, index) in items" :key="index" class="sku-row linked-product-grid">
                <el-input :model-value="item.site_code" readonly placeholder="店铺带出" />
                <el-select v-model="item.external_product_id" filterable allow-create clearable default-first-option
                  placeholder="选择或输入商品 ID" @change="selectItemProduct(item)">
                  <el-option v-for="id in formProductIds" :key="id" :label="id" :value="id" />
                </el-select>
                <el-select v-model="item.requested_sku" filterable allow-create clearable placeholder="选择或输入实际 SKU"><el-option v-for="sku in itemSkuOptions(item)" :key="sku" :label="sku" :value="sku" /></el-select>
                <el-select v-model="item.warehouse" clearable filterable placeholder="请选择发货仓库">
                  <el-option v-for="warehouse in eligibleWarehouses" :key="warehouse.id" :label="`${warehouse.name}（${warehouse.code}）`" :value="warehouse.id" />
                </el-select>
                <el-input-number v-model="item.quantity" :min="1" />
                <el-button link type="danger" :disabled="items.length === 1" @click="items.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="addSkuItem">+ 添加 SKU</el-button>
              <el-alert class="fulfillment-note" type="warning" :closable="false" title="每个 SKU 须指定发货仓库；仓库国家必须与店铺国家一致。未匹配到该仓库有效成本时，不会借用其他仓库成本。" />
            </div>
          </el-form-item>
          <el-form-item label="备注" class="form-span-2">
            <el-input v-model="form.notes" type="textarea" :rows="3" placeholder="填写送样备注" />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="visible = false">取消</el-button>
        <el-button type="primary" :disabled="selectedInfluencer?.is_blacklisted" :loading="saving" @click="submit">{{ editingSample ? '保存修改' : '保存送样' }}</el-button>
      </template>
    </el-dialog>

    <SampleImportDialog
      v-if="importOpened"
      :key="`${auth.currentUser?.id}:${auth.currentUser?.active_membership_id}`"
      v-model="importVisible"
      :can-manage="canManage"
      @imported="load"
    />

    <el-drawer v-model="detailVisible" direction="rtl" size="560px" :with-header="false">
      <div class="detail-drawer" v-if="detailSample">
        <div class="drawer-heading"><div><span>送样履约详情</span><h2>{{ displayValue(detailSample.fulfillment_no) }}</h2><small>{{ displayValue(detailSample.outreach_task_name || detailSample.outreach_task_no) }}</small></div><el-button text @click="detailVisible = false">×</el-button></div>
        <p class="detail-note">时间均为北京时间（UTC+8）。未记录的时间显示“—”。</p>
        <el-alert v-if="publishedEvidenceNotice(detailSample)" :title="publishedEvidenceNotice(detailSample)" type="warning" show-icon :closable="false" />
        <div class="drawer-actions">
          <el-button :disabled="!canManage || detailSample.is_deleted" @click="openEdit(detailSample)">编辑</el-button>
          <el-button v-if="canReassignCreator(detailSample)" @click="openCreatorReplacement(detailSample)">更换达人</el-button>
          <el-button v-if="!detailSample.is_deleted" type="danger" plain :disabled="!canManage" @click="removeSample(detailSample)">删除</el-button>
          <el-button v-else type="primary" :disabled="!canManage" @click="restoreSample(detailSample)">恢复</el-button>
          <el-tag>{{ statusLabel(FULFILLMENT_STATUS_LABELS, detailSample.status) }}</el-tag>
          <small v-if="completionEvidenceLabel(detailSample.completion_evidence)">{{ completionEvidenceLabel(detailSample.completion_evidence) }}</small>
        </div>
        <section class="detail-section"><h3>送样事实</h3><div class="detail-facts">
          <div><span>类型流水号</span><b>{{ displayValue(detailSample.type_no) }}</b></div>
          <div><span>关联建联任务编号</span><b>{{ displayValue(detailSample.outreach_task_no) }}</b></div>
          <div><span>达人</span><b>{{ displayValue(sampleInfluencerName(detailSample)) }}</b></div>
          <div><span>送样负责人</span><b>{{ displayValue(detailSample.owner_name || detailSample.owner) }}</b></div>
          <div><span>主店铺</span><b>{{ displayValue(detailSample.store_name || detailSample.store) }}</b></div>
          <div v-if="detailSample.cost_share_stores?.length"><span>关联分摊店铺</span><b>{{ shareNames(detailSample) }}</b></div>
          <div><span>样品订单</span><b>{{ displayValue(detailSample.sample_order_no) }}</b></div>
          <div><span>建联类型</span><b>{{ statusLabel(FULFILLMENT_LINK_TYPE_LABELS, detailSample.link_type) }}</b></div>
          <div><span>记录来源</span><b>{{ recordSourceLabel(detailSample) }}</b></div>
          <div><span>送样时间</span><b>{{ formatTaskDateTime(detailSample.sample_sent_at) }}</b></div>
          <div><span>发货时间</span><b>{{ formatTaskDateTime(detailSample.shipped_at) }}</b></div>
          <div><span>视频截止</span><b>{{ formatTaskDateTime(detailSample.video_deadline_at) }}</b></div>
          <div><span>视频匹配</span><b>{{ displayValue(matchedVideoCount(detailSample)) }} 条</b></div>
        </div><div class="tag-row"><el-tag v-for="tag in detailSample.quick_tags || []" :key="tag" size="small">{{ tag }}</el-tag></div><p class="detail-note">{{ displayValue(detailSample.notes) }}</p></section>
        <section class="detail-section"><h3>商品成本</h3><div class="detail-facts">
          <div><span>商品成本</span><b>{{ displayValue(detailSample.calculated_cost) }}</b></div>
          <div><span>成本匹配</span><b>{{ costMatchLabel(detailSample) }}</b></div>
        </div></section>
        <section class="detail-section"><h3>视频匹配结果</h3><div v-if="detailSample.video_matches?.length" class="video-list"><p v-for="video in detailSample.video_matches" :key="video.id">{{ displayValue(video.title || video.external_content_id) }} · {{ formatTaskDateTime(video.published_at) }}</p></div><div v-else class="empty-state">暂无已发布匹配视频</div></section>
      </div>
    </el-drawer>
  </section>
</template>

<script setup>
import { useDuplicateSampleWarning } from '../../composables/useDuplicateSampleWarning';
import { computed, defineAsyncComponent, onMounted, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { formatTaskDateTime } from './taskDateTime';
import { recordSourceLabel, publishedEvidenceNotice, matchedVideoCount } from './recordEvidence';
import { ElMessage, ElMessageBox } from 'element-plus';
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '../../stores/auth';
import {
  COST_MATCH_STATUS_LABELS,
  createSampleFulfillment,
  deleteSampleFulfillment,
  fetchOutreachTask,
  fetchOutreachTaskOptions,
  fetchInfluencerResolve,
  fetchSampleFulfillment,
  fetchSampleFulfillmentOptions,
  fetchSampleWarehouseOptions,
  fetchSampleFulfillments,
  formatInfluencerError,
  isInfluencerRequestTimeout,
  FULFILLMENT_LINK_TYPE_LABELS,
  FULFILLMENT_STATUS_LABELS,
  OUTREACH_PRIORITY_LABELS,
  restoreSampleFulfillment,
  resolveOrCreateInfluencerNickname,
  statusLabel,
  updateSampleFulfillment
} from '../../api/influencers';
import { creatorHandleFirst } from './creatorLabel';
import { collectionRows, collectionTotal, detailData } from '../../utils/businessResponse';

const SampleImportDialog = defineAsyncComponent(() => import('./SampleImportDialog.vue'));
const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const rows = ref([]);
const tasks = ref([]);
const storeOptions = ref([]);
const warehouseOptions = ref([]);
const influencerOptions = ref([]);
const ownerOptions = ref([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(50);
const loading = ref(false);
const saving = ref(false);
const influencerLoading = ref(false);
const visible = ref(false);
const importOpened = ref(false);
const importVisible = ref(false);
const detailVisible = ref(false);
const detailSample = ref(null);
const editingSample = ref(null);
const shareOptions = ref([]);
const shareOptionsReady = ref(false);
const shareIds = ref([]);
const shareLabel = (shop) => [shop.platform_name, shop.name].filter(Boolean).join(' · ');
const shareNames = (row) => (row.cost_share_stores || []).map(shareLabel).join('、');
const selectableShare = (shop) => shareOptions.value.some((option) => option.id === shop.id);
const existingShares = computed(() => editingSample.value?.cost_share_stores || []);
const fixedShares = computed(() => existingShares.value.filter((shop) => !selectableShare(shop)));
const editableShares = computed(() => existingShares.value.filter(selectableShare).map((shop) => shop.id));
const replacementVisible = ref(false);
const replacementSample = ref(null);
const replacementCreatorId = ref(null);
const replacementOptions = ref([]);
const replacementLoading = ref(false);
const replacingCreator = ref(false);
let replacementSearchSequence = 0;
const inheritedTask = ref(null);
const draftKey = ref('');
const filters = reactive({ search: '', status: [], store: [], owner: [], createdDateFrom: '', createdDateTo: '', includeDeleted: false, ordering: '-created_at' });
const sampleTable = ref(null);
const selectedSamples = ref([]);
const batchCompleting = ref(false);
const batchBlocking = ref(false);
const orderSearchVisible = ref(false);
const creatorSearchVisible = ref(false);
const creatorDraft = ref('');
const creatorHandles = ref([]);
const unmatchedCreators = ref([]);
function openCreatorSearch() {
  creatorDraft.value = creatorHandles.value.join('\n');
  creatorSearchVisible.value = true;
}
function applyCreatorSearch() {
  const list = [...new Set(creatorDraft.value.normalize('NFKC').split(/[\s,，;；、]+/).filter(Boolean)
    .map(handle => handle.replace(/^@/, '').toLowerCase()))];
  if (!list.length || list.length > 100 || list.join(',').length > 3500 ||
      list.some(handle => !/^[a-z0-9._-]{1,255}$/.test(handle))) {
    return ElMessage.warning('请输入 1 至 100 个有效的 TikTok 用户名，总长度不超过 3500 字符');
  }
  filters.search = '';
  orderNumbers.value = [];
  creatorHandles.value = list;
  creatorSearchVisible.value = false;
  applyFilters();
}
const orderDraft = ref('');
const orderNumbers = ref([]);
const unmatchedOrders = ref([]);
const parsedOrders = computed(() => [...new Set(orderDraft.value.split(/[\s,，;；、]+/).filter(Boolean))]);
function openOrderSearch() {
  orderDraft.value = orderNumbers.value.join('\n');
  orderSearchVisible.value = true;
}
function applyOrderSearch() {
  const numbers = parsedOrders.value;
  if (!numbers.length || numbers.length > 100 || numbers.join(',').length > 3500) {
    return ElMessage.warning('请分批输入，每次 1 至 100 个订单号，总长度不超过 3500 字符');
  }
  if (numbers.some(n => !/^[A-Za-z0-9_./-]{1,120}$/.test(n) || /^\d+(?:\.\d+)?e[+-]?\d+$/i.test(n))) {
    return ElMessage.warning('订单号格式有误，请使用完整订单号文本');
  }
  filters.search = '';
  orderNumbers.value = numbers;
  creatorHandles.value = [];
  orderSearchVisible.value = false;
  applyFilters();
}
function clearOrderSearch() {
  orderNumbers.value = [];
  applyFilters();
}
const expandedSkuRows = reactive({});
const form = reactive({ fulfillment_no: '', type_no: '', outreach_task: null, influencer: null, store: null, product_name_snapshot: '', external_product_id: '', sample_order_no: '', sample_sent_at: '', notes: '', link_type: 'YYJL', quick_tags: [] });
const QUICK_TAG_PRESETS = Object.freeze(['BD建联', '运营建联', '已完成']);
const LEGACY_FULFILLMENT_STATUSES = new Set(['processing', 'creating', 'blank', '']);
const FULFILLMENT_FILTER_STATUS_LABELS = Object.freeze(
  Object.fromEntries(Object.entries(FULFILLMENT_STATUS_LABELS).filter(
    ([value]) => !LEGACY_FULFILLMENT_STATUSES.has(value) && value !== 'live_creator'
  ))
);
const MANUAL_FULFILLMENT_STATUS_LABELS = Object.freeze({
  completed: FULFILLMENT_STATUS_LABELS.completed,
  cancelled: FULFILLMENT_STATUS_LABELS.cancelled
});
const quickTagOptions = computed(() => [...new Set([...QUICK_TAG_PRESETS, ...form.quick_tags])]);
const editableStatusOptions = computed(() => {
  if (!editingSample.value) return {};
  return ['completed', 'cancelled', 'blacklisted'].includes(editingSample.value.status)
    ? {}
    : {
      ...MANUAL_FULFILLMENT_STATUS_LABELS,
      ...(auth.hasPermission('influencers.manage') && auth.hasPermission('influencers.fulfillment.manage')
        ? { blacklisted: FULFILLMENT_STATUS_LABELS.blacklisted } : {})
    };
});
const selectableLinkTypes = computed(() => {
  if (editingSample.value) {
    const linked = editingSample.value.outreach_task || editingSample.value.outreach_target;
    return {
      ...FULFILLMENT_LINK_TYPE_LABELS,
      ...(!linked && editingSample.value.link_type === 'direct' ? { direct: '直接送样（历史）' } : {})
    };
  }
  return inheritedTask.value
    ? { DRJL: FULFILLMENT_LINK_TYPE_LABELS.DRJL }
    : Object.fromEntries(Object.entries(FULFILLMENT_LINK_TYPE_LABELS).filter(([value]) => value !== 'DRJL'));
});
const productContext = ref(null);
const productSkuOptions = ref([]);
const itemCatalog = reactive(new Map());
const productIds = (value) => [...new Set(String(value || '').split(/[,，、;；\r\n]+/).map((id) => id.trim()).filter(Boolean))];
const formProductIds = computed(() => productIds(form.external_product_id));
const canFillMissingProduct = computed(() => Boolean(editingSample.value)
  && !editingSample.value.outreach_task && !editingSample.value.outreach_target
  && !String(editingSample.value.external_product_id || '').trim());
const sampleProductIds = (row) => [...new Set([
  ...productIds(row.external_product_id),
  ...(row.items || []).flatMap((item) => productIds(item.external_product_id)),
])];
const itemProductId = (item) => item.external_product_id?.trim() || (formProductIds.value.length === 1 ? formProductIds.value[0] : '');
const itemCatalogKey = (store, productId) => JSON.stringify([String(store), productId]);
function itemSkuOptions(item) {
  const productId = itemProductId(item);
  if (!productId) return [];
  if (productId === form.external_product_id.trim()) return productSkuOptions.value;
  return itemCatalog.get(itemCatalogKey(form.store, productId)) || [];
}
async function loadItemProduct(item) {
  const store = form.store;
  const productId = itemProductId(item);
  if (!store || !productId || productId === form.external_product_id.trim()) return;
  const response = await fetchSampleWarehouseOptions({ store, product_id: productId });
  if (response.success) itemCatalog.set(itemCatalogKey(store, productId), response.data?.product?.skus || []);
}
function selectItemProduct(item) {
  item.requested_sku = null;
  autoSkuValues.delete(item);
  void loadItemProduct(item);
}
const productLookupHint = ref('');
const productCandidates = ref([]);
const autoMatchedStore = ref(null);
const productLookupPending = ref(false);
const productLookupFailed = ref(false);
const matchedProductIdentity = ref(null);
let productLookupTimer;
let productLookupSequence = 0;
const autoSkuValues = new WeakMap();
const newItem = () => ({ site_code: productContext.value?.country_code || '', external_product_id: '', requested_sku: null, warehouse: null, quantity: 1 });
const items = ref([newItem()]);
const canManage = computed(() => auth.hasPermission('influencers.fulfillment.manage'));
const canBlacklist = computed(() => canManage.value && auth.hasPermission('influencers.manage'));
const batchCompletableStatuses = new Set(['pending', 'processing', 'shipped', 'delivered', 'published', 'live_creator', 'overdue']);
const canCompleteSample = (row) => canManage.value && !row.is_deleted && Number.isInteger(row.version) && batchCompletableStatuses.has(row.status);
const fulfilledStatuses = ['shipped', 'delivered', 'received', 'creating', 'published', 'completed', 'live_creator'];
const fulfilledCount = computed(() => rows.value.filter((row) => fulfilledStatuses.includes(row.status) || row.shipped_at || row.sample_order_no).length);
const pendingCount = computed(() => rows.value.filter((row) => row.status === 'pending').length);
const exceptionCount = computed(() => rows.value.filter((row) => ['overdue', 'cancelled'].includes(row.status)).length);
const filterStoreOptions = ref([]);
const filterOptionsLoading = ref(false);
const filterOptionsFailed = ref(false);
const hasValue = (value) => value !== undefined && value !== null && value !== '';
const sampleInfluencerName = (row) => creatorHandleFirst(row);
const displayValue = (value) => hasValue(value) ? String(value) : '—';
const selectedInfluencer = computed(() => influencerOptions.value.find((influencer) => String(influencer.id) === String(form.influencer)) || null);
const selectedStore = computed(() => storeOptions.value.find((store) => String(store.id) === String(form.store)) || null);
const productStoreOptions = computed(() => productCandidates.value.length
  ? productCandidates.value.map((candidate) => ({ id: candidate.store_id, name: candidate.store_name, country_code: candidate.country_code }))
  : storeOptions.value);
const productStoreLocked = computed(() => matchedProductIdentity.value
  && String(matchedProductIdentity.value.store) === String(form.store)
  && matchedProductIdentity.value.productId === form.external_product_id.trim());
const matchedStoreName = computed(() => productCandidates.value.find((row) => String(row.store_id) === String(form.store))?.store_name
  || selectedStore.value?.name || String(form.store || ''));
const eligibleWarehouses = computed(() => {
  const context = String(productContext.value?.id) === String(form.store) ? productContext.value : selectedStore.value;
  const country = String(context?.country_code ?? '').trim().toUpperCase();
  return warehouseOptions.value.filter((warehouse) => country && String(warehouse.country_code || '').trim().toUpperCase() === country);
});
async function refreshProductContext(fillNewItems = false, reverseLookup = false) {
  const sequence = ++productLookupSequence;
  const store = form.store;
  const rawProductId = form.external_product_id.trim();
  const productId = editingSample.value && formProductIds.value.length > 1 ? '' : rawProductId;
  if (String(productContext.value?.id) !== String(store)) productContext.value = null;
  productSkuOptions.value = [];
  productLookupHint.value = '';
  if (!store && !productId) { productLookupPending.value = false; return false; }
  if (!store && !reverseLookup) return false;
  productLookupPending.value = true;
  productLookupFailed.value = false;
  const response = await fetchSampleWarehouseOptions({ ...(reverseLookup ? {} : { store }), product_id: productId });
  if (sequence !== productLookupSequence || store !== form.store || rawProductId !== form.external_product_id.trim()) return;
  productLookupPending.value = false;
  if (!response.success) {
    matchedProductIdentity.value = null;
    productLookupFailed.value = true;
    productLookupHint.value = '商品和仓库加载失败，请重试';
    ElMessage.error(formatInfluencerError(response, productLookupHint.value));
    return false;
  }
  if (reverseLookup) {
    productCandidates.value = response.data?.candidates || [];
    if (response.data?.unique && response.data?.store) {
      form.store = response.data.store.id;
      autoMatchedStore.value = form.store;
      if (!storeOptions.value.some((row) => String(row.id) === String(form.store))) {
        const candidate = productCandidates.value[0];
        storeOptions.value.push({ id: form.store, name: candidate.store_name, country_code: candidate.country_code });
      }
    } else {
      matchedProductIdentity.value = null;
      const multiple = productCandidates.value.length > 0 || response.data?.truncated;
      if (multiple || String(form.store) === String(autoMatchedStore.value)) form.store = null;
      autoMatchedStore.value = null;
      productContext.value = null;
      warehouseOptions.value = [];
      if (fillNewItems && !editingSample.value) {
        for (const item of items.value) {
          item.site_code = '';
          item.warehouse = null;
          if (autoSkuValues.has(item) && item.requested_sku === autoSkuValues.get(item)) item.requested_sku = null;
          autoSkuValues.delete(item);
        }
      }
      const hint = multiple ? '商品匹配多个店铺，请手动选择店铺后带出国家、SKU和仓库' : '未在授权店铺中匹配到商品，请核对商品 ID，或手动选择店铺并填写 SKU';
      if (!multiple && form.store) await refreshProductContext(fillNewItems);
      productLookupHint.value = hint;
      return !multiple && !!form.store;
    }
  }
  productContext.value = response.data?.store || selectedStore.value;
  matchedProductIdentity.value = response.data?.product ? { store: form.store, productId } : null;
  warehouseOptions.value = response.data?.warehouses || [];
  productSkuOptions.value = response.data?.product?.skus || [];
  productLookupHint.value = response.data?.product?.product_name || (productId ? '当前店铺未匹配商品，请核对商品 ID；可手工填写实际 SKU' : '请输入商品 ID');
  if (!editingSample.value) form.product_name_snapshot = response.data?.product?.product_name || '';
  if (fillNewItems && !editingSample.value) {
    for (const item of items.value) {
      item.site_code = productContext.value?.country_code || '';
      if (autoSkuValues.has(item) && item.requested_sku === autoSkuValues.get(item)) item.requested_sku = null;
      autoSkuValues.delete(item);
      if (!item.requested_sku && itemProductId(item) === productId && productSkuOptions.value.length === 1) {
        item.requested_sku = productSkuOptions.value[0];
        autoSkuValues.set(item, item.requested_sku);
      }
    }
  }
  return true;
}
function lookupProductById() {
  clearTimeout(productLookupTimer);
  productLookupTimer = null;
  if (editingSample.value) return canFillMissingProduct.value ? refreshProductContext(false) : undefined;
  if (inheritedTask.value) return;
  if (!form.external_product_id.trim()) {
    matchedProductIdentity.value = null;
    productLookupSequence += 1;
    productLookupPending.value = false;
    productCandidates.value = [];
    if (String(form.store) === String(autoMatchedStore.value)) form.store = null;
    autoMatchedStore.value = null;
    productContext.value = null;
    productSkuOptions.value = [];
    productLookupHint.value = '';
    form.product_name_snapshot = '';
    warehouseOptions.value = [];
    for (const item of items.value) {
      item.site_code = selectedStore.value?.country_code || '';
      if (autoSkuValues.has(item) && item.requested_sku === autoSkuValues.get(item)) item.requested_sku = null;
      autoSkuValues.delete(item);
    }
    return;
  }
  return refreshProductContext(true, true);
}
function selectProductStore() {
  clearTimeout(productLookupTimer);
  productLookupTimer = null;
  autoMatchedStore.value = null;
  return refreshProductContext(true);
}
watch(() => form.external_product_id, () => {
  if (!visible.value || ((inheritedTask.value || editingSample.value) && !canFillMissingProduct.value)) return;
  clearTimeout(productLookupTimer);
  productLookupSequence += 1;
  productLookupPending.value = true;
  productLookupHint.value = canFillMissingProduct.value ? '正在核对原店铺商品…' : '正在匹配商品对应的授权店铺…';
  productLookupTimer = setTimeout(lookupProductById, 350);
});
watch(visible, (value) => {
  if (value) return;
  clearTimeout(productLookupTimer);
  productLookupTimer = null;
  productLookupSequence += 1;
  productLookupPending.value = false;
  productLookupFailed.value = false;
});
async function addSkuItem() {
  if (!productContext.value && !await refreshProductContext(false)) return;
  const item = newItem();
  item.warehouse = eligibleWarehouses.value.length === 1 ? eligibleWarehouses.value[0].id : null;
  items.value.push(item);
}
watch([eligibleWarehouses, () => items.value.length], () => {
  // Do not silently rewrite historical item warehouses in the edit dialog.
  if (editingSample.value) return;
  for (const item of items.value) {
    if (!eligibleWarehouses.value.some((warehouse) => String(warehouse.id) === String(item.warehouse))) {
      item.warehouse = eligibleWarehouses.value.length === 1 ? eligibleWarehouses.value[0].id : null;
    }
  }
});
const { warning: duplicateSampleWarning } = useDuplicateSampleWarning(() => visible.value && !editingSample.value, () => selectedInfluencer.value?.id);
const todayLabel = formatTaskDateTime(new Date()).slice(0, 10);

function sampleTimeInput(value) {
  if (!value || !Number.isFinite(Date.parse(value))) return '';
  return formatTaskDateTime(value).replace(' ', 'T');
}

const listFailed = ref(false);
let listRequest = 0;
function onPageSizeChange() {
  page.value = 1;
  load();
}

async function load() {
  const request = ++listRequest;
  loading.value = true;
  sampleTable.value?.clearSelection?.();
  selectedSamples.value = [];
  const params = { page: page.value, page_size: pageSize.value, search: filters.search, ordering: filters.ordering };
  if (orderNumbers.value.length) params.sample_order_nos = orderNumbers.value.join(',');
  if (creatorHandles.value.length) params.creator_handles = creatorHandles.value.join(',');
  if (filters.owner.length) params.owner = filters.owner.join(',');
  if (filters.status.length) params.status = filters.status.join(',');
  if (filters.store.length) params.store = filters.store.join(',');
  if (filters.createdDateFrom) params.created_date_from = filters.createdDateFrom;
  if (filters.createdDateTo) params.created_date_to = filters.createdDateTo;
  if (filters.includeDeleted) params.include_deleted = 'true';
  const r = await fetchSampleFulfillments(params);
  if (request !== listRequest) return;
  loading.value = false;
  listFailed.value = !r.success;
  if (creatorHandles.value.length && (!r.success || !Array.isArray(r.data?.unmatched_creator_handles))) {
    rows.value = [];
    total.value = 0;
    listFailed.value = true;
    return ElMessage.error('批量达人查询未成功，请刷新后重试');
  }
  unmatchedCreators.value = r.data?.unmatched_creator_handles || [];
  if (orderNumbers.value.length && (!r.success || !Array.isArray(r.data?.unmatched_order_nos))) {
    rows.value = [];
    total.value = 0;
    listFailed.value = true;
    return ElMessage.error('批量订单号查询未成功，请刷新后重试');
  }
  unmatchedOrders.value = r.data?.unmatched_order_nos || [];
  if (r.success) {
    rows.value = collectionRows(r.data);
    sampleTable.value?.setScrollTop?.(0);
    total.value = collectionTotal(r.data);
  } else {
    ElMessage.error(formatInfluencerError(r, '送样列表加载失败'));
  }
}

async function blacklistSelectedSamples() {
  if (!canBlacklist.value || loading.value || listFailed.value || batchCompleting.value || batchBlocking.value) return;
  const targets = rows.value.filter(row => canCompleteSample(row) && selectedSamples.value.some(s => s.id === row.id));
  if (!targets.length || targets.some(row => !row.influencer)) return ElMessage.warning('请刷新后重新选择有效送样');
  const creators = new Set(targets.map(row => String(row.influencer)));
  const request = listRequest;
  batchBlocking.value = true;
  try {
    try {
      await ElMessageBox.confirm(
        `将拉黑本页勾选的 ${targets.length} 条送样及对应的 ${creators.size} 份达人档案。未勾选的送样保持原状。确认继续？`,
        '确认批量拉黑', { type: 'warning', confirmButtonText: '确认拉黑', cancelButtonText: '取消' }
      );
    } catch { return; }
    if (request !== listRequest || !canBlacklist.value) return;
    const failed = [];
    for (const row of targets) {
      try {
        const response = await updateSampleFulfillment(row.id, { status: 'blacklist_selected', confirm_terminal: true }, row.version);
        if (response.success && response.data?.status === 'blacklisted') continue;
      } catch { /* Never retry an uncertain write automatically. */ }
      failed.push(row.fulfillment_no || row.id);
    }
    if (request === listRequest) page.value = 1;
    await load();
    if (failed.length) {
      ElMessage.warning(`有 ${failed.length} 条送样未确认拉黑，请核对：${failed.join('、')}`);
    } else {
      ElMessage.success(`已拉黑 ${targets.length} 条送样及对应的 ${creators.size} 份达人档案`);
    }
  } finally {
    batchBlocking.value = false;
  }
}

async function completeSelectedSamples() {
  if (!canManage.value || loading.value || listFailed.value || batchBlocking.value || batchCompleting.value) return;
  const targets = rows.value.filter((row) => selectedSamples.value.some((selected) => String(selected.id) === String(row.id)) && canCompleteSample(row));
  if (!targets.length) return;
  const requestAtConfirm = listRequest;
  const pageAtConfirm = page.value;
  const targetIds = targets.map((row) => String(row.id));
  batchCompleting.value = true;
  try {
    try {
      await ElMessageBox.confirm(`将本页勾选的 ${targets.length} 条送样标记为已完成？完成后不可撤销。`, '确认批量完成', { type: 'warning' });
    } catch { return; }
    if (requestAtConfirm !== listRequest || pageAtConfirm !== page.value || targets.some((target) => !rows.value.some((row) => String(row.id) === String(target.id)))) return;
    let confirmed = 0;
    const unconfirmed = [];
    for (const target of targets) {
      if (!canCompleteSample(target)) { unconfirmed.push(target.fulfillment_no || target.id); continue; }
      try {
        const response = await updateSampleFulfillment(target.id, { status: 'completed', confirm_terminal: true }, target.version);
        if (response.success) { confirmed += 1; continue; }
      } catch { /* Refresh before retrying unconfirmed records. */ }
      unconfirmed.push(target.fulfillment_no || target.id);
    }
    if (targetIds.length !== targets.length) return;
    page.value = 1;
    await load();
    if (unconfirmed.length) {
      await ElMessageBox.alert(`已确认完成 ${confirmed} 条，${unconfirmed.length} 条未确认完成。列表已刷新，请核对这些记录后再重试：${unconfirmed.join('、')}`, '批量完成结果', { type: 'warning' });
    } else {
      ElMessage.success(`已完成 ${confirmed} 条送样`);
    }
  } finally {
    batchCompleting.value = false;
  }
}

function showCompleted() {
  filters.status = ['completed'];
  applyFilters();
}

function onSampleSort({ prop, order }) {
  const ordering = order ? (order === 'descending' ? '-' : '') + prop : '-created_at';
  if (ordering === filters.ordering) return;
  filters.ordering = ordering;
  applyFilters();
}

watch(() => filters.ordering, (ordering) => {
  const prop = ordering.replace(/^-/, '');
  if (['outreach_task_no', 'outreach_task__task_name', 'sku_quantity', 'video_match_count', 'finalized_at'].includes(prop)) {
    sampleTable.value?.clearSort?.();
  } else {
    sampleTable.value?.sort?.(prop, ordering.startsWith('-') ? 'descending' : 'ascending');
  }
});

function applyFilters() {
  page.value = 1;
  load();
}

function openImport() {
  if (!canManage.value) return;
  importOpened.value = true;
  importVisible.value = true;
}

function resetFilters() {
  orderNumbers.value = [];
  creatorHandles.value = [];
  Object.assign(filters, { search: '', status: [], store: [], owner: [], createdDateFrom: '', createdDateTo: '', includeDeleted: false, ordering: '-created_at' });
  applyFilters();
}

const newKey = () => globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
let editRequest = 0;
onBeforeUnmount(() => { editRequest += 1; productLookupSequence += 1; clearTimeout(productLookupTimer); });
function discardDraft() { editRequest += 1; draftKey.value = ''; clearEditor(); }

function clearEditor() {
  editingSample.value = null;
  inheritedTask.value = null;
  items.value = [newItem()];
}

function queryValue(primary, fallback) {
  const value = route.query?.[primary] ?? route.query?.[fallback];
  return Array.isArray(value) ? value[0] : value;
}

function querySelection() {
  return {
    taskId: queryValue('outreach_task', 'task')
  };
}

async function consumeTaskQuery() {
  if (!queryValue('outreach_task', 'task')) return;
  const query = { ...route.query };
  delete query.outreach_task;
  delete query.task;
  await router.replace({ query });
}

async function findTask(taskId) {
  let task = tasks.value.find((item) => String(item.id) === String(taskId));
  if (task) return task;
  const r = await fetchOutreachTask(taskId);
  if (!r.success) return null;
  task = detailData(r.data);
  if (!task.id || task.status === 'cancelled') return null;
  tasks.value = [task, ...tasks.value];
  return task;
}

async function openCreate(selection = {}) {
  matchedProductIdentity.value = null;
  productLookupSequence += 1;
  productContext.value = null;
  productSkuOptions.value = [];
  productLookupHint.value = '';
  productCandidates.value = [];
  autoMatchedStore.value = null;
  productLookupPending.value = false;
  productLookupFailed.value = false;
  editRequest += 1;
  editingSample.value = null;
  Object.assign(form, {
    fulfillment_no: '',
    type_no: '',
    outreach_task: null,
    influencer: null,
    store: null,
    product_name_snapshot: '',
    external_product_id: '',
    sample_order_no: '',
    notes: '',
    link_type: 'YYJL',
    quick_tags: []
  });
  inheritedTask.value = null;
  items.value = [newItem()];
  draftKey.value = newKey();
  visible.value = true;
  const [optionResponse, taskOptionResponse] = await Promise.all([
    fetchSampleFulfillmentOptions(),
    fetchOutreachTaskOptions({ include_influencers: 'false' })
  ]);
  tasks.value = optionResponse.success ? (optionResponse.data?.tasks || []) : [];
  storeOptions.value = taskOptionResponse.success ? (taskOptionResponse.data?.stores || []) : [];
  warehouseOptions.value = optionResponse.success ? (optionResponse.data?.warehouses || []) : [];
  influencerOptions.value = [];
  ownerOptions.value = optionResponse.success ? (optionResponse.data?.owners || []) : [];
  if (!optionResponse.success) ElMessage.error(formatInfluencerError(optionResponse, '送样选项加载失败，可稍后重试'));
  if (!taskOptionResponse.success) ElMessage.error(formatInfluencerError(taskOptionResponse, '店铺选项加载失败，可稍后重试'));
  const routeSelection = querySelection();
  const requested = { ...routeSelection, ...(selection?.taskId ? selection : {}) };
  if (routeSelection.taskId) await consumeTaskQuery();
  if (requested.taskId) {
    const task = await findTask(requested.taskId);
    if (task) {
      form.outreach_task = task.id;
      await selectTask(task.id);
    }
  }
}

async function loadFilterOptions() {
  if (filterOptionsLoading.value) return;
  filterOptionsLoading.value = true;
  try {
    const response = await fetchSampleFulfillmentOptions({ filters_only: 'true' });
    if (!response.success || !Array.isArray(response.data?.stores)) {
      filterOptionsFailed.value = true;
      ElMessage.error(formatInfluencerError(response, '筛选选项加载失败，请重新打开店铺下拉重试'));
      return;
    }
    filterStoreOptions.value = response.data.stores;
    ownerOptions.value = response.data.owners || [];
    filterOptionsFailed.value = false;
  } finally {
    filterOptionsLoading.value = false;
  }
}

function retryFilterOptions(visible) {
  if (visible && filterOptionsFailed.value) void loadFilterOptions();
}

async function selectTask(id) {
  inheritedTask.value = tasks.value.find((item) => String(item.id) === String(id)) || null;
  if (!id) inheritedTask.value = null;
  if (inheritedTask.value) {
    form.link_type = 'DRJL';
    form.store = inheritedTask.value.store;
    form.product_name_snapshot = inheritedTask.value.task_name || inheritedTask.value.external_product_id || '';
    form.external_product_id = inheritedTask.value.external_product_id || '';
    await refreshProductContext(true);
  }
}

function influencerLabel(influencer) {
  const account = influencer.handle || influencer.code || `达人 ${influencer.id}`;
  const suffix = [influencer.name, influencer.platform].filter(hasValue).join(' · ');
  return suffix ? `${account}（${suffix}）` : account;
}

async function searchInfluencers(search) {
  influencerLoading.value = true;
  const response = await fetchInfluencerResolve(String(search || '').trim());
  influencerLoading.value = false;
  if (!response.success) return ElMessage.error(formatInfluencerError(response, '达人信息查询失败'));
  influencerOptions.value = response.data?.candidates || response.data?.results || [];
}

async function resolveSelectedInfluencer(id) {
  const selected = influencerOptions.value.find((item) => String(item.id) === String(id));
  if (!selected) {
    const nickname = String(id || '').trim();
    if (!nickname) return;
    influencerLoading.value = true;
    const created = await resolveOrCreateInfluencerNickname(nickname, draftKey.value, form.store);
    influencerLoading.value = false;
    if (!created.success) {
      form.influencer = null;
      return ElMessage.error(formatInfluencerError(created, '达人昵称保存失败'));
    }
    const resolved = created.data;
    influencerOptions.value = [resolved, ...influencerOptions.value.filter((item) => String(item.id) !== String(resolved.id))];
    form.influencer = resolved.id;
    if (resolved.created) ElMessage.success('已按昵称建立达人档案，达人 ID 可后续补录');
    return resolved;
  }
  const response = await fetchInfluencerResolve(selected.handle || selected.code || selected.name);
  if (!response.success) return;
  const resolved = (response.data?.candidates || response.data?.results || []).find((item) => String(item.id) === String(id));
  if (resolved) influencerOptions.value = influencerOptions.value.map((item) => String(item.id) === String(id) ? resolved : item);
}

function outreachDate(row) {
  return row.outreach_at || row.first_linked_at || '—';
}

function costMatchLabel(row) {
  const statuses = (row?.items || []).map((item) => item.cost_match_status).filter(hasValue);
  if (!statuses.length) return '商品成本待匹配';
  const unmatched = statuses.find((status) => !String(status).startsWith('matched'));
  return statusLabel(COST_MATCH_STATUS_LABELS, unmatched || statuses[0]);
}

function matchTagType(status) {
  if (status === 'matched' || String(status || '').startsWith('matched_')) return 'success';
  if (['pending', 'not_imported'].includes(status)) return 'warning';
  return 'danger';
}

function completionEvidenceLabel(evidence) {
  if (!evidence) return '';
  const at = evidence.at ? ` · ${formatTaskDateTime(evidence.at)}` : '';
  if (evidence.kind === 'system') return `系统核验视频 ${evidence.video_id || ''}${at}`;
  if (evidence.kind === 'linked') return `历史视频关联（来源未核验） ${evidence.video_id || ''}${at}`;
  if (evidence.kind === 'manual') return `人工标记完成 · ${evidence.actor || '未知操作人'}${at}`;
  if (evidence.kind === 'generic') return `状态修改 · ${evidence.actor || '未知操作人'}${at}`;
  return '';
}

async function openDetail(row) {
  const response = await fetchSampleFulfillment(row.id, { include_deleted: row.is_deleted ? 'true' : undefined });
  detailSample.value = response.success ? { ...row, ...response.data } : { ...row };
  detailVisible.value = true;
  if (!response.success) ElMessage.error(formatInfluencerError(response, '送样详情加载失败，当前展示列表已有数据'));
}

const reassignableStatuses = new Set(['pending', 'shipped', 'delivered', 'overdue']);

function canReassignCreator(row) {
  return canManage.value && !row.is_deleted && !row.outreach_task && !row.outreach_target
    && reassignableStatuses.has(row.status) && Number.isInteger(row.version);
}

function openCreatorReplacement(row) {
  if (!canReassignCreator(row) || replacingCreator.value) return;
  replacementSearchSequence += 1;
  replacementSample.value = row;
  replacementCreatorId.value = null;
  replacementOptions.value = [];
  replacementLoading.value = false;
  replacementVisible.value = true;
}

async function searchReplacementCreators(search) {
  const sequence = ++replacementSearchSequence;
  const query = String(search || '').trim();
  replacementOptions.value = [];
  replacementLoading.value = Boolean(query);
  if (!query) return;
  try {
    const response = await fetchInfluencerResolve(query);
    if (sequence !== replacementSearchSequence || !replacementVisible.value) return;
    if (!response.success) return ElMessage.error(formatInfluencerError(response, '达人信息查询失败'));
    replacementOptions.value = (response.data?.candidates || response.data?.results || [])
      .filter((creator) => String(creator.id) !== String(replacementSample.value.influencer)
        && !creator.is_blacklisted && !String(creator.name || '').startsWith('待识别达人'));
  } finally {
    if (sequence === replacementSearchSequence) replacementLoading.value = false;
  }
}

async function saveCreatorReplacement() {
  const row = replacementSample.value;
  const id = replacementCreatorId.value;
  if (!row || !canReassignCreator(row) || replacingCreator.value
    || !replacementOptions.value.some((creator) => creator.id === id)) return;
  replacingCreator.value = true;
  try {
    const response = await updateSampleFulfillment(row.id, { replacement_influencer_id: id }, row.version);
    if (!response.success) return ElMessage.error(formatInfluencerError(response, '更换达人失败'));
    replacementVisible.value = false;
    if (detailSample.value?.id === row.id) detailSample.value = { ...detailSample.value, ...response.data };
    ElMessage.success('已更换达人');
    await load();
  } finally {
    replacingCreator.value = false;
  }
}

async function openEdit(row) {
  if (!canManage.value || row.is_deleted) return;
  matchedProductIdentity.value = null;
  productLookupSequence += 1;
  productContext.value = null;
  productSkuOptions.value = [];
  productLookupHint.value = '';
  productCandidates.value = [];
  autoMatchedStore.value = null;
  productLookupPending.value = false;
  const requestId = ++editRequest;
  const [detailResponse, optionResponse, taskOptionResponse] = await Promise.all([
    fetchSampleFulfillment(row.id), fetchSampleFulfillmentOptions({ include_cost_share_stores: 'true' }),
    fetchOutreachTaskOptions({ include_influencers: 'false' })
  ]);
  if (requestId !== editRequest) return;
  if (!detailResponse.success) return ElMessage.error(formatInfluencerError(detailResponse, '最新送样详情读取失败，请重试'));
  // A sample's items are SKU lines, not a collection envelope.
  const latest = detailResponse.data;
  if (!latest || String(latest.id) !== String(row.id) || !Number.isInteger(latest.version) || latest.is_deleted) {
    return ElMessage.error('无法取得有效的最新送样记录，请刷新后重试。');
  }
  row = latest;
  warehouseOptions.value = optionResponse.success ? (optionResponse.data?.warehouses || []) : [];
  storeOptions.value = taskOptionResponse.success ? (taskOptionResponse.data?.stores || []) : [];
  editingSample.value = { ...row };
  const available = optionResponse.data?.cost_share_stores;
  shareOptionsReady.value = optionResponse.success && Array.isArray(available) && Array.isArray(row.cost_share_stores);
  shareOptions.value = shareOptionsReady.value ? available.filter((shop) => String(shop.id) !== String(row.store)) : [];
  shareIds.value = [...editableShares.value];
  Object.assign(form, {
    fulfillment_no: row.fulfillment_no || '',
    type_no: row.type_no || '',
    outreach_task: row.outreach_task,
    influencer: row.influencer,
    store: row.store,
    product_name_snapshot: row.product_name_snapshot || '',
    external_product_id: row.external_product_id || '',
    sample_sent_at: sampleTimeInput(row.sample_sent_at),
    sample_order_no: row.sample_order_no || '',
    notes: row.notes || '',
    link_type: row.link_type || 'DRJL',
    quick_tags: [...(row.quick_tags || [])],
    status: ''
  });
  influencerOptions.value = [{
    id: row.influencer,
    name: row.influencer_name,
    code: row.influencer_code,
    handle: row.influencer_handle,
    platform: row.influencer_platform,
    is_blacklisted: row.is_blacklisted
  }];
  inheritedTask.value = row;
  items.value = row.items?.length ? row.items.map((item) => ({
    ...item,
    external_product_id: productIds(item.external_product_id).length > 1 ? '' : item.external_product_id,
  })) : [newItem()];
  visible.value = true;
  await refreshProductContext(false);
  if (requestId === editRequest && !row.items?.length) {
    const store = String(productContext.value?.id) === String(form.store) ? productContext.value : selectedStore.value;
    const country = String(store?.country_code || '').trim().toUpperCase();
    if (country) items.value.forEach((item) => { if (!item.site_code) item.site_code = country; });
  }
  if (requestId === editRequest) items.value.forEach((item) => { void loadItemProduct(item); });
}

async function removeSample(row) {
  if (!canManage.value || row.is_deleted) return;
  try {
    await ElMessageBox.confirm('删除后可在“显示已删除”中恢复，确认删除该送样吗？', '确认删除', { type: 'warning' });
  } catch {
    return;
  }
  const response = await deleteSampleFulfillment(row.id, row.version);
  if (!response.success) return ElMessage.error(formatInfluencerError(response));
  ElMessage.success('送样已删除');
  detailVisible.value = false;
  await load();
}

async function restoreSample(row) {
  if (!canManage.value || !row.is_deleted) return;
  const response = await restoreSampleFulfillment(row.id, row.version);
  if (!response.success) return ElMessage.error(formatInfluencerError(response));
  ElMessage.success('送样已恢复');
  await load();
}

async function submit() {
  if (editingSample.value) return submitEdit();
  if (productLookupTimer) await lookupProductById();
  if (productLookupPending.value) return ElMessage.warning('正在匹配商品，请稍候再保存');
  if (productLookupFailed.value) return ElMessage.warning('商品匹配失败，请重试或重新选择店铺后保存');
  if (!form.influencer || !form.store || !form.external_product_id.trim()) return ElMessage.warning('请填写达人、店铺和产品 ID');
  if (formProductIds.value.length !== 1) return ElMessage.warning('上方填写一个商品 ID，其他商品请在 SKU 行填写');
  if (!await refreshProductContext(true)) return;
  if (items.value.some((item) => !item.site_code)) return ElMessage.warning('店铺缺少国家，请先完善店铺档案');
  if (items.value.some((item) => item.requested_sku?.trim() && !item.warehouse)) return ElMessage.warning('每个已填写 SKU 都须指定发货仓库');
  if (items.value.some((item) => item.warehouse && !eligibleWarehouses.value.some((warehouse) => String(warehouse.id) === String(item.warehouse)))) return ElMessage.warning('发货仓库国家必须与店铺国家一致');
  if (!selectedInfluencer.value && !await resolveSelectedInfluencer(form.influencer)) return;
  if (selectedInfluencer.value?.is_blacklisted) return ElMessage.error('该达人在黑名单中，不能保存送样');
  saving.value = true;
  const payload = {
    ...(form.outreach_task ? { outreach_task: form.outreach_task } : {}),
    ...(selectedInfluencer.value?.sample_link ? { sample_link: selectedInfluencer.value.sample_link } : {}),
    influencer: form.influencer,
    store: form.store,
    product_name_snapshot: form.product_name_snapshot.trim() || form.external_product_id.trim(),
    external_product_id: form.external_product_id.trim(),
    sample_order_no: form.sample_order_no,
    notes: form.notes,
    link_type: form.link_type,
    quick_tags: form.quick_tags,
    items: items.value.map((item) => ({
      ...item,
      external_product_id: item.external_product_id || '',
      requested_sku: item.requested_sku?.trim() || null
    }))
  };
  const r = await createSampleFulfillment(payload, draftKey.value);
  saving.value = false;
  if (!r.success) {
    if (isInfluencerRequestTimeout(r)) {
      return ElMessage.warning('提交响应超时，结果暂不确定。请先核对送样记录；如重试，请保留当前表单以沿用本次请求编号。');
    }
    return ElMessage.error(formatInfluencerError(r, '送样创建失败'));
  }
  draftKey.value = '';
  visible.value = false;
  ElMessage.success('送样已创建');
  load();
}

async function submitEdit() {
  if (form.status === 'blacklisted') {
    try {
      await ElMessageBox.confirm('仅拉黑本条送样及对应达人档案，其他送样保持原状。本次不提交表单其他修改。', '确认拉黑达人', { type: 'warning' });
    } catch {
      return;
    }
    saving.value = true;
    try {
      const response = await updateSampleFulfillment(editingSample.value.id, { status: 'blacklist_selected', confirm_terminal: true }, editingSample.value.version);
      if (!response.success) return ElMessage.error(formatInfluencerError(response, '拉黑失败'));
      visible.value = false;
      detailVisible.value = false;
      ElMessage.success('送样及达人档案已同步拉黑');
      await load();
    } finally {
      saving.value = false;
    }
    return;
  }
  if (!form.fulfillment_no.trim()) return ElMessage.warning('请填写送样编号');
  // Legacy rows remain editable before the separately approved number backfill.
  // An existing serial must not be cleared; a missing one may stay missing.
  if (!form.type_no.trim() && editingSample.value.type_no) return ElMessage.warning('请填写类型流水号');
  const localTime = form.sample_sent_at.replace(/\.0+$/, '');
  const input = localTime.length === 16 ? `${localTime}:00` : localTime;
  const timestampChanged = input !== sampleTimeInput(editingSample.value.sample_sent_at);
  if (timestampChanged && !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(input)) {
    return ElMessage.warning('请填写有效的送样时间');
  }
  const sharesChanged = shareOptionsReady.value && (shareIds.value.length !== editableShares.value.length
    || shareIds.value.some((id) => !editableShares.value.includes(id)));
  const identifiers = {
    ...(sharesChanged ? { cost_share_store_ids: [...shareIds.value] } : {}),
    ...(timestampChanged ? { sample_sent_at: `${input}+08:00` } : {}),
    ...(form.fulfillment_no.trim() !== editingSample.value.fulfillment_no ? { fulfillment_no: form.fulfillment_no.trim() } : {}),
    ...(form.type_no.trim() && form.type_no.trim() !== (editingSample.value.type_no || '') ? { type_no: form.type_no.trim() } : {})
  };
  if (canFillMissingProduct.value && form.external_product_id.trim()) {
    if (formProductIds.value.length !== 1) return ElMessage.warning('请填写一个商品 ID，其他商品请在 SKU 行填写');
    if (!await lookupProductById() || !productStoreLocked.value) {
      return ElMessage.warning('该商品未匹配到原店铺，请核对商品 ID');
    }
    identifiers.external_product_id = form.external_product_id.trim();
  }
  const comparableItems = (values) => values.filter((item) => item.requested_sku?.trim() || item.warehouse || item.sku || item.external_product_id).map((item) => ({
    site_code: item.site_code, requested_sku: item.requested_sku?.trim() || null,
    warehouse: item.warehouse || null, quantity: item.quantity,
    external_product_id: productIds(item.external_product_id).length > 1 ? '' : item.external_product_id || '',
  }));
  const identifierOnly = Object.keys(identifiers).length > 0 && !form.status
    && form.link_type === (editingSample.value.link_type || 'DRJL')
    && form.sample_order_no === (editingSample.value.sample_order_no || '')
    && form.notes === (editingSample.value.notes || '')
    && JSON.stringify(form.quick_tags) === JSON.stringify(editingSample.value.quick_tags || [])
    && JSON.stringify(comparableItems(items.value)) === JSON.stringify(comparableItems(editingSample.value.items || []));
  if (identifierOnly) {
    saving.value = true;
    const response = await updateSampleFulfillment(editingSample.value.id, identifiers, editingSample.value.version);
    saving.value = false;
    if (!response.success) return ElMessage.error(formatInfluencerError(response, sharesChanged ? '关联店铺修改失败' : (timestampChanged ? '送样时间修改失败' : '编号修改失败')));
    visible.value = false;
    detailVisible.value = false;
    if (sharesChanged) ElMessage.success('送样修改已保存，主店铺和成本保持不变');
    else ElMessage.success(timestampChanged ? '送样时间已修改，原关联和成本保持不变' : (identifiers.external_product_id ? '商品 ID 已补录，原 SKU 和成本保持不变' : '编号已修改，原关联和成本保持不变'));
    await load();
    return;
  }
  if (items.value.some((item) => item.requested_sku?.trim() && !item.warehouse)) return ElMessage.warning('每个已填写 SKU 都须指定发货仓库');
  if (items.value.some((item) => item.warehouse && !eligibleWarehouses.value.some((warehouse) => String(warehouse.id) === String(item.warehouse)))) return ElMessage.warning('发货仓库国家必须与店铺国家一致');
  let confirmTerminal = false;
  const terminalStatuses = ['completed', 'cancelled', 'blacklisted'];
  if (form.status && terminalStatuses.includes(form.status)) {
    try {
      await ElMessageBox.confirm('状态改为终态后不能再次修改，确认继续吗？', '确认终态变更', { type: 'warning' });
      confirmTerminal = true;
    } catch {
      return;
    }
  }
  saving.value = true;
  const response = await updateSampleFulfillment(editingSample.value.id, {
    ...identifiers,
    sample_order_no: form.sample_order_no,
    notes: form.notes,
    link_type: form.link_type,
    quick_tags: form.quick_tags,
    ...(form.status ? { status: form.status } : {}),
    ...(confirmTerminal ? { confirm_terminal: true } : {}),
    items: items.value.map((item) => ({
      site_code: item.site_code,
      requested_sku: item.requested_sku?.trim() || null,
      warehouse: item.warehouse || null,
      quantity: item.quantity,
      external_product_id: item.external_product_id || ''
    })),
    items_mode: 'replace'
  }, editingSample.value.version);
  saving.value = false;
  if (!response.success) return ElMessage.error(formatInfluencerError(response, '送样修改失败'));
  visible.value = false;
  detailVisible.value = false;
  ElMessage.success('送样已修改');
  await load();
}

onMounted(async () => {
  await Promise.all([load(), loadFilterOptions()]);
  if (canManage.value) {
    const selection = querySelection();
    if (selection.taskId) await openCreate(selection);
  }
});
</script>

<style scoped>
/* Render the header inside the same scroll viewport as the rows. */
.sample-grid :deep(.el-table__body-wrapper .el-scrollbar__wrap) { max-height: clamp(300px, 58vh, 900px); }
.sample-grid :deep(.el-table__body) { table-layout: fixed !important; }
.sample-grid :deep(.el-table__body thead) { position: sticky; top: 0; z-index: 5; }
.sample-page { display: grid; gap: 18px; }
.sample-page .page-hero { display: flex; justify-content: space-between; align-items: end; padding: 24px; border-radius: 16px; background: linear-gradient(120deg, #0b5345, #167d68); color: #fff; }
.page-hero h1 { margin: 6px 0; }
.page-hero p { margin: 0; opacity: .82; }
.metrics { display: grid; grid-template-columns: repeat(4, 1fr); border: 1px solid #e5e7eb; border-radius: 12px; background: #fff; overflow: hidden; }
.metrics div { padding: 15px 18px; border-right: 1px solid #e5e7eb; }
.metrics div:last-child { border: 0; }
.metrics span, .metrics strong, td small, .sku-match small { display: block; }
.metrics span, td small, .sku-match small { color: #84909c; font-size: 12px; }
.metrics strong { margin-top: 5px; font-size: 24px; color: #1f2937; }
.order-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; padding: 10px 14px; background: #edf7f5; color: #15594f; font-size: 13px; border-radius: 6px; }
.order-summary details { width: 100%; overflow-wrap: anywhere; color: #924815; }
.order-summary summary { cursor: pointer; }
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 16px; }
.toolbar-row { display: contents; }
.toolbar .el-input { flex: 0 1 320px; width: 320px; min-width: 0; }
.toolbar .el-select { flex: 0 1 160px; width: 160px; min-width: 0; }
.toolbar .sort-select { flex: 0 1 210px; width: 210px; }
.toolbar-actions .el-checkbox { margin-right: 0; }
.toolbar-actions .el-button + .el-button { margin-left: 0; }
.toolbar .el-button { flex: 0 0 auto; }
.sku-match { display: grid; gap: 4px; margin-bottom: 6px; }
.sku-match .el-tag + .el-tag { margin-left: 5px; }
.el-pagination { margin-top: 16px; justify-content: flex-end; }
.dialog-heading span { display: block; color: #167d68; font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.dialog-heading h2 { margin: 5px 0 0; color: #1f2937; font-size: 22px; }
.sample-form { padding: 0 8px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 18px; }
.form-span-2 { grid-column: 1 / -1; }
.share-summary { display: block; color: #0f766e; max-width: 180px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sample-form :deep(.el-form-item) { margin-bottom: 14px; }
.sample-form :deep(.el-form-item__label) { padding-bottom: 5px; color: #374151; font-weight: 600; }
.sample-form :deep(.el-select), .sample-form :deep(.el-input), .sample-form :deep(.el-input-number) { width: 100%; }
.sku-editor { width: 100%; container-type: inline-size; }
.sku-header, .sku-row {
  display: grid;
  grid-template-columns: 64px minmax(0, 1.1fr) minmax(0, 1fr) 118px 104px 36px;
  gap: 8px;
  align-items: center;
}
.sku-row > * { min-width: 0; }
.sku-row > :is(.el-input, .el-select, .el-input-number) { width: 100%; }
@container (max-width: 639px) {
  .sku-header { display: none; }
  .sku-row { grid-template-columns: 104px minmax(0, 1fr); padding-block: 8px; }
  .sku-row > :nth-child(3), .sku-row > :nth-child(4) { grid-column: 1 / -1; }
  .sku-row > :last-child { justify-self: end; }
}
.sku-header { margin-bottom: 6px; color: #84909c; font-size: 12px; }
.sku-row { margin-bottom: 8px; }
.sku-row .el-button { padding: 0; }
.fulfillment-note { margin-top: 12px; }
.blacklist-alert { margin-top: 8px; }
.detail-drawer { min-height: 100%; padding: 4px 2px 24px; }
.drawer-heading, .drawer-actions { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.drawer-heading { padding-bottom: 16px; border-bottom: 1px solid #eef0f3; }
.drawer-heading span { color: #167d68; font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.drawer-heading h2 { margin: 5px 0; color: #1f2937; font-size: 22px; }
.drawer-actions { align-items: center; flex-wrap: wrap; padding: 14px 0; }
.detail-section { padding: 16px 0; border-top: 1px solid #eef0f3; }
.detail-section h3 { margin: 0 0 14px; color: #1f2937; font-size: 16px; }
.detail-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.detail-facts span { display: block; color: #84909c; font-size: 12px; }
.detail-facts b { display: block; margin-top: 4px; overflow-wrap: anywhere; color: #1f2937; font-size: 13px; }
.tag-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 14px; }
.detail-note { margin: 14px 0 0; color: #4b5563; white-space: pre-wrap; }
.video-list p { margin: 8px 0; color: #4b5563; font-size: 13px; }
@media (max-width: 760px) {
  .sample-page .page-hero { align-items: stretch; flex-direction: column; gap: 16px; }
  .metrics { grid-template-columns: 1fr 1fr; }
  .toolbar { flex-wrap: wrap; overflow-x: visible; }
  .toolbar .el-input, .toolbar .el-select { flex: 1 1 100%; width: 100%; min-width: 100%; }
  .form-grid { grid-template-columns: 1fr; }
  .form-span-2 { grid-column: auto; }

  .detail-facts { grid-template-columns: 1fr; }
}
</style>
