<template>
  <section class="sales-workspace" :class="{ 'sales-orders': mode === 'orders', 'sales-overview': isReport, 'sales-order-report': mode === 'overview', 'sales-store-report': mode === 'stores', 'sales-sku-report': mode === 'skus' }" :aria-busy="loading">
    <header class="sales-header">
      <div>
        <p v-if="!isReport && mode !== 'orders'" class="sales-eyebrow">{{ contract.eyebrow }}</p>
        <h1>{{ contract.title }}</h1>
        <p>{{ contract.description }}</p>
      </div>
      <div class="sales-header__actions">
        <el-button v-if="canRemind" :disabled="reminderDisabled || !selectedReminderIds.length" @click="reminderOpen = true">提醒所选 {{ selectedReminderIds.length }} 条</el-button>
        <BusinessDashboardLink v-if="isReport" module="销售管理" />
        <el-tag :type="sourceTagType" effect="plain">{{ sourceStatusLabel }}</el-tag>
        <el-button v-if="canExport" :disabled="isReport && (loading || !!errorMessage || !appliedOverviewFilters)" @click="openExportDialog">{{ isReport ? '按已查询条件申请导出' : '按当前筛选申请导出' }}</el-button>
      </div>
    </header>

    <el-alert
      v-if="!isReport && mode !== 'orders'"
      title="只读分析：本模块不会执行平台改价、退款、库存调整或订单状态写回。"
      type="info"
      show-icon
      :closable="false"
    />

    <component :is="mode === 'orders' ? 'details' : 'section'" v-if="mode !== 'exports' && !isReport" class="freshness-rail" aria-label="数据新鲜度与来源">
      <summary v-if="mode === 'orders'">数据来源与范围 · {{ sourceStatusLabel }}</summary>
      <div class="freshness-rail__lead">
        <span class="status-dot" :class="sourceStatus" />
        <div><small>数据新鲜度与来源</small><strong>{{ sourceStatusLabel }}</strong></div>
      </div>
      <dl>
        <div><dt>来源更新时间（协调世界时）</dt><dd>{{ refreshedAt ? formatField(refreshedAt, { format: 'datetime' }) : '尚无来源时间' }}</dd></div>
        <div><dt>数据范围</dt><dd>当前租户 · 当前角色 · 授权门店</dd></div>
        <div><dt>币种口径</dt><dd>按来源币种分别展示，不跨币种相加</dd></div>
        <div><dt>质量检查评分</dt><dd>{{ quality.checked_rows === 0 || quality.score == null ? '尚未评估' : `${quality.score} / 100` }}</dd></div>
      </dl>
    </component>

    <div v-if="mode === 'data-quality'" class="filter-recovery">
      <span class="field-note">先读取问题与同步记录；销售事实质量统计按需读取，未读取不代表没有问题。</span>
      <el-button :loading="qualitySummaryLoading" :disabled="loading || !!errorMessage || qualityFiltersChanged || !appliedQualityFilters" @click="loadQualitySummary">读取质量统计</el-button>
      <span v-if="qualityFiltersChanged" class="field-note">筛选已修改，请先查询，再读取相同范围的质量统计。</span>
      <el-alert v-if="qualitySummaryError" :title="qualitySummaryError" type="warning" :closable="false" />
    </div>
    <p v-if="quality.checked_rows > 0 && !isReport" class="field-note">质量检查覆盖 {{ formatField(quality.checked_rows, { numeric: true }) }} 条事实记录，发现 {{ formatField(quality.problem_rows, { numeric: true }) }} 条问题。评分不代表同步成功率或 SKU 关联率。</p>

    <nav v-if="isReport && reportTabs.length" class="overview-detail-switch" aria-label="销售报表导航">
      <el-button v-for="tab in reportTabs" :key="tab.path" :type="tab.mode === mode ? 'primary' : 'default'" :aria-current="tab.mode === mode ? 'page' : undefined" @click="navigateReport(tab.path)">{{ tab.label }}</el-button>
    </nav>
    <div v-if="mode === 'skus'" class="overview-detail-switch" role="group" aria-label="SKU 汇总方式"><el-button :type="skuGrouping === 'store' ? 'primary' : 'default'" :aria-pressed="skuGrouping === 'store'" @click="changeSkuGrouping('store')">按店铺 SKU 汇总</el-button><el-button :type="skuGrouping === 'product' ? 'primary' : 'default'" :aria-pressed="skuGrouping === 'product'" @click="changeSkuGrouping('product')">按商品 SKU 汇总</el-button></div>
    <div v-if="mode === 'orders'" class="field-note"><el-button :loading="orderSummaryLoading" :disabled="loading || !!errorMessage" @click="loadOrderSummary">加载订单及仓库状态汇总</el-button><span v-if="orderSummaryError" role="alert">{{ orderSummaryError }}</span><span v-else-if="!orderSummary">按需加载，不影响订单列表读取。</span></div>
    <nav v-if="mode === 'orders' && orderSummary" class="order-status-tabs" aria-label="订单状态"><button :class="{ active: !query.status?.length }" @click="selectOrderStatus('')">全部订单 {{ orderSummary.statuses.reduce((sum,row) => sum + row.count, 0) }}</button><button v-for="row in orderSummary.statuses" :key="row.normalized_status" :class="{ active: query.status?.includes(row.normalized_status) }" @click="selectOrderStatus(row.normalized_status)">{{ statusLabel(row.normalized_status) }} {{ row.count }}</button></nav>
    <p v-if="mode === 'orders' && orderSummary?.warehouse_counts" class="field-note">其他筛选条件范围（不含订单状态）：仓库已匹配 {{ orderSummary.warehouse_counts.matched || 0 }} · 未查到 {{ orderSummary.warehouse_counts.not_found || 0 }} · 尚未查询 {{ orderSummary.warehouse_counts.not_requested || 0 }} · 其余查询状态 {{ Object.entries(orderSummary.warehouse_counts).filter(([key]) => !['matched','not_found','not_requested'].includes(key)).reduce((sum,[,value]) => sum + value, 0) }}</p>
    <el-form v-if="resolvedFilters.length" class="sales-filters" :class="{ 'order-filters': mode === 'orders' }" :model="query" label-position="top" @submit.prevent="applyFilters">
      <div class="filter-grid">
        <el-form-item v-for="filter in resolvedFilters" v-show="mode !== 'orders' || orderMoreFilters || ['date_range', 'platform', 'region', 'store_id', 'status', 'search', 'warehouse_id', 'warehouse_status'].includes(filter.key) || query[filter.key]" :key="filter.key" :label="filter.label" :class="`filter-${filter.key}`">
          <div v-if="isReport && filter.type === 'daterange'" class="quick-dates" role="group" aria-label="快捷日期"><button v-for="days in [1, 7, 15, 30]" :key="days" type="button" :aria-pressed="isQuickRange(days)" @click="applyQuickRange(days)">{{ days === 1 ? '昨天' : `过去${days}天` }}</button></div>
          <el-date-picker
            v-if="filter.type === 'daterange'"
            v-model="query[filter.key]"
            type="daterange"
            unlink-panels
            range-separator="至"
            start-placeholder="开始日期"
            end-placeholder="结束日期"
            value-format="YYYY-MM-DD"
          />
          <el-date-picker v-else-if="filter.type === 'date'" v-model="query[filter.key]" type="date" value-format="YYYY-MM-DD" clearable />
          <el-select
            v-else-if="filter.type === 'select'"
            v-model="query[filter.key]"
            placeholder="全部"
            :multiple="isMultiFilter(filter.key)"
            collapse-tags
            collapse-tags-tooltip
            clearable
            @change="filter.key === 'platform' && onPlatformChange()"
          >
            <el-option v-for="option in filter.options" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-input v-else v-model="query[filter.key]" :placeholder="filter.placeholder || `输入${filter.label}`" clearable />
        </el-form-item>
      </div>
      <div class="filter-actions">
        <el-button type="primary" native-type="submit" :loading="loading">查询</el-button>
        <el-button @click="resetFilters">重置</el-button>
        <el-button v-if="mode === 'orders'" link :aria-expanded="orderMoreFilters" @click="orderMoreFilters = !orderMoreFilters">{{ orderMoreFilters ? '收起筛选 ↑' : '更多筛选 ↓' }}</el-button>
      </div>
    </el-form>

    <p v-if="mode === 'orders' && query.internal_sku_id" class="field-note" aria-label="系统SKU限定">当前限定系统SKU ID：{{ query.internal_sku_id }} <el-button link @click="clearInternalSkuScope">取消商品限定</el-button></p>
    <div v-if="filterError" class="filter-recovery"><el-alert :title="filterError" type="warning" show-icon :closable="false" /><el-button :loading="filterLoading" @click="loadFilterOptions">重试筛选目录</el-button></div>
    <p v-if="hasUnappliedFilters" class="field-note">筛选已修改，请点击查询。当前报表与导出仍使用上次查询条件。</p>
    <p v-if="isReport && appliedOverviewFilters" class="field-note" aria-label="已查询范围">已查询范围：{{ queryScope({ dataset: mode === 'skus' ? 'sales_skus' : 'sales', filters: appliedOverviewFilters }).join(' · ') }} · 门店当地业务日期；退款按申请日期。来源时间不代表采集完整。</p>

    <el-alert
      v-if="currencyConversion"
      :title="`已按每日参考汇率自动换算为 ${currencyConversion.target}。汇率日期：${currencyConversion.rate_dates?.join('、') || '未提供'}`"
      :description="currencyConversion.formula"
      type="info"
      show-icon
      :closable="false"
    />

    <el-alert v-if="pageState === 'error'" :title="errorMessage" type="error" show-icon :closable="false" />
    <div v-if="pageState === 'error'" class="field-note"><span>{{ appliedOverviewFilters ? '保留上次成功结果及原范围，暂不可导出或穿透。' : '本次读取失败，尚不能判断该范围是否有记录。' }}</span><el-button plain @click="loadData()">重试读取</el-button></div>

    <div v-if="!errorMessage || appliedOverviewFilters && rows.length" v-loading="pageState === 'loading'" class="sales-content">
      <SalesReportTable v-if="mode === 'overview'" title="订单概览 · 最近两个有数据日期" :rows="recentOrderDays" />
      <template v-if="isReport"><SalesOverviewPanel v-for="(code, index) in reportCurrencies" :key="code" :currency-code="code" :data="overviewData" :store-report="mode === 'stores'" :report-kind="mode">
        <template v-if="mode === 'overview' && index === 0" #date-controls>
          <div class="summary-dates" role="group" aria-label="汇总数据日期筛选">
            <div class="quick-dates"><button v-for="days in [1, 7, 15, 30]" :key="days" type="button" :aria-pressed="isQuickRange(days)" @click="applyQuickRange(days)">{{ days === 1 ? '昨天' : `过去${days}天` }}</button></div>
            <el-date-picker v-model="query.date_range" type="daterange" unlink-panels range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" value-format="YYYY-MM-DD" aria-label="汇总数据日期范围" @change="applyFilters" />
          </div>
        </template>
      </SalesOverviewPanel></template>
      <SalesReportTable v-if="mode === 'overview'" title="订单汇总明细" :rows="overviewData.order_daily || []" />
      <template v-if="mode === 'skus'"><SalesReportTable title="产品销量信息" :sku-report="true" :rows="rows" @sort="sortSkus" /><el-pagination v-model:current-page="page" :page-size="pageSize" :total="total" layout="prev, pager, next, total" background @current-change="loadData(true)" /></template>
      <section v-if="metrics.length && !isReport" class="metric-grid" aria-label="核心销售指标">
        <article v-for="metric in metrics" :key="metric.code" class="metric-card">
          <div><span>{{ metric.label }}</span><small>{{ metric.definition || '当前筛选口径' }}</small></div>
          <strong>{{ metric.display }} <em>{{ metric.unit }}</em></strong>
          <p>{{ metric.change || '当前筛选范围 · 无同期对比' }}</p>
        </article>
      </section>

      <details v-if="isReport" class="overview-source">
        <summary>数据来源与质量 · {{ refreshedAt ? formatField(refreshedAt, { format: 'datetime' }) + ' 协调世界时' : '尚无来源时间' }}</summary>
        <p>当前租户 · 当前角色 · 授权门店。质量检查评分：{{ quality.checked_rows === 0 || quality.score == null ? '尚未评估' : `${quality.score} / 100` }}。评分不代表同步成功率或 SKU 关联率。</p>
        <p>只读分析，不执行平台改价、退款或订单状态写回。</p>
        <p>{{ Array.isArray(overviewData.anomalies) ? `接口返回 ${overviewData.anomalies.length} 条异常记录` : `${mode === 'stores' ? '门店报告' : '总览'}接口未提供异常明细，请到数据同步与质量核查。` }}</p>
        <p v-for="issue in overviewData.anomalies || []" :key="issue.id">{{ issueLabel(issue.issue_type) }} · {{ reportError(issue.message, '存在异常，请查看同步记录。') }} <el-button text type="primary" @click="goToIntegrations">查看同步</el-button></p>
        <el-button text type="primary" @click="router.push('/sales-management/data-quality')">查看数据同步与质量</el-button>
      </details>

      <section v-if="mode === 'data-quality'" class="sales-panel table-panel">
        <h2>数据关联缺口</h2>
        <p class="field-note">销售商品行未关联：{{ quality.linkage?.unmapped_order_items ?? '未评估' }} / {{ quality.linkage?.order_item_count ?? '未评估' }}；退款未关联订单：{{ quality.linkage?.unlinked_refunds ?? '未评估' }} / {{ quality.linkage?.refund_count ?? '未评估' }}；退款商品行未关联：{{ quality.linkage?.unmapped_refund_items ?? '未评估' }}。</p>
        <el-button v-if="canAccessPath(auth.currentUser, '/products/platform-details')" @click="router.push('/products/platform-details')">检查平台商品关联</el-button>
        <div class="panel-heading"><div><h2>同步来源</h2><p>展示接口返回的授权范围内任务，最多 100 条；查看本页不会启动同步。</p></div></div>
        <el-table :data="sources" stripe empty-text="尚无可见同步来源，或当前角色没有同步查看权限。">
          <el-table-column v-for="column in sourceColumns" :key="column.prop" :label="column.label" :min-width="column.width || 140" :align="column.numeric ? 'right' : 'left'" show-overflow-tooltip>
            <template #default="{ row }"><el-tag v-if="column.status" :type="statusType(valueAt(row, column.prop))">{{ formatField(valueAt(row, column.prop), column) }}</el-tag><span v-else>{{ formatField(valueAt(row, column.prop), column) }}</span></template>
          </el-table-column>
        </el-table>
      </section>

      <section v-if="!['overview', 'skus'].includes(mode)" class="sales-panel table-panel">
        <div class="panel-heading">
          <div><h2>{{ mode === 'orders' ? '订单列表' : contract.tableTitle }}</h2><p v-if="mode !== 'orders'">{{ contract.tableNote }}</p></div>
          <el-tag effect="plain">{{ total }} 条</el-tag>
          <details v-if="mode === 'stores'" class="store-columns"><summary>展示列</summary><div><label v-for="column in contract.columns" :key="column.prop"><input v-model="storeColumns" type="checkbox" :value="column.prop" :disabled="column.prop === 'store_name'">{{ column.label }}</label></div></details>
        </div>
        <SalesOrderCards v-if="mode === 'orders'" :rows="rows" :ordering="orderOrdering || '-created_at_utc'" :selectable="canRemind" :selection-disabled="reminderDisabled" @open="selectRow" @copy="copyReference" @sort="sortOrderCards" @selection="selectReminderRows" />
        <p v-if="mode !== 'orders'" class="field-note">金额保留两位小数，数量使用千分位；“—”表示未提供，不等于 0。时间统一为协调世界时。点击详情可核对完整字段和原始值。</p>
        <el-table ref="salesTable" v-if="mode !== 'orders' && (rows.length || pageState === 'empty')" row-key="id" @selection-change="selectReminderRows" :data="rows" :empty-text="contract.emptyText" stripe @row-click="selectRow" @sort-change="sortStores">
          <el-table-column v-if="canRemind" type="selection" width="48" :selectable="() => !reminderDisabled" />
          <el-table-column
            v-for="column in displayedColumns"
            :key="column.prop"
            :prop="column.prop"
            :label="column.label"
            :min-width="column.width || 120"
            :align="column.numeric ? 'right' : 'left'"
            :sortable="mode === 'stores' ? 'custom' : column.sortable || false"
            :fixed="mode === 'stores' && column.prop === 'store_name' ? 'left' : false"
            show-overflow-tooltip
          >
            <template #default="{ row }">
              <el-tag v-if="column.status" :type="statusType(valueAt(row, column.prop))" effect="light">{{ statusLabel(valueAt(row, column.prop)) }}</el-tag>
              <div v-else-if="mode === 'stores' && column.prop === 'store_name'" class="store-identity"><strong>{{ row.store_name || row.store_code }}</strong><small>{{ formatField(row.platform, { format: 'platform' }) }} · {{ row.region || '站点未提供' }}</small></div>
              <span v-else :class="{ 'numeric-value': column.numeric }">{{ formatField(valueAt(row, column.prop) ?? valueAt(row, column.fallback), column) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" :width="mode === 'orders' ? 150 : (['stores', 'skus', 'exports'].includes(mode) ? 190 : 100)" fixed="right">
            <template #default="{ row }">
              <el-button text type="primary" @click.stop="selectRow(row)">查看详情</el-button>
              <el-button v-if="(mode === 'stores' || mode === 'skus') && canAccessPath(auth.currentUser, '/sales-management/orders')" text type="primary" @click.stop="drillToOrders(row)">查看订单</el-button>
              <el-button v-if="mode === 'exports' && row.status === 'completed' && auth.hasPermission('reports.download')" text type="primary" :loading="downloadId === row.id" :disabled="downloadId !== null && downloadId !== row.id" @click.stop="downloadSalesExport(row)">下载文件</el-button>
              <el-button v-if="mode === 'orders'" text @click.stop="copyReference(row.external_order_id)">复制</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="pageState === 'empty'" class="guided-empty">
          <div><el-button @click="resetFilters">调整筛选</el-button><el-button v-if="mode !== 'exports'" type="primary" plain @click="goToIntegrations">检查数据接入</el-button></div>
        </div>
        <el-pagination
          v-if="total > pageSize"
          v-model:current-page="page"
          background
          layout="prev, pager, next, total"
          :page-size="pageSize"
          :total="total"
          @current-change="loadData(isReport)"
        />
      </section>
    </div>

    <component :is="mode === 'orders' ? ElDialog : ElDrawer" v-model="detailOpen" :title="mode === 'orders' ? '订单详情' : `${contract.title} · 只读详情`" size="min(960px, 100vw)" width="min(1240px, calc(100vw - 32px))" top="4vh" :class="{ 'sales-order-modal': mode === 'orders' }" :close-on-click-modal="false" @closed="!detailOpen && closeDetail()">
      <template v-if="mode === 'orders'">
        <div class="sales-order-modal__content" v-loading="detailLoading">
          <el-alert v-if="detailError" :title="detailError" type="error" :closable="false" /><el-button v-if="detailError && selectedRow" @click="selectRow(selectedRow)">重试</el-button>
          <SalesOrderDetailPanel v-if="selectedRow && !detailLoading && !detailError" :key="selectedRow.id" :order="selectedRow" @warehouse-updated="updateWarehouseSummary" @copy="copyReference" />
          <p v-if="detailLoading" role="status">正在读取订单详情…</p>
        </div>
      </template>
      <details v-if="mode !== 'orders' || (selectedRow && !detailLoading && !detailError)" :open="mode !== 'orders'" class="order-evidence">
        <summary v-if="mode === 'orders'">原始字段、商品明细与售后证据（原始时间为 UTC）</summary>
      <OrderRegistrationLinks v-if="mode === 'orders' && selectedRow" :store-id="selectedRow.store?.id || selectedRow.store_id" :order-number="selectedRow.external_order_id || ''" />
      <dl v-if="selectedRow" v-loading="detailLoading" class="detail-list">
        <div v-for="column in contract.columns" :key="column.prop"><dt>{{ column.label }}</dt><dd>{{ formatField(valueAt(selectedRow, column.prop), column) }}<small v-if="column.format === 'money' && valueAt(selectedRow, column.prop) != null" class="raw-value">原始金额：{{ rawAmount(selectedRow, column.prop) }}</small></dd></div>
      </dl>
      <section v-if="mode === 'orders' && selectedRow" class="detail-lines">
        <h3>订单补充信息</h3>
        <p class="field-note">“—”表示本地尚无已确认值，不代表零费用。原价、实付价及优惠不互相推算，商品行金额保留原采集口径；规范状态不作为实际出库依据。</p>
        <dl class="detail-list">
          <div v-for="column in orderDetailColumns" :key="column.prop"><dt>{{ column.label }}</dt><dd>{{ formatField(valueAt(selectedRow, column.prop), column) }}</dd></div>
          <div><dt>运费口径</dt><dd>{{ ({ actual: '实际运费', estimated: '预估运费' })[selectedRow.order_observations?.shipping_amount_basis] || '平台返回口径／未注明' }}</dd></div>
          <template v-if="selectedRow.platform === 'shopee'">
            <div><dt>预约单号（非订单号）</dt><dd>{{ selectedRow.order_observations?.booking_sn || '—' }}</dd></div>
            <div><dt>平台揽收时间（UTC）</dt><dd>{{ formatField(selectedRow.order_observations?.platform_pickup_at_utc, { format: 'datetime' }) }}</dd></div>
            <div><dt>平台发货截止时间（UTC）</dt><dd>{{ formatField(selectedRow.order_observations?.ship_by_at_utc, { format: 'datetime' }) }}</dd></div>
            <div><dt>平台履约方式</dt><dd>{{ selectedRow.order_observations?.fulfillment_flag || '—' }}</dd></div>
            <div><dt>实际运费已确认</dt><dd>{{ yesNo(selectedRow.order_observations?.actual_shipping_fee_confirmed) }}</dd></div>
          </template>
          <div><dt>收件人（脱敏）</dt><dd>{{ selectedRow.order_observations?.recipient_summary?.name_masked || '—' }}</dd></div>
          <div><dt>联系电话（脱敏）</dt><dd>{{ selectedRow.order_observations?.recipient_summary?.phone_masked || '—' }}</dd></div>
          <div><dt>目的地区域</dt><dd>{{ ['country', 'state', 'province', 'city'].map(key => selectedRow.order_observations?.recipient_summary?.[key]).filter(Boolean).join(' / ') || '—' }}</dd></div>
        </dl>
        <h3>平台包裹信息</h3>
        <p v-if="selectedRow.platform === 'shopee'" class="field-note">平台包裹、揽收时间和发货截止时间分别展示；不替代仓库实际出库、签收或退货入仓凭据。</p>
        <el-table v-if="selectedRow.order_observations?.packages?.length" :data="selectedRow.order_observations.packages" size="small">
          <el-table-column prop="package_number" label="包裹编号" min-width="180" />
          <el-table-column prop="package_id" label="包裹 ID" min-width="150" />
          <el-table-column label="运单号" min-width="180"><template #default="{ row }">{{ row.tracking_number || row.tracking_no || '—' }}</template></el-table-column>
          <el-table-column prop="logistics_status" label="平台物流状态" min-width="160" />
          <el-table-column prop="shipping_carrier" label="包裹物流商" min-width="160" />
          <el-table-column v-if="selectedRow.platform === 'shopee'" label="包裹商品（商品 ID / 规格 ID × 数量）" min-width="260"><template #default="{ row }">{{ row.items?.map(item => `${item.item_id || '—'} / ${item.model_id || '—'} × ${item.quantity ?? '未知'}`).join('；') || '—' }}</template></el-table-column>
        </el-table>
        <p v-else class="field-note">本地尚无平台包裹信息；查看详情不会自动补查平台，也不据此判定未发货。</p>
        <template v-if="selectedRow.platform === 'shopee' && selectedRow.order_observations?.platform_logistics">
          <h3>独立物流查询快照</h3>
          <p class="field-note">采集时间：{{ formatField(selectedRow.order_observations.platform_logistics.collected_at_utc, { format: 'datetime' }) }} UTC · {{ logisticsQueryLabel(selectedRow.order_observations.platform_logistics.status) }}。以下为平台轨迹，不代表本地仓库已出库或入仓。</p>
          <template v-for="(segment, index) in selectedRow.order_observations.platform_logistics.packages || []" :key="segment.package_number || index">
            <ShopeeLogisticsSegment :title="`包裹 ${segment.package_number || '订单级'} · 正向物流`" :segment="segment" />
            <ShopeeLogisticsSegment v-if="segment.failed_delivery_return" title="派送失败后的跨境退回" :segment="segment.failed_delivery_return" />
          </template>
        </template>
      </section>
      <section v-if="mode === 'orders' && unlinkedReturnLogistics.length" class="detail-lines">
        <h3>平台售后物流快照（尚无本地售后单）</h3>
        <p class="field-note">仅补充该订单对应的平台物流信息，未创建售后登记，也未生成仓库入仓记录。</p>
        <article v-for="snapshot in unlinkedReturnLogistics" :key="snapshot.return_sn">
          <h4>平台售后单号：{{ snapshot.return_sn }}</h4>
          <p>{{ logisticsQueryLabel(snapshot.status) }} · {{ formatField(snapshot.collected_at_utc, { format: 'datetime' }) }} UTC</p>
          <ShopeeLogisticsSegment title="买家退回验证点" :segment="snapshot.buyer_return" />
          <ShopeeLogisticsSegment title="验证仓再退给卖家（如平台提供）" :segment="snapshot.post_return" />
        </article>
      </section>
      <section v-if="mode === 'returns' && selectedRow?.platform === 'shopee'" class="detail-lines">
        <h3>平台退货物流（只读）</h3>
        <template v-if="selectedRow.platform_logistics">
          <p>{{ logisticsQueryLabel(selectedRow.platform_logistics.status) }} · {{ formatField(selectedRow.platform_logistics.collected_at_utc, { format: 'datetime' }) }} UTC</p>
          <ShopeeLogisticsSegment title="买家退回验证点" :segment="selectedRow.platform_logistics.buyer_return" />
          <ShopeeLogisticsSegment title="验证仓再退给卖家（如平台提供）" :segment="selectedRow.platform_logistics.post_return" />
        </template>
        <p v-else class="field-note">尚无已关联订单的退货轨迹快照；不会自动补查平台或推断已入仓。</p>
      </section>
      <section v-if="selectedRow?.items?.length" class="detail-lines">
        <h3>商品行</h3>
        <el-table :data="selectedRow.items" size="small">
          <el-table-column label="商品图片" width="100"><template #default="{ row }"><el-image v-if="row.platform_image_url" :src="row.platform_image_url" :preview-src-list="[row.platform_image_url]" preview-teleported fit="contain" class="sales-item-image"><template #error><span class="image-empty">暂无图片</span></template></el-image><span v-else class="image-empty">暂无图片</span></template></el-table-column>
          <el-table-column prop="seller_sku" label="平台 SKU" min-width="160" />
          <el-table-column v-if="selectedRow?.platform === 'shopee'" prop="platform_item_identity.platform_item_sku" label="原平台商品 SKU" min-width="160" />
          <el-table-column v-if="selectedRow?.platform === 'shopee'" prop="platform_item_identity.platform_model_sku" label="原平台规格 SKU" min-width="160" />
          <el-table-column label="内部 SKU" min-width="160"><template #default="{ row }">{{ row.internal_sku || '未关联' }}</template></el-table-column>
          <el-table-column prop="item_name_snapshot" label="商品" min-width="180" />
          <el-table-column v-if="mode === 'orders'" prop="variation_snapshot" label="规格" min-width="160" />
          <el-table-column v-if="mode === 'orders'" prop="external_line_id" label="商品行标识" min-width="180" />
          <el-table-column v-if="mode === 'orders'" prop="platform_product_id" label="平台商品 ID" min-width="150" />
          <el-table-column v-if="mode === 'orders'" prop="platform_variant_id" label="平台规格 ID" min-width="150" />
          <el-table-column v-if="mode === 'orders'" prop="internal_spu" label="内部 SPU" min-width="150" />
          <el-table-column v-if="mode === 'orders'" prop="raw_line_status" label="商品行原始状态" min-width="150" />
          <el-table-column prop="currency" label="币种" width="80" />
          <el-table-column v-for="column in itemColumns" :key="column.prop" :label="column.label" min-width="120" align="right"><template #default="{ row }"><span :title="String(valueAt(row, column.prop) ?? '')">{{ mode === 'returns' && column.prop === 'refund_amount' ? refundLineAmount(row) : formatField(valueAt(row, column.prop), column) }}</span><small v-if="mode === 'returns' && column.prop === 'refund_amount'" class="field-note">{{ refundAmountBasis(row) }}</small></template></el-table-column>
        </el-table>
      </section>
      <section v-if="selectedRow?.refund_returns?.length" class="detail-lines">
        <h3>退款退货</h3>
        <article v-for="refund in selectedRow.refund_returns" :key="refund.id" class="refund-card">
          <dl class="detail-list">
            <div><dt>售后单号</dt><dd>{{ displayValue(refund.external_return_id) }}</dd></div>
            <div><dt>退款单号</dt><dd>{{ displayValue(refund.external_refund_id) }}</dd></div>
            <div><dt>类型 / 状态</dt><dd>{{ statusLabel(refund.case_type) }} / {{ statusLabel(refund.normalized_status) }}</dd></div>
            <div><dt>平台售后金额</dt><dd>{{ refund.currency }} {{ formatField(refund.refund_amount, { format: 'money' }) }}</dd></div>
            <div><dt>方案是否要求退货</dt><dd>{{ yesNo(refund.requires_physical_return) }}（不代表已退回或已入仓）</dd></div>
            <div><dt>费用拆分（{{ refund.currency || '币种未提供' }}）</dt><dd>商品 {{ formatField(refund.refund_subtotal, { format: 'money' }) }} · 运费 {{ formatField(refund.refund_shipping_fee, { format: 'money' }) }} · 税 {{ formatField(refund.refund_tax, { format: 'money' }) }}</dd></div>
            <div><dt>退款标志</dt><dd>部分数量 {{ yesNo(refund.is_partial_quantity_return) }} · 金额调整 {{ yesNo(refund.is_refund_amount_adjusted) }}</dd></div>
          </dl>
          <p v-if="refund.platform === 'shopee' || selectedRow.platform === 'shopee'" class="field-note">此处为平台售后单报告金额；受理或协商中不等于退款已支付，实际财务退款以结算流水核对。</p>
          <template v-if="refund.platform_logistics">
            <p>退货轨迹查询：{{ logisticsQueryLabel(refund.platform_logistics.status) }} · {{ formatField(refund.platform_logistics.collected_at_utc, { format: 'datetime' }) }} UTC</p>
            <ShopeeLogisticsSegment title="买家退回验证点" :segment="refund.platform_logistics.buyer_return" />
            <ShopeeLogisticsSegment title="验证仓再退给卖家（如平台提供）" :segment="refund.platform_logistics.post_return" />
          </template>
          <el-table v-if="refund.items?.length" :data="refund.items" size="small">
            <el-table-column label="商品图片" width="100"><template #default="{ row }"><el-image v-if="row.platform_image_url" :src="row.platform_image_url" :preview-src-list="[row.platform_image_url]" preview-teleported fit="contain" class="sales-item-image"><template #error><span class="image-empty">暂无图片</span></template></el-image><span v-else class="image-empty">暂无图片</span></template></el-table-column>
            <el-table-column prop="seller_sku" label="平台 SKU" min-width="160" />
            <el-table-column prop="item_name_snapshot" label="商品" min-width="180" />
            <el-table-column prop="quantity" label="退款数量" width="100" align="right" />
            <el-table-column prop="currency" label="币种" width="80" />
            <el-table-column label="商品行退款金额" min-width="180" align="right"><template #default="{ row }">{{ refundLineAmount(row) }}<small class="field-note">{{ refundAmountBasis(row) }}</small></template></el-table-column>
          </el-table>
        </article>
      </section>
      <el-alert title="敏感客户字段已脱敏；详情查看不会触发平台写操作。" type="info" :closable="false" />
      </details>
      <template v-if="mode === 'orders'" #footer><span class="field-note">当前页 {{ selectedOrderIndex + 1 }} / {{ rows.length }} · 只读查看</span><el-button :disabled="selectedOrderIndex <= 0" @click="selectRow(rows[selectedOrderIndex - 1])">上一单</el-button><el-button :disabled="selectedOrderIndex < 0 || selectedOrderIndex >= rows.length - 1" @click="selectRow(rows[selectedOrderIndex + 1])">下一单</el-button><el-button @click="detailOpen = false">关闭</el-button></template>
    </component>

    <el-dialog v-model="exportDialogOpen" title="新建销售导出" width="520px">
      <el-form label-position="top">
        <el-form-item label="导出类型">
          <el-select v-model="exportForm.export_type">
            <el-option v-for="option in exportTypes" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
        </el-form-item>
        <el-alert :title="exportProgress || (mode === 'orders' ? '每批最多10000单，自动生成CSV并打包ZIP；保留来源币种，包含统一订单状态。' : '任务将继承当前租户、角色、数据范围和筛选条件，默认生成脱敏文件。')" type="info" :closable="false" />
        <p v-if="isReport" class="field-note">当前导出提供筛选范围内的销售事实明细，不是本页按日／SKU 聚合表。</p>
      </el-form>
      <template #footer><el-button @click="exportDialogOpen = false">取消</el-button><el-button type="primary" :loading="actionLoading" @click="submitExport">创建任务</el-button></template>
    </el-dialog>

    <button v-if="canRemind" type="button" class="feishu-reminder-shortcut" title="提醒当前已查询数据" aria-label="飞书提醒" :disabled="reminderDisabled" @click="reminderOpen = true">飞书提醒</button>
    <FeishuReminderDrawer v-if="canRemind" v-model="reminderOpen" :source="mode" :record-ids="selectedReminderIds" :filters="appliedReminderFilters || {}" :disabled="reminderDisabled" :allow-filtered="!route.query.reminder_id" />
  </section>
</template>

<script setup>
import FeishuReminderDrawer from '../../components/FeishuReminderDrawer.vue';
import { reminderOptions } from '../../api/feishuReminders';
import BusinessDashboardLink from '../reports/BusinessDashboardLink.vue';
import OrderRegistrationLinks from '../../components/OrderRegistrationLinks.vue';
import SalesOrderCards from '../../components/SalesOrderCards.vue';
import SalesOrderDetailPanel from '../../components/SalesOrderDetailPanel.vue';
import { computed, onMounted, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, ElDialog, ElDrawer } from 'element-plus';
import { createSalesExport, fetchSalesFilters, fetchSalesOrderDetail, fetchSalesPage, fetchOrderWorkspaceSummary } from '../../api/salesManagement';
import { downloadApiFile, formatApiError, requestApi } from '../../api/request';
import { reportResponseError, accessFailure, queryScope } from '../reports/reportContext';
import { reportError } from '../reports/reportDisplay';
import { useAuthStore } from '../../stores/auth';
import { salesPageContracts } from './pageContracts';
import { formatField, formatMetric, statusLabel, statusType, orderStatusOptions } from './display';
import ShopeeLogisticsSegment from '../../components/ShopeeLogisticsSegment.vue';
import SalesOverviewPanel from './SalesOverviewPanel.vue';
import SalesReportTable from './SalesReportTable.vue';
import { completedDateRange } from './overviewTrend';
import { canAccessPath } from '../../router/menu';

const props = defineProps({ mode: { type: String, required: true } });
const salesError = response => reportError(formatApiError(response), '销售数据读取失败，请重试或检查数据接入状态。');
const issueLabel = value => /\p{Script=Han}/u.test(String(value || '')) ? String(value) : '数据质量异常';
const router = useRouter();
const route = useRoute();
const auth = useAuthStore();
const reminderOpen = ref(false), reminderSources = ref([]), selectedReminderIds = ref([]), appliedReminderFilters = ref(null);
const canRemind = computed(() => ['orders', 'returns'].includes(props.mode) && reminderSources.value.includes(props.mode) && !auth.authorizationStale);
const reminderDisabled = computed(() => loading.value || !!errorMessage.value || !appliedReminderFilters.value || sourceStatus.value === 'mock');
function selectReminderRows(items) { selectedReminderIds.value = items.map(item => item.id); }
async function loadReminderAccess() {
  reminderSources.value = [];
  if (!['orders', 'returns'].includes(props.mode) || auth.authorizationStale) return;
  try { const response = await reminderOptions(); if (response?.success && response.data.can_send) reminderSources.value = response.data.sources; } catch { /* No shortcut without confirmed access. */ }
}
onMounted(loadReminderAccess);
watch(() => [auth.authorizationStale, auth.currentUser, props.mode], loadReminderAccess);

const UI_STATES = ['loading', 'empty', 'error', 'pending', 'stale', 'partial'];
const contract = computed(() => salesPageContracts[props.mode] || salesPageContracts.overview);
const isReport = computed(() => ['overview', 'stores', 'skus'].includes(props.mode));
const skuGrouping = ref('store'), skuOrdering = ref('-gross_sales');
const recentOrderDays = computed(() => {
  const rows = overviewData.value.order_daily || [];
  const dates = [...new Set(rows.map(row => row.date))].sort().reverse().slice(0, 2);
  return rows.filter(row => dates.includes(row.date));
});
const storeColumns = ref(['store_name', 'gross_sales', 'currency', 'valid_order_count', 'order_count', 'units_sold', 'refund_amount', 'refund_case_count', 'cancelled_order_count', 'cancelled_amount', 'net_sales']);
const displayedColumns = computed(() => props.mode === 'stores' ? storeColumns.value.map(prop => contract.value.columns.find(column => column.prop === prop)).filter(Boolean) : contract.value.columns);
const storeOrdering = ref('');
const orderOrdering = ref('');
const salesTable = ref(null);
const query = reactive({});
const orderSummary = ref(null);
const orderWarehouses = ref([]);
const orderSummaryLoading = ref(false);
const orderSummaryError = ref('');
let orderSummarySequence = 0;
let orderSummaryController = null;
let appliedOrderParams = null;
onBeforeUnmount(() => { ++orderSummarySequence; orderSummaryController?.abort(); });
async function loadOrderSummary() {
  if (!appliedOrderParams || orderSummaryLoading.value) return;
  const sequence = ++orderSummarySequence;
  orderSummaryController?.abort();
  orderSummaryController = new AbortController();
  orderSummaryLoading.value = true;
  orderSummaryError.value = '';
  try {
    const { page, page_size, ordering, status, order_statuses, include_summary, currency_basis, presentation, workspace_summary, ...summaryParams } = appliedOrderParams;
    const response = await fetchOrderWorkspaceSummary(summaryParams, orderSummaryController.signal);
    if (sequence !== orderSummarySequence) return;
    if (!response?.success) throw reportResponseError(response);
    if (!response.data?.workspace_summary) throw new Error('汇总读取失败');
    orderSummary.value = response.data.workspace_summary;
  } catch (error) {
    if (sequence !== orderSummarySequence) return;
    if (accessFailure(error)) {
      clearData();
      errorMessage.value = salesError({ message: error?.message });
    } else orderSummaryError.value = '状态汇总读取失败，可点击重试；订单列表仍可使用。';
  } finally {
    if (sequence === orderSummarySequence) orderSummaryLoading.value = false;
  }
}
function selectOrderStatus(status) { query.status = status ? [status] : []; applyFilters(); }
const filterData = reactive({ platforms: [], stores: [], currencies: [], order_statuses: [], refund_statuses: [] });
const tkOrderScope = computed(() => {
  if (props.mode !== 'orders') return false;
  const platforms = [].concat(query.platform || []).filter(Boolean);
  const stores = [].concat(query.store_id || []).filter(Boolean);
  if (platforms.some(p => p !== 'tiktok')) return false;
  return stores.length ? stores.every(id => filterData.stores.some(s => String(s.id) === String(id) && s.platform === 'tiktok')) : platforms.includes('tiktok');
});
watch(tkOrderScope, enabled => {
  if (!enabled) delete query.tk_order_type;
});
const resolvedFilters = computed(() => {
  const filters = (isReport.value
    ? [...contract.value.filters].sort((a, b) => ['platform', 'store_id', 'currency', 'date_range', 'sku'].indexOf(a.key) - ['platform', 'store_id', 'currency', 'date_range', 'sku'].indexOf(b.key))
    : contract.value.filters).filter(filter => props.mode !== 'overview' || filter.key !== 'date_range').map((filter) => ({
  ...filter,
  options: filter.options || optionsFor(filter.optionSource)
  }));
  if (props.mode === 'skus') filters.push(
    { key: 'sku_mode', label: 'SKU 查询口径', type: 'select', options: [{ label: '同商品新旧编码', value: 'related' }, { label: '来源原始编码', value: 'source' }] },
    { key: 'mapping_as_of', label: '别名核对日期', type: 'date' }
  );
  if (tkOrderScope.value) {
    const options = pairs => pairs.map(([value, label]) => ({ value, label }));
    filters.push(
      { key: 'tk_order_type', label: '订单类型', type: 'select', options: options([['sample','送样订单'],['affiliate','联盟订单']]) },
    );
  }
  if (props.mode === 'orders') {
    const names = { PH: '菲律宾', MY: '马来西亚', TH: '泰国', SG: '新加坡', VN: '越南', ID: '印度尼西亚' };
    const options = [...new Set(filterData.stores.map(store => String(store.region || '').toUpperCase()).filter(Boolean))]
      .sort().map(value => ({ value, label: `${names[value] || value} (${value})` }));
    filters.splice(filters.findIndex(filter => filter.key === 'platform') + 1, 0,
      { key: 'region', label: '国家', type: 'select', options });
  }
  return filters;
});
const loading = ref(false);
const errorMessage = ref('');
const filterError = ref('');
const filterLoading = ref(false);
let filterSequence = 0;
const rows = ref([]);
const metrics = ref([]);
const overviewData = ref({});
const currencyConversion = ref(null);
const reportCurrencies = computed(() => {
  const codes = [...new Set([overviewData.value.currency,
    ...(overviewData.value.currency_groups || []).map(group => group.currency),
    ...(overviewData.value.trend || []).flatMap(row => ['gross_sales', 'net_sales', 'refund_amount'].flatMap(field => Object.keys(row[field] || {})))
  ].filter(Boolean))].sort();
  return codes.length ? codes : [''];
});
const appliedOverviewFilters = ref(null);
const hasUnappliedFilters = computed(() => {
  if (!isReport.value || !appliedOverviewFilters.value) return false;
  const current = requestParams(), applied = appliedOverviewFilters.value;
  return [...new Set([...Object.keys(current), ...Object.keys(applied)])]
    .filter(key => !['page', 'page_size', 'ordering'].includes(key))
    .some(key => current[key] !== applied[key]);
});
const sources = ref([]);
const sourceColumns = [
  { prop: 'id', label: '任务编号', width: 100 }, { prop: 'platform', label: '平台', format: 'platform' },
  { prop: 'store_id', label: '来源标识', width: 220 }, { prop: 'resource', label: '同步内容', format: 'enum' },
  { prop: 'run_status', label: '最近运行状态', status: true },
  { prop: 'last_success_at', label: '最近成功（协调世界时）', format: 'datetime', width: 195 },
  { prop: 'last_run_at', label: '最近运行（协调世界时）', format: 'datetime', width: 195 },
  { prop: 'fetched_count', label: '最近获取记录数', numeric: true }, { prop: 'error_summary', label: '错误摘要', width: 240 }
];
const itemColumns = computed(() => props.mode === 'returns' ? [
  { prop: 'quantity', label: '退款数量', numeric: true }, { prop: 'refund_amount', label: '退款金额', format: 'money' }
] : [
  { prop: 'quantity', label: '数量', numeric: true },
  ...[['original_unit_price', '原价'], ['sale_unit_price', '折后／实付单价'], ['reported_paid_price', '平台实付价格（原口径）'], ['discount_amount', '平台明示折扣'], ['tax_amount', '商品行税额'], ['line_total_amount', '商品行金额']].map(([prop, label]) => ({ prop, label, format: 'money' }))
]);
const orderDetailColumns = [
  { prop: 'updated_at_utc', label: '平台更新时间', format: 'datetime' }, { prop: 'paid_at_utc', label: '付款时间', format: 'datetime' },
  { prop: 'cancelled_at_utc', label: '平台取消时间', format: 'datetime' }, { prop: 'completed_at_utc', label: '平台完成时间', format: 'datetime' },
  { prop: 'source_alias', label: '接入配置' }, { prop: 'line_count', label: '商品行数', numeric: true },
  { prop: 'status_mapping_version', label: '状态映射版本' },
  { prop: 'order_observations.payment_method', label: '付款方式' },
  { prop: 'order_observations.shipping_carrier', label: '物流商' },
  { prop: 'order_observations.cancel_reason', label: '平台取消原因' },
  ...[['seller_discount_amount', '商家优惠'], ['platform_discount_amount', '平台优惠'], ['shipping_amount', '运费'], ['tax_amount', '订单税额']].map(([prop, label]) => ({ prop, label, format: 'money' }))
];
const quality = ref({});
const qualitySummaryLoading = ref(false), qualitySummaryError = ref('');
let qualitySummarySequence = 0;
const appliedQualityFilters = ref(null);
const qualityFiltersChanged = computed(() => props.mode === 'data-quality' && appliedQualityFilters.value && JSON.stringify(requestParams()) !== JSON.stringify(appliedQualityFilters.value));
const sourceStatus = ref('pending');
const refreshedAt = ref('');
const total = ref(0);
const page = ref(1);
const pageSize = 20;
const selectedRow = ref(null);
const orderMoreFilters = ref(false);
function updateWarehouseSummary({ orderId, summary }) {
  if (selectedRow.value?.id !== orderId) return;
  selectedRow.value = { ...selectedRow.value, warehouse_summary: summary };
  rows.value = rows.value.map(row => row.id === orderId ? { ...row, warehouse_summary: summary } : row);
}
const unlinkedReturnLogistics = computed(() => (selectedRow.value?.order_observations?.return_logistics_snapshots || [])
  .filter(snapshot => !(selectedRow.value?.refund_returns || []).some(refund => refund.external_return_id === snapshot.return_sn)));
const detailOpen = ref(false);
const detailError = ref('');
const selectedOrderIndex = computed(() => rows.value.findIndex(row => row.id === selectedRow.value?.id));
function sortOrderCards(value) { orderOrdering.value = value; page.value = 1; loadData(); }
const detailLoading = ref(false);
const exportDialogOpen = ref(false);
const downloadId=ref(null);async function downloadSalesExport(row){
 if(downloadId.value!==null||row.status!=='completed')return;
 if(!['zip','csv','txt'].includes(row.file_format))return ElMessage.error('文件格式不受支持。');
 downloadId.value=row.id;
 try{
  const grant=await requestApi({method:'post',url:'/api/report/exports/'+row.id+'/download/',data:{}});
  if(!grant?.success)throw Error(salesError(grant));
  if(grant.data?.placeholder_only)throw Error('文件尚未生成，请重新申请导出。');
  const result=await downloadApiFile(grant.data.download_reference,'sales-details-'+row.id+'.'+row.file_format);
  if(!result?.success)throw Error(salesError(result));
 }catch(error){ElMessage.error(error?.message||'文件下载失败，请重试。');}finally{downloadId.value=null;}
}
const exportProgress = ref('');
let exportPoll = 0;
onBeforeUnmount(() => { ++exportPoll; });
const actionLoading = ref(false);
const exportForm = reactive({ export_type: 'orders' });
const exportTypes = computed(() => props.mode === 'orders' ? [{ label: '订单明细（分批 ZIP）', value: 'order_lines' }] : [
  { label: '订单汇总', value: 'orders' }, { label: '订单行', value: 'order_lines' },
  { label: '订单售后', value: 'returns' }, { label: '门店销售', value: 'store_sales' },
  { label: 'SKU 销售', value: 'sku_sales' }
]);

const permissions = computed(() => new Set(auth.currentUser?.permissions || []));
const canExport = computed(() => auth.currentUser?.is_superuser || permissions.value.has('sales_management.export'));
const reportTabs = computed(() => [
  { mode: 'overview', path: '/sales-management/overview', label: '总览' },
  { mode: 'stores', path: '/sales-management/stores', label: '门店' },
  { mode: 'skus', path: '/sales-management/skus', label: 'SKU' },
  { mode: 'returns', path: '/sales-management/returns', label: '订单售后' }
].filter(tab => canAccessPath(auth.currentUser, tab.path)));
const pageState = computed(() => loading.value ? 'loading' : errorMessage.value ? 'error' : rows.value.length ? 'success' : 'empty');
const sourceStatusLabel = computed(() => errorMessage.value ? '读取失败' : loading.value ? '正在读取' : props.mode === 'exports' && sourceStatus.value !== 'mock' ? '任务列表已读取' : sourceStatus.value === 'ready' && !refreshedAt.value ? '读取成功 · 来源时间未知' : ({
  pending: '该范围尚无订单记录', stale: '数据已过期', partial: '部分数据可用', ready: '本次读取成功', unknown: '列表已读取 · 质量统计未评估', mock: '模拟数据'
}[sourceStatus.value] || '状态待确认'));
const sourceTagType = computed(() => errorMessage.value ? 'danger' : sourceStatus.value === 'ready' && !refreshedAt.value ? 'warning' : ({ ready: 'success', partial: 'warning', stale: 'warning', pending: 'info', mock: 'info' }[sourceStatus.value] || 'info'));
let requestSequence = 0;
let detailSequence = 0;
let detailController = null;

function optionsFor(source) {
  if (source === 'order_statuses' && props.mode === 'orders') return orderStatusOptions;
  if (source === 'order_warehouses') return orderWarehouses.value;
  if (!source) return [];
  const values = filterData[source] || [];
  if (source === 'stores') {
    return values
      .filter((store) => Array.isArray(query.platform) ? !query.platform.length || query.platform.includes(store.platform) : !query.platform || store.platform === query.platform)
      .map((store) => ({ label: `${store.name} · ${store.region}`, value: store.id }));
  }
  const labels = { shopee: 'Shopee', tiktok: 'TikTok Shop' };
  const options = values.map((value) => ({
    label: source === 'currencies' ? String(value).toUpperCase() : labels[value] || statusLabel(value),
    value
  }));
  return source === 'currencies'
    ? [{ label: 'CNY', value: '__AUTO_CNY__' }, ...options]
    : options;
}

async function loadFilterOptions() {
  const current = ++filterSequence;
  filterError.value = '';
  // Export task filters are plain inputs; do not load an unrelated sales catalogue.
  if (!contract.value.filters.some(filter => filter.optionSource)) {
    filterLoading.value = false;
    Object.keys(filterData).forEach(key => { filterData[key] = []; });
    return;
  }
  filterLoading.value = true;
  try {
    const params = !isReport.value && query.platform ? { platform: query.platform } : {};
    if (['overview', 'orders', 'returns', 'stores', 'skus'].includes(props.mode)) params.catalog = 'sales';
    if (props.mode === 'data-quality') Object.assign(params, { catalog: 'quality', projection: 'dimensions' });
    const response = await fetchSalesFilters(params);
    if (current !== filterSequence) return;
    if (!response?.success || ['degraded', 'mock'].includes(response.data?.api_status)) throw new Error('筛选目录未从正式来源读取，请重试；示例门店不会用于查询。');
    Object.keys(filterData).forEach((key) => { filterData[key] = response.data?.[key] || []; });
  } catch (failure) {
    if (current !== filterSequence) return;
    Object.keys(filterData).forEach((key) => { filterData[key] = []; });
    filterError.value = salesError({ message: failure.message });
  } finally { if (current === filterSequence) filterLoading.value = false; }
}

function isMultiFilter(key) { return ((isReport.value || ['orders', 'returns'].includes(props.mode)) && ['platform', 'store_id'].includes(key)) || (props.mode === 'orders' && key === 'status'); }

function initializeFilters() {
  Object.keys(query).forEach((key) => delete query[key]);
  contract.value.filters.forEach((filter) => { query[filter.key] = filter.type === 'daterange' ? (isReport.value ? completedDateRange(30) : recentThirtyDays()) : isMultiFilter(filter.key) ? [] : ''; });
  if (Object.hasOwn(query, 'currency')) query.currency = '__AUTO_CNY__';
  if (['skus', 'orders', 'returns'].includes(props.mode)) { query.sku_mode = ''; query.mapping_as_of = ''; }
  applyRouteFilters(route.query, false);
  page.value = 1;
}

function queryArray(value) { return Array.isArray(value) ? value.flatMap(item => String(item).split(',')).filter(Boolean) : value == null || value === '' ? [] : String(value).split(',').filter(Boolean); }
function applyRouteFilters(routeQuery, load = true) {
  const from = routeQuery.date_from, to = routeQuery.date_to;
  if (routeQuery.reminder_id && Object.hasOwn(query, 'date_range')) query.date_range = [];
  if (from && to && Object.hasOwn(query, 'date_range')) query.date_range = [String(from), String(to)];
  if (Object.hasOwn(query, 'platform')) {
    const platforms = queryArray(routeQuery.platforms ?? routeQuery.platform);
    query.platform = isMultiFilter('platform') ? platforms : (platforms[0] || '');
  }
  if (Object.hasOwn(query, 'store_id')) {
    const stores = queryArray(routeQuery.store_ids ?? routeQuery.store_id).map(value => /^\d+$/.test(value) ? Number(value) : value);
    query.store_id = isMultiFilter('store_id') ? stores : (stores[0] || '');
  }
  for (const key of ['currency', 'sku', 'external_order_id', 'sku_mode', 'mapping_as_of', 'search', 'warehouse_id', 'warehouse_status']) if (routeQuery[key] != null && Object.hasOwn(query, key)) query[key] = String(routeQuery[key]);
  if (Object.hasOwn(query, 'status')) query.status = props.mode === 'orders' ? queryArray(routeQuery.order_statuses ?? routeQuery.order_status ?? routeQuery.status) : String(routeQuery.refund_status || routeQuery.status || '');
  for (const key of ['region','sku_exact','source_sku','order_exact','exclude_cancelled','unmapped_only']) {
    if (routeQuery[key] != null) query[key] = String(routeQuery[key]); else delete query[key];
  }
  if (props.mode === 'orders' && routeQuery.internal_sku_id != null) query.internal_sku_id = String(routeQuery.internal_sku_id);
  else delete query.internal_sku_id;
  if (routeQuery.currency_basis === 'CNY' && Object.hasOwn(query, 'currency')) query.currency = '__AUTO_CNY__';
  if (load) { page.value = 1; loadData(); }
}

function routeFilters() {
  const params = appliedOverviewFilters.value || requestParams();
  const filters = {};
  for (const key of ['date_from', 'date_to', 'platforms', 'store_ids', 'currency', 'currency_basis', 'sku', 'source_sku', 'external_order_id', 'sku_mode', 'mapping_as_of']) {
    if (params[key] != null && params[key] !== '') filters[key] = params[key];
  }
  if (params.currency_basis === 'CNY') filters.currency = 'CNY';
  return filters;
}
function navigateReport(path) { router.push({ path, query: routeFilters() }); }
function drillToOrders(row) {
  if (isReport.value && (loading.value || errorMessage.value || !appliedOverviewFilters.value)) return;
  if (!canAccessPath(auth.currentUser, '/sales-management/orders')) return;
  const filters = routeFilters();
  if (row?.store_id != null) filters.store_ids = String(row.store_id);
  if (row?.currency || row?.source_currency) filters.currency = row.source_currency || row.currency;
  if (props.mode === 'skus') {
    const sku = row?.source_sku || row?.seller_sku || row?.sku;
    if (sku) filters.sku = sku;
  }
  router.push({ path: '/sales-management/orders', query: filters });
}

function formatDate(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function recentThirtyDays() {
  const end = new Date();
  const start = new Date(end);
  start.setDate(start.getDate() - 29);
  return [formatDate(start), formatDate(end)];
}

function requestParams() {
  const params = { page: page.value, page_size: pageSize };
  if (['orders', 'returns'].includes(props.mode) && route.query.reminder_id) params.reminder_id = route.query.reminder_id;
  if (props.mode === 'skus') Object.assign(params, { report: 'true', grouping: skuGrouping.value, ordering: skuOrdering.value });
  if (['orders', 'returns', 'data-quality'].includes(props.mode)) params.include_summary = 'false';
  if (props.mode === 'stores' && storeOrdering.value) params.ordering = storeOrdering.value;
  if (props.mode === 'orders' && orderOrdering.value) params.ordering = orderOrdering.value;
  if (props.mode === 'orders') { params.presentation = 'workspace'; params.workspace_summary = 'false'; }
  Object.entries(query).forEach(([key, value]) => {
    if (key === 'tk_order_type' && !tkOrderScope.value) return;
    if (key === 'date_range' && value?.length === 2) {
      params.date_from = value[0];
      params.date_to = value[1];
    } else if (value !== '' && value !== null && (!Array.isArray(value) || value.length)) {
      if (key === 'currency' && value === '__AUTO_CNY__') {
        params.currency_basis = 'CNY';
        return;
      }
      if (isMultiFilter(key) && Array.isArray(value)) {
        params[key === 'platform' ? 'platforms' : key === 'status' ? 'order_statuses' : 'store_ids'] = [...value].sort().join(',');
      } else params[key] = value;
    }
  });
  return params;
}

function clearInternalSkuScope() {
  delete query.internal_sku_id;
  page.value = 1;
  loadData();
}

function normalizeRows(items) {
  return (items || []).map((item) => ({
    ...item,
    filter_summary: item.filter_summary || summarizeObject(item.filters),
    scope_summary: item.scope_summary || summarizeScope(item.data_scope)
  }));
}

function summarizeObject(value) {
  if (!value || !Object.keys(value).length) return '当前全部筛选';
  return Object.entries(value).map(([key, item]) => `${key}: ${Array.isArray(item) ? item.join('、') : item}`).join(' · ');
}

function summarizeScope(value) {
  if (!Array.isArray(value) || !value.length) return '当前授权范围';
  return value.some((scope) => scope.scope_type === 'all') ? '全部授权数据' : `${value.length} 组数据范围`;
}

async function loadQualitySummary() {
  if (props.mode !== 'data-quality' || loading.value || qualitySummaryLoading.value || qualityFiltersChanged.value || !appliedQualityFilters.value) return;
  const current = requestSequence, summarySequence = ++qualitySummarySequence;
  qualitySummaryLoading.value = true;
  qualitySummaryError.value = '';
  try {
    const response = await fetchSalesPage('data-quality', { ...appliedQualityFilters.value, include_summary: 'true' });
    if (current !== requestSequence || props.mode !== 'data-quality' || qualityFiltersChanged.value) return;
    if (!response?.success || ['mock', 'degraded'].includes(response.data?.api_status)) throw reportResponseError(response);
    quality.value = response.data?.quality || {};
    refreshedAt.value = response.data?.refreshed_at || quality.value.refreshed_at || '';
    sourceStatus.value = response.data?.source_status || 'pending';
  } catch (failure) {
    if (current === requestSequence) qualitySummaryError.value = reportError(failure.message, '质量统计读取失败，问题列表仍可使用，请重试。');
  } finally { if (summarySequence === qualitySummarySequence) qualitySummaryLoading.value = false; }
}

async function loadData(useApplied = false) {
  const sequence = ++requestSequence;
  qualitySummarySequence++;
  qualitySummaryError.value = '';
  qualitySummaryLoading.value = false;
  const params = isReport.value && useApplied === true && appliedOverviewFilters.value
    ? { ...appliedOverviewFilters.value, page: page.value, page_size: pageSize }
    : requestParams();
  if (props.mode === 'stores') {
    delete params.ordering;
    if (storeOrdering.value) params.ordering = storeOrdering.value;
  }
  if (props.mode === 'skus') params.ordering = skuOrdering.value;
  if (props.mode === 'orders') {
    const summaryFilters = value => {
      const { page, page_size, ordering, status, order_statuses, include_summary, currency_basis, presentation, workspace_summary, ...filters } = value || {};
      return JSON.stringify(filters);
    };
    const changedSummaryFilters = appliedOrderParams && summaryFilters(params) !== summaryFilters(appliedOrderParams);
    if (changedSummaryFilters) {
      ++orderSummarySequence;
      orderSummaryController?.abort();
      orderSummaryLoading.value = false;
      orderSummary.value = null;
      orderSummaryError.value = '';
    }
  }
  loading.value = true;
  selectedReminderIds.value = [];
  errorMessage.value = '';
  try {
    const response = await fetchSalesPage(props.mode, params);
    if (sequence !== requestSequence) return;
    if (!response?.success) throw reportResponseError({ ...response, message: salesError(response) });
    const data = response.data || {};
    if (props.mode === 'orders') {
      appliedOrderParams = { ...params };
      orderWarehouses.value = data.workspace_warehouses || data.workspace_summary?.warehouses || [];
    }
    if (data.api_status === 'degraded' || data.api_status === 'mock' && import.meta.env.VITE_USE_MOCK !== 'true') throw new Error(data.api_error || '读取失败，不能使用示例数据代替正式结果。');
    if (['orders', 'returns'].includes(props.mode)) {
      const { page: ignoredPage, page_size: ignoredSize, ordering: ignoredOrdering, include_summary: ignoredSummary, currency_basis: ignoredBasis, reminder_id: ignoredReminder, presentation: ignoredPresentation, workspace_summary: ignoredWorkspaceSummary, ...filters } = params;
      appliedReminderFilters.value = filters;
    }
    if (props.mode === 'data-quality') appliedQualityFilters.value = JSON.parse(JSON.stringify(params));
    currencyConversion.value = data.currency_conversion || null;
    rows.value = normalizeRows(data.results || data.issues || []);
    total.value = Number(data.count ?? rows.value.length);
    metrics.value = data.metrics?.length
      ? data.metrics.map(formatMetric)
      : (data.currency_groups || []).flatMap((group) =>
          (group.metrics || []).map((metric) => { const formatted = formatMetric(metric); return { ...formatted, code: `${group.currency}-${metric.code}`, label: `${group.currency} · ${formatted.label}` }; })
        );
    overviewData.value = isReport.value ? data : {};
    if (isReport.value) {
      const { page: ignoredPage, page_size: ignoredSize, ...filters } = params;
      appliedOverviewFilters.value = filters;
    }
    sources.value = data.sources || [];
    quality.value = data.quality || {};
    sourceStatus.value = data.api_status === 'mock' ? 'mock' : data.source_status || 'pending';
    refreshedAt.value = data.refreshed_at || data.quality?.refreshed_at || '';
    if (data.api_status === 'degraded') errorMessage.value = salesError({ ...response, message: data.api_error || response.message });
  } catch (error) {
    if (sequence !== requestSequence) return;
    errorMessage.value = salesError({ message: error?.message });
    if (!isReport.value || accessFailure(error)) clearData();
  } finally {
    if (sequence === requestSequence) loading.value = false;
  }
}

function applyFilters() { page.value = 1; selectedRow.value = null; loadData(); }
function changeSkuGrouping(grouping) { skuGrouping.value = grouping; page.value = 1; loadData(); }
function sortSkus({ prop, order }) { skuOrdering.value = order ? `${order === 'descending' ? '-' : ''}${prop}` : '-gross_sales'; page.value = 1; loadData(true); }
function sortStores({ prop, order }) {
  if (props.mode === 'orders') {
    if (order && !contract.value.columns.some(column => column.prop === prop && column.sortable === 'custom')) return;
    const next = order ? `${order === 'descending' ? '-' : ''}${prop}` : '';
    if (next === orderOrdering.value) return;
    orderOrdering.value = next;
    page.value = 1;
    selectedRow.value = null;
    loadData();
    return;
  }
  if (props.mode !== 'stores') return;
  storeOrdering.value = order ? `${order === 'descending' ? '-' : ''}${prop}` : '';
  page.value = 1;
  selectedRow.value = null;
  loadData(true);
}
function isQuickRange(days) { return JSON.stringify(query.date_range) === JSON.stringify(completedDateRange(days)); }
function applyQuickRange(days) { query.date_range = completedDateRange(days); applyFilters(); }
function resetFilters() {
  if (props.mode === 'orders') { orderOrdering.value = ''; salesTable.value?.clearSort?.(); }
  initializeFilters(); loadFilterOptions(); loadData();
}
function onPlatformChange() {
  if (isReport.value) {
    const allowed = new Set(optionsFor('stores').map(store => store.value));
    query.store_id = (Array.isArray(query.store_id) ? query.store_id : []).filter(id => allowed.has(id));
  } else query.store_id = '';
  page.value = 1;
  selectedRow.value = null;
  detailOpen.value = false;
  if (!isReport.value) loadFilterOptions();
  if (!isReport.value) loadData();
}
function clearData() {
  ++orderSummarySequence; orderSummaryController?.abort(); orderSummaryLoading.value = false;
  orderSummary.value = null; orderSummaryError.value = ''; appliedOrderParams = null;
  rows.value = []; metrics.value = []; overviewData.value = {}; sources.value = [];
  currencyConversion.value = null;
  appliedOverviewFilters.value = null;
  total.value = 0; appliedQualityFilters.value = null; quality.value = {}; refreshedAt.value = ''; sourceStatus.value = 'pending';
}
function displayValue(value) { return formatField(value); }
function valueAt(row, path) { return path?.split('.').reduce((value, key) => value?.[key], row); }
function rawAmount(row, prop) {
  const sourceValue = row?.source_amounts?.[prop];
  return sourceValue === undefined ? valueAt(row, prop) : `${row.source_currency} ${sourceValue}`;
}
function yesNo(value) { return value === null || value === undefined ? '—' : (value ? '是' : '否'); }
function refundLineAmount(row) {
  return row.amount_observations?.refund_amount_basis === 'unverified' ? '待核对' : formatField(row.refund_amount, { format: 'money' });
}
function refundAmountBasis(row) {
  const facts = row.amount_observations || {};
  const basis = ({ line_total: '行总额已核平', unit_times_quantity: '按数量核平', unverified: '行金额未核平，不计入商品退款金额汇总' })[facts.refund_amount_basis] || '平台报告原口径';
  const raw = facts.reported_refund_amount ?? facts.reported_amount_refunded ?? facts.reported_item_price;
  return raw == null ? basis : `${basis} · 原值 ${raw} ${row.source_currency || row.currency || ''}`;
}
function logisticsQueryLabel(value) { return ({ ok: '查询完成', partial: '部分未获取，需复查', unavailable: '未获取，需复查', missing_package_identity: '缺少唯一包裹号，未查询' })[value] || '未查询'; }
async function selectRow(row) {
  const sequence = ++detailSequence;
  detailController?.abort();
  selectedRow.value = row;
  detailOpen.value = true;
  detailError.value = '';
  if (props.mode !== 'orders') return;
  detailLoading.value = true;
  const controller = new AbortController();
  detailController = controller;
  let timer;
  const deadline = new Promise((_,reject) => {
    controller.signal.addEventListener('abort', () => reject(new DOMException('请求已取消','AbortError')), { once: true });
    timer = setTimeout(() => { reject(new Error('订单详情读取超时，请重试。')); controller.abort(); }, 12000);
  });
  try {
    const response = await Promise.race([
      fetchSalesOrderDetail(row.id, query.currency === '__AUTO_CNY__' ? { currency_basis: 'CNY' } : {}, { signal: controller.signal }),
      deadline
    ]);
    if (sequence !== detailSequence) return;
    if (!response?.success) { detailError.value = salesError(response); return; }
    if (response.data?.api_status === 'degraded' || response.data?.api_status === 'mock' && import.meta.env.VITE_USE_MOCK !== 'true') {
      detailError.value = /timeout|超时/i.test(response.data?.api_error || '')
        ? '订单详情读取超时，请重试。'
        : '订单详情读取失败，不能使用示例数据代替正式结果，请重试。';
      return;
    }
    selectedRow.value = response.data;
  } catch (error) {
    if (sequence === detailSequence) detailError.value = salesError({ message: error?.message });
  } finally {
    clearTimeout(timer);
    if (detailController === controller) detailController = null;
    if (sequence === detailSequence) detailLoading.value = false;
  }
}
function closeDetail() { ++detailSequence; detailController?.abort(); detailController = null; detailLoading.value = false; selectedRow.value = null; }
watch(detailOpen, value => { if (!value) closeDetail(); });
onBeforeUnmount(closeDetail);
async function copyReference(value) { await navigator.clipboard?.writeText(value || ''); ElMessage.success('已复制平台订单号'); }
function goToIntegrations() { router.push('/integrations/sync-runs'); }
function openExportDialog() { if (isReport.value && (loading.value || errorMessage.value || !appliedOverviewFilters.value)) return; if (props.mode === 'stores') exportForm.export_type = 'store_sales'; if (props.mode === 'orders') exportForm.export_type = 'order_lines'; exportDialogOpen.value = true; }
function newKey(prefix) { return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`; }

async function submitExport() {
  if (actionLoading.value || (isReport.value && (loading.value || errorMessage.value || !appliedOverviewFilters.value))) return;
  const ticket = ++exportPoll;
  actionLoading.value = true;
  exportProgress.value = '正在提交导出任务…';
  try {
    const filters = isReport.value ? { ...appliedOverviewFilters.value } : requestParams();
    for (const key of ['platforms', 'store_ids', 'order_statuses']) {
      if (filters[key] && !Array.isArray(filters[key])) filters[key] = filters[key].split(',').map(value => key === 'store_ids' ? Number(value) : value);
    }
    for (const key of ['page', 'page_size', 'ordering', 'report', 'grouping', 'presentation', 'workspace_summary', 'include_summary']) delete filters[key];
    if (props.mode === 'orders') filters.unified_status = 'true';
    let response = await createSalesExport({ export_type: exportForm.export_type, filters,
      ...(props.mode === 'orders' ? { file_format: 'zip' } : {}) }, newKey('sales-export'));
    if (response?.success && response.data?.job_id) {
      let job = response.data;
      const deadline = Date.now() + 10 * 60 * 1000;
      while (['queued', 'running'].includes(job.status)) {
        if (ticket !== exportPoll) return;
        const progress = job.progress || {};
        exportProgress.value = job.status === 'queued' ? '已排队，等待生成压缩包…' : progress.phase === 'selecting'
          ? `正在选取订单：已选 ${progress.orders_selected || 0} 单`
          : `已处理 ${progress.orders_done || 0} / ${progress.orders_total || 0} 单，${progress.batches_done || 0} / ${progress.batches_total || 0} 批`;
        if (Date.now() > deadline) throw new Error(`后台任务仍未结束，请保留任务编号 ${job.job_id} 后稍后查询。`);
        await new Promise(resolve => setTimeout(resolve, 2000));
        if (ticket !== exportPoll) return;
        const result = await fetchSalesPage('exports', { job_id: job.job_id });
        if (!result?.success) throw new Error(salesError(result));
        job = result.data;
      }
      if (job.status !== 'completed') throw new Error(job.error || '导出未完成，请重新申请。');
      response = { success: true, data: job.export };
    }
    if (!response?.success) return ElMessage.error(salesError(response));
    if (response.data?.status === 'rejected') return ElMessage.error((response.data.rejection_reason === 'row_limit_exceeded' || response.data.record_count >= 10000)
      ? '当前范围超过 10000 条导出上限，请缩小日期、国家或店铺范围后重试。' : '导出申请未通过，请查看任务中的原因。');
    exportDialogOpen.value = false;
    exportProgress.value = '生成完成，可在销售明细导出下载。';
    ElMessage.success('导出已完成，可在销售明细导出下载');
  } catch (error) {
    exportProgress.value = salesError({ message: error?.message });
    ElMessage.error(exportProgress.value);
  } finally { actionLoading.value = false; }
}

watch(() => props.mode, () => { closeDetail(); detailOpen.value = false; clearData(); initializeFilters(); loadFilterOptions(); loadData(); }, { immediate: true });
watch(() => route.query, (next, previous) => {
  if (JSON.stringify(next) === JSON.stringify(previous)) return;
  applyRouteFilters(next);
}, { deep: true });
void UI_STATES;
</script>

<style scoped>
.sales-item-image { width: 48px; height: 48px; }
.image-empty { color: #94a3b8; font-size: 12px; }
.filter-recovery { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.filter-recovery :deep(.el-alert) { flex: 1 1 280px; }
.sales-workspace { display: grid; gap: 16px; color: #172033; }
.sales-overview { gap: 12px; container: sales-overview / inline-size; min-width: 0; }
.sales-store-report .panel-heading { flex-wrap: wrap; }
.store-columns { font-size: 13px; color: #475569; }
.store-columns summary { cursor: pointer; padding: 6px 0; }
.store-columns[open] { flex-basis: 100%; }
.store-columns > div { display: flex; flex-wrap: wrap; gap: 8px 20px; padding: 10px 0; }
.store-columns label { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; }
.store-columns input { accent-color: #5941c6; }
.store-identity { display: grid; gap: 4px; }
.store-identity strong { font-weight: 500; }
.store-identity small { color: #596579; font-size: 12px; }
.sales-overview .sales-header { align-items: center; }
.sales-overview .sales-header h1 { font-size: 22px; }
.sales-overview .sales-header p { margin-top: 4px; font-size: 12px; }
.sales-overview .sales-filters { display: grid; grid-template-columns: 140px minmax(160px, 200px) 110px minmax(0, 1fr) auto; align-items: end; gap: 12px; padding: 12px 14px; border-radius: 6px; }
.sales-overview .filter-grid { display: contents; }
.sales-order-report .sales-filters { display: flex; flex-wrap: wrap; }
.sales-order-report .filter-grid :deep(.el-form-item) { flex: 0 1 200px; }
.sales-order-report .sales-filters .filter-actions { margin-left: auto; }
.summary-dates { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.summary-dates :deep(.el-date-editor) { width: 280px; max-width: 100%; flex: 0 1 280px; }
@media (max-width: 600px) {
  .summary-dates { width: 100%; }
  .summary-dates :deep(.el-date-editor) { flex: 1 1 100%; width: 100%; min-width: 0; }
  .sales-order-report .filter-grid :deep(.el-form-item) { flex: 1 1 100%; }
}
.sales-overview .filter-grid :deep(.el-form-item) { min-width: 0; margin: 0; }
.sales-overview .filter-grid :deep(.el-form-item.filter-date_range) { grid-column: 4; }
.sales-overview .filter-grid :deep(.el-form-item.filter-sku) { grid-column: 1 / 3; grid-row: 2; }
.sales-overview :deep(.filter-date_range .el-form-item__content) { display: flex; flex-wrap: nowrap; gap: 8px; }
.sales-overview :deep(.filter-date_range .el-date-editor) { flex: 1; width: 100%; min-width: 280px; height: 32px; }
.sales-overview .filter-grid :deep(.el-form-item__label) { margin-bottom: 5px; font-size: 12px; color: #475569; }
.sales-overview .filter-actions { border: 0; padding: 0; }
.sales-overview .filter-actions :deep(.el-button + .el-button) { margin-left: 0; }
.sales-overview .filter-actions :deep(.el-button--primary) { --el-button-bg-color: #5941c6; --el-button-border-color: #5941c6; --el-button-hover-bg-color: #4933aa; --el-button-hover-border-color: #4933aa; }
.overview-source { padding: 10px 14px; color: #475569; font-size: 12px; line-height: 1.7; }
.overview-source summary { cursor: pointer; width: fit-content; }
.overview-source p { margin: 8px 0; }
.quick-dates { display: inline-flex; flex: 0 0 auto; }
.quick-dates button { height: 32px; padding: 0 10px; border: 1px solid #dce3ec; background: #fff; color: #334155; cursor: pointer; font: inherit; font-size: 12px; white-space: nowrap; line-height: 1; }
.quick-dates button + button { margin-left: -1px; }
.quick-dates button:first-child { border-radius: 4px 0 0 4px; }
.quick-dates button:last-child { border-radius: 0 4px 4px 0; }
.quick-dates button:hover { background: #f4f1ff; }
.quick-dates button[aria-pressed=true] { color: #513ab9; border-color: #6952d9; background: #f4f1ff; }
.quick-dates button:focus-visible { outline: 2px solid #6952d9; outline-offset: 2px; }
.overview-detail-switch { display: flex; gap: 8px; flex-wrap: wrap; padding-top: 8px; }
@container sales-overview (max-width: 1250px) {
  .sales-sku-report .filter-grid :deep(.el-form-item.filter-date_range) { grid-row: 2; }
  .sales-sku-report .filter-grid :deep(.el-form-item.filter-sku) { grid-row: 3; }
  .sales-sku-report .sales-filters .filter-actions { grid-row: 3; }
  .sales-overview .sales-filters { grid-template-columns: minmax(120px, 1fr) minmax(160px, 1.4fr) minmax(100px, .8fr); }
  .sales-overview .filter-grid :deep(.el-form-item.filter-date_range) { grid-column: 1 / -1; }
  .sales-overview .filter-actions { grid-column: 1 / -1; }
}
@container sales-overview (min-width: 720px) and (max-width: 1250px) {
  .sales-overview .sales-filters { grid-template-columns: minmax(120px, 1fr) minmax(160px, 1.4fr) minmax(100px, .8fr) auto; }
  .sales-overview .filter-grid :deep(.el-form-item.filter-date_range) { grid-column: 1 / 4; }
  .sales-overview .filter-actions { grid-column: 4; grid-row: 2; }
}
@container sales-overview (max-width: 620px) {
  .sales-sku-report .filter-grid :deep(.el-form-item.filter-date_range) { grid-row: 3; }
  .sales-sku-report .filter-grid :deep(.el-form-item.filter-sku) { grid-column: 1 / -1; grid-row: 4; }
  .sales-sku-report .sales-filters .filter-actions { grid-column: 1 / -1; grid-row: 5; }
  .sales-overview .sales-filters { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .sales-overview .filter-grid :deep(.filter-store_id) { grid-column: 1 / -1; grid-row: 2; }
  .sales-overview .filter-grid :deep(.filter-currency) { grid-column: 2; grid-row: 1; }
  .sales-overview :deep(.filter-date_range .el-form-item__content) { flex-wrap: wrap; }
  .sales-overview :deep(.filter-date_range .el-date-editor) { flex-basis: 100%; min-width: 0; }
  .quick-dates { width: 100%; }
  .quick-dates button { flex: 1; height: 44px; padding: 0 4px; }
  .sales-store-report :deep(.el-table-fixed-column--left),
  .sales-store-report :deep(.el-table-fixed-column--right) { position: static !important; }
  .sales-store-report :deep(.el-table-fixed-column--left::before),
  .sales-store-report :deep(.el-table-fixed-column--right::before) { display: none; }
}
.sales-content, .table-panel { min-width: 0; }
.field-note { margin: 0 0 12px; color: #475569; font-size: 12px; line-height: 1.6; }
.numeric-value { font-variant-numeric: tabular-nums; white-space: nowrap; }
.raw-value { display: block; margin-top: 5px; color: #475569; font-size: 12px; }
.sales-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 24px; }
.sales-eyebrow { margin: 0 0 6px; color: #0f766e; font-size: 12px; font-weight: 750; letter-spacing: .08em; text-transform: uppercase; }
.sales-header h1 { margin: 0; font-size: 26px; letter-spacing: -.02em; }
.sales-header p:not(.sales-eyebrow) { max-width: 720px; margin: 8px 0 0; color: #64748b; font-size: 14px; line-height: 1.6; }
.sales-header__actions { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.freshness-rail { display: grid; grid-template-columns: 200px 1fr; gap: 24px; padding: 15px 18px; border: 1px solid #cbdbe0; border-radius: 8px; background: #fff; }
.freshness-rail__lead { display: flex; align-items: center; gap: 12px; }
.freshness-rail__lead div { display: grid; gap: 3px; }
.freshness-rail small, .freshness-rail dt { color: #64748b; font-size: 11px; }
.freshness-rail strong { font-size: 15px; }
.status-dot { width: 11px; height: 11px; border: 3px solid #e2e8f0; border-radius: 50%; background: #64748b; box-shadow: 0 0 0 4px #f1f5f9; }
.status-dot.ready { background: #059669; box-shadow: 0 0 0 4px #d1fae5; }
.status-dot.partial, .status-dot.stale { background: #d97706; box-shadow: 0 0 0 4px #fef3c7; }
.freshness-rail dl { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 18px; margin: 0; }
.freshness-rail dl div { min-width: 0; padding-left: 16px; border-left: 1px solid #e2e8f0; }
.freshness-rail dd { margin: 5px 0 0; color: #334155; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.sales-filters { padding: 14px 16px; border: 1px solid #dce3ec; border-radius: 8px; background: #fff; }
.filter-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 4px 12px; }
.filter-grid :deep(.el-form-item) { margin: 0 0 10px; }
.filter-grid :deep(.el-select), .filter-grid :deep(.el-date-editor) { width: 100%; }
.filter-actions { display: flex; justify-content: flex-end; gap: 8px; padding-top: 2px; border-top: 1px solid #eef2f6; }
.sales-content { display: grid; gap: 16px; min-height: 240px; }
.metric-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.metric-card { min-width: 0; padding: 16px; border: 1px solid #dce3ec; border-radius: 8px; background: #fff; box-shadow: 0 2px 8px rgba(15, 23, 42, .035); }
.metric-card > div { display: grid; gap: 5px; }
.metric-card span { color: #475569; font-size: 13px; font-weight: 650; }
.metric-card small { color: #475569; font-size: 12px; line-height: 1.5; }
.metric-card > strong { display: block; margin-top: 16px; font-size: 25px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.metric-card em { color: #64748b; font-size: 11px; font-style: normal; font-weight: 500; letter-spacing: 0; }
.metric-card p { margin: 9px 0 0; color: #64748b; font-size: 11px; }
.metric-card p.up { color: #047857; } .metric-card p.down { color: #b45309; }
.sales-panel { padding: 17px; border: 1px solid #dce3ec; border-radius: 8px; background: #fff; }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.panel-heading h2 { margin: 0; font-size: 16px; }
.panel-heading p { margin: 5px 0 0; color: #475569; font-size: 12px; line-height: 1.5; }
.guided-empty { display: grid; justify-items: center; padding: 16px 0; }
.table-panel :deep(.el-table__row) { cursor: pointer; }
.table-panel :deep(.el-pagination) { justify-content: flex-end; margin-top: 16px; }
.detail-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1px; margin: 0 0 18px; overflow: hidden; border: 1px solid #e2e8f0; border-radius: 8px; background: #e2e8f0; }
.detail-list div { min-width: 0; padding: 12px; background: #fff; }
.detail-list dt { color: #64748b; font-size: 11px; } .detail-list dd { margin: 5px 0 0; overflow-wrap: anywhere; font-size: 13px; }
.detail-lines { margin-bottom: 18px; } .detail-lines h3 { margin: 0 0 10px; font-size: 14px; }
.dialog-context { margin: 0 0 12px; color: #475569; font-size: 13px; }
@media (max-width: 1180px) { .metric-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } .freshness-rail dl { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 820px) { .sales-header { flex-direction: column; } .sales-header__actions { flex-wrap: wrap; } .freshness-rail { grid-template-columns: 1fr; } .freshness-rail dl { grid-template-columns: 1fr 1fr; } .freshness-rail dl div { padding: 0; border: 0; } }
@media (max-width: 560px) { .metric-grid, .freshness-rail dl, .detail-list { grid-template-columns: 1fr; } .sales-header__actions { align-items: stretch; flex-direction: column; width: 100%; } }
.filter-grid :deep(.el-form-item:has(.el-date-editor)) { grid-column: span 2; }
.sales-workspace :deep(.el-input__inner::placeholder) { color: #64748b; }
@media (max-width: 560px) { .filter-grid { grid-template-columns: minmax(0, 1fr); } .filter-grid :deep(.el-form-item:has(.el-date-editor)) { grid-column: auto; } }
.sales-workspace:has(.order-filters) { container: sales-orders / inline-size; }
.order-filters { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; align-items: end; }
.order-filters .filter-grid { display: contents; }
.order-filters .filter-grid :deep(.el-form-item) { min-width: 0; margin: 0; }
.order-filters .filter-grid :deep(.filter-date_range),
.order-filters .filter-grid :deep(.filter-sku) { grid-column: span 2; }
.order-filters :deep(.el-form-item__label) { margin-bottom: 6px; font-size: 12px; color: #475569; }
.order-filters :deep(.el-date-editor) { min-width: 0; width: 100%; }
.order-filters .filter-actions { border: 0; padding: 0; gap: 8px; }
.order-filters .filter-actions :deep(.el-button + .el-button) { margin-left: 0; }
@container sales-orders (max-width: 1100px) {
  .order-filters { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@container sales-orders (max-width: 720px) {
  .order-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .order-filters .filter-grid :deep(.filter-external_order_id),
  .order-filters .filter-actions { grid-column: 1 / -1; }
}
@container sales-orders (max-width: 420px) {
  .order-filters { padding: 12px; }
  .order-filters .filter-grid :deep(.el-form-item),
  .order-filters .filter-actions { grid-column: 1 / -1; }
  .order-filters .filter-actions :deep(.el-button) { min-height: 44px; flex: 1; }
}
.order-status-tabs{display:flex;flex-wrap:wrap;gap:16px;border-bottom:1px solid #dce5f0}.order-status-tabs button{padding:12px 4px;background:none;border:0;color:#576982;cursor:pointer}.order-status-tabs button.active{color:#235bd2;border-bottom:2px solid #235bd2;font-weight:600}</style>


<style scoped>
.feishu-reminder-shortcut { position: fixed; z-index: 31; right: 18px; bottom: 104px; border: 1px solid #cbd5e1; border-radius: 20px; background: #fff; color: #1d4ed8; padding: 9px 12px; cursor: pointer; box-shadow: 0 2px 8px rgb(15 23 42 / 14%); }
.feishu-reminder-shortcut:disabled { color: #94a3b8; cursor: not-allowed; }
.order-status-tabs{display:flex;flex-wrap:wrap;gap:16px;border-bottom:1px solid #dce5f0}.order-status-tabs button{padding:12px 4px;background:none;border:0;color:#576982;cursor:pointer}.order-status-tabs button.active{color:#235bd2;border-bottom:2px solid #235bd2;font-weight:600}</style>
<style>
.sales-order-modal.el-dialog { display: flex; flex-direction: column; max-height: 92vh; margin-bottom: 4vh; }
.sales-order-modal .el-dialog__body { min-height: 0; overflow: auto; padding-top: 0; }
.sales-order-modal .el-dialog__footer { flex-shrink: 0; border-top: 1px solid #dce5f0; padding-top: 14px; }
.sales-order-modal .el-dialog__footer .field-note { margin-right: 16px; }
.sales-order-modal__content { min-height: 160px; }

.sales-orders .freshness-rail{display:block;padding:10px 14px;background:transparent;border:0;margin:0;color:#576982;font-size:12px}
.sales-orders .freshness-rail summary{cursor:pointer;width:fit-content;padding:4px 0}
.sales-orders .freshness-rail[open] .freshness-rail__lead{display:none}
.sales-orders .freshness-rail dl{margin-top:12px}
.sales-orders .order-filters{gap:12px;padding:16px}
.sales-orders .table-panel{padding:0;background:transparent;border:0}
.sales-orders .table-panel>.panel-heading{padding:4px 0;margin-bottom:0}
.sales-orders .table-panel>.panel-heading h2{font-size:14px}
.sales-orders .sales-header{margin-bottom:4px}
.sales-orders .order-filters .filter-actions{flex-wrap:wrap;grid-column:span 2;justify-content:flex-start}
@container sales-orders (max-width: 560px){.sales-orders .order-filters .filter-actions{grid-column:1/-1}}
.order-status-tabs{display:flex;flex-wrap:wrap;gap:16px;border-bottom:1px solid #dce5f0}.order-status-tabs button{padding:12px 4px;background:none;border:0;color:#576982;cursor:pointer}.order-status-tabs button.active{color:#235bd2;border-bottom:2px solid #235bd2;font-weight:600}</style>
