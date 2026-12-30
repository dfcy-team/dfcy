<template>
  <section class="creator-page">
    <OutreachCrm v-if="showCrm" :can-manage="canManage" @back="showCrm = false" />
    <template v-else>
    <header class="page-hero">
      <div>
        <span>CREATOR OPERATIONS</span>
        <h1>建联任务</h1>
        <p>统一查看任务、进度、负责人和履约反馈。</p>
      </div>
      <el-button @click="showCrm = true">建联 CRM · 私信 / 邀请函</el-button>
    </header>

    <div class="overview">
    <div class="metrics">
      <div><span>任务总数（接口筛选范围）</span><strong>{{ displayValue(taskStats.total) }}</strong></div>
      <div><span>进行中（接口当前页）</span><strong>{{ displayValue(taskStats.inProgress) }}</strong></div>
      <div><span>已建联（接口当前页）</span><strong>{{ displayValue(taskStats.linked) }}</strong></div>
      <div><span>送样记录（接口当前页）</span><strong>{{ displayValue(taskStats.fulfillments) }}</strong></div>
    </div>
    <div class="activity-board">
    <section class="activity" aria-labelledby="priority-title" ref="priorityPanel">
      <div class="activity-heading">
        <h2 id="priority-title">重点建联任务</h2>
        <nav v-if="priorityPages > 1 && !activityError && !priorityLoadError" class="priority-pager" aria-label="重点任务翻组">
          <button type="button" aria-label="上一组重点任务" @click="turnPriority(-1)">‹</button>
          <span>{{ priorityPage + 1 }} / {{ priorityPages }}</span>
          <button type="button" aria-label="下一组重点任务" @click="turnPriority(1)">›</button>
        </nav>
      </div>
      <p v-if="activityError || priorityLoadError" class="activity-message" role="status">未能加载重点任务，请刷新动态重试。</p>
      <p v-else-if="!priorityTasks.urgent.length && !priorityTasks.high.length" class="activity-message">{{ activityLoading ? '正在加载重点任务…' : '暂无紧急或高优先级任务' }}</p>
      <ul v-else :key="priorityPage" class="activity-list priority-slides">
        <li v-for="task in visiblePriorities" :key="task.id" class="priority-task">
          <el-tag size="small" :type="priorityTagType(task.priority)">{{ OUTREACH_PRIORITY_LABELS[task.priority] }}</el-tag>
          <strong>{{ task.task_no }}</strong>
          <span class="priority-name" :title="task.task_name">{{ displayValue(task.task_name) }}</span>
        </li>
      </ul>
    </section>
    <section class="activity" aria-labelledby="activity-title">
      <div class="activity-heading">
        <h2 id="activity-title">最新运营要求 / 任务动态</h2>
        <el-button link type="primary" :disabled="activityLoading" @click="loadRecentRequirements">刷新动态</el-button>
      </div>
      <p v-if="activityError" class="activity-message" role="status">任务动态刷新失败，请重试。</p>
      <p v-else-if="!recentRequirements.length" class="activity-message">{{ activityLoading ? '正在加载任务动态…' : '暂无已下发的运营要求' }}</p>
      <ul v-if="recentRequirements.length" class="activity-list">
        <li v-for="task in recentRequirements" :key="task.id">
          <button type="button" class="activity-row" @click="openDetail(task)">
            <el-tag size="small" :type="priorityTagType(task.priority)">{{ statusLabel(OUTREACH_PRIORITY_LABELS, task.priority) }}</el-tag>
            <strong>{{ task.task_no }}</strong>
            <span class="activity-requirement" :title="task.dispatch_requirements">{{ task.dispatch_requirements }}</span>
            <el-tag size="small" effect="plain">{{ statusLabel(OUTREACH_STATUS_LABELS, task.status) }}</el-tag>
            <time :datetime="task.dispatch_time">{{ formatTaskTime(task.dispatch_time) }}</time>
          </button>
        </li>
      </ul>
    </section>
    </div>
    </div>
    <p class="metrics-note">下发人和正常任务筛选适用于全部有权查看的记录；除任务总数外，其余指标按当前页统计。</p>

    <el-card class="workspace-card" shadow="never">
      <div class="toolbar">
        <el-input
          v-model="filters.search"
          clearable
          placeholder="搜索任务/店铺/商品/负责人"
          @keyup.enter="applyFilters"
        />
        <el-select v-model="filters.status" multiple collapse-tags collapse-tags-tooltip clearable placeholder="全部状态" @change="applyFilters">
          <el-option v-for="(label, value) in OUTREACH_STATUS_LABELS" :key="value" :label="label" :value="value" />
        </el-select>
        <el-select v-model="filters.store" multiple collapse-tags collapse-tags-tooltip clearable filterable placeholder="全部店铺" @change="applyFilters">
          <el-option v-for="store in filterStoreOptions" :key="store.id" :label="store.name" :value="store.id" />
        </el-select>
        <el-select v-model="filters.dispatcher" clearable filterable placeholder="全部下发人" @change="applyFilters">
          <el-option v-for="dispatcher in dispatcherOptions" :key="dispatcher.id" :label="dispatcher.name" :value="dispatcher.id" />
        </el-select>
        <el-select v-model="filters.ordering" class="sort-select" aria-label="建联任务排序" placeholder="排序" @change="applyFilters">
          <el-option label="创建时间：最新优先" value="-created_at" />
          <el-option label="创建时间：最早优先" value="created_at" />
          <el-option label="任务完成时间：最新优先" value="-finalized_at" />
          <el-option label="任务完成时间：最早优先" value="finalized_at" />
          <el-option label="开始时间：最新优先" value="-started_at" />
          <el-option label="开始时间：最早优先" value="started_at" />
          <el-option label="下发时间：最新优先" value="-dispatch_time" />
          <el-option label="下发时间：最早优先" value="dispatch_time" />
          <el-option label="店铺：升序" value="store_name" />
          <el-option label="店铺：降序" value="-store_name" />
          <el-option label="商品 ID：升序" value="external_product_id" />
          <el-option label="商品 ID：降序" value="-external_product_id" />
          <el-option label="目标进度：低到高" value="progress" />
          <el-option label="目标进度：高到低" value="-progress" />
          <el-option label="运营下发要求：升序" value="dispatch_requirements" />
          <el-option label="运营下发要求：降序" value="-dispatch_requirements" />
          <el-option label="状态：升序" value="status" />
          <el-option label="状态：降序" value="-status" />
          <el-option label="任务下发人：升序" value="dispatcher_name" />
          <el-option label="任务下发人：降序" value="-dispatcher_name" />
          <el-option label="任务履约反馈：升序" value="notes" />
          <el-option label="任务履约反馈：降序" value="-notes" />
          <el-option label="任务编号：升序" value="task_no" />
          <el-option label="任务编号：降序" value="-task_no" />
          <el-option label="任务名称：升序" value="task_name" />
          <el-option label="任务名称：降序" value="-task_name" />
          <el-option label="优先级：高到低" value="-priority" />
          <el-option label="优先级：低到高" value="priority" />
        </el-select>
        <el-checkbox v-model="filters.normalOnly" @change="applyFilters">正常任务</el-checkbox>
        <el-checkbox v-model="filters.deletedOnly" @change="applyFilters">只显示删除的</el-checkbox>
        <el-button type="primary" @click="applyFilters">查询</el-button>
        <el-button @click="resetFilters">重置</el-button>
        <el-button type="primary" :disabled="!canManage" @click="openCreate()">新建任务</el-button>
      </div>

      <el-table
        ref="taskTable"
        :default-sort="{ prop: 'created_at', order: 'descending' }"
        @sort-change="onTaskSort"
        v-loading="loading"
        :data="rows"
        row-key="id"
        :row-class-name="rowClassName"
        empty-text="暂无建联任务"
        @row-click="openDetail"
      >
        <el-table-column prop="task_no" sortable="custom" label="任务" min-width="190">
          <template #default="{ row }">
            <b>{{ displayValue(row.task_no) }}</b>
            <small>{{ displayValue(row.task_name) }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="创建时间" min-width="165">
          <template #default="{ row }">{{ formatTaskTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="store_name" sortable="custom" label="店铺 / 商品 ID" min-width="210">
          <template #default="{ row }">
            <b>{{ displayValue(row.store_name || row.store) }}</b>
            <small>商品 ID {{ displayValue(row.external_product_id) }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="priority" sortable="custom" label="优先级" width="100">
          <template #default="{ row }">
            <el-tag v-if="hasValue(row.priority)" :type="priorityTagType(row.priority)">
              {{ statusLabel(OUTREACH_PRIORITY_LABELS, row.priority) }}
            </el-tag>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="progress" sortable="custom" label="目标进度" min-width="160">
          <template #default="{ row }">
            <template v-if="hasValue(row.target_count)">
              <el-progress :percentage="progress(row)" :format="() => progressLabel(row)" />
              <small>送样达人 {{ sampledInfluencerCount(row) }}/{{ row.target_count }}</small>
            </template>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="dispatch_requirements" sortable="custom" label="运营下发要求" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            {{ displayValue(row.dispatch_requirements) }}
          </template>
        </el-table-column>
        <el-table-column prop="status" sortable="custom" label="状态" width="100">
          <template #default="{ row }">
            <el-tag v-if="hasValue(row.status)">{{ statusLabel(OUTREACH_STATUS_LABELS, row.status) }}</el-tag>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="dispatcher_name" sortable="custom" label="任务下发人" min-width="130">
          <template #default="{ row }">{{ displayValue(row.dispatcher_name || row.dispatcher_id) }}</template>
        </el-table-column>
        <el-table-column prop="notes" sortable="custom" label="任务履约反馈" min-width="180">
          <template #default="{ row }">{{ displayValue(row.notes) }}</template>
        </el-table-column>
        <el-table-column prop="started_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="开始时间" min-width="165">
          <template #default="{ row }">{{ formatTaskTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column prop="dispatch_time" sortable="custom" :sort-orders="['descending', 'ascending']" label="下发时间" min-width="165">
          <template #default="{ row }">{{ formatTaskTime(row.dispatch_time) }}</template>
        </el-table-column>
        <el-table-column prop="finalized_at" sortable="custom" :sort-orders="['descending', 'ascending']" label="任务完成时间" min-width="165">
          <template #default="{ row }">{{ formatTaskTime(row.finalized_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" min-width="240" fixed="right">
          <template #default="{ row }">
            <el-button link @click.stop="openDetail(row)">查看详情</el-button>
            <el-button v-if="!row.is_deleted" link :disabled="!canManage" @click.stop="openEdit(row)">修改</el-button>
            <el-button v-if="TASK_REUSE_ENABLED && !row.is_deleted" link :disabled="!canManage" @click.stop="openReuse(row)">复用</el-button>
            <el-button v-if="!row.is_deleted" link type="danger" :disabled="!canManage" @click.stop="removeTask(row)">删除</el-button>
            <el-button v-else link type="primary" :disabled="!canManage" @click.stop="restoreTask(row)">恢复</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        v-if="total"
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="total"
        layout="total, sizes, prev, pager, next"
        :page-sizes="[25, 50, 100, 200]"
        @size-change="onPageSizeChange"
        @current-change="load"
      />
    </el-card>

    <el-dialog
      v-model="createVisible"
      :title="editingTask ? '修改建联任务' : '新建建联任务'"
      width="620px"
      :close-on-click-modal="false"
      @closed="clearTaskDraft"
    >
      <el-form label-width="110px">
        <el-form-item v-if="editingTask" label="任务编号" required>
          <el-input v-model="form.task_no" maxlength="80" placeholder="请输入任务编号" />
          <small>保存后，关联送样记录会显示新任务编号，原关联关系不变。</small>
        </el-form-item>
        <el-form-item v-else label="任务编号">
          <el-input model-value="系统自动生成" readonly />
        </el-form-item>
        <el-form-item label="任务名称" required><el-input v-model="form.task_name" :disabled="editingTaskTerminal" /></el-form-item>
        <el-form-item label="任务优先级" required>
          <el-select v-model="form.priority" :disabled="editingTaskTerminal" placeholder="请选择优先级">
            <el-option v-for="(label, value) in OUTREACH_PRIORITY_LABELS" :key="value" :label="label" :value="value" />
          </el-select>
        </el-form-item>
        <el-form-item label="店铺" required>
          <el-select v-model="form.store" :disabled="editingTaskTerminal" filterable placeholder="按店铺名称搜索" @change="selectMatchedStore">
            <el-option
              v-for="store in visibleStoreOptions"
              :key="store.id"
              :label="`${store.name}（${store.code || '—'} / ${store.country_code || '—'}）`"
              :value="store.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="商品 ID"><el-input v-model="form.external_product_id" :disabled="editingTaskTerminal" @change="matchProduct" /></el-form-item>
        <el-form-item v-if="productMatchHint" label="匹配结果"><el-alert :closable="false" :type="productMatchType" :title="productMatchHint" /></el-form-item>
        <el-form-item label="SKU 前缀">
          <el-input v-model="form.sku_prefix" :disabled="editingTaskTerminal" placeholder="匹配商品后自动填写，也可人工调整" />
        </el-form-item>
        <el-form-item label="目标人数" required><el-input-number v-model="form.target_count" :disabled="editingTaskTerminal" :min="editingTask ? 0 : 1" :step="1" step-strictly /></el-form-item>
        <el-form-item label="运营下发要求">
          <el-input v-model="form.dispatch_requirements" type="textarea" :rows="3" maxlength="1000" show-word-limit :disabled="editingTaskTerminal" placeholder="填写视频内容、产品展示等要求（选填）" />
        </el-form-item>
        <el-form-item v-if="editingTask" label="任务状态" required>
          <el-select v-model="form.status" :disabled="editingTask?.status === 'cancelled'">
            <el-option v-for="value in editableTaskStatuses" :key="value" :label="statusLabel(OUTREACH_STATUS_LABELS, value)" :value="value" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="editingTask" label="开始时间"><el-input :model-value="formatTaskTime(form.started_at)" readonly /></el-form-item>
        <el-form-item v-if="editingTask" label="任务完成时间"><el-input :model-value="formatTaskTime(form.finalized_at)" readonly /></el-form-item>
        <el-form-item label="负责人（BD）" required>
          <el-select v-model="form.owners" multiple :disabled="editingTaskTerminal" collapse-tags collapse-tags-tooltip filterable placeholder="按姓名或账号搜索，可选择多个负责人">
            <el-option v-for="user in bdOptions" :key="user.id" :label="`${user.full_name || user.username}（${user.username}）`" :value="user.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">{{ editingTask ? '保存修改' : '创建' }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="targetsVisible" :title="`关联达人 · ${activeTask?.task_name || ''}`" width="820px">
      <div class="target-bar">
        <el-select
          v-if="influencerOptions.length"
          v-model="targetForm.influencer"
          filterable
          remote
          reserve-keyword
          clearable
          :remote-method="searchTargetInfluencers"
          :loading="targetLoading"
          @change="resolveSelectedTargetInfluencer"
          placeholder="搜索达人名称/账号"
        >
          <el-option
            v-for="influencer in influencerOptions"
            :key="influencer.id"
            :label="influencerOptionLabel(influencer)"
            :value="influencer.id"
          />
        </el-select>
        <el-alert v-if="selectedTargetInfluencer?.is_blacklisted" class="blacklist-alert" type="error" :closable="false" title="该达人在黑名单中，不能关联。" />
        <el-input-number v-else v-model="targetForm.influencer" :min="1" placeholder="达人 ID" />
        <el-input v-model="targetForm.notes" placeholder="备注（可选）" />
        <el-button type="primary" :disabled="!canManage || isTerminal(activeTask)" @click="addTarget">添加关联达人</el-button>
      </div>
      <el-table v-loading="targetLoading" :data="displayTargets" empty-text="暂无关联达人">
        <el-table-column label="达人" min-width="220">
          <template #default="{ row }">
            <b>{{ targetDisplayName(row) }}</b>
            <small>{{ targetAccount(row) }}</small>
          </template>
        </el-table-column>
        <el-table-column label="建联结果" min-width="160">
          <template #default="{ row }">
            <el-select
              v-if="!row.is_deleted"
              v-model="row.outreach_result"
              :disabled="!canManage || isTerminal(activeTask) || isTargetTerminal(row)"
              @change="updateResult(row)"
            >
              <el-option v-for="(label, value) in OUTREACH_RESULT_LABELS" :key="value" :label="label" :value="value" />
            </el-select>
            <el-tag v-else>已删除</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="notes" label="备注" min-width="150" />
        <el-table-column prop="version" label="版本" width="70" />
        <el-table-column label="操作" min-width="145" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="!row.is_deleted"
              link
              type="primary"
              :disabled="!canCreateFulfillment || isCancelled(activeTask) || activeTask?.status === 'paused'"
              @click="openSampleFulfillment(row)"
            >创建送样</el-button>
            <el-button
              v-if="!row.is_deleted"
              link
              type="danger"
              :disabled="!canManage || isTerminal(activeTask) || isTargetTerminal(row)"
              @click="removeTarget(row)"
            >删除</el-button>
            <el-button v-else link type="primary" :disabled="!canManage || isTerminal(activeTask)" @click="restoreTarget(row)">恢复</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <el-dialog v-model="sampleVisible" title="创建送样" width="700px" :close-on-click-modal="false">
      <el-form label-width="105px">
        <el-form-item label="建联任务">
          <el-input :model-value="`${displayValue(sampleContext?.task_no)} · ${displayValue(sampleContext?.task_name)}`" readonly />
        </el-form-item>
        <el-form-item label="达人昵称" required>
          <el-select
            v-model="sampleForm.influencer"
            filterable
            allow-create
            default-first-option
            reserve-keyword
            :loading="sampleInfluencerLoading"
            :filter-method="filterSampleInfluencers"
            @change="resolveSelectedSampleInfluencer"
            placeholder="选择或输入达人昵称"
          >
            <el-option
              v-for="influencer in sampleInfluencerOptions"
              :key="influencer.id"
              :label="influencerOptionLabel(influencer)"
              :value="influencer.id"
            />
          </el-select>
          <small class="field-hint">仅输入昵称会创建身份待补全的启用档案；昵称不等于平台账号，平台数字 ID 需核实后补录。</small>
          <el-alert v-if="selectedSampleInfluencer?.is_blacklisted" class="blacklist-alert" type="error" :closable="false" title="该达人在黑名单中，不能创建送样。" />
          <el-alert v-else-if="duplicateSampleWarning" class="blacklist-alert" type="warning" :closable="false" :title="duplicateSampleWarning" />
        </el-form-item>
        <el-form-item label="店铺">
          <el-input :model-value="displayValue(sampleContext?.store_name || sampleForm.store)" readonly />
        </el-form-item>
        <el-form-item label="商品">
          <el-input :model-value="`${displayValue(sampleContext?.product_name_snapshot || sampleContext?.task_name)} · ID ${displayValue(sampleForm.external_product_id)}`" readonly />
        </el-form-item>
        <el-form-item label="商品 ID"><el-input :model-value="sampleForm.external_product_id" readonly /><small class="field-hint">自动继承建联任务商品；如需更换，请先修改任务。</small></el-form-item>
        <el-form-item label="样品订单号"><el-input v-model="sampleForm.sample_order_no" placeholder="可先留空" /></el-form-item>
        <el-form-item label="国家"><el-input :model-value="sampleCountry || '店铺未配置国家'" readonly /></el-form-item>
        <template v-for="(item, index) in sampleItems" :key="index">
        <el-form-item :label="`送样 SKU ${index + 1}`"><el-select v-model="item.requested_sku" filterable allow-create clearable placeholder="选择或输入实际 SKU"><el-option v-for="sku in sampleSkuOptions" :key="sku" :label="sku" :value="sku" /></el-select></el-form-item>
        <el-form-item label="发货仓库" required>
          <el-select v-model="item.warehouse" filterable clearable placeholder="请选择该SKU的发货仓库">
            <el-option v-for="warehouse in sampleWarehouses" :key="warehouse.id" :value="warehouse.id" :label="`${warehouse.name}（${warehouse.code}）`" />
          </el-select>
          <small class="field-hint">仅显示店铺同国且有权限的仓库；缺少系统人民币成本时标记待匹配，不使用其他仓库成本。</small>
        </el-form-item>
        <el-form-item label="数量" required><el-input-number v-model="item.quantity" :min="1" :step="1" step-strictly /><el-button v-if="index > 0" link type="danger" @click="sampleExtraItems.splice(index - 1, 1)">删除 SKU</el-button></el-form-item>
        </template>
        <el-form-item><el-button link type="primary" @click="addSampleItem">+ 添加 SKU</el-button></el-form-item>
        <el-form-item label="备注"><el-input v-model="sampleForm.notes" type="textarea" :rows="3" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="sampleVisible = false">取消</el-button>
        <el-button type="primary" :disabled="sampleInfluencerLoading || selectedSampleInfluencer?.is_blacklisted" :loading="sampleSaving" @click="submitSample">创建送样</el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="detailVisible" direction="rtl" size="560px" :with-header="false" class="task-detail-drawer">
      <div class="drawer-body">
        <div class="drawer-head">
          <div>
            <span class="drawer-kicker">建联任务</span>
            <h2>{{ displayValue(detailTask?.task_name || detailTask?.task_no) }}</h2>
            <p>{{ displayValue(detailTask?.task_no) }} · ID {{ displayValue(detailTask?.id) }}</p>
          </div>
          <el-button circle text aria-label="关闭详情" @click="detailVisible = false">×</el-button>
        </div>

        <el-skeleton v-if="detailLoading" :rows="10" animated />
        <template v-else-if="detailTask">
          <el-alert v-if="detailError" class="drawer-alert" type="warning" :closable="false" :title="detailError" />
          <div class="drawer-actions">
            <OutreachMarketplace v-if="canManage && detailTask.marketplace_available" :key="detailTask.id" :task="detailTask" />
            <el-button v-if="!detailTask.is_deleted" :disabled="!canManage" @click="openEdit(detailTask)">修改</el-button>
            <el-button v-if="!detailTask.is_deleted" type="danger" plain :disabled="!canManage" @click="removeTask(detailTask)">删除</el-button>
            <el-button v-if="detailTask.is_deleted" type="primary" :disabled="!canManage" @click="restoreTask(detailTask)">恢复任务</el-button>
            <el-button
              v-for="nextStatus in nextTaskStatuses(detailTask)"
              :key="nextStatus"
              link
              type="primary"
              :disabled="!canManage"
              @click="changeStatus(detailTask, nextStatus)"
            >{{ taskStatusActionLabel(nextStatus, detailTask) }}</el-button>
          </div>

          <section class="detail-section">
            <div class="section-heading"><h3>任务事实</h3><el-tag>{{ statusLabel(OUTREACH_STATUS_LABELS, detailTask.status) }}</el-tag></div>
            <el-alert v-if="taskProgressNotice(detailTask)" :title="taskProgressNotice(detailTask)" type="warning" :closable="false" show-icon />
            <p class="detail-note">记录来源：{{ recordSourceLabel(detailTask) }} · 时间均为北京时间（UTC+8）</p>
            <div class="detail-facts">
              <div><span>任务编号</span><b>{{ displayValue(detailTask.task_no) }}</b></div>
              <div><span>任务 ID</span><b>{{ displayValue(detailTask.id) }}</b></div>
              <div><span>店铺</span><b>{{ displayValue(detailTask.store_name || detailTask.store) }}</b></div>
              <div><span>商品</span><b>{{ displayValue(detailTask.product_name_snapshot) }}</b></div>
              <div><span>商品 ID</span><b>{{ displayValue(detailTask.external_product_id) }}</b></div>
              <div><span>SKU 前缀</span><b>{{ displayValue(detailTask.sku_prefix) }}</b></div>
              <div><span>优先级</span><b>{{ statusLabel(OUTREACH_PRIORITY_LABELS, detailTask.priority) }}</b></div>
              <div><span>目标进度</span><b>{{ detailProgressLabel }}</b></div>
              <div><span>负责人</span><b>{{ displayValue(taskOwnerNames(detailTask)) }}</b></div>
              <div><span>任务下发人</span><b>{{ displayValue(detailTask.dispatcher_name || detailTask.dispatcher_id) }}</b></div>
              <div><span>开始时间</span><b>{{ formatTaskTime(detailTask.started_at) }}</b></div>
              <div><span>下发时间</span><b>{{ formatTaskTime(detailTask.dispatch_time) }}</b></div>
              <div><span>建联时间</span><b>{{ formatTaskTime(detailTask.outreach_at) }}</b></div>
              <div><span>任务完成时间</span><b>{{ formatTaskTime(detailTask.finalized_at) }}</b></div>
            </div>
            <OutreachCoreMetrics v-if="detailTask.outreach_core" :metrics="detailTask.outreach_core"
                                 :cycle="detailTask.outreach_cycle" :sends="detailTask.send_counts" />
            <OutreachSendCounts v-if="detailTask.send_counts" :sends="detailTask.send_counts" />
            <div class="detail-validation">
              <b>送样记录进度</b>
              <span>{{ sampledInfluencerCount(detailTask) }} / {{ detailTask.target_count || 0 }}</span>
              <el-tag :type="sampleRecordTargetReached(detailTask) ? 'success' : 'info'">{{ sampleRecordTargetReached(detailTask) ? '已达到目标' : '未达到目标' }}</el-tag>
            </div>
            <div class="status-summary"><span v-for="[status, count] in sampleStatusSummaryEntries(detailTask)" :key="status">{{ statusLabel(FULFILLMENT_STATUS_LABELS, status) }} {{ count }}</span></div>
            <div class="detail-note"><span>运营下发要求</span><p>{{ displayValue(detailTask.dispatch_requirements) }}</p></div>
            <div class="detail-note"><span>任务履约反馈</span><p>{{ displayValue(detailTask.notes) }}</p></div>
          </section>

          <section class="detail-section">
            <div class="section-heading">
              <h3>送样信息</h3>
              <div class="section-heading-actions">
                <el-tag>{{ detailSamples.length }}</el-tag>
                <el-button
                  type="primary"
                  :disabled="!canCreateFulfillment || isCancelled(detailTask) || detailTask?.status === 'paused'"
                  @click="createSampleFromDetail"
                >创建送样</el-button>
              </div>
            </div>
            <div v-if="!canViewFulfillment" class="empty-state">当前账号无送样查看权限</div>
            <div v-else-if="detailSamples.length" class="sample-cards">
              <article v-for="sample in detailSamples" :key="sample.id" class="sample-card">
                <div><b>{{ displayValue(sample.fulfillment_no) }}</b><el-tag size="small">{{ statusLabel(FULFILLMENT_STATUS_LABELS, sample.status) }}</el-tag></div>
                <p>样品订单：{{ displayValue(sample.sample_order_no) }}</p>
                <p>达人：{{ displayValue(sampleInfluencerName(sample)) }}　成本：{{ displayValue(sample.calculated_cost) }}　视频匹配：{{ sample.video_match_count || 0 }}</p>
                <p>送样人：{{ displayValue(sampleSenderName(sample)) }}</p>
                <small>创建时间：{{ formatTaskTime(sample.created_at) }}（北京时间）</small>
                <small v-if="publishedEvidenceNotice(sample)">{{ publishedEvidenceNotice(sample) }}</small>
              </article>
            </div>
            <div v-else class="empty-state">暂无送样记录</div>
          </section>
        </template>
        <div v-else class="empty-state">任务详情不可用</div>
      </div>
    </el-drawer>
    </template>
  </section>
</template>

<script setup>
import OutreachSendCounts from './OutreachSendCounts.vue';
import OutreachCrm from './OutreachCrm.vue';
import OutreachMarketplace from './OutreachMarketplace.vue';
import OutreachCoreMetrics from './OutreachCoreMetrics.vue';
import { useDuplicateSampleWarning } from '../../composables/useDuplicateSampleWarning';
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { taskProgressNotice, recordSourceLabel, publishedEvidenceNotice } from './recordEvidence';
import { ElMessage, ElMessageBox } from 'element-plus';
import { useAuthStore } from '../../stores/auth';
import {
  addOutreachTarget,
  createOutreachTask,
  createSampleFulfillment,
  deleteOutreachTarget,
  deleteOutreachTask,
  fetchInfluencerResolve,
  fetchOutreachProgress,
  fetchOutreachTargets,
  fetchOutreachTask,
  fetchOutreachTaskOptions,
  fetchOutreachTasks,
  fetchSampleFulfillments,
  fetchSampleWarehouseOptions,
  formatInfluencerError,
  isInfluencerRequestTimeout,
  FULFILLMENT_STATUS_LABELS,
  matchOutreachProduct,
  OUTREACH_PRIORITY_LABELS,
  OUTREACH_RESULT_LABELS,
  OUTREACH_STATUS_LABELS,
  restoreOutreachTarget,
  restoreOutreachTask,
  resolveOrCreateInfluencerNickname,
  statusLabel,
  updateOutreachStatus,
  updateOutreachTarget,
  updateOutreachTask
} from '../../api/influencers';
import { applyProductCandidate } from './outreachProductMatch';
import { creatorDisplayName, creatorHandleFirst, creatorOptionLabel } from './creatorLabel';
import { fulfillmentCount, outreachProgressLabel, requiresCancellationConfirmation, sampledInfluencerCount, sampleProgressLabel, sampleStatusSummaryEntries } from './outreachTaskState';
import { formatTaskDateTime } from './taskDateTime';
import { collectionRows, collectionTotal, detailData } from '../../utils/businessResponse';

const auth = useAuthStore();
const TASK_REUSE_ENABLED = true;
const rows = ref([]);
const recentRequirements = ref([]);
const priorityTasks = ref({ urgent: [], high: [] });
const priorityLoadError = ref(false);
const priorityPanel = ref(null);
const priorityPage = ref(0);
const priorityRows = computed(() => ['urgent', 'high'].flatMap(priority =>
  priorityTasks.value[priority].map(task => ({ ...task, priority }))));
const priorityPages = computed(() => Math.ceil(priorityRows.value.length / 3));
const visiblePriorities = computed(() => priorityRows.value.slice(priorityPage.value * 3, priorityPage.value * 3 + 3));
watch(priorityPages, count => { if (priorityPage.value >= count) priorityPage.value = 0; });
function turnPriority(delta) {
  const count = priorityPages.value;
  if (count > 1) priorityPage.value = (priorityPage.value + delta + count) % count;
}
let priorityTimer;
function rotatePriorities() {
  const panel = priorityPanel.value;
  if (document.hidden || !panel?.isConnected || panel.matches(':hover') || panel.contains(document.activeElement) ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  turnPriority(1);
}
const activityLoading = ref(false);
const activityError = ref(false);
let activityTimer;
const total = ref(0);
const page = ref(1);
const pageSize = ref(50);
const loading = ref(false);
let listRequest = 0;
const saving = ref(false);
const createVisible = ref(false);
const targetsVisible = ref(false);
const targetLoading = ref(false);
const activeTask = ref(null);
const targets = ref([]);
const deletedTargets = ref([]);
const detailVisible = ref(false);
const detailLoading = ref(false);
const detailTask = ref(null);
const detailProgress = ref(null);
const detailTargets = ref([]);
const detailSamples = ref([]);
const detailSampleTargetId = ref(null);
const detailError = ref('');
const editingTask = ref(null);
const editingTaskTerminal = computed(() => ['completed', 'cancelled'].includes(editingTask.value?.status));
const storeOptions = ref([]);
const bdOptions = ref([]);
const dispatcherOptions = ref([]);
const influencerOptions = ref([]);
const taskOptionsLoaded = ref(false);
const influencerOptionsLoaded = ref(false);
const filters = reactive({ search: '', status: [], store: [], dispatcher: null, normalOnly: false, deletedOnly: false, ordering: '-created_at' });
const displayTargets = computed(() => [...targets.value, ...deletedTargets.value]);
const canManage = computed(() => auth.hasPermission('influencers.outreach.manage'));
const showCrm = ref(false);
const canCreateFulfillment = computed(() => auth.hasPermission('influencers.fulfillment.manage'));
const canViewFulfillment = computed(() => auth.hasPermission('influencers.fulfillment.view'));
const form = reactive({
  task_no: '',
  task_name: '',
  priority: 'normal',
  store: null,
  external_product_id: '',
  sku_prefix: '',
  target_count: 1,
  dispatch_requirements: '',
  owners: [],
  status: 'pending',
  started_at: null,
  finalized_at: null
});
const targetForm = reactive({ influencer: null, notes: '' });
const selectedTargetInfluencer = computed(() => influencerOptions.value.find((item) => String(item.id) === String(targetForm.influencer)) || null);
const matchedStoreIds = ref([]);
const matchedCandidates = ref([]);
const matchedSkuPrefixes = ref([]);
const productMatching = ref(false);
const productMatchHint = ref('');
const productMatchType = ref('info');
const productMatchSeq = ref(0);
const sampleVisible = ref(false);
const sampleSaving = ref(false);
const sampleInfluencerLoading = ref(false);
const sampleInfluencerQuery = ref('');
const sampleRequestKey = ref('');
const sampleContext = ref(null);
const sampleTargetInfluencerId = ref(null);
const sampleWarehouses = ref([]);
const sampleCountry = ref('');
const sampleSkuOptions = ref([]);
const sampleExtraItems = ref([]);
const sampleForm = reactive({
  outreach_task: null,
  outreach_target: null,
  influencer: null,
  store: null,
  external_product_id: '',
  sample_order_no: '',
  notes: '',
  site_code: 'PH',
  requested_sku: '',
  warehouse: null,
  quantity: 1
});
const selectedSampleInfluencer = computed(() => influencerOptions.value.find((item) => String(item.id) === String(sampleForm.influencer)) || null);
const sampleItems = computed(() => [sampleForm, ...sampleExtraItems.value]);
function addSampleItem() {
  sampleExtraItems.value.push({ requested_sku: '', warehouse: sampleWarehouses.value.length === 1 ? sampleWarehouses.value[0].id : null, quantity: 1 });
}
const sampleInfluencerOptions = computed(() => {
  const query = sampleInfluencerQuery.value.toLowerCase();
  if (!query) return influencerOptions.value;
  return influencerOptions.value.filter((item) => influencerOptionLabel(item).toLowerCase().includes(query));
});
const { warning: duplicateSampleWarning } = useDuplicateSampleWarning(sampleVisible, () => selectedSampleInfluencer.value?.id);

const hasValue = (value) => value !== undefined && value !== null && value !== '';
const displayValue = (value) => hasValue(value) ? String(value) : '—';
const formatTaskTime = (value) => formatTaskDateTime(value);
const newRequestKey = () => globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
const sampleInfluencerName = (row) => creatorHandleFirst(row);
const sampleSenderName = (row) => row?.owner_name?.trim() || row?.source_owner_name_snapshot?.trim();
const taskOwnerNames = (row) => (row?.owner_names?.length ? row.owner_names : [row?.owner_name]).filter(hasValue).join('、');

const filterStoreOptions = computed(() => {
  const optionsById = new Map(storeOptions.value.map((store) => [store.id, store]));
  rows.value.forEach((row) => {
    const id = row.store;
    if (hasValue(id) && !optionsById.has(id)) optionsById.set(id, { id, name: row.store_name || id });
  });
  return [...optionsById.values()];
});

const visibleStoreOptions = computed(() => {
  if (!matchedStoreIds.value.length) return storeOptions.value;
  const optionsById = new Map(storeOptions.value.map((store) => [store.id, store]));
  matchedCandidates.value.forEach((candidate) => optionsById.set(candidate.store_id, {
    id: candidate.store_id,
    name: candidate.store_name,
    code: candidate.store_code,
    country_code: candidate.country_code
  }));
  return matchedStoreIds.value.map((storeId) => optionsById.get(storeId)).filter(Boolean);
});

const isTerminal = (row) => ['completed', 'cancelled'].includes(row?.status);
const isCancelled = (row) => row?.status === 'cancelled';
const isTargetTerminal = (row) => ['success', 'rejected', 'no_response', 'blocked'].includes(row?.outreach_result);
const sampleProgressCount = (row) => sampledInfluencerCount(row);
const progress = (row) => row.target_count ? Math.min(100, Math.round(sampleProgressCount(row) * 100 / row.target_count)) : 0;
const sampleRecordTargetReached = (row) => Number(row?.target_count || 0) > 0 && sampledInfluencerCount(row) >= Number(row.target_count);
const progressLabel = (row) => sampleProgressLabel(row);
const priorityTagType = (priority) => ({ urgent: 'danger', high: 'warning', low: 'info', normal: 'success' }[priority] || 'info');
const taskStatusTransitions = {
  pending: ['in_progress', 'paused', 'cancelled'],
  in_progress: ['paused', 'completed', 'cancelled'],
  paused: ['in_progress', 'cancelled'],
  completed: ['in_progress'],
  cancelled: []
};
const taskStatusActionLabel = (status, row) => ({ in_progress: row?.status === 'completed' ? '重新打开任务' : row?.status === 'paused' ? '恢复任务' : '开始任务', paused: '暂停任务', completed: '完成任务', cancelled: '取消任务' }[status] || statusLabel(OUTREACH_STATUS_LABELS, status));
const nextTaskStatuses = (row) => row?.status === 'paused' && row.paused_from_pending
  ? ['pending', 'cancelled'] : taskStatusTransitions[row?.status] || [];
const editableTaskStatuses = computed(() => {
  const current = editingTask.value?.status || 'pending';
  return [current, ...nextTaskStatuses(editingTask.value)].filter((value, index, values) => values.indexOf(value) === index);
});
const rowClassName = () => 'clickable-task-row';

const taskStats = computed(() => {
  const linkedValues = rows.value.map((row) => row.linked_count).filter(hasValue);
  const fulfillmentValues = rows.value
    .map((row) => row.sample_fulfillment_count ?? row.fulfillment_count ?? row.sample_count)
    .filter(hasValue);
  return {
    total: total.value,
    inProgress: rows.value.filter((row) => row.status === 'in_progress').length,
    linked: linkedValues.length ? linkedValues.reduce((sum, value) => sum + Number(value || 0), 0) : '—',
    fulfillments: fulfillmentValues.length ? fulfillmentValues.reduce((sum, value) => sum + Number(value || 0), 0) : '—'
  };
});
const detailProgressLabel = computed(() => {
  return outreachProgressLabel(detailProgress.value, detailTask.value);
});

let loadSeq = 0;
async function loadRecentRequirements() {
  if (activityLoading.value) return;
  activityLoading.value = true;
  activityError.value = false;
  try {
    const response = await fetchOutreachTasks({ recent_requirements: 'true' });
    if (!response.success) throw new Error('Task activity unavailable');
    recentRequirements.value = collectionRows(response.data);
    const grouped = response.data?.priority_tasks;
    priorityLoadError.value = !Array.isArray(grouped?.urgent) || !Array.isArray(grouped?.high);
    priorityTasks.value = {
      urgent: priorityLoadError.value ? [] : grouped.urgent,
      high: priorityLoadError.value ? [] : grouped.high
    };
  } catch {
    recentRequirements.value = [];
    priorityTasks.value = { urgent: [], high: [] };
    activityError.value = true;
  } finally {
    activityLoading.value = false;
  }
}

function onPageSizeChange() {
  page.value = 1;
  load();
}

async function load() {
  const request = ++listRequest;
  loading.value = true;
  const params = { page: page.value, page_size: pageSize.value, ordering: filters.ordering };
  if (filters.search.trim()) params.search = filters.search.trim();
  if (filters.status.length) params.status = filters.status.join(',');
  if (filters.store.length) params.store = filters.store.join(',');
  if (filters.dispatcher) params.dispatcher = filters.dispatcher;
  if (filters.normalOnly) params.normal_only = 'true';
  if (filters.deletedOnly) params.deleted_only = 'true';
  const r = await fetchOutreachTasks(params);
  if (request !== listRequest) return;

  loading.value = false;
  if (r.success) {
    rows.value = collectionRows(r.data);
    total.value = collectionTotal(r.data);
  } else {
    ElMessage.error(formatInfluencerError(r, '任务加载失败'));
  }
}

const taskTable = ref(null);
function onTaskSort({ prop, order }) {
  const ordering = order ? (order === 'descending' ? '-' : '') + prop : '-created_at';
  if (ordering === filters.ordering) return;
  filters.ordering = ordering;
  applyFilters();
}

watch(() => filters.ordering, (ordering) => {
  const prop = ordering.replace(/^-/, '');
  if (prop === 'task_name' || prop === 'external_product_id') {
    taskTable.value?.clearSort();
  } else {
    taskTable.value?.sort(prop, ordering.startsWith('-') ? 'descending' : 'ascending');
  }
});

function applyFilters() {
  page.value = 1;
  load();
}

function resetFilters() {
  Object.assign(filters, { search: '', status: [], store: [], dispatcher: null, normalOnly: false, deletedOnly: false, ordering: '-created_at' });
  applyFilters();
}

function applyTaskOptions(data = {}) {
  storeOptions.value = data.stores || [];
  bdOptions.value = data.bd_users || [];
  dispatcherOptions.value = data.dispatchers || [];
  if (Array.isArray(data.influencers)) {
    influencerOptions.value = data.influencers.filter((influencer) => influencer?.id !== undefined && influencer?.id !== null);
    influencerOptionsLoaded.value = true;
  }
}

async function loadTaskOptions(required = false, includeInfluencers = false) {
  if (taskOptionsLoaded.value && (!includeInfluencers || influencerOptionsLoaded.value)) return true;
  const r = await fetchOutreachTaskOptions({ include_influencers: includeInfluencers ? 'true' : 'false' });
  if (!r.success) {
    if (required) ElMessage.error(formatInfluencerError(r, '店铺、BD 和达人选项加载失败'));
    return false;
  }
  applyTaskOptions(r.data);
  taskOptionsLoaded.value = true;
  return true;
}

function clearProductMatch() {
  matchedStoreIds.value = [];
  matchedCandidates.value = [];
  matchedSkuPrefixes.value = [];
  productMatchHint.value = '';
  productMatchType.value = 'info';
}

async function openCreate(source = null) {
  if (!canManage.value || !await loadTaskOptions(true)) return;
  editingTask.value = null;
  Object.assign(form, {
    task_no: '',
    task_name: source?.task_name || '',
    priority: 'normal',
    store: source?.store ?? null,
    external_product_id: source?.external_product_id || '',
    sku_prefix: source?.sku_prefix || '',
    target_count: 1,
    dispatch_requirements: source?.dispatch_requirements || '',
    owners: source?.owners?.length ? [...source.owners] : (hasValue(source?.owner) ? [source.owner] : []),
    status: 'pending',
    started_at: null,
    finalized_at: null
  });
  clearProductMatch();
  createVisible.value = true;
}

function openReuse(row) {
  if (!row || row.is_deleted) return;
  return openCreate(row);
}

async function openEdit(row) {
  if (!canManage.value || row.is_deleted) return;
  if (!await loadTaskOptions(true)) return;
  editingTask.value = { ...row };
  Object.assign(form, {
    task_no: row.task_no || '',
    task_name: row.task_name || '',
    priority: row.priority || 'normal',
    store: row.store ?? null,
    external_product_id: row.external_product_id || '',
    sku_prefix: row.sku_prefix || '',
    target_count: row.target_count ?? 0,
    dispatch_requirements: row.dispatch_requirements || '',
    owners: row.owners?.length ? [...row.owners] : (hasValue(row.owner) ? [row.owner] : []),
    status: row.status || 'pending',
    started_at: row.started_at || null,
    finalized_at: row.finalized_at || null
  });
  clearProductMatch();
  createVisible.value = true;
}

function clearTaskDraft() {
  editingTask.value = null;
}

function selectMatchedStore(storeId) {
  const candidate = matchedCandidates.value.find((item) => String(item.store_id) === String(storeId));
  matchedSkuPrefixes.value = applyProductCandidate(form, candidate);
}

async function matchProduct() {
  const productId = form.external_product_id.trim();
  const requestSeq = ++productMatchSeq.value;
  form.store = null;
  form.sku_prefix = '';
  matchedStoreIds.value = [];
  matchedCandidates.value = [];
  matchedSkuPrefixes.value = [];
  if (!productId) {
    productMatchHint.value = '';
    return;
  }
  productMatching.value = true;
  const r = await matchOutreachProduct(productId);
  if (requestSeq !== productMatchSeq.value || productId !== form.external_product_id.trim()) return;
  productMatching.value = false;
  if (!r.success) {
    productMatchType.value = 'error';
    productMatchHint.value = formatInfluencerError(r, '商品匹配失败');
    return;
  }
  const candidates = r.data?.candidates || [];
  matchedCandidates.value = candidates;
  matchedStoreIds.value = candidates.map((item) => item.store_id);
  if (!candidates.length) {
    productMatchType.value = 'warning';
    productMatchHint.value = '商品数据未匹配，不影响创建；请手动选择店铺，SKU 前缀可填写或留空';
    return;
  }
  if (r.data?.unique) {
    const candidate = candidates[0];
    form.store = candidate.store_id;
    selectMatchedStore(candidate.store_id);
    productMatchType.value = 'success';
    productMatchHint.value = `已匹配店铺：${candidate.store_name}${candidate.sku_prefixes?.length ? `，SKU 前缀：${candidate.sku_prefixes.join(',')}` : '，未找到 SKU 前缀'}`;
    return;
  }
  productMatchType.value = 'warning';
  productMatchHint.value = `匹配到 ${candidates.length}${r.data?.truncated ? '+' : ''} 家店铺，请选择正确店铺`;
}

async function submit() {
  if (editingTask.value) return submitEdit();
  if (!form.task_name || !form.store || !form.owners.length) return ElMessage.warning('请填写必填字段');
  saving.value = true;
  const {
    task_no: ignoredTaskNo,
    status: ignoredStatus,
    started_at: ignoredStartedAt,
    finalized_at: ignoredFinalizedAt,
    ...payload
  } = form;
  const r = await createOutreachTask(payload);
  saving.value = false;
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  createVisible.value = false;
  ElMessage.success('任务已创建');
  void loadRecentRequirements();
  load();
}

async function submitEdit() {
  if (!form.task_no.trim()) return ElMessage.warning('请填写任务编号');
  if (!editingTaskTerminal.value && (!form.task_name || !form.store || !form.owners.length)) return ElMessage.warning('请填写必填字段');
  if (requiresCancellationConfirmation(editingTask.value?.status, form.status)) {
    try {
      await ElMessageBox.confirm('取消后不可恢复，确认取消该任务吗？', '确认取消', { type: 'warning' });
    } catch {
      return;
    }
  }
  saving.value = true;
  let payload = editingTaskTerminal.value ? { task_no: form.task_no.trim() } : {
    task_no: form.task_no.trim(),
    task_name: form.task_name,
    priority: form.priority,
    store: form.store,
    external_product_id: form.external_product_id,
    sku_prefix: form.sku_prefix,
    target_count: form.target_count,
    dispatch_requirements: form.dispatch_requirements,
    owners: form.owners,
    status: form.status
  };
  if (editingTaskTerminal.value && form.status !== editingTask.value.status) {
    payload.status = form.status;
    if (payload.task_no === (editingTask.value.task_no || '').trim()) delete payload.task_no;
  }
  if (!editingTaskTerminal.value) {
    const row = editingTask.value;
    const original = {
      task_no: (row.task_no || '').trim(), task_name: row.task_name || '',
      priority: row.priority || 'normal', store: row.store ?? null,
      external_product_id: row.external_product_id || '', sku_prefix: row.sku_prefix || '',
      target_count: row.target_count ?? 0,
      owners: row.owners?.length ? row.owners : (hasValue(row.owner) ? [row.owner] : []),
      status: row.status || 'pending'
    };
    payload = Object.fromEntries(Object.entries(payload).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(original[key])));
    if (!Object.keys(payload).length) {
      saving.value = false;
      createVisible.value = false;
      return;
    }
  }
  const r = await updateOutreachTask(editingTask.value.id, payload, editingTask.value.version);
  saving.value = false;
  if (!r.success) {
    ElMessage.error(formatInfluencerError(r));
    if (r.http_status === 409 || r.code === 'STATE_CONFLICT' || r.code === 'CONFLICT') await load();
    return;
  }
  const updated = detailData(r.data);
  if (detailTask.value?.id === editingTask.value.id) detailTask.value = { ...detailTask.value, ...updated };
  createVisible.value = false;
  ElMessage.success('任务已修改');
  void loadRecentRequirements();
  await load();
  if (detailTask.value?.id === updated.id) await loadDetailData(detailTask.value, false);
}

async function changeStatus(row, status) {
  if (!nextTaskStatuses(row).includes(status)) return;
  if (status === 'cancelled') {
    try {
      await ElMessageBox.confirm('取消后不可恢复，确认取消该任务吗？', '确认取消', { type: 'warning' });
    } catch {
      return;
    }
  }
  const r = await updateOutreachStatus(row.id, status, row.version);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  Object.assign(row, detailData(r.data));
  ElMessage.success('任务状态已更新');
  void loadRecentRequirements();
  await load();
  if (detailTask.value?.id === row.id) {
    detailTask.value = { ...detailTask.value, ...row };
    await loadDetailData(detailTask.value, false);
  }
}

async function openDetail(row) {
  if (!row?.id) return;
  detailVisible.value = true;
  detailTask.value = { ...row };
  detailProgress.value = null;
  detailSamples.value = [];
  detailError.value = '';
  await loadDetailData(row);
}

let detailLoadSequence = 0;

async function loadDetailData(task, showLoading = true) {
  if (!task?.id) return;
  const sequence = ++detailLoadSequence;
  const taskId = task.id;
  if (showLoading) detailLoading.value = true;
  const sampleRequest = canViewFulfillment.value && task.id
    ? fetchSampleFulfillments({ outreach_task: task.id, page: 1, page_size: 100 })
    : Promise.resolve(null);
  const [taskResponse, progressResponse, sampleResponse] = await Promise.all([
    fetchOutreachTask(taskId, { include_deleted: task.is_deleted ? 'true' : undefined }),
    fetchOutreachProgress(taskId),
    sampleRequest
  ]);
  if (sequence !== detailLoadSequence || detailTask.value?.id !== taskId) return;
  const failures = [];
  if (taskResponse?.success) detailTask.value = { ...detailTask.value, ...detailData(taskResponse.data) };
  else failures.push('任务事实加载失败');
  if (progressResponse?.success) detailProgress.value = detailData(progressResponse.data);
  else failures.push('进度加载失败');
  if (sampleResponse?.success) {
    detailSamples.value = collectionRows(sampleResponse.data);
  } else if (canViewFulfillment.value) {
    failures.push('送样信息加载失败');
  }
  detailError.value = failures.join('；');
  detailLoading.value = false;
}

async function removeTask(row) {
  if (!canManage.value || !row?.id || row.is_deleted) return;
  try {
    await ElMessageBox.confirm(`确认删除任务“${displayValue(row.task_no)}”吗？全部关联送样记录也会级联删除，后端保留软删除记录。`, '确认删除任务及关联送样', { type: 'warning' });
  } catch {
    return;
  }
  const r = await deleteOutreachTask(row.id, row.version);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  const deletedSampleCount = Number(r.data?.deleted_sample_count || 0);
  ElMessage.success(`任务及 ${deletedSampleCount} 条关联送样已删除`);
  void loadRecentRequirements();
  if (detailTask.value?.id === row.id) {
    detailVisible.value = false;
    detailTask.value = null;
  }
  await load();
}

async function restoreTask(row) {
  if (!canManage.value || !row?.id || !row.is_deleted) return;
  const r = await restoreOutreachTask(row.id, row.version);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  ElMessage.success('任务已恢复');
  void loadRecentRequirements();
  await load();
}

async function openTargets(row) {
  activeTask.value = row;
  targetsVisible.value = true;
  deletedTargets.value = [];
  Object.assign(targetForm, { influencer: null, notes: '' });
  await loadTaskOptions(false, true);
  await loadTargets();
}

async function loadTargets() {
  if (!activeTask.value?.id) return;
  targetLoading.value = true;
  const r = await fetchOutreachTargets(activeTask.value.id, { page: 1, page_size: 100 });
  targetLoading.value = false;
  targets.value = r.success ? collectionRows(r.data) : [];
  if (!r.success) ElMessage.error(formatInfluencerError(r));
  if (detailTask.value?.id === activeTask.value.id && r.success) detailTargets.value = [...targets.value];
}

async function refreshActiveTask() {
  const activeId = activeTask.value?.id || detailTask.value?.id;
  await load();
  const fresh = rows.value.find((item) => item.id === activeId);
  if (activeTask.value?.id === activeId && fresh) activeTask.value = fresh;
  if (detailTask.value?.id === activeId) {
    detailTask.value = { ...detailTask.value, ...(fresh || {}) };
    await loadDetailData(detailTask.value, false);
  }
}

function influencerOptionLabel(influencer) {
  return creatorOptionLabel(influencer);
}

function targetDisplayName(row) {
  return creatorHandleFirst(row);
}

function targetAccount(row) {
  const displayName = creatorDisplayName(row);
  const account = [displayName !== '—' ? displayName : '', row.influencer_platform].filter(Boolean).join(' · ');
  return account || (row.influencer ? `ID ${row.influencer}` : '—');
}

function ensureSampleInfluencer(task, target) {
  const influencerId = target?.influencer ?? task?.influencer ?? null;
  if (influencerId === null || influencerId === undefined) return null;
  if (!influencerOptions.value.some((item) => String(item.id) === String(influencerId))) {
    influencerOptions.value = [{
      id: influencerId,
      name: target?.influencer_name || task?.influencer_name || `达人 ${influencerId}`,
      display_name: target?.influencer_display_name || task?.influencer_display_name || target?.influencer_name || task?.influencer_name || '',
      handle: target?.influencer_handle || task?.influencer_handle || '',
      code: target?.influencer_code || task?.influencer_code || '',
      platform: target?.influencer_platform || task?.influencer_platform || ''
    }, ...influencerOptions.value];
  }
  return influencerId;
}

async function refreshSampleInfluencer(id) {
  const selected = influencerOptions.value.find((item) => String(item.id) === String(id));
  const account = String(selected?.handle || '').trim().replace(/^@+/, '');
  if (!account) return;
  const response = await fetchInfluencerResolve(account);
  if (!response.success) return;
  const candidates = response.data?.candidates || response.data?.results || [];
  const canonicalAccount = account.toLowerCase();
  const resolved = candidates.find((item) => String(item.id) === String(id))
    || candidates.find((item) => String(item.handle || '').trim().replace(/^@+/, '').toLowerCase() === canonicalAccount);
  if (resolved) {
    influencerOptions.value = influencerOptions.value.map((item) => (
      String(item.id) === String(id)
        ? {
            ...item,
            is_blacklisted: resolved.is_blacklisted,
            open_sample_statuses: resolved.open_sample_statuses || []
          }
        : item
    ));
  }
}

async function resolveSelectedSampleInfluencer() {
  const selected = selectedSampleInfluencer.value;
  if (selected) {
    await refreshSampleInfluencer(selected.id);
    return selectedSampleInfluencer.value;
  }
  const nickname = String(sampleForm.influencer || '').trim();
  if (!nickname) return null;
  sampleInfluencerLoading.value = true;
  const response = await resolveOrCreateInfluencerNickname(nickname, sampleRequestKey.value, sampleForm.store);
  sampleInfluencerLoading.value = false;
  if (!response.success) {
    ElMessage.error(formatInfluencerError(response, '达人昵称保存失败'));
    return null;
  }
  const resolved = response.data;
  influencerOptions.value = [
    resolved,
    ...influencerOptions.value.filter((item) => String(item.id) !== String(resolved.id))
  ];
  sampleForm.influencer = resolved.id;
  if (resolved.created) ElMessage.success('已按昵称建立达人档案，达人 ID 可后续补录');
  return resolved;
}

function filterSampleInfluencers(query) {
  sampleInfluencerQuery.value = String(query || '').trim();
}

async function openSampleCreate(task, target = null) {
  if (!task?.id || !canCreateFulfillment.value || isCancelled(task) || task.status === 'paused') return;
  if (target && (!target.id || target.is_deleted)) return;
  if (!await loadTaskOptions(true, false)) return;
  const store = storeOptions.value.find((item) => String(item.id) === String(task.store));
  sampleWarehouses.value = [];
  const options = await fetchSampleWarehouseOptions({ store: task.store, product_id: task.external_product_id || '' });
  if (!options.success) return ElMessage.error(formatInfluencerError(options, '发货仓库加载失败，请重试'));
  const country = String(options.data?.store?.country_code ?? store?.country_code ?? task.store_country_code ?? '').trim().toUpperCase();
  sampleCountry.value = country;
  sampleSkuOptions.value = options.data?.product?.skus || [];
  sampleExtraItems.value = [];
  sampleWarehouses.value = (options.data?.warehouses || []).filter((warehouse) => country && String(warehouse.country_code || '').trim().toUpperCase() === country);
  sampleContext.value = {
    ...task,
    store_name: task.store_name || store?.name || task.store,
    product_name_snapshot: options.data?.product?.product_name || task.product_name_snapshot || task.task_name || ''
  };
  Object.assign(sampleForm, {
    outreach_task: task.id,
    outreach_target: target?.id || null,
    influencer: ensureSampleInfluencer(task, target),
    store: task.store ?? null,
    external_product_id: task.external_product_id || '',
    sample_order_no: '',
    notes: '',
    site_code: country,
    requested_sku: sampleSkuOptions.value.length === 1 ? sampleSkuOptions.value[0] : '',
    warehouse: sampleWarehouses.value.length === 1 ? sampleWarehouses.value[0].id : null,
    quantity: 1
  });
  sampleTargetInfluencerId.value = target?.influencer ?? null;
  sampleInfluencerQuery.value = '';
  await refreshSampleInfluencer(sampleForm.influencer);
  sampleRequestKey.value = newRequestKey();
  sampleVisible.value = true;
}

function openSampleFulfillment(row) {
  if (!activeTask.value || !row?.id) return;
  return openSampleCreate(activeTask.value, row);
}

function createSampleFromDetail() {
  return openSampleCreate(detailTask.value);
}

async function submitSample() {
  if (!canCreateFulfillment.value) return;
  if (!sampleForm.outreach_task || !sampleForm.store) {
    return ElMessage.warning('当前建联任务缺少店铺，不能创建送样');
  }
  if (!sampleForm.influencer && sampleInfluencerQuery.value) {
    sampleForm.influencer = sampleInfluencerQuery.value;
  }
  if (!sampleForm.influencer) {
    return ElMessage.warning('请先选择送样达人');
  }
  if (sampleItems.value.some((item) => !item.warehouse)) return ElMessage.warning('请选择该SKU的发货仓库');
  if (sampleItems.value.some((item) => !sampleWarehouses.value.some((warehouse) => String(warehouse.id) === String(item.warehouse)))) {
    return ElMessage.warning('请选择店铺同国且有权限的发货仓库');
  }
  const resolvedInfluencer = await resolveSelectedSampleInfluencer();
  if (!resolvedInfluencer) return;
  if (selectedSampleInfluencer.value?.is_blacklisted) return ElMessage.error('该达人在黑名单中，不能创建送样');
  const siteCode = String(sampleForm.site_code || '').trim().toUpperCase();
  if (!siteCode || sampleItems.value.some((item) => !Number.isInteger(Number(item.quantity)) || Number(item.quantity) < 1)) {
    return ElMessage.warning('请确认店铺国家并填写有效数量');
  }
  sampleSaving.value = true;
  const payload = {
    outreach_task: sampleForm.outreach_task,
    ...(sampleForm.outreach_target && String(sampleTargetInfluencerId.value) === String(sampleForm.influencer)
      ? { outreach_target: sampleForm.outreach_target }
      : {}),
    influencer: sampleForm.influencer,
    store: sampleForm.store,
    external_product_id: sampleForm.external_product_id,
    sample_order_no: sampleForm.sample_order_no,
    notes: sampleForm.notes,
    link_type: 'DRJL',
    items: sampleItems.value.map((item) => ({
      site_code: siteCode,
      requested_sku: String(item.requested_sku || '').trim() || null,
      warehouse: item.warehouse,
      quantity: Number(item.quantity),
      external_product_id: sampleForm.external_product_id
    }))
  };
  const response = await createSampleFulfillment(payload, sampleRequestKey.value);
  sampleSaving.value = false;
  if (!response.success) {
    if (isInfluencerRequestTimeout(response)) {
      return ElMessage.warning('提交响应超时，结果暂不确定。请先核对送样记录；如重试，请保留当前表单以沿用本次请求编号。');
    }
    return ElMessage.error(formatInfluencerError(response, '送样创建失败'));
  }
  const createdStatus = response.data?.status;
  if (['pending', 'shipped', 'overdue'].includes(createdStatus)) {
    influencerOptions.value = influencerOptions.value.map((item) => {
      if (String(item.id) !== String(sampleForm.influencer)) return item;
      const statuses = new Set(item.open_sample_statuses || []);
      statuses.add(createdStatus);
      return { ...item, open_sample_statuses: ['pending', 'shipped', 'overdue'].filter((status) => statuses.has(status)) };
    });
  }
  sampleVisible.value = false;
  sampleRequestKey.value = '';
  ElMessage.success('送样已创建');
  await load();
  if (detailTask.value?.id === sampleForm.outreach_task) await loadDetailData(detailTask.value, false);
}

async function addTarget() {
  if (!targetForm.influencer) return ElMessage.warning('请选择达人');
  if (selectedTargetInfluencer.value?.is_blacklisted) return ElMessage.error('该达人在黑名单中，不能关联');
  const r = await addOutreachTarget(activeTask.value.id, targetForm.influencer, undefined, targetForm.notes);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  Object.assign(targetForm, { influencer: null, notes: '' });
  ElMessage.success('达人已关联');
  await loadTargets();
  await refreshActiveTask();
}

async function searchTargetInfluencers(search) {
  const response = await fetchInfluencerResolve(String(search || '').trim());
  if (!response.success) return ElMessage.error(formatInfluencerError(response, '达人账号搜索失败'));
  influencerOptions.value = response.data?.candidates || response.data?.results || [];
}

async function resolveSelectedTargetInfluencer(id) {
  const selected = influencerOptions.value.find((item) => String(item.id) === String(id));
  if (!selected) return;
  const account = String(selected.handle || '').trim().replace(/^@+/, '');
  if (!account) return;
  const response = await fetchInfluencerResolve(account);
  if (!response.success) return;
  const resolved = (response.data?.candidates || response.data?.results || []).find((item) => String(item.id) === String(id));
  if (resolved) influencerOptions.value = influencerOptions.value.map((item) => String(item.id) === String(id) ? resolved : item);
}

async function updateResult(row) {
  const r = await updateOutreachTarget(activeTask.value.id, row.id, { outreach_result: row.outreach_result }, row.version);
  if (!r.success) {
    ElMessage.error(formatInfluencerError(r));
    return loadTargets();
  }
  Object.assign(row, detailData(r.data));
  await refreshActiveTask();
}

async function removeTarget(row) {
  const r = await deleteOutreachTarget(activeTask.value.id, row.id, row.version);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  const deleted = { ...row, ...detailData(r.data), is_deleted: true };
  deletedTargets.value.push(deleted);
  targets.value = targets.value.filter((item) => item.id !== row.id);
  ElMessage.success('关联达人已删除');
  await refreshActiveTask();
}

async function restoreTarget(row) {
  const r = await restoreOutreachTarget(activeTask.value.id, row, row.version);
  if (!r.success) return ElMessage.error(formatInfluencerError(r));
  deletedTargets.value = deletedTargets.value.filter((item) => item.id !== row.id);
  targets.value.push(detailData(r.data));
  ElMessage.success('关联达人已恢复');
  await refreshActiveTask();
}

onMounted(async () => {
  priorityTimer = window.setInterval(rotatePriorities, 5000);
  void loadRecentRequirements();
  activityTimer = window.setInterval(() => {
    if (!document.hidden) void loadRecentRequirements();
  }, 60_000);
  await load();
  await loadTaskOptions();
});
onUnmounted(() => {
  window.clearInterval(activityTimer);
  window.clearInterval(priorityTimer);
});
</script>

<style scoped>
.creator-page { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; }
.creator-page .page-hero { display: flex; justify-content: space-between; align-items: end; padding: 24px; border-radius: 16px; background: linear-gradient(120deg, #0b5345, #167d68); color: #fff; }
.page-hero h1 { margin: 6px 0; }
.page-hero p { margin: 0; opacity: .82; }
.creator-page small, .target-card small, .sample-card small { display: block; color: #84909c; font-size: 12px; }
.overview { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); gap: 12px; }
.activity-board { min-width: 0; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 12px; }
.metrics { display: grid; grid-template-columns: repeat(4, 1fr); border: 1px solid #e5e7eb; border-radius: 12px; background: #fff; overflow: hidden; }
.metrics div { padding: 15px 18px; border-right: 1px solid #e5e7eb; }
.metrics div:last-child { border: 0; }
.metrics span, .metrics strong { display: block; }
.metrics span { color: #84909c; font-size: 12px; }
.metrics strong { margin-top: 5px; color: #1f2937; font-size: 24px; }
.metrics-note { margin: 0; color: #64748b; font-size: 12px; }
.activity { min-width: 0; border: 1px solid #e5e7eb; border-radius: 12px; padding: 10px 14px; background: #fff; }
.activity-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.activity-heading h2 { margin: 0; font-size: 14px; color: #14594c; }
.activity-list { margin: 4px 0 0; padding: 0; list-style: none; }
.priority-pager { display:flex; align-items:center; gap:8px; font-size:12px; color:#64748b; }
.priority-pager button { background:#f5f8fc; color:#2459cf; border:1px solid #dce5ef; border-radius:5px; cursor:pointer; width:26px; height:24px; font-size:18px; line-height:1; }
.priority-slides { min-height:84px; }
@media (prefers-reduced-motion: no-preference) {
  .priority-slides { animation: priority-in .24s ease-out; }
  @keyframes priority-in { from { opacity:0; transform:translateY(6px); } }
}
.priority-task { display: flex; align-items: center; gap: 8px; min-height:28px; color: #334155; font-size: 12px; }
.priority-task strong { flex-shrink: 0; font-variant-numeric: tabular-nums; }
.priority-name { min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.activity-message { margin: 8px 0; font-size: 12px; color: #64748b; }
.activity-row { display: flex; align-items: center; gap: 8px; width: 100%; padding: 5px 3px; border: 0; border-radius: 5px; background: transparent; color: #334155; text-align: left; font: inherit; font-size: 12px; cursor: pointer; }
.activity-row:hover, .activity-row:focus-visible { background: #f0f7f4; }
.activity-row strong, .activity-row time { flex-shrink: 0; }
.activity-row time { color: #64748b; }
.activity-requirement { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 1050px) {
  .overview { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 620px) {
  .activity-board { grid-template-columns: minmax(0, 1fr); }
  .activity-row { flex-wrap: wrap; }
  .activity-requirement { order: 1; flex-basis: 100%; white-space: normal; overflow-wrap: anywhere; }
}
.toolbar { display: flex; flex-wrap: nowrap; align-items: center; gap: 10px; margin-bottom: 16px; overflow-x: auto; }
.toolbar .el-input { flex: 1 1 420px; min-width: 280px; }
.toolbar .el-select { flex: 0 0 140px; width: 140px; }
.toolbar .sort-select { flex-basis: 220px; width: 220px; }
.toolbar .el-checkbox, .toolbar .el-button { flex: 0 0 auto; }
.target-bar { display: flex; gap: 10px; margin-bottom: 14px; }
.target-bar .el-input, .target-bar .el-select { max-width: 320px; flex: 1; }
.el-pagination { margin-top: 16px; justify-content: flex-end; }
.clickable-task-row { cursor: pointer; }
.drawer-body { min-height: 100%; padding: 4px 2px 22px; }
.drawer-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; padding-bottom: 18px; border-bottom: 1px solid #eef0f3; }
.drawer-kicker { color: #167d68; font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.drawer-head h2 { margin: 6px 0 4px; color: #1f2937; font-size: 22px; }
.drawer-head p { margin: 0; color: #84909c; font-size: 12px; }
.drawer-alert { margin-top: 16px; }
.drawer-actions { display: flex; flex-wrap: wrap; gap: 6px; padding: 16px 0; border-bottom: 1px solid #eef0f3; }
.detail-section { padding: 18px 0; border-bottom: 1px solid #eef0f3; }
.section-heading { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 14px; }
.section-heading h3 { margin: 0; color: #1f2937; font-size: 16px; }
.section-heading-actions { display: flex; align-items: center; gap: 8px; }
.detail-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.detail-facts div, .detail-note { min-width: 0; }
.detail-facts span, .detail-note > span { display: block; margin-bottom: 4px; color: #84909c; font-size: 12px; }
.detail-facts b { display: block; overflow-wrap: anywhere; color: #1f2937; font-size: 13px; font-weight: 600; }
.detail-note { margin-top: 15px; padding-top: 14px; border-top: 1px dashed #e5e7eb; }
.detail-note p { margin: 0; color: #374151; line-height: 1.6; white-space: pre-wrap; overflow-wrap: anywhere; }
.detail-validation { display: flex; align-items: center; gap: 10px; margin-top: 16px; padding: 12px; border-radius: 8px; background: #f5faf7; color: #374151; }
.status-summary { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; color: #84909c; font-size: 12px; }
.status-summary span { padding: 4px 7px; border: 1px solid #e5e7eb; border-radius: 999px; background: #fff; }
.blacklist-alert { margin-bottom: 10px; }
.target-cards, .sample-cards { display: grid; gap: 10px; }
.target-card, .sample-card { padding: 12px; border: 1px solid #e5e7eb; border-radius: 10px; background: #fafcfb; }
.target-card > div { display: flex; justify-content: space-between; gap: 8px; }
.target-card p, .sample-card p { margin: 8px 0 0; color: #4b5563; font-size: 12px; }
.target-card .el-button { margin-top: 7px; padding-left: 0; }
.sample-card > div { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.sample-create-row { display: flex; gap: 8px; margin-bottom: 12px; }
.sample-create-row .el-select { flex: 1; }
.empty-state { padding: 16px 0; color: #84909c; font-size: 13px; text-align: center; }
@media (max-width: 800px) {
  .creator-page .page-hero, .target-bar { align-items: stretch; flex-direction: column; }
  .metrics { grid-template-columns: 1fr 1fr; }
  .toolbar { flex-wrap: wrap; overflow-x: visible; }
  .toolbar .el-input, .toolbar .el-select { flex: 1 1 100%; width: 100%; min-width: 100%; }
  .target-bar .el-input, .target-bar .el-select { max-width: none; }
  .detail-facts { grid-template-columns: 1fr; }
  .sample-create-row { flex-direction: column; }
}
</style>
