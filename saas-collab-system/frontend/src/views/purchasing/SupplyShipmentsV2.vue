<template>
  <AppPage class="sc2-ui shipment-workbench" :title="supplier ? '发货单' : '供应商发货单'" :subtitle="supplier ? '填写采购订单的分批发货信息，并上传包含全部箱号的文件。' : '协助供应商录入发货，核对价格与到仓状态。'" :capability="error ? 'degraded' : 'connected'">
    <template #action><router-link v-if="!supplier" to="/supply-chain/count-differences">清点超发差额</router-link><el-button @click="load" :disabled="busy">刷新</el-button><el-button v-if="canManage" type="primary" @click="newShipment" :disabled="busy || !selectedOrder">新建发货草稿</el-button></template>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="notice" />
    <nav v-if="!supplier" class="shipment-state-tabs" aria-label="发货单阶段"><button v-for="item in shipmentTabs" :key="item.value" :class="{active:status===item.value}" :aria-pressed="status===item.value" @click="selectShipmentStatus(item.value)">{{item.label}}</button></nav>
    <section class="filters">
      <el-select v-model="orderId" filterable clearable :remote="!supplier" :remote-method="searchPurchaseOrders" :loading="orderSearchLoading" :disabled="!!route.query.order_id" :placeholder="supplier ? '选择采购订单' : '搜索采购单号 / 备注单号'" aria-label="选择采购订单" @visible-change="resetOrderSearchOnClose" @change="selectPurchaseOrder">
        <el-option v-for="o in displayedOrders" :key="o.id" :label="purchaseOrderLabel(o)" :value="o.id" />
        <template #footer><el-button v-if="hasMoreOrders" link :loading="ordersLoadingMore || orderSearchLoading" @click="loadMoreOrders">加载更多采购订单</el-button><span v-else class="sub">采购订单已加载完</span></template>
      </el-select>
      <el-select v-model="status" clearable placeholder="全部发货状态" aria-label="发货状态" @change="onOrderChange"><el-option label="草稿" value="draft"/><el-option label="已提交" value="submitted"/><el-option label="已清点" value="counted"/><el-option label="已作废" value="cancelled"/></el-select>
      <el-input v-model="search" clearable placeholder="发货单号 / 备注 / SPU / 新旧SKU / 商品名称" aria-label="发货单号 / 备注 / SPU / 新旧SKU / 商品名称" maxlength="200" @keyup.enter="onOrderChange" @clear="onOrderChange"/>
      <el-button @click="onOrderChange" :disabled="busy">查询</el-button>
    </section>
    <div class="table-scroll shipment-list" :class="{ 'supplier-list': supplier }" v-loading="loading">
      <el-table :data="shipments" :max-height="!supplier && selectedProgress ? 440 : 650" :row-class-name="({row}) => row.id===selectedProgress?.id ? 'selected-progress-row' : ''" empty-text="暂无发货单">
        <el-table-column label="发货单 / 采购单" min-width="225"><template #default="{row}"><el-button link type="primary" @click="supplier ? openShipment(row) : openShipmentProgress(row)">{{row.number}}</el-button><small class="sub">{{sourceOrderText(row)}}</small></template></el-table-column>
        <el-table-column v-if="!supplier" prop="supplier_name" label="供应商" min-width="105"/>
        <el-table-column label="发货方式 / 日期" min-width="145"><template #default="{row}">{{row.delivery_mode==='factory_loading'?'货柜上门装载':'送集货中心'}}<small class="sub">{{row.shipment_date}}</small></template></el-table-column>
        <el-table-column label="数量" width="85"><template #default="{row}"><strong>{{totalQty(row).toLocaleString()}}</strong><small class="sub">件</small></template></el-table-column>
        <el-table-column v-if="!supplier" label="国内运费承担" min-width="145"><template #default="{row}">{{({company_direct:'我司直付承运商',supplier_advance:'供应商代垫',supplier_borne:'供应商自担'})[row.domestic_freight_settlement_mode||'company_direct']}}</template></el-table-column>
        <el-table-column label="发货状态" width="95"><template #default="{row}"><el-tag size="small" :type="row.status==='submitted'?'success':row.status==='cancelled'?'info':'warning'">{{row.status === 'submitted' && row.inbound_counted_at ? '已清点' : statusText(row.status)}}</el-tag></template></el-table-column>
        <el-table-column label="集货情况" min-width="120"><template #default="{row}"><span class="collection-state">{{collectionStateText(row)}}</span><small class="sub">{{allocatedQty(row)}} 已分配 · {{Math.max(0,totalQty(row)-allocatedQty(row))}} 待分配</small><small v-if="shippedQty(row)>0" class="sub">{{shippedQty(row)}} 已发运 · {{Math.max(0,allocatedQty(row)-shippedQty(row))}} 待发运</small></template></el-table-column>
        <el-table-column label="批次物流" min-width="145"><template #default="{row}"><el-tag size="small" :type="row.logistics_stage==='arrived_warehouse'?'success':row.logistics_stage==='unmarked'?'info':'primary'">{{shipmentLogisticsText(row)}}</el-tag></template></el-table-column>
        <el-table-column label="箱号文件" width="80"><template #default="{row}">{{row.attachments?.length||0}} 份</template></el-table-column>
        <el-table-column label="操作" width="105" fixed="right"><template #default="{row}"><el-button link type="primary" @click="supplier ? openShipment(row) : openShipmentProgress(row)">{{supplier?'查看 / 编辑':'查看进度'}}</el-button></template></el-table-column>
      </el-table>
    </div>
    <section v-if="supplier" class="mobile-shipment-cards" aria-label="发货单">
      <article v-for="row in shipments" :key="row.id" class="mobile-shipment-card">
        <header><strong>{{ row.number || '发货单' }}</strong><el-tag :type="row.status==='submitted'?'success':row.status==='cancelled'?'info':'warning'">{{ statusText(row.status) }}</el-tag></header>
        <p>采购单：{{ sourceOrderText(row) }}</p>
        <p>{{ row.delivery_mode==='factory_loading' ? '货柜上门装载' : '送集货中心' }} · {{ row.shipment_date || '—' }} · {{ totalQty(row) }} 件</p>
        <p>集货到仓：{{ row.delivery_mode==='factory_loading' ? '不经集货中心' : row.collection_arrived ? '已到仓' : '未到仓' }} · 箱号文件：{{ row.attachments?.length || 0 }} 个</p>
        <p>批次物流：{{ shipmentLogisticsText(row) }}</p>
        <footer><el-button link type="primary" @click="openShipment(row)">查看 / 编辑</el-button></footer>
      </article>
      <p v-if="!shipments.length" class="mobile-empty">暂无发货单</p>
    </section>
    <el-pagination class="pagination" background layout="total, sizes, prev, pager, next" :total="total" :current-page="page" :page-size="limit" :page-sizes="[10,20,50]" @current-change="p=>{page=p;loadShipments()}" @size-change="s=>{limit=s;page=1;loadShipments()}"/>
    <section v-if="!supplier && selectedProgress" class="shipment-progress-panel" aria-label="发货单流程详情" v-loading="progressLoading">
      <header><div><strong>{{selectedProgress.number}}</strong><p>供应商：{{selectedProgress.supplier_name}} <span>采购单：{{selectedProgress.order_number}}</span> <el-tag size="small">{{statusText(selectedProgress.status)}}</el-tag></p></div><el-button text @click="closeProgress">收起进度</el-button></header>
      <PurchaseContractV2 v-if="selectedProgress.status==='submitted'" :shipment-id="selectedProgress.id" />
      <el-alert v-if="progressError" :title="progressError" type="error" :closable="false"/>
      <ol class="shipment-timeline"><li :class="{reached:selectedProgress.status==='submitted'}"><span class="node">1</span><div><b>供应商发货</b><el-tag size="small" :type="selectedProgress.status==='submitted'?'success':'info'">{{statusText(selectedProgress.status)}}</el-tag><p>发货数量：{{totalQty(selectedProgress)}} 件</p><p>发货日期：{{selectedProgress.shipment_date||'未填写'}}</p></div></li><li :class="{reached:allocatedQty(selectedProgress)>0}"><span class="node">2</span><div><b>集货发运</b><el-tag size="small" :type="allocatedQty(selectedProgress)?'primary':'info'">{{allocatedQty(selectedProgress)?'已分配':'待集货'}}</el-tag><p>已分配：{{allocatedQty(selectedProgress)}} 件</p><p>待分配：{{Math.max(0,totalQty(selectedProgress)-allocatedQty(selectedProgress))}} 件</p></div></li><li :class="{reached:selectedProgress.dispatch_allocations?.some(item=>item.stage!=='unmarked')}"><span class="node">3</span><div><b>物流跟踪</b><p>{{shipmentLogisticsText(selectedProgress)}}</p><p>开船 → 到港 → 到仓，按批次同步</p></div></li></ol>
      <div class="shipment-related"><div class="related-docs"><div><b>相关采购单</b><router-link to="/supply-chain/purchase-orders">{{selectedProgress.order_number}}</router-link></div><div><b>集货批次</b><router-link v-for="batch in selectedProgress.dispatch_allocations||[]" :key="batch.batch_id" :to="`/supply-chain/logistics?batch_id=${batch.batch_id}`">{{batch.batch_number}} · {{batch.quantity}} 件</router-link><span v-if="!selectedProgress.dispatch_allocations?.length">尚未集货</span></div><div><b>装箱附件</b><span>{{selectedProgress.attachments?.length||0}} 份箱号文件</span></div></div><aside class="next-action"><b>下一步操作</b><p>{{selectedProgress.status==='cancelled'?'单据已作废，仅供查阅':selectedProgress.status==='draft'?'完善商品和箱号文件后提交发货':Math.max(0,totalQty(selectedProgress)-allocatedQty(selectedProgress))?'选择剩余数量进行集货发运':'按集货批次跟进运输状态'}}</p><el-button size="small" type="primary" @click="openShipment(selectedProgress)">查看 / 编辑发货单</el-button><router-link v-if="selectedProgress.status==='submitted'" to="/supply-chain/logistics" class="dispatch-next-link">前往集货 / 物流</router-link></aside></div>
    </section>

    <el-drawer v-model="open" :title="current?.number || '新建发货草稿'" :size="fullScreenReview ? '100%' : 'min(1080px, 96vw)'" :before-close="closeDrawer" destroy-on-close class="sc2-ui">
      <template v-if="current">
        <el-alert v-if="current.status==='submitted'" title="发货单已提交；采购可调整价格，供应商可查看与下载箱号文件。" type="info" :closable="false" class="notice"/>
        <PurchaseContractV2 v-if="!supplier && current.status==='submitted'" :shipment-id="current.id" />
        <CostSettlementLinkV2 v-if="!supplier && current.status==='submitted'" kind="shipment" :id="current.id" :version="current.version" @updated="onCostUpdated" />
        <div class="form-grid"><el-form-item label="主采购订单"><el-input :model-value="current.order_number" disabled/></el-form-item><el-form-item v-if="canEdit" label="添加来源采购单"><el-select v-model="sourceOrderIds" multiple filterable placeholder="选择同供应商、国家的采购单" :disabled="busy" @change="loadSourceOrders"><el-option v-for="o in compatibleOrders" :key="o.id" :label="`${o.number} · ${o.supplier_name || ''} · ${o.country_code || ''} · ${o.currency || ''}`" :value="o.id"/></el-select></el-form-item><el-form-item label="发货日期 *"><el-date-picker v-model="form.shipment_date" type="date" value-format="YYYY-MM-DD" :disabled="!canEdit"/></el-form-item></div>
        <el-form-item label="发货方式 *"><el-select v-model="form.delivery_mode" :disabled="!canEdit" aria-label="发货方式"><el-option label="送集货中心" value="collection_center"/><el-option label="货柜上门装载" value="factory_loading"/></el-select></el-form-item><el-form-item v-if="form.delivery_mode==='factory_loading'" label="装柜地址（提交时必填）"><el-input v-model="form.loading_address" type="textarea" :disabled="!canEdit" maxlength="4000" aria-label="装柜地址" placeholder="未填写时带入供应商装柜地址或工厂地址"/></el-form-item><p v-if="form.delivery_mode==='factory_loading'" class="sub">货柜到供应商地址装载，无需集货到仓标识；提交后仍按发运批次跟踪开船、到港和目的仓到仓。</p><el-form-item label="备注"><el-input v-model="form.notes" type="textarea" :rows="2" :disabled="!canEdit"/></el-form-item>
        <DomesticTransportV2 ref="domesticTransport" :hide-save="!supplier" v-if="current.id && open" :key="current.id" :shipment="current" :supplier="supplier" :editable="canEdit || (!supplier && canManage && current.status==='submitted')" :disabled="busy && !domesticSaving" @updated="onDomesticUpdated">
        <ShipmentDomesticExpenses ref="domesticExpenses" :transport-defaults="domesticTransport?.form" hide-save v-if="current.id && !supplier" :key="current.id" :shipment="current"
          :editable="canManage && ['draft','submitted'].includes(current.status)" :disabled="busy && !domesticSaving" @updated="onDomesticUpdated"/>
        <el-button v-if="current.id && !supplier && canManage && ['draft','submitted'].includes(current.status)" type="primary" :loading="domesticSaving" :disabled="busy" @click="saveDomesticAll">保存运输与费用</el-button>
        </DomesticTransportV2>
        <p v-if="!current.id" class="sub">保存发货草稿后可选择国内承运商和填写运单号。</p>
        <section v-if="current.status==='draft' && canEdit" class="draft-steps" aria-label="发货草稿步骤"><strong>发货流程</strong><span>1 保存草稿</span><i>→</i><span>2 上传全部箱号文件</span><i>→</i><span>3 提交发货</span></section>
        <el-descriptions v-if="current.status==='submitted'" border :column="2" class="notice">
          <el-descriptions-item label="批次物流状态">{{ logisticsText(current.logistics_stage) }}</el-descriptions-item>
          <el-descriptions-item label="开船时间">{{ logisticsDate(current.logistics_dates?.departed_at) }}</el-descriptions-item>
          <el-descriptions-item label="到港时间">{{ logisticsDate(current.logistics_dates?.arrived_port_at) }}</el-descriptions-item>
          <el-descriptions-item label="目的仓到仓时间">{{ logisticsDate(current.logistics_dates?.arrived_warehouse_at) }}</el-descriptions-item>
        </el-descriptions>
        <section v-if="current.dispatch_allocations?.length" class="dispatch-allocation-history"><h3>分批集货与物流</h3><article v-for="allocation in current.dispatch_allocations" :key="allocation.batch_id" class="dispatch-allocation"><strong>{{ allocation.batch_number || `批次 ${allocation.batch_id}` }} · {{ logisticsText(allocation.stage) }} · 本批 {{ allocation.quantity }} 件</strong><p>开船：{{ logisticsDate(allocation.logistics_dates?.departed_at) }} · 到港：{{ logisticsDate(allocation.logistics_dates?.arrived_port_at) }} · 到仓：{{ logisticsDate(allocation.logistics_dates?.arrived_warehouse_at) }}</p><ul><li v-for="line in allocation.lines || []" :key="line.shipment_line_id">SKU {{ line.sku || line.sku_code || line.shipment_line_id }} · 本批 {{ line.quantity }} 件</li></ul></article></section>
        <div ref="lineReviewHeading" class="heading">
          <h3>本次发货商品</h3>
          <div>
            <el-button v-if="canEdit" type="danger" plain :disabled="busy || !form.lines.length" @click="clearShipmentLines">清空商品</el-button>
            <el-button :disabled="!form.lines.length || exportingLines" :loading="exportingLines" @click="exportShipmentLines">导出 Excel</el-button>
            <el-button :aria-pressed="fullScreenReview" @click="toggleFullScreenReview">{{ fullScreenReview ? '退出全屏' : '全屏查看' }}</el-button>
            <el-button v-if="canEdit" :disabled="busy" @click="openSkuPaste">粘贴添加 SKU</el-button>
            <el-button v-if="canEdit" @click="addLine">添加 SKU</el-button>
          </div>
        </div>
        <div class="line-review-toolbar">
          <el-input v-model="lineSearch" clearable placeholder="新旧 SKU / 商品名 / 采购单号" aria-label="搜索本次发货商品"/>
          <el-checkbox v-model="onlyLineIssues">只看异常</el-checkbox>
          <span aria-live="polite">显示 {{ visibleLines.length }} / {{ form.lines.length }} 行 · 整单 {{ totalQty({lines:form.lines}) }} 件 · {{ lineIssueCount }} 行异常</span>
          <span v-if="!supplier" aria-live="polite">
            <strong>{{ goodsValue.unpriced ? '已定价货值' : '整单货值' }} {{ anchorOrder()?.currency || 'CNY' }} {{ goodsValue.amount }}</strong>
            <span v-if="goodsValue.unpriced"> · {{ goodsValue.unpriced }} 行待补价</span>
          </span>
        </div>
        <p v-if="canEdit && !form.lines.length" class="sub">可粘贴添加 SKU，系统会匹配已选采购单的商品。</p>
        <div class="table-scroll supplier-line-table" :class="{ 'supplier-mode': supplier }"><el-table :data="visibleLines" size="small" :max-height="fullScreenReview ? 'max(220px, calc(100dvh - 235px))' : 'min(55vh, 620px)'" empty-text="没有符合条件的商品" border>
          <el-table-column type="index" :index="index => linePositions.get(visibleLines[index])" label="行" width="55"/><el-table-column label="商品图片" width="76"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="采购来源 / 商品" min-width="240"><template #default="{row}"><el-select v-if="canEdit && editingSource === row" v-model="row.purchase_line_id" filterable clearable placeholder="选择具体采购单行" @change="changePurchaseLine(row); editingSource = null"><el-option v-for="line in sourceLines" :key="line.id" :label="purchaseLineLabel(line)" :value="line.id"/></el-select><div v-else class="line-source">
            <small class="sub">{{ purchaseLine(row)?.purchase_order_number || row.purchase_order_number || '未关联采购行' }}</small>
            <el-button v-if="canEdit" link type="primary" @click="editingSource = row">更换来源</el-button>
          </div><el-select v-if="canEdit && !row.id && (!row.sku_id || editingSource === row)" v-model="row.sku_id" filterable remote reserve-keyword clearable :remote-method="searchShipmentSkus" :loading="skuOptionsLoading" placeholder="搜索 SKU / 商品名" @visible-change="visible=>visible&&loadShipmentOptions()" @change="changeLineSku(row)"><el-option v-for="sku in optionsForRow(row)" :key="sku.id" :label="`${sku.sku_code}${sku.legacy_sku_code ? ` · 旧 ${sku.legacy_sku_code}` : ''} · ${sku.product_name}`" :value="sku.id"/></el-select><DocumentSkuV2 v-if="row.sku_id" :sku="row.sku || row.sku_code" :legacy-sku-code="row.legacy_sku_code"/><small class="sub">{{ row.product_name }}</small></template></el-table-column>
          <el-table-column label="采购量 / 累计已发" min-width="145"><template #default="{row}"><span>{{ purchaseQuantity(row) }} / {{ shippedQuantity(row) }}</span><small class="sub">本次 {{ row.quantity || 0 }} · 超出 {{ excessQuantity(row) }}</small></template></el-table-column>
          <el-table-column label="发货数量" width="140"><template #default="{row}"><el-input-number v-if="canEdit" v-model="row.quantity" :min="1" :precision="0" :controls="false"/><span v-else>{{ row.quantity }}</span></template></el-table-column>
          <el-table-column v-if="!supplier" label="单价" width="150"><template #default="{row}"><el-input-number v-if="canManage && canEdit" v-model="row.unit_price" :min="0" :precision="4" :controls="false"/><el-input-number v-else-if="canPriceEdit && current.status==='submitted'" v-model="row.unit_price" :min="0" :precision="4" :controls="false"/><span v-else>{{ row.unit_price == null ? '待采购补价' : row.unit_price }}</span></template></el-table-column>
          <el-table-column label="超量提示" min-width="140"><template #default="{row}"><el-tag v-if="!purchaseLine(row) && row.sku_id" type="warning">采购单外 SKU</el-tag><el-tag v-else-if="typeof excessQuantity(row)==='number' && excessQuantity(row)>0" type="warning">超出采购 {{ excessQuantity(row) }} 件</el-tag><span v-else class="sub">{{ excessQuantity(row)==='—'?'待确认':'正常' }}</span></template></el-table-column>
          <el-table-column v-if="canEdit" label="操作" width="80"><template #default="{ row }"><el-button link type="danger" @click="removeLine(row)">移除</el-button></template></el-table-column>
        </el-table></div>
        <section v-if="supplier" class="mobile-line-cards" aria-label="本次发货商品">
          <article v-for="(row,index) in visibleLines" :key="row.id || `line-${index}`" class="mobile-line-card">
            <div class="mobile-line-heading"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/><div><DocumentSkuV2 v-if="row.sku_id" :sku="row.sku || row.sku_code" :legacy-sku-code="row.legacy_sku_code"/><small v-if="row.product_name" class="sub">{{ row.product_name }}</small><span v-if="!row.sku_id" class="sub">请选择 SKU</span></div></div>
            <el-select v-if="canEdit" v-model="row.purchase_line_id" filterable clearable placeholder="选择具体采购单行" @change="changePurchaseLine(row)"><el-option v-for="line in sourceLines" :key="line.id" :label="purchaseLineLabel(line)" :value="line.id"/></el-select>
            <el-select v-if="canEdit && !row.id" v-model="row.sku_id" filterable remote reserve-keyword clearable :remote-method="searchShipmentSkus" :loading="skuOptionsLoading" placeholder="搜索 SKU / 商品名" @visible-change="visible=>visible&&loadShipmentOptions()" @change="changeLineSku(row)"><el-option v-for="sku in optionsForRow(row)" :key="sku.id" :label="`${sku.sku_code}${sku.legacy_sku_code ? ` · 旧 ${sku.legacy_sku_code}` : ''} · ${sku.product_name}`" :value="sku.id"/></el-select>
            <div class="mobile-line-quantities"><span>采购 {{ purchaseQuantity(row) }}</span><span>已发 {{ shippedQuantity(row) }}</span><label>本次<el-input-number v-if="canEdit" v-model="row.quantity" :min="1" :precision="0" :controls="false"/><b v-else>{{ row.quantity }}</b></label></div>
            <el-tag v-if="!purchaseLine(row) && row.sku_id" type="warning">采购单外 SKU</el-tag><el-tag v-else-if="typeof excessQuantity(row)==='number' && excessQuantity(row)>0" type="warning">超出采购 {{ excessQuantity(row) }} 件</el-tag><span v-else class="sub">{{ excessQuantity(row)==='—'?'待确认':'正常' }}</span>
            <el-button v-if="canEdit" link type="danger" @click="removeLine(row)">移除</el-button>
          </article>
          <p v-if="!visibleLines.length" class="mobile-empty">没有符合条件的商品</p>
        </section>
        <p class="sub">保存和提交会处理整单商品。超出采购数量会提示，但不会阻止提交。</p>
        <el-form-item v-if="canPriceEdit && current.status==='submitted' && shipmentPriceChanged()" label="调价原因（已集货商品调价时必填）"><el-input v-model="priceReason" type="textarea" :rows="2" placeholder="请说明本次商品单价调整原因" :disabled="busy"/></el-form-item>
        <el-form-item label="箱号文件（保存草稿后上传）"><input ref="fileInput" type="file" accept=".pdf,.xlsx,.csv,.png,.jpg,.jpeg,application/pdf" :disabled="busy || !current.id || current.status!=='draft' || !canEdit" @change="uploadFile"/><p class="sub">请上传包含本次全部箱号的文件；支持 PDF、Excel、CSV、PNG、JPG，最大 10MB。提交前至少上传一份附件。</p></el-form-item>
        <div class="table-scroll attachment-table-scroll"><el-table :data="current.attachments || []" border empty-text="还没有箱号文件"><el-table-column prop="file_name" label="文件名" min-width="210"/><el-table-column label="大小" width="100"><template #default="{row}">{{ formatSize(row.file_size) }}</template></el-table-column><el-table-column prop="sha256" label="校验值" min-width="180"/><el-table-column label="操作" width="180"><template #default="{row}"><el-button link type="primary" @click="download(row)">下载</el-button><el-button v-if="canEdit" link type="danger" :disabled="busy" @click="removeAttachment(row)">移除</el-button></template></el-table-column></el-table></div>
        <el-alert v-if="formError" :title="formError" type="error" :closable="false" class="notice"/>
      </template>
      <template #footer><div class="actions"><el-button @click="open=false" :disabled="busy">关闭</el-button><el-button v-if="canEdit" @click="save" :loading="busy">保存草稿</el-button><el-button v-if="canPriceEdit && current?.status==='submitted'" @click="savePrices" :loading="busy">保存调价</el-button><el-button v-if="canEdit" type="success" :disabled="busy || !current.attachments?.length" @click="act('submit')">提交发货</el-button><el-button v-if="canEdit && current?.id" type="danger" plain :disabled="busy" @click="act('cancel')">作废</el-button><el-button v-if="!supplier && canManage && current?.status==='submitted' && current.delivery_mode!=='factory_loading' && !current.collection_arrived" type="primary" plain :disabled="busy" @click="arrived">标记到仓</el-button></div></template>
    </el-drawer>
    <el-dialog v-model="pasteOpen" title="快速粘贴添加 SKU" width="min(680px, 92vw)" append-to-body>
      <el-radio-group v-model="pasteMode" @change="pasteErrors = []">
        <el-radio-button value="sku">SKU</el-radio-button>
        <el-radio-button value="quantity">SKU + 数量</el-radio-button>
        <el-radio-button v-if="!supplier" value="price">SKU + 数量 + 单价</el-radio-button>
      </el-radio-group>
      <p class="sub">可从 Excel 粘贴，每行一个新或旧 SKU，最多 500 行。已有商品按粘贴数量覆盖；新增商品匹配已选采购来源。</p>
      <p v-if="pasteMode === 'price'" class="sub">已有商品按粘贴值更新数量和单价。</p>
      <el-input v-model="pasteText" type="textarea" :rows="8" aria-label="粘贴发货商品" @input="pasteErrors = []" />
      <el-alert v-if="pasteErrors.length" type="error" :closable="false">
        <div class="sku-paste-errors"><div v-for="message in pasteErrors" :key="message">{{ message }}</div></div>
      </el-alert>
      <template #footer>
        <el-button @click="pasteOpen = false">取消</el-button>
        <el-button type="primary" :disabled="!pasteText.trim() || busy || !canEdit" @click="applySkuPaste">解析并添加</el-button>
      </template>
    </el-dialog>
  </AppPage>
</template>

<script setup>
import { useTrackingContext } from '../../composables/useTrackingContext';
import { allocatedQty, shippedQty, collectionStateText } from './collectionState.js';
import '../../styles/supplyTypography.css';
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import AppPage from '../../components/AppPage.vue';
import ShipmentDomesticExpenses from '../../components/supply-chain/ShipmentDomesticExpenses.vue';
import DomesticTransportV2 from '../../components/supply-chain/DomesticTransportV2.vue';
import PurchaseContractV2 from '../../components/supply-chain/PurchaseContractV2.vue';
import CostSettlementLinkV2 from '../../components/supply-chain/CostSettlementLinkV2.vue';
import DocumentSkuV2 from '../../components/supply-chain/DocumentSkuV2.vue';
import DocumentProductImageV2 from '../../components/supply-chain/DocumentProductImageV2.vue';
import * as api from '../../api/supplyShipmentsV2';
import { parsePurchaseSkuPaste } from '../../utils/purchaseSkuPaste';
import { planShipmentSkuPaste, shipmentGoodsValue } from '../../utils/shipmentSkuPaste';
import { useAuthStore } from '../../stores/auth';

const props = defineProps({ supplier: { type: Boolean, default: false } });
const domesticTransport=ref(null), domesticExpenses=ref(null), domesticSaving=ref(false);
async function saveDomesticAll(){
 if(domesticSaving.value)return false;
 domesticSaving.value=true;
 try{
 const previous=current.value.version;
 if(!await domesticTransport.value?.save())return false;
 await nextTick();
 domesticExpenses.value?.advanceVersion(previous,current.value.version);
 if(!props.supplier && !await domesticExpenses.value?.save())return false;
 return true;
 }catch(e){ElMessage.error(e.message||'运输与费用保存失败');return false;}
 finally{domesticSaving.value=false;}
}

function onDomesticUpdated(data){if(current.value){Object.assign(current.value,data);const row=shipments.value.find(r=>r.id===current.value.id);if(row)Object.assign(row,data);}}
const route = useRoute();
const auth=useAuthStore();
const orders=ref([]), orderTotal=ref(0), orderOffset=ref(0), ordersLoadingMore=ref(false), shipments=ref([]), skus=ref([]), skuOptionsLoading=ref(false), skuSearch=ref(''), orderId=ref(route.query.order_id ? Number(route.query.order_id) : ''), status=ref(''), search=ref(''), page=ref(1), limit=ref(20), total=ref(0), loading=ref(false), busy=ref(false), error=ref(''), open=ref(false), current=ref(null), formError=ref(''), fileInput=ref(null), savedPayload=ref('');
const form=reactive({shipment_date:'',delivery_mode:'collection_center',loading_address:'',notes:'',lines:[]});
const sourceOrderIds=ref([]);
const priceReason=ref('');
const selectedProgress=ref(null),progressLoading=ref(false),progressError=ref('');let progressRequest=0;
const shipmentTabs=[{value:'',label:'全部'},{value:'draft',label:'待提交'},{value:'submitted',label:'已发货'},{value:'cancelled',label:'已作废'}];
function closeProgress(){++progressRequest;selectedProgress.value=null;progressLoading.value=false;}
function selectShipmentStatus(value){status.value=value;closeProgress();onOrderChange();}

async function openShipmentProgress(row){const sequence=++progressRequest;selectedProgress.value=row;progressError.value='';progressLoading.value=true;try{const result=unwrap(await api.fetchShipment(row.id,props.supplier));if(sequence===progressRequest)selectedProgress.value=result;}catch(e){if(sequence===progressRequest)progressError.value=e.message||'读取流程失败';}finally{if(sequence===progressRequest)progressLoading.value=false;}}

const orderSearch = ref('');
const orderSearchResults = ref([]);
const orderSearchTotal = ref(0);
const orderSearchOffset = ref(0);
const orderSearchLoading = ref(false);
let orderSearchGeneration = 0;

const displayedOrders = computed(() => orderSearch.value ? orderSearchResults.value : orders.value);
const hasMoreOrders = computed(() => orderSearch.value
  ? orderSearchOffset.value < orderSearchTotal.value
  : orderOffset.value < orderTotal.value);

function purchaseOrderLabel(order) {
  return [order.number, order.supplier_name || '供应商', order.country_code,
    !props.supplier && order.reference_number ? `备注单号：${order.reference_number}` : ''].filter(Boolean).join(' · ');
}

function searchPurchaseOrders(value) {
  orderSearchGeneration += 1;
  orderSearch.value = value.trim();
  orderSearchResults.value = [];
  orderSearchTotal.value = 0;
  orderSearchOffset.value = 0;
  orderSearchLoading.value = false;
  if (orderSearch.value) return loadOrderSearchPage();
}

async function loadOrderSearchPage() {
  const generation = orderSearchGeneration;
  orderSearchLoading.value = true;
  try {
    const response = await api.fetchShipmentOrders(false, {
      search: orderSearch.value, limit: orderPageSize, offset: orderSearchOffset.value,
    });
    if (generation !== orderSearchGeneration) return;
    const results = rowsOf(unwrap(response));
    orderSearchResults.value.push(...results.filter(order => order.status === 'confirmed'));
    orderSearchTotal.value = Number(response.count || 0);
    orderSearchOffset.value += orderPageSize;
  } catch (e) {
    if (generation === orderSearchGeneration) error.value = `采购订单查询失败：${e.message || '请求失败'}`;
  } finally {
    if (generation === orderSearchGeneration) orderSearchLoading.value = false;
  }
}

function selectPurchaseOrder(id) {
  const order = orderSearchResults.value.find(item => String(item.id) === String(id));
  if (order) upsertSourceOrder(order);
  onOrderChange();
}

function resetOrderSearchOnClose(visible) {
  if (!visible && orderSearch.value) searchPurchaseOrders('');
}

const selectedOrder=computed(()=>orders.value.find(o=>String(o.id)===String(orderId.value)));
const compatibleOrders=computed(()=>orders.value.filter(o=>String(o.id)!==String(current.value?.order_id)&&compatibleOrder(o,anchorOrder())));
const sourceOrders=computed(()=>orders.value.filter(o=>[current.value?.order_id,...sourceOrderIds.value].some(id=>String(id)===String(o.id))));
const sourceLines=computed(()=>sourceOrders.value.flatMap(o=>(o.lines||[]).map(line=>({...line,purchase_order_id:o.id,purchase_order_number:o.number}))));
const canManage=computed(()=>props.supplier || (!auth.authorizationStale && auth.hasPermission('supply.v2.manage')));
const canEdit=computed(()=>canManage.value && !!current.value && current.value.status==='draft' && current.value.editable!==false);
const pasteOpen = ref(false), pasteText = ref(''), pasteMode = ref('quantity'), pasteErrors = ref([]);
const goodsValue = computed(() => shipmentGoodsValue(form.lines));
watch(open, value => { if (!value) pasteOpen.value = false; });

function openSkuPaste() {
  pasteText.value = '';
  pasteMode.value = 'quantity';
  pasteErrors.value = [];
  pasteOpen.value = true;
}

function applySkuPaste() {
  if (!canEdit.value || busy.value || !pasteText.value.trim()) return;
  const mode = props.supplier && pasteMode.value === 'price' ? 'quantity' : pasteMode.value;
  const { rows, errors } = parsePurchaseSkuPaste(pasteText.value, mode);
  pasteErrors.value = errors;
  if (errors.length) return;
  const plan = planShipmentSkuPaste(rows, form.lines, sourceLines.value);
  pasteErrors.value = plan.errors;
  if (plan.errors.length) return;
  for (const { line, quantity, price } of plan.updates) {
    line.quantity = quantity;
    if (price !== null) line.unit_price = price;
  }
  form.lines.push(...plan.additions);
  lineSearch.value = '';
  onlyLineIssues.value = false;
  pasteOpen.value = false;
  ElMessage.success(`已更新 ${plan.updates.length} 行，新增 ${plan.additions.length} 行。`);
}
const canPriceEdit=computed(()=>!props.supplier && canManage.value && !!current.value && current.value.price_editable!==false);
const dirty=computed(()=>JSON.stringify(payload())!==savedPayload.value);
const pendingKeys=new Map();
let skuOptionsRequest=0;
function unwrap(r){if(!r?.success)throw new Error(r?.message||'请求失败');return r.data;}
function rowsOf(data){return Array.isArray(data)?data:(data?.results||data?.items||data?.rows||[]);}
const orderPageSize=20;
async function loadOrderPage(reset=false){if(reset){orders.value=[];orderOffset.value=0;}ordersLoadingMore.value=true;try{const response=await api.fetchShipmentOrders(props.supplier,{limit:orderPageSize,offset:orderOffset.value});orders.value.push(...rowsOf(unwrap(response)).filter(o=>o.status==='confirmed'&&!orders.value.some(old=>String(old.id)===String(o.id))));orderTotal.value=Number(response.count||0);orderOffset.value+=orderPageSize;return '';}catch(e){const problem=`采购订单加载失败：${e.message||'请求失败'}`;error.value=problem;return problem;}finally{ordersLoadingMore.value=false;}}
async function loadMoreOrders() {
  if (!hasMoreOrders.value || ordersLoadingMore.value || orderSearchLoading.value) return;
  if (orderSearch.value) await loadOrderSearchPage();
  else await loadOrderPage();
}
async function load(){error.value='';let routeProblem='';const shipmentProblem=await loadShipments();const orderProblem=await loadOrderPage(true);if(orderProblem||shipmentProblem)error.value=orderProblem||shipmentProblem;if(orderId.value&&!orders.value.some(o=>String(o.id)===String(orderId.value))){try{const detail=unwrap(await api.fetchShipmentOrder(orderId.value,props.supplier));if(detail.status==='confirmed')orders.value.unshift(detail);else if(route.query.order_id)routeProblem='链接中的采购订单尚未确认，发货单目前不可见。';}catch(e){if(route.query.order_id)routeProblem=`无法读取指定采购订单：${e.message||'请求失败'}`;}}if(routeProblem)error.value=routeProblem;}
async function loadShipments(){loading.value=true;try{const response=await api.fetchShipments(props.supplier,{summary:1,limit:limit.value,offset:(page.value-1)*limit.value,...(search.value.trim()?{search:search.value.trim()}:{}),...(status.value?{status:status.value}:{}),...(orderId.value?{order_id:orderId.value}:{})});const data=unwrap(response);shipments.value=rowsOf(data);total.value=Number(response.count||0);return '';}catch(e){const problem=`发货单加载失败：${e.message||'请求失败'}`;error.value=problem;return problem;}finally{loading.value=false;}}
function onOrderChange(){closeProgress();page.value=1;loadShipments();}
watch(()=>route.query.order_id,(v)=>{if(v){orderId.value=Number(v);onOrderChange();}});
function statusText(s){return {draft:'草稿',submitted:'已提交',cancelled:'已作废'}[s]||s;}
function logisticsText(s){return {unmarked:'未标记',departed:'开船',arrived_port:'到港',arrived_warehouse:'到仓',split:'分批运输'}[s]||'未标记';}
function shipmentLogisticsText(row){const allocations=row.dispatch_allocations||[];if(!allocations.length)return logisticsText(row.logistics_stage);return `${allocations.length} 个批次 · ${allocations.map(item=>logisticsText(item.stage)).join(' / ')}`;}
function logisticsDate(value){return value?new Date(value).toLocaleString():'未记录';}
function totalQty(s){return (s.lines||[]).reduce((n,l)=>n+Number(l.quantity||0),0);}
function shipmentPriceChanged(){
  const price=value=>value==null||value===''?null:Number(value);
  return form.lines.some(line=>{
    const original=(current.value?.lines||[]).find(item=>String(item.id)===String(line.id));
    return original && price(line.unit_price)!==price(original.unit_price);
  });
}
function cleanLine(l){return { ...(l.id?{id:l.id}:{}),sku_id:l.sku_id, purchase_line_id:l.purchase_line_id??null,quantity:Number(l.quantity), ...(!props.supplier?{unit_price:l.unit_price==null||l.unit_price===''?null:Number(l.unit_price)}:{})};}
function payload(){return {shipment_date:form.shipment_date,delivery_mode:form.delivery_mode,...(form.delivery_mode==='factory_loading'?{loading_address:form.loading_address}:{}),notes:form.notes,lines:form.lines.map(cleanLine)};}
function editForm(s){current.value=s;Object.assign(form,{shipment_date:s.shipment_date||today(),delivery_mode:s.delivery_mode||'collection_center',loading_address:s.loading_address||'',notes:s.notes||'',lines:(s.lines||[]).map(l=>({...l,quantity:Number(l.quantity),unit_price:l.unit_price==null?null:Number(l.unit_price)}))});savedPayload.value=JSON.stringify(payload());formError.value='';}
function compatibleOrder(a,b){if(!a||!b)return false;return ['supplier_id','country_code'].every(k=>a[k]==null||b[k]==null||String(a[k]).toLowerCase()===String(b[k]).toLowerCase());}
function upsertSourceOrder(order){const index=orders.value.findIndex(o=>String(o.id)===String(order.id));if(index<0)orders.value.push(order);else orders.value.splice(index,1,order);}
function anchorOrder(){return orders.value.find(o=>String(o.id)===String(current.value?.order_id))||current.value;}
async function loadSourceOrders(ids){ids=[...new Set([...ids,...form.lines.map(l=>l.purchase_order_id).filter(id=>id&&String(id)!==String(current.value?.order_id))])];const accepted=[];for(const id of ids){let o=orders.value.find(item=>String(item.id)===String(id));if(!o?.lines){try{o=unwrap(await api.fetchShipmentOrder(id,props.supplier));if(o.status==='confirmed')upsertSourceOrder(o);}catch(e){formError.value=`采购单 ${id} 加载失败：${e.message||'请求失败'}`;continue;}}if(compatibleOrder(o,anchorOrder()))accepted.push(id);else formError.value=`采购单 ${o.number||id} 与主采购单的供应商或国家不一致。`;}sourceOrderIds.value=accepted;}
function purchaseLineLabel(line){if(!line)return '采购来源待确认';return `${line.purchase_order_number||current.value?.order_number||''} · ${line.sku||line.sku_code||''} · ${line.product_name||line.name||''} · ${line.id}`;}
function changePurchaseLine(row){const line=sourceLines.value.find(l=>String(l.id)===String(row.purchase_line_id));if(!line)return;row.sku_id=line.sku_id;row.sku=line.sku||line.sku_code;row.product_name=line.product_name||line.name;row.legacy_sku_code=line.legacy_sku_code||'';row.purchase_order_id=line.purchase_order_id;row.unit_price=line.unit_price==null?null:Number(line.unit_price);}
function today(){const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;}
function mutate(slot,data,execute){const fingerprint=JSON.stringify(data);let pending=pendingKeys.get(slot);if(!pending||pending.fingerprint!==fingerprint){pending={fingerprint,key:api.createIdempotencyKey()};pendingKeys.set(slot,pending);}return execute(pending.key).then(response=>{const result=unwrap(response);pendingKeys.delete(slot);return result;});}
function mergeSnapshot(data){if(!data)return;current.value={...current.value,...data};}
async function newShipment() {
  if (!canManage.value || busy.value || !selectedOrder.value) return;
  const requestedOrderId = selectedOrder.value.id;
  busy.value = true;
  try {
    const order = unwrap(await api.fetchShipmentOrder(requestedOrderId, props.supplier));
    if (String(orderId.value) !== String(requestedOrderId)) return;
    if (order.status !== 'confirmed') throw new Error('只有已确认采购单可以新建发货单。');
    upsertSourceOrder(order);
    editForm({ id: null, order_id: order.id, order_number: order.number, status: 'draft', version: 0, attachments: [], lines: [] });
    sourceOrderIds.value = [];
    lineSearch.value = '';
    onlyLineIssues.value = false;
    open.value = true;
  } catch (e) {
    error.value = e.message || '读取采购订单失败';
  } finally {
    busy.value = false;
  }
}
let shipmentDetailSequence=0;
async function resolveShipmentDraft(){if(busy.value||domesticSaving.value)return false;const dirtyNow=dirty.value||domesticTransport.value?.dirty||domesticExpenses.value?.dirty;if(!dirtyNow)return true;let action;try{await ElMessageBox.confirm('存在未保存的发货、运输或费用修改。确认=保存并继续；取消=放弃修改；关闭提示=继续编辑。','未保存的发货单',{type:'warning',confirmButtonText:'保存并继续',cancelButtonText:'放弃修改',distinguishCancelAndClose:true,closeOnClickModal:false});action='save';}catch(result){if(result==='cancel')action='discard';else action='continue';}if(action==='continue')return false;if(action==='discard')return true;return dirty.value?await save():await saveDomesticAll();}
async function openShipment(row){if(open.value&&String(current.value?.id)!==String(row.id)&&!await resolveShipmentDraft())return;const sequence=++shipmentDetailSequence;busy.value=true;try{const shipment=unwrap(await api.fetchShipment(row.id,props.supplier));if(sequence!==shipmentDetailSequence)return;const ids=[...(shipment.order_ids||[]),...(shipment.orders||[]).map(o=>o.id),...(shipment.lines||[]).map(l=>l.purchase_order_id),shipment.order_id].filter((id,i,a)=>id!=null&&a.findIndex(x=>String(x)===String(id))===i);sourceOrderIds.value=ids.filter(id=>String(id)!==String(shipment.order_id));for(const id of ids){if(orders.value.some(order=>String(order.id)===String(id)&&order.lines))continue;try{const order=unwrap(await api.fetchShipmentOrder(id,props.supplier));if(order.status==='confirmed')upsertSourceOrder(order);}catch{}}if(sequence!==shipmentDetailSequence)return;editForm(shipment);open.value=true;}catch(e){if(sequence===shipmentDetailSequence)error.value=e.message||'读取发货单失败';}finally{if(sequence===shipmentDetailSequence)busy.value=false;}}
function optionsForRow(row){const list=[...skus.value];if(row.sku_id&&!list.some(s=>String(s.id)===String(row.sku_id)))list.unshift({id:row.sku_id,sku_code:row.sku||row.sku_code||String(row.sku_id),legacy_sku_code:row.legacy_sku_code||'',product_name:row.product_name||''});return list;}
async function loadShipmentOptions(search=skuSearch.value){skuSearch.value=search||'';const request=++skuOptionsRequest;skuOptionsLoading.value=true;try{const response=unwrap(await api.fetchShipmentOptions(props.supplier,{search:skuSearch.value,limit:50,offset:0}));if(request===skuOptionsRequest)skus.value=Array.isArray(response)?response:(response?.skus||[]);}catch(e){if(request===skuOptionsRequest)formError.value=`SKU 选项加载失败：${e.message||'请求失败'}`;}finally{if(request===skuOptionsRequest)skuOptionsLoading.value=false;}}
function searchShipmentSkus(query){loadShipmentOptions(query);}
function changeLineSku(row){const sources=sourceLines.value.filter(l=>String(l.sku_id)===String(row.sku_id));if(sources.length===1){row.purchase_line_id=sources[0].id;row.purchase_order_id=sources[0].purchase_order_id;}else row.purchase_line_id=null;const sku=skus.value.find(s=>String(s.id)===String(row.sku_id));row.sku=sku?.sku_code;row.legacy_sku_code=sku?.legacy_sku_code||'';row.image_preview_url=sku?.image_preview_url||'';row.product_name=sku?.product_name;row.unit_price=sources.length===1&&sources[0].unit_price!=null?Number(sources[0].unit_price):null;}
function sourceOrderText(row){const list=row.orders?.map(o=>o.number)||row.order_numbers||[];return [...new Set((list.length?list:[row.order_number]).filter(Boolean))].join('、')||'—';}
function purchaseLine(row){if(row.purchase_line_id)return sourceLines.value.find(l=>String(l.id)===String(row.purchase_line_id));const matches=sourceLines.value.filter(l=>String(l.sku_id)===String(row.sku_id));return matches.length===1?matches[0]:null;}
function purchaseQuantity(row){const line=purchaseLine(row);return line?.quantity??'—';}
function shippedQuantity(row){const line=purchaseLine(row);return line?.shipped_quantity??'—';}
function excessQuantity(row){const line=purchaseLine(row);if(!line)return row.sku_id?'采购单外 SKU':0;const purchased=Number(line.quantity),shipped=line.shipped_quantity!=null?Number(line.shipped_quantity):line.unshipped_quantity!=null?Math.max(0,Number(line.quantity)-Number(line.unshipped_quantity)):NaN;if(!Number.isFinite(purchased)||!Number.isFinite(shipped))return '—';const proposed=current.value?.status==='draft'?form.lines.filter(item=>String(item.purchase_line_id)===String(line.id)).reduce((sum,item)=>sum+Number(item.quantity||0),0):0;return Math.max(0,shipped+proposed-purchased);}
const exportingLines = ref(false);

async function exportShipmentLines() {
  if (exportingLines.value || !form.lines.length) return;
  const showPrice = !props.supplier;
  const filename = String(current.value?.number || '发货草稿').replace(/[\\/:*?"<>|]/g, '_');
  const headers = ['行号', '采购单号', '新 SKU', '旧 SKU', '商品名称', '采购量', '累计已发', '发货数量'];
  if (showPrice) headers.push('单价');
  headers.push('超量提示');
  const rows = form.lines.map((row, index) => {
    const source = purchaseLine(row);
    const excess = excessQuantity(row);
    const cells = [
      index + 1, source?.purchase_order_number || row.purchase_order_number || '',
      row.sku || row.sku_code || '', row.legacy_sku_code || '', row.product_name || '',
      purchaseQuantity(row), shippedQuantity(row), row.quantity ?? '',
    ];
    if (showPrice) cells.push(row.unit_price ?? '');
    cells.push(!source && row.sku_id ? '采购单外 SKU'
      : excess === '—' ? '待确认' : excess > 0 ? `超出采购 ${excess} 件` : '正常');
    return cells;
  });

  exportingLines.value = true;
  try {
    const { downloadWorkbook } = await import('../../utils/bigsellerWorkbook');
    downloadWorkbook(`${filename}-发货商品.xlsx`, headers, rows, '本次发货商品');
  } catch {
    ElMessage.error('导出 Excel 失败，请重试。');
  } finally {
    exportingLines.value = false;
  }
}

const fullScreenReview = ref(false);
const lineReviewHeading = ref(null);

async function toggleFullScreenReview() {
  fullScreenReview.value = !fullScreenReview.value;
  if (fullScreenReview.value) {
    lineSearch.value = '';
    onlyLineIssues.value = false;
  }
  await nextTick();
  lineReviewHeading.value?.scrollIntoView?.({ block: 'start' });
}

const lineSearch = ref('');
const onlyLineIssues = ref(false);
const editingSource = ref(null);
const linePositions = computed(() => new Map(form.lines.map((row, index) => [row, index + 1])));

const lineIssues = computed(() => new Set(form.lines.filter(row => {
  const quantity = Number(row.quantity);
  const missingPrice = !props.supplier && (row.unit_price == null || row.unit_price === '');
  return !row.sku_id || !row.purchase_line_id || !purchaseLine(row) || missingPrice
    || !Number.isInteger(quantity) || quantity < 1 || excessQuantity(row) === '—' || excessQuantity(row) > 0;
})));
const lineIssueCount = computed(() => lineIssues.value.size);
const visibleLines = computed(() => {
  const term = lineSearch.value.trim().toLowerCase();
  return form.lines.filter(row => {
    if (onlyLineIssues.value && !lineIssues.value.has(row)) return false;
    if (!term) return true;
    const source = purchaseLine(row);
    return [row.sku, row.sku_code, row.legacy_sku_code, row.product_name,
      row.purchase_order_number, source?.purchase_order_number]
      .some(value => String(value ?? '').toLowerCase().includes(term));
  });
});

async function clearShipmentLines() {
  if (!open.value || !canEdit.value || busy.value || !form.lines.length) return;
  const shipment = current.value;
  const count = form.lines.length;
  try {
    await ElMessageBox.confirm(
      `将清空本次发货的全部 ${count} 行商品（含筛选隐藏的商品）。清空后可重新粘贴，保存草稿后生效。`,
      '清空本次发货商品',
      { type: 'warning', confirmButtonText: '清空商品', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  if (!open.value || !canEdit.value || busy.value || current.value !== shipment) return;
  form.lines = [];
  editingSource.value = null;
  lineSearch.value = '';
  onlyLineIssues.value = false;
}
function removeLine(row) {
  const index = form.lines.indexOf(row);
  if (index >= 0) form.lines.splice(index, 1);
  if (editingSource.value === row) editingSource.value = null;
}

watch(open, visible => {
  if (visible) return;
  fullScreenReview.value = false;
  lineSearch.value = '';
  onlyLineIssues.value = false;
  editingSource.value = null;
});

function addLine(){if(canEdit.value){lineSearch.value='';onlyLineIssues.value=false;form.lines.push({sku_id:null,purchase_line_id:null,quantity:1,unit_price:null});loadShipmentOptions('');}}
async function save(){if(!canEdit.value||busy.value)return false;formError.value='';if(!form.shipment_date||!form.lines.length||form.lines.some(l=>!l.sku_id||!Number.isInteger(Number(l.quantity))||Number(l.quantity)<1)){formError.value='请填写发货日期，并为每行选择 SKU 和大于 0 的整数数量。';return false;}if(form.lines.some(l=>!l.purchase_line_id&&sourceLines.value.filter(x=>String(x.sku_id)===String(l.sku_id)).length>1)){formError.value='同一 SKU 有多条采购来源，请逐行选择具体采购单行。';return false;}busy.value=true;try{const data={...payload(),...(current.value.id?{expected_version:current.value.version}:{order_id:current.value.order_id})};const previousVersion=current.value.version;const result=await mutate(`save-${current.value.id||'new'}`,data,key=>current.value.id?api.updateShipment(current.value.id,data,props.supplier,key):api.createShipment(data,props.supplier,key));editForm(result);await nextTick();domesticExpenses.value?.advanceVersion(previousVersion,current.value.version);domesticTransport.value?.advanceVersion(previousVersion,current.value.version);if(!await saveDomesticAll()){formError.value='主表已保存，运输或费用保存失败；请处理提示后重试。';return false;}ElMessage.success('发货草稿已保存。');await loadShipments();return true;}catch(e){formError.value=e.message||'保存失败，草稿内容已保留。';return false;}finally{busy.value=false;}}
async function savePrices(){if(!canPriceEdit.value||busy.value)return;if(form.lines.some(l=>l.unit_price==null||l.unit_price===''||!Number.isFinite(Number(l.unit_price))||Number(l.unit_price)<0)){formError.value='请为每行填写大于或等于 0 的有效单价。';return;}if(shipmentPriceChanged()&&current.value.price_adjustment_requires_reason&&!priceReason.value.trim()){formError.value='已集货的发货单调价必须填写原因。';return;}busy.value=true;formError.value='';try{const lines=form.lines.map(l=>({id:l.id,unit_price:Number(l.unit_price)})),data={expected_version:current.value.version,lines,...(priceReason.value.trim()?{reason:priceReason.value.trim()}:{})};const result=await mutate(`prices-${current.value.id}`,data,key=>api.updateShipmentPrices(current.value.id,data,key));editForm(result);priceReason.value='';ElMessage.success('价格已保存。');await loadShipments();}catch(e){formError.value=e.message||'调价失败';}finally{busy.value=false;}}
function onCostUpdated(target){if(target&&current.value&&String(target.id)===String(current.value.id))current.value={...current.value,...target};}
async function withdrawShipment() {
  if (props.supplier || !canManage.value || busy.value || current.value?.status !== 'submitted') return;
  let reason;
  try {
    const result = await ElMessageBox.prompt('填写撤回原因，撤回后按实际集货清单修改并重新提交。', '撤回修改', {
      inputValidator: value => !!value?.trim() || '请填写撤回原因',
      inputPlaceholder: '例如集货实收与供应商发货清单不一致',
    });
    reason = result.value.trim();
  } catch { return; }
  busy.value = true;
  formError.value = '';
  try {
    const body = { expected_version: current.value.version, reason };
    const result = await mutate(`withdraw-${current.value.id}`, body,
      key => api.withdrawShipment(current.value.id, body, key));
    editForm(result);
    await openShipment(result);
    await loadShipments();
    ElMessage.success('已撤回为草稿，请修改明细后重新提交。');
  } catch (e) {
    formError.value = e.message || '撤回失败';
  } finally {
    busy.value = false;
  }
}
async function act(action){if(!current.value||!canManage.value&&action==='cancel')return;if(action==='submit'&&dirty.value&&!await save())return;if(action==='submit'&&current.value.id&&!await saveDomesticAll()){formError.value='运输或费用未保存，提交已停止，请检查区域提示。';return;}if(action==='submit'&&current.value.delivery_mode==='factory_loading'&&!String(current.value.loading_address||'').trim()){formError.value='货柜上门装载的发货单提交前必须填写装柜地址。';return;}try{await ElMessageBox.confirm(action==='submit'?'提交后供应商发货信息将进入采购协同。':'作废这张发货单？',action==='submit'?'提交发货':'作废发货单',{type:'warning'});}catch{return;}busy.value=true;try{const body={expected_version:current.value.version};const result=await mutate(`${action}-${current.value.id}`,body,key=>action==='submit'?api.submitShipment(current.value.id,body,props.supplier,key):api.cancelShipment(current.value.id,body,props.supplier,key));editForm(result);await loadShipments();ElMessage.success(action==='submit'?'发货单已提交。':'发货单已作废。');}catch(e){formError.value=e.message||'操作失败';}finally{busy.value=false;}}
async function arrived(){if(props.supplier||!canManage.value||busy.value)return;busy.value=true;try{const body={expected_version:current.value.version};editForm(await mutate(`arrival-${current.value.id}`,body,key=>api.markShipmentArrived(current.value.id,body,key)));await loadShipments();ElMessage.success('已标记到仓。');}catch(e){formError.value=e.message||'标记到仓失败';}finally{busy.value=false;}}
async function uploadFile(event){const file=event.target.files?.[0];event.target.value='';if(!file)return;if(file.size>10*1024*1024||! /\.(pdf|xlsx|csv|png|jpe?g)$/i.test(file.name)){formError.value='请选择 10MB 以内的 PDF、XLSX、CSV、PNG 或 JPG 文件。';return;}if(!canEdit.value)return;if(dirty.value&&!await save())return;if(!current.value?.id){formError.value='请先保存发货草稿，再上传箱号文件。';return;}busy.value=true;try{const version=current.value.version,result=await mutate(`upload-${current.value.id}-${file.name}`,{version,name:file.name,size:file.size,modified:file.lastModified},key=>api.uploadShipmentAttachment(current.value.id,file,version,props.supplier,key));mergeSnapshot(result);formError.value='';}catch(e){formError.value=e.message||'上传失败';}finally{busy.value=false;}}
async function removeAttachment(a){if(!canEdit.value)return;try{await ElMessageBox.confirm(`移除附件“${a.file_name}”？`,'移除附件',{type:'warning'});}catch{return;}busy.value=true;try{const body={expected_version:current.value.version};const result=await mutate(`remove-${current.value.id}-${a.id}`,body,key=>api.removeShipmentAttachment(current.value.id,a.id,body,props.supplier,key));mergeSnapshot(result);}catch(e){formError.value=e.message||'移除失败';}finally{busy.value=false;}}
async function download(a){const r=await api.downloadShipmentAttachment(current.value.id,a.id,a.file_name,props.supplier);if(!r?.success)formError.value=r?.message||'下载失败';}
function formatSize(n){return n<1024?`${n} B`:n<1048576?`${(n/1024).toFixed(1)} KB`:`${(n/1048576).toFixed(1)} MB`;}
async function closeDrawer(done){if(!await resolveShipmentDraft())return;done();}
defineExpose({savePrices,priceReason,current,form,formError,sourceOrderIds,sourceLines,compatibleOrders,loadSourceOrders,changePurchaseLine,openShipment,lineSearch,onlyLineIssues,visibleLines,removeLine});
function openLinkedShipment(){shipmentDetailSequence++;const id=route?.query?.shipment_id;if(id==null)return;if(!/^\d+$/.test(String(id))||!Number.isSafeInteger(Number(id))||Number(id)<1){error.value='关联发货单链接无效。';return;}return openShipment({id:Number(id)});}
watch(()=>route?.query?.shipment_id,openLinkedShipment);
onUnmounted(()=>{shipmentDetailSequence++;});
onMounted(()=>{load();openLinkedShipment();});

useTrackingContext(() => !props.supplier && (open.value ? current.value : selectedProgress.value)?.id ? {record_type:'supplier_shipment',record_id:String((open.value ? current.value : selectedProgress.value).id),record_number:(open.value ? current.value : selectedProgress.value).number} : null);


</script>

<style scoped>
.line-review-toolbar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 10px;font-size:12px;color:#475569}
.line-review-toolbar :deep(.el-input){width:min(310px,100%)}
.sku-paste-errors{max-height:180px;overflow:auto}
.supplier-line-table :deep(.el-table__cell){padding:4px 0}
.supplier-line-table :deep(img){width:40px;height:40px;object-fit:contain}
.supplier-line-table :deep(.cell){line-height:1.35}
.line-source{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.line-source .sub{margin:0}

.notice{margin:0 0 16px}.filters{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0 18px}.filters :deep(.el-select){width:min(320px,100%)}.table-scroll{width:100%;overflow-x:auto}.pagination{margin-top:18px;overflow-x:auto}.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 18px}.form-grid :deep(.el-date-editor){width:100%}.heading,.actions{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}.heading{margin:18px 0 10px}.heading h3{margin:0;font-size:16px}.actions{justify-content:flex-end;position:sticky;bottom:0;z-index:5;padding:10px 0;background:#fff;border-top:1px solid #e2e8f0}.sub{display:block;color:#64748b;font-size:12px;margin-top:4px}.draft-steps{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:14px 0;padding:12px 14px;background:#f1f5f9;border-radius:8px;color:#334155}.draft-steps strong{margin-right:4px}.draft-steps i{font-style:normal;color:#94a3b8}.dispatch-allocation-history{margin:18px 0}.dispatch-allocation{margin:10px 0;padding:12px;background:#f8fafc;border:1px solid #dbe3ee;border-radius:8px}.dispatch-allocation p{margin:6px 0;color:#475569}.dispatch-allocation ul{margin:6px 0}.table-scroll :deep(.el-input-number),.table-scroll :deep(.el-select){width:100%}.table-scroll :deep(.el-table){min-width:820px}.pagination :deep(.el-pagination){min-width:500px}@media(max-width:680px){.form-grid{grid-template-columns:1fr}.actions{justify-content:flex-start}.draft-steps{align-items:flex-start;flex-direction:column}.draft-steps i{display:none}}
.mobile-shipment-cards,.mobile-line-cards{display:none}
:deep(fieldset){min-width:0;max-width:100%;box-sizing:border-box}
@media(max-width:680px){.shipment-list.supplier-list{display:none}.mobile-shipment-cards,.mobile-line-cards{display:grid;gap:12px}.mobile-shipment-card,.mobile-line-card{min-width:0;border:1px solid #dce3ed;border-radius:10px;padding:14px}.mobile-shipment-card header{display:flex;align-items:center;justify-content:space-between;gap:10px}.mobile-shipment-card header strong{overflow-wrap:anywhere}.mobile-shipment-card p{margin:8px 0;color:#475569;line-height:1.5;overflow-wrap:anywhere}.mobile-shipment-card footer{margin-top:10px}.mobile-shipment-card footer :deep(.el-button){min-height:44px;padding:0 8px}.mobile-empty{color:#64748b;padding:10px}.supplier-line-table.supplier-mode{display:none}.mobile-line-heading{display:flex;align-items:center;gap:12px;margin-bottom:12px}.mobile-line-heading :deep(img){width:64px;height:64px;object-fit:cover;border:1px solid #e2e8f0;border-radius:8px}.mobile-line-heading>div{min-width:0;overflow-wrap:anywhere}.mobile-line-card>.el-select{width:100%;margin-bottom:12px}.mobile-line-quantities{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:12px 0;align-items:center}.mobile-line-quantities label{grid-column:1/-1;display:flex;align-items:center;gap:10px}.mobile-line-quantities label :deep(.el-input-number){max-width:160px}.mobile-line-quantities b{font-weight:500}}
:deep(.el-drawer__body){min-width:0;max-width:100%;overflow-x:hidden;box-sizing:border-box}:deep(input[type="file"]){display:block;max-width:100%;box-sizing:border-box}.attachment-table-scroll{max-width:100%;min-width:0}

.shipment-workbench :deep(.app-page__header){margin-bottom:14px}.shipment-workbench :deep(.app-page__heading h1){font-size:22px;margin:0 0 5px}.shipment-workbench :deep(.app-page__heading p){font-size:12px;margin:0;color:#64748b}.shipment-workbench :deep(.app-page__actions>.el-tag){display:none}.shipment-state-tabs{display:flex;gap:24px;border-bottom:1px solid #e1e7f0;margin:8px 0 12px}.shipment-state-tabs button{border:0;background:transparent;color:#64748b;font-size:13px;padding:10px 2px;border-bottom:2px solid transparent;cursor:pointer}.shipment-state-tabs button.active{border-color:#2563eb;color:#2563eb;font-weight:600}.shipment-state-tabs button:focus-visible{outline:2px solid #2563eb}.shipment-list :deep(.el-table){font-size:12px;min-width:1080px}.shipment-list :deep(th.el-table__cell),.shipment-list :deep(td.el-table__cell){font-size:12px}.shipment-list :deep(.cell){line-height:1.5}.shipment-list :deep(th.el-table__cell){background:#f7f9fc;color:#526078;padding:8px 0}.shipment-list :deep(td.el-table__cell){padding:7px 0;border-bottom-color:#edf1f7}.shipment-list :deep(.selected-progress-row td.el-table__cell){background:#edf4ff}.shipment-list :deep(.el-table__cell .el-button){font-size:12px}.shipment-list :deep(.el-tag){font-size:11px}.shipment-list .sub{font-size:11px;margin-top:2px}.shipment-workbench .pagination{margin:12px 0;display:flex;justify-content:flex-end}.shipment-progress-panel{border-top:2px solid #e3eaf5;margin-top:14px;padding:16px 0 0;background:white}.shipment-progress-panel>header{display:flex;justify-content:space-between;gap:16px}.shipment-progress-panel>header strong{font-size:16px;color:#1d2d45}.shipment-progress-panel>header p{font-size:12px;color:#64748b;margin:6px 0 16px}.shipment-progress-panel>header p span{margin:0 16px}.shipment-timeline{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));list-style:none;padding:0;margin:6px 0 20px;gap:24px}.shipment-timeline li{position:relative;display:flex;gap:12px;font-size:12px;min-width:0}.shipment-timeline .node{display:flex;align-items:center;justify-content:center;flex:none;width:26px;height:26px;border-radius:50%;background:#e4eaf3;color:#617087;font-weight:600}.shipment-timeline li.reached .node{background:#2563eb;color:white}.shipment-timeline li:not(:last-child):after{content:'';position:absolute;top:12px;left:55%;right:-12px;height:1px;background:#d9e2f0}.shipment-timeline b{display:inline-block;margin-right:8px;line-height:26px}.shipment-timeline p{font-size:12px;color:#64748b;margin:6px 0 0}.shipment-related{display:grid;grid-template-columns:minmax(0,3fr) minmax(220px,1fr);gap:12px}.related-docs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border:1px solid #e3eaf5;border-radius:5px;padding:14px;gap:18px}.related-docs b,.related-docs a,.related-docs span{display:block;font-size:12px;line-height:1.8;overflow-wrap:anywhere}.related-docs b{font-size:11px;color:#475569;margin-bottom:5px}.related-docs a{color:#2563eb}.related-docs span{color:#64748b}.next-action{background:#f4f7fc;padding:12px 16px;border-radius:5px;font-size:12px;color:#334155}.dispatch-next-link{display:block;margin:10px 0 0;color:#2563eb;font-size:12px}.next-action p{font-size:12px;color:#64748b;line-height:1.6;margin:6px 0 10px}@media(max-width:680px){.shipment-timeline,.shipment-related,.related-docs{grid-template-columns:1fr}.shipment-timeline li:after{display:none}.shipment-progress-panel>header p span{display:block;margin:5px 0}.shipment-workbench :deep(.app-page__header){flex-wrap:wrap}}
</style>
