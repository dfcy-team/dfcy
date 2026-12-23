<template>
  <AppPage class="registration-page" :title="title" :subtitle="subtitle" capability="内部登记">
    <template #action><el-button :disabled="busy" :type="trash ? 'primary' : ''" plain @click="toggleTrash">{{ trash ? '返回正常记录' : '已删除记录' }}</el-button><el-button v-if="can('import') && !trash" @click="historyVisible = true">导入记录</el-button><el-button v-if="kind !== 'promotion' && can('import') && !trash" @click="importVisible = true">批量登记</el-button><el-button v-if="can('export')" :disabled="busy || count === null" @click="exportRecords">导出筛选结果</el-button><el-button v-if="kind === 'promotion' && can('import') && can('create') && !trash" :disabled="busy" @click="newRecord(true)">导入登记</el-button><el-button v-if="can('create') && !trash" type="primary" :disabled="busy" @click="newRecord()">{{ kind === 'promotion' ? '批量登记' : '新建登记' }}</el-button></template>
    <el-alert v-if="trash" title="已删除记录：仅从正常列表移除，原登记、凭证和操作历史均保留。恢复换货登记时会重新校验当前订单及商品明细。" type="info" :closable="false" show-icon />
    <div class="metrics" :class="{ 'promotion-metrics': kind === 'promotion' }" aria-label="筛选结果统计"><div><span>登记总数</span><strong>{{ count ?? '—' }}</strong><small>当前筛选范围</small></div><div v-if="kind !== 'promotion'"><span>草稿</span><strong>{{ count === null ? '—' : summary.draft || 0 }}</strong><small>尚未提交或确认</small></div><div><span>{{ kind === 'exchange' ? '待审批／待更新' : statuses.registered }}</span><strong>{{ count === null ? '—' : kind === 'exchange' ? (summary.pending || 0) + (summary.pending_update || 0) : summary.registered || 0 }}</strong><small>{{ kind === 'exchange' ? '不代表明细已更新' : kind === 'promotion' ? '登记后直接生效' : '已确认实际付款' }}</small></div><div><span>{{ kind === 'exchange' ? '更新异常' : '已作废' }}</span><strong>{{ count === null ? '—' : summary[kind === 'exchange' ? 'update_failed' : 'void'] || 0 }}</strong><small>{{ kind === 'exchange' ? '需要核对并重试' : '保留原登记历史' }}</small></div>
      <template v-if="kind === 'promotion'">
        <div><span>待关联</span><strong>{{ summary.unlinked ?? '—' }}</strong><small>已登记中未关联原单</small></div>
        <div><span>人民币总支出</span><strong>{{ summary.total_cny == null ? '—' : '¥' + Number(summary.total_cny).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}</strong><small>仅计有效登记，含待关联</small></div>
      </template>
    </div>
    <section class="workspace-card" aria-label="登记列表">
      <form class="toolbar" aria-label="登记筛选" @submit.prevent="queryRecords">
        <el-input v-model="filters.order_number" clearable placeholder="输入完整平台订单号" aria-label="订单号筛选" />
        <el-select v-model="filters.store_id" filterable remote :remote-method="searchFilterStores" clearable placeholder="全部可见店铺" aria-label="店铺筛选"><el-option v-for="store in filterStores" :key="store.id" :label="`${store.code} · ${store.name}`" :value="store.id" /></el-select>
        <el-select v-model="filters.status" clearable placeholder="全部状态" aria-label="状态筛选"><el-option v-for="value in availableStatuses" :key="value" :label="statuses[value]" :value="value" /></el-select>
        <el-select v-if="kind === 'gcash'" v-model="filters.type" clearable placeholder="全部类型" aria-label="类型筛选"><el-option label="退款" value="refund" /><el-option label="其他" value="other" /></el-select>
        <el-date-picker v-model="dateRange" type="daterange" value-format="YYYY-MM-DD" start-placeholder="登记开始日期" end-placeholder="结束日期" range-separator="至" aria-label="登记日期范围（中国时间）" />
        <el-button type="primary" native-type="submit" :loading="busy">查询</el-button><el-button :disabled="busy" @click="resetFilters">重置</el-button><el-button :loading="busy" @click="load">刷新</el-button>
      </form>
      <div class="list-context"><span>{{ trash ? '已删除记录 · 统计按删除前状态展示' : '仅展示当前权限范围' }} · 日期按中国时间筛选</span><el-tag v-if="batchId" closable @close="clearBatch">导入批次 #{{ batchId }}</el-tag><el-button v-if="!trash && (kind !== 'promotion') && can('edit')" type="danger" plain :disabled="busy || !selectedIds.length" @click="beginBatchDelete">批量删除草稿（{{ selectedIds.length }}）</el-button><el-button v-if="!trash && kind === 'exchange' && can('submit')" :disabled="busy || !selectedIds.length || !submitSelectionAllowed" title="仅可提交本人待处理的换货登记" @click="batchSubmit">提交所选草稿审批（{{ selectedIds.length }}）</el-button></div>
      <el-alert v-if="listError" :title="listError" type="error" show-icon :closable="false" /><el-alert v-if="feedback && !editing" :title="feedback" type="success" :closable="false" />
      <el-table v-loading="busy" :data="rows" row-key="id" :empty-text="listError ? '登记读取失败，请点击刷新重试。' : trash ? '当前筛选范围暂无已删除记录。' : kind === 'promotion' ? Object.keys(params()).length ? '没有符合筛选条件的推广支出。' : '暂无推广支出。' : '暂无登记，可新建业务记录或按模板导入草稿。'" @row-click="row => open(row)" @selection-change="selection => selectedIds = selection.map(row => row.id)">
        <el-table-column v-if="!trash && (kind !== 'promotion') && (can('edit') || (kind === 'exchange' && can('submit')))" type="selection" :selectable="selectableRow" width="45" />
        <el-table-column label="登记／订单" min-width="205" fixed="left"><template #default="{ row }"><b>#{{ row.id }} · {{ row.order_number || '其他付款' }}</b><el-tag v-if="kind === 'promotion' && row.status === 'registered'" size="small" type="info">{{ row.order_id ? '已关联' : '待关联' }}</el-tag><small>{{ row.store_code || '' }} · {{ row.store }}</small></template></el-table-column>
        <el-table-column v-if="kind === 'exchange'" label="商品调整" min-width="210"><template #default="{ row }"><b>{{ changeSummary(row.payload.changes) }}</b><small>{{ row.payload.reason }}</small></template></el-table-column>
        <template v-if="kind === 'promotion'"><el-table-column label="费用归属日" width="120"><template #default="{ row }">{{ row.payload.expense_date || row.payload.rate_date || '—' }}</template></el-table-column><el-table-column label="支出（元）" width="115" align="right"><template #default="{ row }">{{ row.payload.cost_cny || '—' }}</template></el-table-column><el-table-column label="登记实付" min-width="130" align="right"><template #default="{ row }">{{ row.payload.order_amount }} {{ row.payload.currency }}</template></el-table-column><el-table-column label="推广服务费／汇率" min-width="160" align="right"><template #default="{ row }"><b>{{ row.payload.fee_amount }} {{ row.payload.fee_currency }}</b><small>汇率 {{ row.payload.exchange_rate }}</small></template></el-table-column></template>
        <el-table-column v-if="kind !== 'exchange'" :label="kind === 'gcash' ? '实际付款金额' : '登记整单成本'" min-width="145" align="right"><template #default="{ row }"><b class="numeric">{{ row.payload.cost || row.payload.amount || '—' }} {{ row.payload.currency || '' }}</b><small v-if="kind === 'gcash'">{{ row.payload.type === 'refund' ? '退款' : '其他付款' }}</small></template></el-table-column>
        <el-table-column v-if="kind === 'gcash'" label="付款日期" min-width="120"><template #default="{ row }">{{ row.payload.paid_at }}</template></el-table-column>
        <el-table-column label="状态" min-width="160"><template #default="{ row }"><el-tag :type="statusType(row.status)" size="small">{{ statuses[row.status] || row.status }}</el-tag><small v-if="kind === 'exchange'">{{ row.status === 'historical_recorded' ? '仅历史留档，不调整履约或库存' : row.detail_updated ? '内部明细已更新' : '内部明细未完成更新' }}</small></template></el-table-column>
        <el-table-column v-if="kind === 'gcash'" label="凭证" width="75"><template #default="{ row }">{{ row.evidence_count }} 张</template></el-table-column>
        <el-table-column label="登记时间／操作人" min-width="170"><template #default="{ row }">{{ formatTime(row.created_at) }}<small>{{ row.requested_by_name || '—' }}</small></template></el-table-column>
        <el-table-column v-if="trash" label="删除信息" min-width="220"><template #default="{ row }"><b>{{ formatTime(row.deleted_at) }} · {{ row.deleted_by_name }}</b><small>{{ row.delete_reason }}</small></template></el-table-column>
        <el-table-column label="操作" width="170" fixed="right"><template #default="{ row }"><el-button link type="primary" @click.stop="open(row)">详情</el-button><el-button v-if="kind !== 'promotion' && !row.deleted_at && can('edit') && ['draft', 'rejected', 'withdrawn'].includes(row.status)" link @click.stop="open(row, true)">编辑</el-button><el-button v-if="canDelete(row)" link type="danger" :disabled="busy" @click.stop="beginLifecycle(row, 'delete')">删除</el-button><el-button v-if="kind !== 'promotion' && row.deleted_at && can('edit')" link type="primary" :disabled="busy" @click.stop="beginLifecycle(row, 'restore')">恢复</el-button></template></el-table-column>
      </el-table>
      <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :page-sizes="[20, 50, 100]" :total="count || 0" layout="total, sizes, prev, pager, next" @current-change="load" @size-change="queryRecords" />
    </section>
    <p class="boundary">{{ notice }}</p>

    <PromotionExpenses v-if="promotionOpen && kind === 'promotion'" ref="promotionPanel" :importing="promotionImport" :request="call" :initial-number="filters.order_number" @close="promotionOpen = false" @saved="promotionSaved" />
    <component :is="dialogMode ? ElDialog : ElDrawer" v-if="editing" class="registration-editor" :class="{ 'registration-dialog': dialogMode }" aria-label="登记详情" :model-value="editing" :title="selected ? `${title} #${selected.id}` : `新建${title}`" :width="'900px'" :size="'min(900px, 100vw)'" append-to-body :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" :before-close="beforeClose" @update:model-value="editing = $event">
      <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" role="alert" /><el-alert v-if="feedback" :title="feedback" :type="selected?.status === 'update_failed' ? 'warning' : 'success'" :closable="false" /><el-alert v-if="listError && selected" :title="`登记处理结果已保留，但列表未刷新：${listError}。请勿重复提交，可关闭后刷新列表。`" type="warning" :closable="false" />
      <el-alert v-if="recovery" title="提交结果尚未确认。请先核对服务器记录，不要另建重复登记。" type="warning" :closable="false" /><div v-if="recovery" class="actions"><el-button :loading="busy" @click="recover">核对服务器结果</el-button><el-button v-if="recovery.canRetry" :loading="busy" @click="retryOriginal">重试原提交（保持原登记标识）</el-button></div>
      <el-button v-if="conflict && selected" :disabled="busy" @click="open(selected, dialogMode)">重新加载当前登记并核对</el-button>
      <div v-if="selected" class="detail-heading"><el-tag :type="statusType(selected.status)">{{ selected.deleted_at ? '已删除 · ' : '' }}{{ statuses[selected.status] }}</el-tag><span>{{ selected.store_code }} · {{ selected.store }} · {{ selected.requested_by_name || '—' }}</span><el-button v-if="kind !== 'promotion' && !selected.deleted_at && !dialogMode && can('edit') && ['draft', 'rejected', 'withdrawn'].includes(selected.status)" type="primary" plain :disabled="busy" @click="open(selected, true)">编辑草稿</el-button><el-button v-if="!selected.deleted_at && !dialogMode && kind !== 'exchange' && selected.status === 'registered' && can('edit')" @click="startCorrection">更正登记（保留历史）</el-button><el-button v-if="canDelete(selected) && !dirty" type="danger" plain :disabled="busy || Boolean(recovery)" @click="beginLifecycle(selected, 'delete')">删除草稿</el-button><el-button v-if="kind !== 'promotion' && selected.deleted_at && can('edit')" type="primary" plain :disabled="busy" @click="beginLifecycle(selected, 'restore')">恢复登记</el-button></div>
      <el-alert v-if="selected?.deleted_at" :title="`已删除：${formatTime(selected.deleted_at)} · ${selected.deleted_by_name}；原因：${selected.delete_reason}。凭证和历史保留，恢复前不可编辑或提交。`" type="info" :closable="false" />
      <el-alert v-if="selected?.status === 'historical_recorded'" title="此记录为历史补录。商品快照仅用于核对历史事实，未修改订单、待发货明细、库存或仓库数据，不能提交审批或执行换货。" type="info" :closable="false" />
      <el-alert v-if="selected?.duplicate_order_count" :title="`同一订单还有 ${selected.duplicate_order_count} 条同类登记，请核对重复业务或部分退款。`" type="warning" :closable="false" />
      <el-alert v-if="kind === 'exchange' && ['pending_update', 'update_failed'].includes(selected?.status)" title="审批已通过，但待发货明细尚未更新，登记未完成。请重试更新；若明细已变化，请取消异常申请后重新申请。" type="warning" :closable="false" />
      <template v-if="!dialogMode && selected">
        <h3>业务概览</h3><el-descriptions :column="2" border><el-descriptions-item label="订单号">{{ selected.order_number || '未关联（其他付款）' }}</el-descriptions-item><el-descriptions-item label="登记时间">{{ formatTime(selected.created_at) }}</el-descriptions-item><el-descriptions-item v-if="kind === 'promotion'" label="登记实付">{{ selected.payload.order_amount }} {{ selected.payload.currency }}</el-descriptions-item><el-descriptions-item v-if="kind === 'promotion'" label="发包价">{{ selected.payload.fee_amount }} {{ selected.payload.fee_currency }}</el-descriptions-item><el-descriptions-item v-if="kind === 'promotion'" label="汇率">1 {{ selected.payload.fee_currency }} = {{ selected.payload.exchange_rate }} {{ selected.payload.currency }}</el-descriptions-item><el-descriptions-item v-if="kind === 'promotion'" label="整单成本">{{ selected.payload.cost }} {{ selected.payload.currency }}</el-descriptions-item><el-descriptions-item v-if="kind === 'promotion' && selected.status === 'registered'" label="订单关联">{{ selected.order_id ? '已关联' : '待关联' }}</el-descriptions-item><template v-if="selected.payload.expense_date"><el-descriptions-item :span="2" label="计算方式">人民币支出 = 登记实付 ÷ 汇率 + 单价 + 空包费</el-descriptions-item><el-descriptions-item label="平台原实付">{{ selected.payload.source_order_amount == null ? '—' : selected.payload.source_order_amount + ' ' + selected.payload.currency }}</el-descriptions-item><el-descriptions-item label="费用归属日">{{ selected.payload.expense_date }}</el-descriptions-item><el-descriptions-item label="人民币支出">{{ selected.payload.cost_cny }} 元</el-descriptions-item><el-descriptions-item label="单价 / 空包费">{{ selected.payload.unit_price }} / {{ selected.payload.empty_fee }} 元</el-descriptions-item></template><el-descriptions-item v-else-if="kind === 'promotion'" label="汇率日期／来源" :span="2">{{ selected.payload.rate_date || '同币种不需要' }} · {{ selected.payload.rate_source || '—' }}</el-descriptions-item><el-descriptions-item v-if="kind === 'gcash'" label="实际付款">{{ selected.payload.amount }} {{ selected.payload.currency }}</el-descriptions-item><el-descriptions-item v-if="kind === 'gcash'" label="付款日期">{{ selected.payload.paid_at }}</el-descriptions-item><el-descriptions-item v-if="kind === 'gcash'" label="收款人／手机号">{{ selected.payload.recipient || '—' }} · {{ selected.payload.phone || '—' }}</el-descriptions-item><el-descriptions-item v-if="kind === 'gcash'" label="付款账户／参考号">{{ selected.payload.payment_account || '—' }} · {{ selected.payload.transaction_reference || '—' }}</el-descriptions-item><el-descriptions-item v-if="kind === 'exchange'" label="调整原因" :span="2">{{ selected.payload.reason }}</el-descriptions-item><el-descriptions-item label="备注" :span="2">{{ selected.payload.note || '—' }}</el-descriptions-item></el-descriptions>
      </template>
      <el-form v-if="dialogMode" ref="formElement" label-position="top" :disabled="busy || locked || Boolean(recovery)" @submit.prevent="save">
        <h3>关联业务</h3><div class="form-grid"><el-form-item label="店铺" required :error="fieldErrors.store_id"><el-select v-model="form.store_id" filterable remote :remote-method="searchStores" :disabled="Boolean(selected)" @change="clearOrder"><el-option v-for="store in stores" :key="store.id" :label="`${store.code} · ${store.name}`" :value="store.id" /></el-select></el-form-item><el-form-item label="平台订单号" :required="kind !== 'gcash' || form.payload.type === 'refund'" :error="fieldErrors.order_id"><div class="order-lookup"><el-input v-model="orderNumber" :disabled="Boolean(selected)" placeholder="输入完整订单号" /><el-button :disabled="!form.store_id || !orderNumber || Boolean(selected)" @click="findOrder">关联订单</el-button></div></el-form-item></div>
        <p v-if="order && !form.payload.expense_date" class="order-note">已关联 {{ order.number }} · 来源整单金额 {{ order.source_order_amount }} {{ order.currency }} · 状态 {{ order.status }}。来源金额仅供核对，不替代人工登记金额。</p>
        <el-alert v-if="kind === 'exchange' && order?.adjustment_blockers?.length" :title="order.adjustment_blockers.join('；')" type="warning" :closable="false" />
        <template v-if="kind === 'exchange'">
          <h3>当前待发货商品</h3><el-table :data="order?.pending || []" size="small" empty-text="先关联订单，再核对当前商品和数量"><el-table-column prop="sku_code" label="SKU" min-width="130" /><el-table-column prop="product_name" label="商品" min-width="170" /><el-table-column prop="quantity" label="当前数量" width="100" /></el-table>
          <h3>商品变化</h3><p v-if="fieldErrors.changes" class="field-error">{{ fieldErrors.changes }}</p>
          <div v-for="(change, index) in form.payload.changes" :key="index" class="change-row"><div class="change-heading"><b>变化 {{ index + 1 }}</b><el-button link type="danger" @click="form.payload.changes.splice(index, 1)">删除此行</el-button></div><div class="change-grid"><el-form-item label="变化类型"><el-select v-model="change.action" @change="resetChange(change)"><el-option label="替换" value="replace" /><el-option label="增加" value="add" /><el-option label="减少" value="reduce" /></el-select></el-form-item><el-form-item v-if="change.action !== 'add'" label="原SKU"><el-select v-model="change.old_sku_id" filterable><el-option v-for="line in order?.pending || []" :key="line.sku_id" :label="`${line.sku_code || skuLabel(line.sku_id)} · 当前${line.quantity}件`" :value="line.sku_id" /></el-select></el-form-item><el-form-item v-if="change.action !== 'add'" label="减少数量"><el-input-number v-model="change.reduce_quantity" :min="1" :max="pendingQuantity(change.old_sku_id)" :precision="0" controls-position="right" /></el-form-item><el-form-item v-if="change.action !== 'reduce'" label="新SKU"><el-select v-model="change.new_sku_id" filterable remote :remote-method="searchSkus"><el-option v-for="sku in skus" :key="sku.id" :label="`${sku.sku_code} · ${sku.product_name || ''}`" :value="sku.id" /></el-select></el-form-item><el-form-item v-if="change.action !== 'reduce'" label="增加数量"><el-input-number v-model="change.add_quantity" :min="1" :precision="0" controls-position="right" /></el-form-item></div></div>
          <el-button :disabled="!order || form.payload.changes.length >= 200" @click="form.payload.changes.push({ action: 'add', add_quantity: 1 })">增加变化行</el-button><h3>调整前后预览</h3><el-table v-if="exchangePreview" :data="exchangePreview" size="small"><el-table-column label="SKU" min-width="130"><template #default="{ row }">{{ skuLabel(row.sku_id) }}</template></el-table-column><el-table-column prop="before" label="调整前数量" /><el-table-column prop="after" label="调整后数量" /></el-table><p class="muted">{{ exchangePreview ? '预览仅供核对，保存和审批时仍由服务端重新校验。' : '请补齐商品变化，数量不能超过当前待发货量，调整后至少保留一件商品。' }}</p><el-form-item label="换货原因" required :error="fieldErrors.reason"><el-input v-model="form.payload.reason" maxlength="500" /></el-form-item>
        </template>
        <div v-if="form.payload.expense_date" class="form-grid">
          <el-form-item :label="'登记实付（' + selected.payload.currency + '）'" :error="fieldErrors.order_amount" required>
            <el-input v-model="form.payload.order_amount" inputmode="decimal" />
            <small>平台原实付 {{ selected.payload.source_order_amount }} {{ selected.payload.currency }}</small>
          </el-form-item>
          <el-form-item label="单价（元）" :error="fieldErrors.unit_price"><el-input v-model="form.payload.unit_price" inputmode="decimal" /></el-form-item>
          <el-form-item label="空包费（元）" :error="fieldErrors.empty_fee"><el-input v-model="form.payload.empty_fee" inputmode="decimal" /></el-form-item>
        </div>
        <template v-else-if="kind === 'promotion'"><h3>推广费用</h3><div class="form-grid"><el-form-item :label="`登记整单金额（${storeCurrency}）`" required :error="fieldErrors.order_amount"><el-input v-model="form.payload.order_amount" inputmode="decimal" /></el-form-item><el-form-item label="推广服务费／发包价" required :error="fieldErrors.fee_amount"><el-input v-model="form.payload.fee_amount" inputmode="decimal" /></el-form-item><el-form-item label="服务费币种" required><el-select v-model="form.payload.fee_currency"><el-option v-for="currency in currencies" :key="currency" :label="currency" :value="currency" /></el-select></el-form-item><el-form-item :label="`汇率：1 ${form.payload.fee_currency} = 若干 ${storeCurrency}`" required :error="fieldErrors.exchange_rate"><el-input v-model="form.payload.exchange_rate" :disabled="form.payload.fee_currency === storeCurrency" inputmode="decimal" /></el-form-item><el-form-item label="汇率日期" :required="crossCurrency" :error="fieldErrors.rate_date"><el-input v-model="form.payload.rate_date" type="date" /></el-form-item><el-form-item label="汇率来源" :required="crossCurrency" :error="fieldErrors.rate_source"><el-input v-model="form.payload.rate_source" placeholder="例如：人工核对的当日牌价" /></el-form-item></div><p class="order-note">成本 = 整单金额 + 服务费 × 汇率。{{ selected?.payload.cost ? `服务端已计算：${selected.payload.cost} ${selected.payload.currency}` : '保存后由服务端精确计算。' }}</p></template>
<template v-if="kind === 'gcash'"><h3>付款信息</h3><div class="form-grid"><el-form-item label="类型" required><el-select v-model="form.payload.type"><el-option label="退款（必须关联订单）" value="refund" /><el-option label="其他（必须填写用途）" value="other" /></el-select></el-form-item><el-form-item label="实际付款金额" required :error="fieldErrors.amount"><el-input v-model="form.payload.amount" inputmode="decimal" /></el-form-item><el-form-item label="凭证实际币种" required><el-select v-model="form.payload.currency"><el-option v-for="currency in currencies" :key="currency" :label="currency" :value="currency" /></el-select></el-form-item><el-form-item label="付款日期（中国时间，YYYY-MM-DD）" required :error="fieldErrors.paid_at"><el-input v-model="form.payload.paid_at" type="date" /></el-form-item><el-form-item label="收款人"><el-input v-model="form.payload.recipient" autocomplete="off" /></el-form-item><el-form-item label="收款手机号（文本，保留前导零）" :error="fieldErrors.phone"><el-input v-model="form.payload.phone" autocomplete="off" /></el-form-item><el-form-item label="付款账户标识（选填，非密码）"><el-input v-model="form.payload.payment_account" autocomplete="off" /></el-form-item><el-form-item label="交易参考号（选填）"><el-input v-model="form.payload.transaction_reference" autocomplete="off" /></el-form-item></div></template>
        <el-form-item v-if="!form.payload.expense_date" label="备注" :required="kind === 'gcash'" :error="fieldErrors.note"><el-input v-model="form.payload.note" type="textarea" :rows="2" maxlength="500" :placeholder="kind === 'gcash' ? '请填写退款原因或其他付款用途' : '补充说明（选填）'" /></el-form-item>
        <el-form-item v-if="correcting" label="更正原因" required :error="fieldErrors.correctionReason"><el-input v-model="correctionReason" type="textarea" :rows="2" maxlength="500" /></el-form-item>
        <div class="actions"><el-button v-if="!locked && can(selected ? 'edit' : 'create')" type="primary" :loading="busy" @click="save">{{ correcting ? '保存更正（不改变实际交易）' : '保存草稿' }}</el-button><el-button v-if="correcting" @click="cancelCorrection">取消更正</el-button></div>
      </el-form>

      <template v-if="selected">
        <div v-if="kind === 'exchange'" class="snapshot-grid"><section v-for="key in ['original', 'before', 'after']" :key="key"><h3>{{ selected.snapshot?.historical ? { original: '原订单商品快照', before: '历史换货前（留档）', after: '历史换货后（仅留档，未执行）' }[key] : { original: '首次原始整单', before: '本次调整前', after: '本次最终整单' }[key] }}</h3><ul><li v-for="line in selected.snapshot?.[key]" :key="line.sku_id">{{ skuLabel(line.sku_id) }} × {{ line.quantity }}</li></ul><p v-if="!selected.snapshot?.[key]?.length">暂无明细快照</p></section></div>
        <p v-for="(change, field) in selected.snapshot?.import_adjustments" :key="field" class="order-note">历史补录调整 · {{ { amount: '付款金额', order_amount: '订单金额', fee_amount: '费用', note: '备注' }[field] || field }}：{{ change.original || '空白' }} → {{ change.adjusted }} {{ change.currency || '' }}</p>
        <template v-if="kind === 'gcash' && selected.order_id"><h3>退款核对（两种来源不相加）</h3><p class="order-note">本系统已登记退款：{{ refundSummary(selected.gcash_registered_refunds) }}</p><p class="order-note">平台已完成退款：{{ refundSummary(selected.platform_completed_refunds) }}。平台采集可能有延迟。</p></template>
        <template v-if="kind === 'gcash' || selected.evidence_count">
        <h3>{{ kind === 'gcash' ? '截图凭证' : '历史附件（保留）' }} <small>{{ selected.evidence_count }} 张</small></h3><p v-if="kind === 'gcash'" class="muted">仅保存已发生业务的证明，上传前请遮盖PIN、密码和验证码。最多10张，每张PNG／JPEG不超过5MB。</p>
        <label v-if="kind === 'gcash' && !selected.deleted_at && ['draft', 'rejected', 'withdrawn'].includes(selected.status) && !correcting && can('edit')" class="evidence-field">上传付款截图<input type="file" accept="image/png,image/jpeg" :disabled="busy || Boolean(recovery)" @change="upload" /></label>
        <p v-if="selected.can_view_evidence === false" class="muted">凭证及收款信息受敏感信息权限保护，当前账号不可查看原文。</p><p v-else-if="!selected.evidence_count" class="muted">尚未上传凭证{{ kind === 'gcash' ? '，请核对实际付款信息后登记' : '' }}。</p><div v-else class="evidence-list"><div v-for="evidence in selected.evidence" :key="evidence.id"><span>{{ evidence.name }}</span><el-button link type="primary" @click="previewEvidence(evidence)">预览</el-button><el-button link @click="downloadEvidence(evidence)">下载</el-button></div></div>
        </template>
        <section v-if="actions.length && !correcting" class="review-panel">
          <h3>核对与处理</h3><p>{{ selected.order_number || '其他付款' }} · {{ kind === 'exchange' ? changeSummary(selected.payload.changes) : kind === 'promotion' && selected.payload.cost_cny != null ? `${selected.payload.cost_cny} 元` : `${selected.payload.cost || selected.payload.amount} ${selected.payload.currency}` }}</p>
          <p v-if="kind === 'promotion' && selected.payload.expense_date">{{ selected.payload.order_amount }} {{ selected.payload.currency }} ÷ {{ selected.payload.exchange_rate }} + {{ selected.payload.unit_price }} 元 + {{ selected.payload.empty_fee }} 元</p>
          <p v-if="kind === 'gcash'">付款日期 {{ selected.payload.paid_at }} · 交易参考号 {{ selected.payload.transaction_reference || '未填写' }} · 凭证 {{ selected.evidence_count }} 张</p>
          <p v-if="dirty" class="field-error">内容尚未保存，请先保存或取消修改，再进行处理。</p>
          <el-input v-model="decisionNote" type="textarea" :rows="2" aria-label="处理说明" :placeholder="kind === 'promotion' ? '请填写作废原因' : '驳回、作废须填写原因；其他操作可补充说明'" maxlength="500" />
          <div class="actions"><el-button v-for="action in actions" :key="action.code" :type="['void', 'cancel', 'reject'].includes(action.code) ? 'danger' : 'primary'" plain :disabled="busy || dirty || Boolean(recovery)" @click="requestAction(action)">{{ action.label }}</el-button></div>
          <div v-if="pendingAction" class="confirmation"><strong>确认{{ pendingAction.label }}？</strong><p>{{ notice }}</p><el-button type="primary" :loading="busy" @click="act(pendingAction.code)">{{ pendingAction.code === 'register' ? '确认已付款并登记' : '核对无误，确认处理' }}</el-button><el-button :disabled="busy" @click="pendingAction = null">返回核对</el-button></div>
        </section>
        <h3>操作与更正历史</h3><RegistrationAuditTrail :events="selected.audit || []" :statuses="statuses" />
      </template>
    </component>

    <el-dialog v-model="importVisible" :title="`${title} · 批量登记`" width="1120px" :close-on-click-modal="false" :before-close="beforeImportClose" destroy-on-close><RegistrationImportPanel v-if="importVisible" ref="importPanel" :key="kind" :kind="kind" :can-view="can('view')" @imported="load" @open-record="openImported" @view-batch="viewBatch" /></el-dialog>
    <el-dialog v-model="historyVisible" :title="`${title} · 导入记录`" width="1120px" destroy-on-close><RegistrationImportHistory v-if="historyVisible" :kind="kind" :can-view="can('view')" @open-record="openImported" @view-batch="viewBatch" @retry="historyVisible = false; importVisible = true" /></el-dialog>
    <el-dialog v-model="imageVisible" title="凭证预览" width="860px" destroy-on-close @closed="clearImage"><img v-if="imageUrl" :src="imageUrl" class="evidence-image" alt="授权范围内的登记凭证" /></el-dialog>
    <el-dialog v-model="lifecycle.visible" :title="lifecycle.operation === 'restore' ? '恢复登记' : '删除草稿（可恢复）'" width="560px" append-to-body :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
      <p class="order-note">{{ lifecycle.operation === 'restore' ? '恢复后保留原登记内容和历史；换货会重新核对订单状态、商品数量及其他处理中登记。' : '仅从正常列表移除，不删除凭证和历史。之后可在“已删除记录”中恢复。' }}</p>
      <p class="order-note">本次 {{ lifecycle.targets.length }} 张：{{ lifecycle.targets.map(row => `#${row.id}`).join('、') }}</p>
      <el-alert v-if="lifecycle.error" :title="lifecycle.error" type="error" :closable="false" />
      <el-form label-position="top"><el-form-item :label="lifecycle.operation === 'restore' ? '恢复说明（选填）' : '删除原因'" :required="lifecycle.operation === 'delete'"><el-input v-model="lifecycle.reason" type="textarea" :rows="3" maxlength="500" :disabled="busy || lifecycle.uncertain" /></el-form-item></el-form>
      <template #footer><el-button :disabled="busy" @click="lifecycle.visible = false">取消</el-button><el-button v-if="lifecycle.uncertain" :loading="busy" @click="checkLifecycleResult">关闭并刷新列表核对</el-button><el-button v-else :type="lifecycle.operation === 'delete' ? 'danger' : 'primary'" :loading="busy" @click="submitLifecycle">{{ lifecycle.operation === 'restore' ? '确认恢复' : '确认删除（可恢复）' }}</el-button></template>
    </el-dialog>
  </AppPage>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router';
import { ElDialog, ElDrawer, ElMessageBox } from 'element-plus';
import 'element-plus/theme-chalk/el-dialog.css';
import 'element-plus/theme-chalk/el-drawer.css';
import 'element-plus/theme-chalk/el-overlay.css';
import { useAuthStore } from '../../stores/auth';
import { requestApi, downloadApiFile } from '../../api/request';
import { apiBaseUrl } from '../../api/baseUrl';
import { getAccessToken } from '../../utils/authSession';
import AppPage from '../../components/AppPage.vue';
import PromotionExpenses from '../../components/PromotionExpenses.vue';
import RegistrationImportPanel from '../../components/RegistrationImportPanel.vue';
import RegistrationImportHistory from '../../components/RegistrationImportHistory.vue';
import RegistrationAuditTrail from '../../components/RegistrationAuditTrail.vue';

const route = useRoute(), auth = useAuthStore();
const promotionImport = ref(false), promotionOpen = ref(false), promotionPanel = ref(null);
async function promotionSaved(total) {
  promotionOpen.value = false;
  feedback.value = '已登记 ' + total + ' 笔推广支出。';
  page.value = 1;
  await load();
}
const kind = computed(() => route.meta.registrationKind);
const prefix = computed(() => ({ exchange: 'sales_management.exchange', promotion: 'sales_management.promotion', gcash: 'finance.gcash' }[kind.value]));
const title = computed(() => ({ exchange: '换货登记', promotion: '订单推广登记', gcash: 'GCash退款登记' }[kind.value]));
const subtitle = computed(() => ({ exchange: '核对原商品与调整结果，跟进审批及内部待发货明细更新。', promotion: '支持批量登记和表格导入，历史订单未匹配时也可导入登记。', gcash: '登记已发生的人工付款，按订单核对退款与截图凭证。' }[kind.value]));
const notice = computed(() => kind.value === 'exchange' ? '仅在出库前调整内部待发货明细。审批通过不代表仓库已发货；不修改平台订单、不预占库存。' : kind.value === 'promotion' ? '登记后直接生效，关联后原订单自动标记为刷单。系统不发起转账，更正和作废不撤销实际付款。' : '“已登记”表示已确认实际付款；草稿尚未确认付款。系统不发起转账，作废登记不撤销实际付款。');
const statusLabels = { draft: '草稿', pending: '待审批', pending_update: '审批通过，待更新', update_failed: '审批通过，更新异常', rejected: '驳回', withdrawn: '撤回', cancelled: '取消', completed: '完成', historical_recorded: '历史已登记（未执行换货）', approved: '审批通过（历史）', registered: '已登记（已付款）', void: '作废' };
const statuses = computed(() => kind.value === 'promotion' ? { ...statusLabels, registered: '已登记', void: '已作废' } : statusLabels);
const availableStatuses = computed(() => kind.value === 'exchange' ? ['draft', 'pending', 'pending_update', 'update_failed', 'rejected', 'withdrawn', 'cancelled', 'completed', 'historical_recorded'] : kind.value === 'promotion' ? ['registered', 'void'] : ['draft', 'registered', 'void']);
const currencies = ['PHP', 'CNY', 'USD', 'MYR', 'THB', 'SGD', 'BRL', 'HKD', 'EUR', 'TWD', 'IDR', 'VND', 'JPY', 'KRW'];
const rows = ref([]), count = ref(null), summary = ref({}), page = ref(1), pageSize = ref(20), dateRange = ref([]), batchId = ref(''), selectedIds = ref([]);
const filters = reactive({ order_number: '', status: '', store_id: '', type: '' });
const selected = ref(null), stores = ref([]), filterStores = ref([]), skus = ref([]), order = ref(null), editing = ref(false), dialogMode = ref(false), busy = ref(false);
const error = ref(''), listError = ref(''), feedback = ref(''), orderNumber = ref(''), decisionNote = ref(''), correctionReason = ref(''), correcting = ref(false), pendingAction = ref(null), recovery = ref(null);
const form = reactive({ store_id: null, order_id: null, payload: {}, idempotency_key: '' }), fieldErrors = ref({}), formElement = ref(null), baseline = ref('');
const importVisible = ref(false), historyVisible = ref(false), imageVisible = ref(false), imageUrl = ref('');
const importPanel = ref(null);
const trash = ref(false);
const lifecycle = reactive({ visible: false, operation: 'delete', targets: [], reason: '', error: '', uncertain: false });
const conflict = ref(false);
let generation = 0, listSequence = 0, storeSequence = 0, filterStoreSequence = 0, skuSequence = 0;
const can = action => auth.hasPermission(`${prefix.value}.${action}`);
const base = () => `/api/internal/commerce/registrations/${kind.value}/`;
const storeCurrency = computed(() => stores.value.find(s => s.id === form.store_id)?.currency || order.value?.currency || selected.value?.payload?.currency || '店铺币种');
const crossCurrency = computed(() => storeCurrency.value !== '店铺币种' && form.payload.fee_currency !== storeCurrency.value);
const locked = computed(() => !dialogMode.value || Boolean(selected.value?.deleted_at) || Boolean(selected.value && !correcting.value && !['draft', 'rejected', 'withdrawn'].includes(selected.value.status)));
const draftState = () => JSON.stringify([form.store_id, form.order_id, orderNumber.value, form.payload, correcting.value, correctionReason.value]);
const dirty = computed(() => editing.value && dialogMode.value && baseline.value !== draftState());
const statusType = status => ['completed', 'approved', 'registered'].includes(status) ? 'success' : ['pending', 'pending_update'].includes(status) ? 'warning' : ['update_failed', 'rejected'].includes(status) ? 'danger' : 'info';
const formatTime = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '—';
const markClean = () => { baseline.value = draftState(); };
const params = () => ({ ...Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== '' && value != null)), ...(dateRange.value?.[0] ? { created_from: dateRange.value[0], created_to: dateRange.value[1] } : {}), ...(batchId.value ? { batch_id: batchId.value } : {}), ...(trash.value ? { deleted: 'true' } : {}) });
async function call(config) {
  const current = generation;
  const response = await requestApi({ ...config, noMockFallback: true });
  if (current !== generation) throw Object.assign(new Error('页面已切换'), { stale: true });
  if (!response.success) throw Object.assign(new Error(response.message), { status: response.http_status, fields: response.data, code: response.code });
  return response.data;
}
function showError(e) { if (e.stale) return; conflict.value = e.status === 409; error.value = (e.message || '操作失败，请核对后重试。') + (conflict.value && selected.value ? ' 请重新加载当前登记，核对是否已被其他人更新。' : ''); if (e.fields && !Array.isArray(e.fields)) fieldErrors.value = Object.fromEntries(Object.entries(e.fields).map(([key, value]) => [key, Array.isArray(value) ? value.join('；') : String(value)])); }
async function guarded(task) { if (busy.value) return; const current = generation; busy.value = true; error.value = ''; try { await task(); } catch (e) { showError(e); } finally { if (current === generation) busy.value = false; } }
async function loadRows() {
  const sequence = ++listSequence;
  try { const data = await call({ url: base(), params: { ...params(), page: page.value, page_size: pageSize.value } }); if (sequence !== listSequence) return; rows.value = data.results; count.value = data.count; summary.value = { ...data.summary, ...data.promotion_totals }; selectedIds.value = []; listError.value = ''; }
  catch (e) { if (!e.stale && sequence === listSequence) { rows.value = []; count.value = null; summary.value = {}; listError.value = e.message || '读取失败，请重试。'; } }
}
async function load() { await guarded(loadRows); }
async function queryRecords() { page.value = 1; await load(); }
async function resetFilters() { Object.assign(filters, { order_number: '', status: '', store_id: '', type: '' }); dateRange.value = []; batchId.value = ''; await queryRecords(); }
const canDelete = row => Boolean(kind.value !== 'promotion' && row && !row.deleted_at && ['draft', 'rejected', 'withdrawn'].includes(row.status) && can('edit'));
const selectableRow = row => canDelete(row) || (!row.deleted_at && kind.value === 'exchange' && can('submit') && ['draft', 'rejected', 'withdrawn'].includes(row.status) && row.requested_by === auth.currentUser?.id);
const submitSelectionAllowed = computed(() => rows.value.filter(row => selectedIds.value.includes(row.id)).every(row => row.requested_by === auth.currentUser?.id));
async function toggleTrash() { if (!(await canDiscard())) return; editing.value = false; selected.value = null; trash.value = !trash.value; feedback.value = ''; error.value = ''; selectedIds.value = []; await queryRecords(); }
function beginLifecycle(row, operation) {
  if (busy.value || recovery.value || dirty.value || !can('edit')) return;
  if (operation === 'delete' ? !canDelete(row) : !row.deleted_at) return;
  Object.assign(lifecycle, { visible: true, operation, targets: [{ id: row.id, version: row.version }], reason: '', error: '', uncertain: false });
}
function beginBatchDelete() {
  if (busy.value || !can('edit') || trash.value) return;
  const targets = rows.value.filter(row => selectedIds.value.includes(row.id) && canDelete(row)).map(({ id, version }) => ({ id, version }));
  if (!targets.length) return;
  Object.assign(lifecycle, { visible: true, operation: 'delete', targets, reason: '', error: '', uncertain: false });
}
async function submitLifecycle() {
  if (busy.value || lifecycle.uncertain) return;
  if (lifecycle.operation === 'delete' && !lifecycle.reason.trim()) { lifecycle.error = '请填写删除原因。'; return; }
  const { targets, operation, reason } = lifecycle;
  if (!targets.length) return;
  await guarded(async () => {
    try {
      const data = await call({ method: 'post', url: targets.length === 1 ? `${base()}${targets[0].id}/${operation}/` : `${base()}batch-delete/`, data: targets.length === 1 ? { version: targets[0].version, note: reason } : { ids: targets.map(row => row.id), versions: Object.fromEntries(targets.map(row => [String(row.id), row.version])), note: reason } });
      lifecycle.visible = false;
      if (targets.length === 1 && selected.value?.id === data.id) { fillRecord(data); dialogMode.value = false; order.value = null; }
      const failures = data.results?.filter(row => !row.success) || [];
      feedback.value = operation === 'restore' ? '登记已恢复，原凭证和历史保留；后续操作仍需核对。' : `${targets.length - failures.length} 张草稿已移入已删除记录，可恢复。`;
      await loadRows();
      if (failures.length) listError.value = failures.map(row => `#${row.id} 未删除：${row.error}`).join('；');
    } catch (e) {
      if (e.stale) return;
      lifecycle.uncertain = !e.status || e.status >= 500;
      lifecycle.error = `${e.message || '操作未完成。'}${lifecycle.uncertain ? ' 结果尚未确认，请先刷新正常列表及已删除记录核对，不要连续提交。' : ' 请关闭后刷新记录再核对。'}`;
    }
  });
}
async function checkLifecycleResult() { lifecycle.visible = false; await load(); listError.value = '请对照正常列表与已删除记录核对刚才的操作结果；未确认前不要重复提交。'; }
async function searchStores(text = '') { const sequence = ++storeSequence; try { const data = await call({ url: `${base()}options/`, params: { store_search: text } }); if (sequence === storeSequence) stores.value = data.stores; } catch (e) { showError(e); } }
async function searchFilterStores(text = '') { const sequence = ++filterStoreSequence; try { const data = await call({ url: `${base()}options/`, params: { store_search: text } }); if (sequence === filterStoreSequence) filterStores.value = data.stores; } catch (e) { if (!e.stale) listError.value = e.message; } }
function clearOrder() { order.value = null; form.order_id = null; skus.value = []; if (kind.value === 'exchange') form.payload.changes = [{ action: 'add', add_quantity: 1 }]; }
async function findOrder() { await guarded(async () => { clearOrder(); const data = await call({ url: `${base()}options/`, params: { store_id: form.store_id, order_number: orderNumber.value.trim() } }); order.value = data.order; skus.value = data.skus; form.order_id = data.order.id; orderNumber.value = data.order.number; fieldErrors.value.order_id = ''; if (kind.value === 'promotion' && form.payload.fee_currency === storeCurrency.value) form.payload.exchange_rate = '1'; }); }
async function searchSkus(text) { const sequence = ++skuSequence; try { const data = await call({ url: `${base()}options/`, params: { store_id: form.store_id, order_number: orderNumber.value, sku_search: text } }); if (sequence === skuSequence) skus.value = data.skus; } catch (e) { showError(e); } }
function newRecord(importing = false) {
  if (kind.value === 'promotion') { feedback.value = ''; promotionImport.value = importing; promotionOpen.value = true; return; }
  dialogMode.value = true; selected.value = null; order.value = null; skus.value = []; orderNumber.value = ''; decisionNote.value = ''; correcting.value = false; correctionReason.value = ''; pendingAction.value = null; recovery.value = null; fieldErrors.value = {}; error.value = ''; feedback.value = ''; editing.value = true;
  Object.assign(form, { store_id: filters.store_id || null, order_id: null, idempotency_key: crypto.randomUUID(), payload: kind.value === 'exchange' ? { changes: [{ action: 'add', add_quantity: 1 }], reason: '', note: '' } : kind.value === 'promotion' ? { order_amount: '', fee_amount: '', fee_currency: 'PHP', exchange_rate: '1', rate_date: '', rate_source: '', note: '' } : { type: 'refund', amount: '', currency: 'PHP', paid_at: '', note: '', recipient: '', phone: '', payment_account: '', transaction_reference: '' } });
  stores.value = [...filterStores.value]; markClean();
}
function fillRecord(data) { selected.value = data; form.store_id = data.store_id; form.order_id = data.order_id; orderNumber.value = data.order_number || ''; form.payload = JSON.parse(JSON.stringify(data.payload)); if (kind.value === 'promotion') for (const key of ['cost', 'currency', 'source_order_amount', 'source_amount_field']) delete form.payload[key]; correcting.value = false; correctionReason.value = ''; pendingAction.value = null; fieldErrors.value = {}; markClean(); }
async function open(row, edit = false) { if (editing.value && !(await canDiscard())) return; await guarded(async () => { const data = await call({ url: `${base()}${row.id}/` }); dialogMode.value = edit; order.value = null; skus.value = []; stores.value = [...filterStores.value]; if (!stores.value.some(store => store.id === data.store_id)) stores.value.push({ id: data.store_id, code: data.store_code || '', name: data.store, currency: data.payload.currency }); error.value = ''; feedback.value = ''; recovery.value = null; decisionNote.value = ''; fillRecord(data); editing.value = true; if (data.order_number) { try { const options = await call({ url: `${base()}options/`, params: { store_id: data.store_id, order_number: data.order_number } }); order.value = options.order; skus.value = options.skus; } catch (e) { showError(e); } } markClean(); }); }
function resetChange(change) { for (const key of ['old_sku_id', 'new_sku_id', 'reduce_quantity', 'add_quantity']) delete change[key]; if (change.action !== 'add') change.reduce_quantity = 1; if (change.action !== 'reduce') change.add_quantity = 1; }
function validate() {
  const errors = {}, payload = form.payload;
  if (!form.store_id) errors.store_id = '请选择店铺。';
  if ((kind.value !== 'gcash' || payload.type === 'refund') && !form.order_id) errors.order_id = '请输入订单号并点击关联订单。';
  const amount = (key, currency) => { const value = String(payload[key] ?? ''), digits = ['JPY', 'VND', 'KRW'].includes(currency) ? 0 : 2; if (!/^\d+(\.\d+)?$/.test(value) || value.split('.')[0].length > 16 || (value.split('.')[1]?.length || 0) > digits) errors[key] = `请输入非负金额，${currency}最多${digits}位小数。`; };
  if (payload.expense_date) {
    amount('order_amount', selected.value.payload.currency);
    if (!selected.value.payload.unlinked_number && Number(payload.order_amount) <= 0) errors.order_amount = '登记实付须大于零。';
    amount('unit_price', 'CNY'); amount('empty_fee', 'CNY');
  }
  else if (kind.value === 'promotion') { amount('order_amount', storeCurrency.value); amount('fee_amount', payload.fee_currency); if (crossCurrency.value) { if (!/^\d+(\.\d{1,10})?$/.test(String(payload.exchange_rate)) || Number(payload.exchange_rate) <= 0) errors.exchange_rate = '汇率必须大于0，最多10位小数。'; if (!payload.rate_date) errors.rate_date = '跨币种请填写汇率日期。'; if (!payload.rate_source?.trim()) errors.rate_source = '跨币种请填写汇率来源。'; } }
  if (kind.value === 'gcash') { amount('amount', payload.currency); if (!/^\d{4}-\d{2}-\d{2}$/.test(payload.paid_at || '')) errors.paid_at = '请填写有效付款日期。'; if (!payload.note?.trim()) errors.note = '请填写退款原因或其他付款用途。'; if (payload.phone && !payload.phone.startsWith('***') && !/^\+?\d+$/.test(payload.phone)) errors.phone = '手机号为文本数字，仅允许开头的加号。'; }
  if (kind.value === 'exchange') { if (!payload.reason?.trim()) errors.reason = '请填写换货原因。'; if (!payload.changes?.length) errors.changes = '至少填写一行商品变化。'; const reductions = {}; for (const row of payload.changes || []) { for (const [idKey, qtyKey, required] of [['old_sku_id', 'reduce_quantity', row.action !== 'add'], ['new_sku_id', 'add_quantity', row.action !== 'reduce']]) if (required && (!row[idKey] || !Number.isInteger(row[qtyKey]) || row[qtyKey] <= 0)) errors.changes = '请补齐每行商品和正整数数量。'; if (row.action !== 'add') reductions[row.old_sku_id] = (reductions[row.old_sku_id] || 0) + row.reduce_quantity; } for (const [id, qty] of Object.entries(reductions)) if (qty > pendingQuantity(Number(id))) errors.changes = '同一原SKU的累计减少数量不能超过当前待发货数量。'; }
  if (correcting.value && !correctionReason.value.trim()) errors.correctionReason = '更正原因不能为空。';
  fieldErrors.value = errors; return !Object.keys(errors).length;
}
async function write(config) { try { return await call(config); } catch (e) { if (!e.stale && (!e.status || e.status >= 500) && !['VALIDATION_ERROR', 'STATE_CONFLICT', 'PERMISSION_DENIED'].includes(e.code)) recovery.value = { config: JSON.parse(JSON.stringify(config)), id: selected.value?.id, key: form.idempotency_key, canRetry: false }; throw e; } }
async function save() {
  if (busy.value || recovery.value || locked.value) return;
  if (!validate()) { error.value = '请检查标记的字段，内容尚未提交。'; await nextTick(); formElement.value?.$el?.querySelector('.is-error input, .is-error textarea, .field-error')?.focus(); return; }
  await guarded(async () => { const payload = JSON.parse(JSON.stringify(form.payload)); if (kind.value === 'promotion' && payload.fee_currency === storeCurrency.value) payload.exchange_rate = '1'; if (kind.value === 'gcash' && selected.value) for (const key of ['phone', 'recipient', 'payment_account', 'transaction_reference']) if (String(payload[key] || '').startsWith('***')) delete payload[key]; const wasCorrection = correcting.value; const config = selected.value ? { method: 'patch', url: `${base()}${selected.value.id}/`, data: { payload, version: selected.value.version, reason: correcting.value ? correctionReason.value : '' } } : { method: 'post', url: base(), data: { ...form, payload } }; const data = await write(config); fillRecord(data); feedback.value = wasCorrection ? '更正已保存，历史记录保留。' : (kind.value === 'gcash' ? '草稿已保存，可继续上传凭证并核对处理。' : '草稿已保存，请核对业务内容后继续处理。'); await loadRows(); });
}
function startCorrection() { dialogMode.value = true; correcting.value = true; correctionReason.value = ''; error.value = ''; feedback.value = ''; markClean(); }
function cancelCorrection() { fillRecord(selected.value); dialogMode.value = false; markClean(); }
const actions = computed(() => {
  const row = selected.value; if (!row || row.deleted_at) return []; const result = [];
  if (kind.value === 'gcash') { if (row.status === 'draft' && can('edit')) result.push({ code: 'register', label: '确认已付款并登记' }); if (row.status === 'registered' && can('edit')) result.push({ code: 'void', label: '作废登记' }); return result; }
  if (kind.value === 'promotion') return row.status === 'registered' && can('edit') ? [{ code: 'void', label: '作废登记' }] : [];
  if (['draft', 'rejected', 'withdrawn'].includes(row.status)) { if (row.requested_by === auth.currentUser?.id && can('submit')) result.push({ code: 'submit', label: '提交审批' }); if (can('edit')) result.push({ code: 'cancel', label: '取消申请' }); }
  if (row.status === 'pending') { if (row.requested_by === auth.currentUser?.id && can('submit')) result.push({ code: 'withdraw', label: '撤回修改' }); else if (can('approve')) result.push({ code: 'approve', label: '审批并更新待发货明细' }, { code: 'reject', label: '驳回' }); }
  if (['pending_update', 'update_failed'].includes(row.status) && can('approve')) { result.push({ code: 'apply', label: '重试更新已批准明细' }); if (row.status === 'update_failed' && can('edit')) result.push({ code: 'cancel', label: '取消异常申请（保留审批记录）' }); }
  return result;
});
function requestAction(action) { if (dirty.value || recovery.value) return; if (['void', 'reject'].includes(action.code) && !decisionNote.value.trim()) { error.value = kind.value === 'promotion' ? '请先填写作废原因。' : '请先填写作废／驳回原因。'; return; } pendingAction.value = action; error.value = ''; }
async function act(operation) { if (dirty.value || recovery.value) return; await guarded(async () => { const data = await write({ method: 'post', url: `${base()}${selected.value.id}/${operation}/`, data: { note: decisionNote.value, version: selected.value.version } }); fillRecord(data); feedback.value = data.status === 'update_failed' ? '审批已通过，但内部明细更新失败，请核对后重试更新。' : `处理完成：${statuses.value[data.status]}。${kind.value === 'exchange' ? '仅表示本系统处理状态。' : data.status === 'registered' ? '已确认实际付款，系统不会重复转账。' : '仅更新登记记录，不撤销实际付款。'}`; await loadRows(); }); }
async function recover() { await guarded(async () => { const pending = recovery.value; const data = await call({ url: pending.id ? `${base()}${pending.id}/` : base(), ...(pending.id ? {} : { params: { request_key: pending.key } }) }); const record = pending.id ? data : data.results?.[0]; if (record) { fillRecord(record); recovery.value = null; feedback.value = '已读取服务器最新记录，请核对状态及内容后继续。'; } else { pending.canRetry = true; error.value = '暂未查到原提交，可重试原提交；内容和登记标识保持不变，不要另建重复记录。'; } await loadRows(); }); }
async function retryOriginal() { if (!recovery.value?.canRetry) return; await guarded(async () => { const data = await write(recovery.value.config); fillRecord(data); recovery.value = null; feedback.value = '已获取原提交结果，请核对记录。'; await loadRows(); }); }
async function upload(event) { const file = event.target.files?.[0]; if (!file) return; if (file.size > 5 * 1048576 || !['image/png', 'image/jpeg'].includes(file.type)) { error.value = '请选择不超过5MB的PNG／JPEG截图。'; event.target.value = ''; return; } await guarded(async () => { const data = new FormData(); data.append('file', file); selected.value = await call({ method: 'post', url: `${base()}${selected.value.id}/evidence/`, data }); feedback.value = '凭证已保存。'; await loadRows(); }); event.target.value = ''; }
async function downloadEvidence(evidence) { await guarded(async () => { const result = await downloadApiFile(`${base()}${selected.value.id}/evidence/${evidence.id}/`, evidence.name); if (result?.success === false) throw new Error(result.message); }); }
async function previewEvidence(evidence) { await guarded(async () => { const current = generation, access = getAccessToken(), membership = sessionStorage.getItem('saas-collab.active-membership.v1'); const response = await fetch(`${apiBaseUrl}${base()}${selected.value.id}/evidence/${evidence.id}/`, { headers: { ...(access ? { Authorization: `Bearer ${access}` } : {}), ...(membership && /^\d+$/.test(membership) ? { 'X-Org-Membership': membership } : {}) } }); if (current !== generation) return; if (!response.ok) throw new Error('凭证读取失败或当前账号无查看权限。'); const blob = await response.blob(); if (current !== generation) return; if (!['image/png', 'image/jpeg'].includes(blob.type)) throw new Error('返回内容不是可预览的截图。'); clearImage(); imageUrl.value = URL.createObjectURL(blob); imageVisible.value = true; }); }
function clearImage() { if (imageUrl.value) URL.revokeObjectURL(imageUrl.value); imageUrl.value = ''; }
async function exportRecords() { await guarded(async () => { const result = await downloadApiFile(`${base()}export/?${new URLSearchParams(params())}`, `${title.value}-筛选结果.csv`); if (result?.success === false) throw new Error(result.message); feedback.value = '已开始下载当前筛选范围的登记，不包含未授权数据。'; }); }
async function batchSubmit() { await guarded(async () => { const data = await call({ method: 'post', url: `${base()}batch-submit/`, data: { ids: selectedIds.value, versions: Object.fromEntries(rows.value.filter(row => selectedIds.value.includes(row.id)).map(row => [String(row.id), row.version])) } }); await loadRows(); const errors = data.results.filter(row => !row.success); if (errors.length) listError.value = errors.map(row => `#${row.id}: ${row.error}`).join('；'); else feedback.value = '所选登记已逐单提交审批，尚未更新待发货明细。'; }); }
async function openImported(id) { importVisible.value = false; historyVisible.value = false; await open({ id }); }
async function viewBatch(id) { importVisible.value = false; historyVisible.value = false; batchId.value = id; page.value = 1; await load(); }
async function clearBatch() { batchId.value = ''; await queryRecords(); }
const refundSummary = (groups = {}) => Object.entries(groups).map(([currency, amount]) => `${amount} ${currency}`).join('；') || '暂无记录（不代表未发生退款）';
const changeSummary = (changes = []) => ['replace', 'add', 'reduce'].map(action => { const count = changes.filter(row => row.action === action).length; return count ? `${({ replace: '替换', add: '增加', reduce: '减少' })[action]}${count}项` : ''; }).filter(Boolean).join('、') || '无商品变化';
const skuLabel = id => selected.value?.sku_details?.find(s => s.id === id)?.sku_code || [...(order.value?.pending || []), ...(order.value?.original || [])].find(row => row.sku_id === id)?.sku_code || skus.value.find(s => s.id === id)?.sku_code || `SKU #${id}`;
const pendingQuantity = id => id ? order.value?.pending?.find(row => row.sku_id === id)?.quantity || 0 : 1000000;
const exchangePreview = computed(() => {
  if (!order.value || !form.payload.changes?.length) return null;
  const before = new Map(order.value.pending.map(row => [row.sku_id, row.quantity])), after = new Map(before), reductions = new Map(), additions = new Map();
  for (const change of form.payload.changes) {
    for (const [idKey, qtyKey, needed, total] of [['old_sku_id', 'reduce_quantity', change.action !== 'add', reductions], ['new_sku_id', 'add_quantity', change.action !== 'reduce', additions]]) {
      if (!needed) continue;
      if (!change[idKey] || !Number.isInteger(change[qtyKey]) || change[qtyKey] <= 0) return null;
      total.set(change[idKey], (total.get(change[idKey]) || 0) + change[qtyKey]);
    }
  }
  for (const [id, qty] of reductions) { if (qty > (before.get(id) || 0)) return null; after.set(id, before.get(id) - qty); }
  for (const [id, qty] of additions) after.set(id, (after.get(id) || 0) + qty);
  if (![...after.values()].some(qty => qty > 0)) return null;
  return [...after].map(([id, qty]) => ({ sku_id: id, before: before.get(id) || 0, after: qty }));
});
async function canDiscard() { if (busy.value || promotionPanel.value?.busy || importPanel.value?.busy) return false; if (!dirty.value && !recovery.value && !importPanel.value?.hasFiles) return true; try { await ElMessageBox.confirm(recovery.value ? '提交结果尚未确认，离开前建议先核对服务器记录。仍要离开吗？' : importPanel.value?.hasFiles ? '离开会清除当前选择的文件和预览，已导入的记录不会删除。确认离开吗？' : '有尚未保存的内容，离开将丢失这些修改。确认放弃吗？', '离开登记', { confirmButtonText: '放弃并离开', cancelButtonText: '继续填写', type: 'warning' }); return true; } catch { return false; } }
async function beforeClose(done) { if (await canDiscard()) { editing.value = false; clearImage(); done(); } }
async function beforeImportClose(done) { if (importPanel.value?.busy) return; if (importPanel.value?.hasFiles) { try { await ElMessageBox.confirm('关闭会清除当前文件和预览，已确认导入的批次可在导入记录中查询。确认关闭吗？', '关闭批量登记', { confirmButtonText: '关闭', cancelButtonText: '继续核对' }); } catch { return; } } done(); }
function unload(event) { if (dirty.value || recovery.value) { event.preventDefault(); event.returnValue = ''; } }
onBeforeRouteLeave(canDiscard); onBeforeRouteUpdate(canDiscard);
watch(orderNumber, value => { if (!selected.value && order.value && value.trim() !== order.value.number) clearOrder(); });
watch(() => form.payload.fee_currency, () => { if (kind.value === 'promotion' && form.payload.fee_currency === storeCurrency.value) form.payload.exchange_rate = '1'; });
watch(selected, row => { conflict.value = false; if (row?.deleted_at) dialogMode.value = false; });
watch(kind, () => { trash.value = false; lifecycle.visible = false; });
watch(kind, async () => { promotionOpen.value = false; generation++; listSequence++; busy.value = false; editing.value = false; importVisible.value = false; historyVisible.value = false; imageVisible.value = false; clearImage(); selected.value = null; recovery.value = null; order.value = null; stores.value = []; skus.value = []; selectedIds.value = []; error.value = ''; feedback.value = ''; Object.assign(filters, { order_number: route.query?.order_number || '', status: '', store_id: route.query?.store_id ? Number(route.query.store_id) : '', type: '' }); dateRange.value = []; batchId.value = ''; rows.value = []; count.value = null; summary.value = {}; page.value = 1; await searchFilterStores(); await load(); });
watch(() => route.query, async () => { filters.order_number = route.query?.order_number || ''; filters.store_id = route.query?.store_id ? Number(route.query.store_id) : ''; page.value = 1; await load(); });
onMounted(async () => { filters.order_number = route.query?.order_number || ''; filters.store_id = route.query?.store_id ? Number(route.query.store_id) : ''; window.addEventListener('beforeunload', unload); await searchFilterStores(); await load(); });
onBeforeUnmount(() => { generation++; window.removeEventListener('beforeunload', unload); clearImage(); });
</script>

<style scoped>
.registration-page { min-width: 0; }.registration-page :deep(.app-page__heading h1) { font-size: 24px; color: #16232d; }.registration-page :deep(.app-page__heading p) { font-size: 13px; color: #475569; }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); overflow: hidden; border: 1px solid #dce4e9; border-radius: 9px; background: #fff; margin-bottom: 14px; }.metrics > div { display: grid; gap: 5px; min-height: 86px; padding: 15px 16px; border-right: 1px solid #e2e8ec; }.metrics > div:last-child { border-right: 0; }.metrics span, .metrics small { color: #475569; font-size: 12px; }.metrics strong { color: #15232e; font-size: 24px; line-height: 1; font-variant-numeric: tabular-nums; }
.promotion-metrics { grid-template-columns: repeat(4, minmax(0, 1fr)) minmax(220px, 1.5fr); }
.promotion-metrics strong { overflow-wrap: anywhere; }
@media (max-width: 700px) { .promotion-metrics > div:last-child { grid-column: 1 / -1; } }
.workspace-card { min-width: 0; padding: 18px; border: 1px solid #dce4e9; border-radius: 8px; background: #fff; }.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px; }.toolbar > .el-input { flex: 1 1 235px; min-width: 200px; }.toolbar > .el-select { width: 180px; }.toolbar :deep(.el-date-editor) { flex: 0 1 300px; width: 300px; min-width: 240px; }.list-context { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; min-height: 30px; margin-bottom: 10px; font-size: 12px; color: #475569; }.list-context > .el-button { margin-left: auto; }.el-table b, .el-table small { display: block; }.el-table small { margin-top: 4px; color: #475569; }.numeric { font-variant-numeric: tabular-nums; }.workspace-card :deep(.el-table__row) { cursor: pointer; }.workspace-card :deep(.el-pagination) { justify-content: flex-end; margin-top: 16px; }.boundary, .muted { color: #475569; font-size: 12px; line-height: 1.8; }.boundary { margin: 12px 0 0; }.el-alert { margin-bottom: 12px; }
.registration-editor { color: #20313d; }.registration-editor h3 { margin: 22px 0 12px; font-size: 14px; color: #20313d; }.detail-heading, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0; }.detail-heading > span { flex: 1; font-size: 12px; color: #475569; }.registration-editor :deep(.el-button + .el-button), .registration-page :deep(.el-button + .el-button) { margin-left: 0; }.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 18px; }.form-grid > *, .change-grid > * { min-width: 0; }.registration-editor :deep(.el-select), .registration-editor :deep(.el-input-number) { width: 100%; }.order-lookup { display: flex; gap: 8px; width: 100%; }.order-note { margin: 0 0 14px; color: #334155; font-size: 13px; line-height: 1.8; }.change-row { padding: 12px; margin-bottom: 12px; border: 1px solid #dce4e9; border-radius: 6px; }.change-heading { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; font-size: 13px; }.change-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0 12px; }.field-error { color: #b91c1c; font-size: 13px; }.snapshot-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-top: 20px; padding: 0 0 16px; border-bottom: 1px solid #e2e8ec; }.snapshot-grid h3 { margin-top: 0; }.snapshot-grid ul { padding-left: 18px; margin: 0; font-size: 13px; line-height: 1.8; }.snapshot-grid p { font-size: 12px; color: #475569; }.evidence-field { display: grid; gap: 8px; margin: 14px 0; font-size: 13px; }.evidence-field input { max-width: 100%; }.evidence-list > div { display: flex; align-items: center; gap: 12px; padding: 9px 0; border-bottom: 1px solid #e2e8ec; }.evidence-list span { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 13px; }.evidence-image { display: block; max-width: 100%; height: auto; margin: auto; }.review-panel { margin-top: 20px; padding-top: 4px; border-top: 1px solid #dce4e9; }.review-panel p { font-size: 13px; line-height: 1.8; }.confirmation { padding: 14px; border: 1px solid #bfdbfe; border-radius: 6px; background: #eff6ff; font-size: 13px; }.registration-editor :deep(.el-form-item__label) { color: #334155; }.registration-editor :deep(input::placeholder), .registration-page :deep(input::placeholder) { color: #64748b; }
@media (max-width: 1000px) { .toolbar > .el-select { flex: 1 1 170px; }.toolbar :deep(.el-date-editor) { flex: 1 1 300px; } }
@media (max-width: 700px) { .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }.metrics > div { border-bottom: 1px solid #e2e8ec; }.metrics > div:nth-child(even) { border-right: 0; }.metrics > div:nth-child(n+3) { border-bottom: 0; }.workspace-card { padding: 12px; }.form-grid, .snapshot-grid, .change-grid { grid-template-columns: 1fr; }.detail-heading { align-items: flex-start; }.toolbar > .el-input { min-width: 100%; }.order-lookup { flex-wrap: wrap; } }
</style>
