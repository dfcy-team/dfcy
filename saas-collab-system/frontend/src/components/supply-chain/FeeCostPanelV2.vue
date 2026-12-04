<template>
  <section ref="panelRoot" class="cost-panel" :class="{ 'embedded-fees': embedded }" v-loading="loading">
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <template v-if="context"><nav v-if="!embedded" class="panel-nav" aria-label="费用详情分区"><el-button v-for="(label,key) in {fee:'费用维护与分摊',cost:'商品成本',payment:'付款、审批与账期'}" :key="key" :type="panelSection===key?'primary':'default'" :aria-pressed="panelSection===key" @click="changePanel(key)">{{label}}</el-button></nav><p v-if="!embedded" class="hint section-hint">{{panelHint}}</p><nav v-if="!embedded" class="source-links"><router-link v-for="link in (context.target?.source_links||[])" :key="link.href" :to="link.href">{{link.label}}</router-link></nav>
      <el-descriptions v-if="!embedded" border :column="2"><el-descriptions-item label="单据">{{ context.target?.number }} · {{ kindLabel }}</el-descriptions-item><el-descriptions-item label="费用维护">{{ context.fee ? (context.fee.state==='confirmed'?'已确认':'估算') : '未维护' }}<span v-if="context.fee?.amount!=null && Number(context.fee.amount)===0"> · 已明确登记为零</span></el-descriptions-item></el-descriptions>
      <el-alert v-if="refreshPending" title="单据版本已变化，当前表单有未保存内容。保存或手动刷新后可读取最新数据。" type="warning" :closable="false" class="spaced"><template #default><el-button link @click="load">刷新最新数据</el-button></template></el-alert>
      <el-alert v-if="!refreshPending && dirty" title="有未保存的费用或结算登记输入。" type="info" :closable="false" class="spaced" />
      <el-alert v-if="context.target?.allocation_pending_reason" :title="context.target.allocation_pending_reason" type="warning" :closable="false" class="spaced" />
      <el-alert v-if="context.target?.fee_block_reason" :title="context.target.fee_block_reason" type="warning" :closable="false" class="spaced" />
      <div v-show="panelSection==='fee'"><section v-if="!embedded && context.freight_quote_reference" class="spaced"><h4>批次冻结报价参考</h4><p>{{context.freight_quote_reference.channel_name}} · v{{context.freight_quote_reference.quote_sequence}} · {{context.freight_quote_reference.billing_basis==='container'?`${context.freight_quote_reference.container_type}，按柜`:'按方'}} · 单价 {{context.freight_quote_reference.unit_price}} · {{context.freight_quote_reference.prices_include_tax?'含税':'未税'}}（税点 {{context.freight_quote_reference.tax_percent}}%）</p><p>按已保存计费资料计算的参考金额：{{context.freight_quote_reference.reference_amount ?? '待维护计费体积'}}<span v-if="context.freight_quote_reference.quantity!=null"> · 计费量 {{context.freight_quote_reference.quantity}}</span></p><p class="hint">报价按批次计费资料试算。收到账单后在此确认实际费用。</p></section>
      <section v-if="context.settlement?.payment_terms" class="spaced"><h4>供应商账期约定</h4><p>{{context.settlement.payment_terms.start_label || '未记录起算方式'}} · {{context.settlement.payment_terms.days==null?'账期未维护':`${context.settlement.payment_terms.days} 天`}} · 参考到期日 {{context.settlement.payment_terms.due_date || '待确定'}}</p><p class="hint">{{context.settlement.payment_terms.message}}</p></section>
      <div v-if="editable" class="fee-form">
        <el-form-item label="成本折算币种">
          <el-input v-model.trim="fee.cost_currency" maxlength="3" placeholder="例如 CNY 或 PHP" :disabled="busy||loading" />
        </el-form-item>
        <el-form-item v-if="fee.cost_currency && fee.cost_currency.toUpperCase()!=='CNY'" label="汇率日期">
          <el-date-picker v-model="fee.cost_rate_date" type="date" value-format="YYYY-MM-DD" placeholder="默认国家档案当前汇率" :disabled="busy||loading" />
        </el-form-item>
        <h4 v-if="!embedded">{{kind==='shipment'?'国内发货费用维护':'费用维护'}}</h4>
        <div class="grid"><el-form-item v-if="!embedded || !breakdown.length" label="费用金额" required :error="fieldErrors['fee.amount']"><el-input :disabled="busy||loading||['batch','inbound'].includes(kind)&&breakdown.length>0" v-model="fee.amount" inputmode="decimal" placeholder="例如 0.0000" /></el-form-item>
        <el-form-item v-if="!embedded" label="费用状态"><el-select :disabled="busy||loading" v-model="fee.state"><el-option label="估算" value="estimated"/><el-option label="已确认" value="confirmed"/></el-select></el-form-item>
        <section v-if="['batch','inbound'].includes(kind)" class="fee-items" aria-label="费用项目">
          <h4>费用项目</h4>
          <p v-if="lclQuote && lclAmount" class="hint">按冻结散货报价试算 CNY {{ lclAmount }}，请按账单核对。</p>
          <p v-if="embedded && quoteSuggestion != null" class="hint">运费建议 CNY {{ quoteSuggestion }}，请按实际账单核对。</p>
          <div class="table-scroll fee-items-table">
            <el-table :data="breakdown" border empty-text="暂无费用明细，可在下方添加。">
              <el-table-column label="费用名称" min-width="225">
                <template #default="{ row }">
                  <el-select v-model="row.fee_item_id" :disabled="busy||loading" placeholder="选择费用项目" aria-label="费用名称" @change="selectFeeItem(row)">
                    <el-option v-for="item in feeItems" :key="item.id" :value="item.id" :disabled="item.is_active===false" :label="`${item.name}（${item.counts_as_cost?'计入成本':'不计成本'}）`" />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="含税应付金额" min-width="135">
                <template #default="{ row }"><el-input v-model="row.amount" :disabled="busy||loading" inputmode="decimal" aria-label="含税应付金额" /><el-button v-if="embedded && quoteSuggestion != null" link type="primary" :disabled="busy || loading || !row.fee_item_id" @click="row.amount = quoteSuggestion">带入报价</el-button></template>
              </el-table-column>
              <el-table-column label="结算性质" width="112">
                <template #default="{ row }">
                  <el-select v-model="row.nature" :disabled="busy||loading" aria-label="结算性质"><el-option label="对公" value="corporate"/><el-option label="对私" value="personal"/></el-select>
                </template>
              </el-table-column>
              <el-table-column label="税点 %" width="105">
                <template #default="{ row }"><el-input v-if="row.nature==='corporate'" v-model="row.tax_rate" :disabled="busy||loading" inputmode="decimal" placeholder="填税点或 0" aria-label="税点百分比" /><span v-else>—</span></template>
              </el-table-column>
              <el-table-column label="税额预览" min-width="170">
                <template #default="{ row }"><span class="hint">{{ feeTaxPreview(row) }}</span></template>
              </el-table-column>
              <el-table-column label="操作" width="72">
                <template #default="{ $index }"><el-button link type="danger" :disabled="busy||loading" @click="removeFeeItem($index)">删除</el-button></template>
              </el-table-column>
            </el-table>
          </div>
          <div class="fee-items-actions">
            <el-button type="primary" plain :disabled="busy||loading||!hasActiveFeeItems" @click="addFeeItem">＋ 添加费用</el-button>
            <strong v-if="breakdown.length">分项合计 {{ fee.amount || '0.0000' }}</strong>
          </div>
          <p v-if="!hasActiveFeeItems" class="hint">暂无启用的承运商费用项目，请先在费用项目设置中启用。</p>
          <p class="hint">各项费用可逐项付款，标记“计入成本”的项目按下方的分摊方式计入商品成本。对公税额从含税应付金额中拆分。已计入发运批次的费用请勿在入库单重复登记。</p>
        </section>
        <el-form-item v-if="embedded" label="费用状态"><el-select :disabled="busy||loading" v-model="fee.state"><el-option label="估算" value="estimated"/><el-option label="已确认" value="confirmed"/></el-select></el-form-item>
        <el-form-item label="分摊方式"><el-select :disabled="busy||loading" v-model="fee.method"><el-option label="按体积" value="volume"/><el-option label="按重量" value="weight"/><el-option label="体积 + 重量" value="mixed"/></el-select></el-form-item><el-form-item v-if="fee.method==='mixed'" label="体积分摊比例 %" required :error="fieldErrors['fee.volume_percent']"><el-input :disabled="busy||loading" v-model="fee.volume_percent" inputmode="decimal" /></el-form-item>
        <el-form-item v-if="kind!=='shipment'" :label="lclQuote ? '散货计费体积 m³' : '计费体积 m³（可选）'" :error="fieldErrors['fee.billed_cbm']"><el-input :disabled="busy||loading" v-model="fee.billed_cbm" inputmode="decimal" placeholder="按货代账单填写计费体积" /></el-form-item><el-form-item label="调整原因（选填）" :error="fieldErrors['fee.reason']"><el-input :disabled="busy||loading" v-model="fee.reason" /></el-form-item></div>
        <el-form-item label="备注"><el-input :disabled="busy||loading" v-model="fee.notes" type="textarea" /></el-form-item>
        <details class="fee-measurements" :open="!embedded"><summary>商品计费资料</summary><div class="table-scroll"><el-table :data="measurements" border><el-table-column label="商品图片" width="112"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="SKU" min-width="190"><template #default="{row}"><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/></template></el-table-column><el-table-column prop="product_name" label="商品"/><el-table-column prop="quantity" label="数量"/><el-table-column label="本行总体积 m³"><template #default="{row}"><el-input :disabled="busy||loading" v-model="row.volume_cbm" :aria-invalid="!!fieldErrors[`measurements.${row.shipment_line_id}.volume_cbm`]" inputmode="decimal" placeholder="补充本行实测总体积"/><p v-if="fieldErrors[`measurements.${row.shipment_line_id}.volume_cbm`]" class="field-error">{{fieldErrors[`measurements.${row.shipment_line_id}.volume_cbm`]}}</p></template></el-table-column><el-table-column label="本行总重量 kg"><template #default="{row}"><el-input :disabled="busy||loading" v-model="row.weight_kg" :aria-invalid="!!fieldErrors[`measurements.${row.shipment_line_id}.weight_kg`]" inputmode="decimal" placeholder="补充本行实测总重量"/><p v-if="fieldErrors[`measurements.${row.shipment_line_id}.weight_kg`]" class="field-error">{{fieldErrors[`measurements.${row.shipment_line_id}.weight_kg`]}}</p></template></el-table-column></el-table></div>
        <p class="hint">体积和重量均为该商品行总量（含该行全部数量）；录入实测总量会覆盖自动计量值。金额最多 4 位小数，计量最多 6 位。</p>
        </details>
        <el-button v-if="!embedded" type="primary" :disabled="busy||!canWrite" :loading="busy" @click="saveFee">保存费用</el-button>
        <el-button v-if="!embedded && kind==='batch' && editable && (context.payment_supported ?? context.settlement_supported)" :disabled="busy || loading" :loading="busy" @click="confirmBatchFeeForPayment">确认费用并进入付款申请</el-button>
      </div>
      <div v-else class="spaced"><el-tag type="info">只读</el-tag></div>
      <p v-if="context.fee?.cost_exchange?.currency" class="hint">
        费用币种 {{context.fee.cost_exchange.currency}}，1 CNY = {{context.fee.cost_exchange.quote}} {{context.fee.cost_exchange.currency}}，人民币分摊合计 {{context.fee.cost_exchange.allocated_cny}}
        <span v-if="context.fee.cost_exchange.rate_date"> · 汇率日期 {{context.fee.cost_exchange.rate_date}}</span>
      </p>
      <div class="table-scroll"><h4>费用分摊</h4><el-table :data="context.fee?.allocations||[]" border empty-text="费用尚未维护"><el-table-column label="商品图片" width="112"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="SKU" min-width="190"><template #default="{row}"><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/></template></el-table-column><el-table-column prop="quantity" label="数量"/><el-table-column prop="volume_cbm" label="体积 m³"/><el-table-column prop="weight_kg" label="重量 kg"/><el-table-column prop="amount" label="分摊金额"/></el-table></div>
      <el-table v-if="context.fee?.item_breakdown?.length" :data="context.fee.item_breakdown" border><el-table-column prop="name" label="费用项目"/><el-table-column prop="amount" label="含税应付金额"/><el-table-column label="计入商品成本"><template #default="{row}">{{row.counts_as_cost===false?'否':'是'}}</template></el-table-column><el-table-column prop="tax_rate" label="税点 %"/><el-table-column prop="tax_amount" label="其中税费"/><el-table-column prop="net_amount" label="未税金额"/></el-table>
      <div v-if="context.fee_history?.length" class="table-scroll"><h4>费用历史</h4><el-table :data="context.fee_history" border><el-table-column label="时间"><template #default="{row}">{{ displayTime(row.created_at) }}</template></el-table-column><el-table-column prop="amount" label="金额"/><el-table-column label="状态"><template #default="{row}">{{ costLabel(row.state) }}</template></el-table-column><el-table-column label="方式"><template #default="{row}">{{ methodLabel(row.method) }}</template></el-table-column><el-table-column prop="reason" label="原因"/></el-table></div>
      </div><section v-show="panelSection==='cost'" class="spaced"><h4>当前成本 · {{ costLabel(context.latest_cost?.status) }} · 版本 {{ context.latest_cost?.sequence ?? '—' }}</h4><el-alert v-if="context.latest_cost?.status==='recalculation_required'" title="输入已变化，当前成本待复算。" type="warning" :closable="false"/><el-alert v-for="issue in (context.latest_cost?.issues||[])" :key="issue" :title="issue" type="info" :closable="false"/><p v-if="context.latest_cost">发货成本 {{ context.latest_cost.summary?.shipped_total ?? '—' }} · 收货成本 {{ context.latest_cost.summary?.received_total ?? '—' }} · 待处理 {{ context.latest_cost.summary?.pending_total ?? '—' }}</p>
        <el-button v-if="context.target?.calculation_allowed" type="primary" plain :disabled="busy||!canWrite" :loading="busy" @click="calculate">计算成本</el-button><p v-else-if="kind==='shipment' && (context.target?.calculation_kind==='batch' || context.target?.related_batches?.length)">该发货单已集货，请分别按发运批次计算成本。<span v-for="batch in (context.target?.related_batches || [])" :key="batch.batch_id"> {{ batch.batch_number }}：{{ batch.quantity }} 件；</span></p><el-table v-if="context.latest_cost?.entries?.length" :data="context.latest_cost.entries" border max-height="420"><el-table-column label="商品图片" width="112"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="SKU" min-width="190"><template #default="{row}"><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/></template></el-table-column><el-table-column prop="quantity" label="发货数"/><el-table-column prop="received_quantity" label="实收数"/><el-table-column prop="goods_amount" label="商品金额（含计成本合同税费）" min-width="180"/><el-table-column prop="goods_tax_amount" label="其中免税合同税费" min-width="150"/><el-table-column prop="collection_fee" label="集货费" min-width="140"/><el-table-column prop="freight_fee" label="运费" min-width="140"/><el-table-column prop="clearance_fee" label="清货费" min-width="140"/><el-table-column prop="shipped_total" label="发货成本" min-width="140"/><el-table-column prop="received_total" label="收货成本" min-width="140"/><el-table-column prop="shipped_unit_cost" label="发运单件成本" min-width="140"/><el-table-column prop="received_unit_cost" label="入库单件成本" min-width="140"/><el-table-column prop="pending_total" label="待处理" min-width="140"/></el-table><el-table v-if="context.latest_cost?.adjustments?.length" :data="context.latest_cost.adjustments" border><el-table-column prop="previous_amount" label="调整前"/><el-table-column prop="current_amount" label="调整后"/><el-table-column prop="delta" label="差额"/></el-table><div v-if="context.cost_history?.length" class="table-scroll"><h5>历史成本版本</h5><el-table :data="context.cost_history" border><el-table-column prop="sequence" label="版本"/><el-table-column label="阶段"><template #default="{row}">{{ stageLabel(row.stage) }}</template></el-table-column><el-table-column label="状态"><template #default="{row}">{{ costLabel(row.status) }}</template></el-table-column><el-table-column label="时间"><template #default="{row}">{{ displayTime(row.created_at) }}</template></el-table-column><el-table-column label="明细"><template #default="{row}"><el-button link @click="loadVersion(row.sequence)">查看冻结明细</el-button></template></el-table-column></el-table></div><el-table v-if="selectedVersion?.entries?.length" :data="selectedVersion.entries" border max-height="420"><el-table-column label="历史版本"><template #default>{{ selectedVersion.sequence }}</template></el-table-column><el-table-column label="商品图片" width="112"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="SKU" min-width="190"><template #default="{row}"><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/></template></el-table-column><el-table-column prop="quantity" label="发货数"/><el-table-column prop="received_quantity" label="实收数"/><el-table-column prop="goods_amount" label="商品金额（含计成本合同税费）" min-width="180"/><el-table-column prop="goods_tax_amount" label="其中免税合同税费" min-width="150"/><el-table-column prop="collection_fee" label="集货费" min-width="140"/><el-table-column prop="freight_fee" label="运费" min-width="140"/><el-table-column prop="clearance_fee" label="清货费" min-width="140"/><el-table-column prop="shipped_total" label="发货成本" min-width="140"/><el-table-column prop="received_total" label="收货成本" min-width="140"/><el-table-column prop="shipped_unit_cost" label="发运单件成本" min-width="140"/><el-table-column prop="received_unit_cost" label="入库单件成本" min-width="140"/></el-table></section>
      <div v-if="paymentVisited" v-show="panelSection==='payment'"><div v-if="context.settlement_supported && context.settlement" class="hint">历史累计结算状态：{{settlementLabel}}。此处不会执行付款。<span v-if="context.settlement.adjustment_due">历史待对账差额 {{context.settlement.adjustment_due}}</span><el-alert v-if="Number(context.settlement.over_recorded_amount)>0" title="历史累计金额高于当前应结金额，请核对。" type="warning" :closable="false"/></div>
      <PurchaseContractV2 v-if="kind==='shipment'" :shipment-id="id" @updated="refreshAfterContractUpdate" />
      <PaymentLedgerV2 v-if="context.payment_supported ?? context.settlement_supported" :key="`${kind}-${id}`" :kind="kind" :id="id" :refresh-version="context.input_fingerprint" :disabled="busy" @updated="emit('updated')" />
      <details v-if="kind==='shipment'" class="domestic-payment-section" @toggle="domesticPaymentsOpen=$event.target.open"><summary>国内运费付款 · {{domesticPayeeName}}</summary><p class="hint">结算方式：{{domesticModeLabel}}。应付金额按此单确认的国内费用计算，与供应商货款分别登记。</p><PaymentLedgerV2 v-if="domesticPaymentsOpen && !!context.target?.domestic_freight_payable_party_type" :key="`domestic-${id}-${context.target?.domestic_freight_settlement_mode}-${context.target?.domestic_carrier_id||''}`" kind="domestic_freight" :id="id" :refresh-version="context.fee?.version" :disabled="busy" @updated="emit('updated')"/><p v-else-if="context.target?.domestic_freight_settlement_mode==='supplier_borne'" class="hint">供应商自行承担，我司不生成应付或付款申请。</p><p v-else-if="!context.target?.domestic_freight_payable_party_type" class="hint">请先指定国内运费收款方，再登记付款。</p></details>
      <section v-if="context.settlement_history?.length" class="spaced"><h4>历史累计结算记录</h4><p class="hint">保留历史版本与凭证供核对；付款面板只将最后一次累计金额作为期初，不累加历史版本。</p><el-table v-if="context.settlement_history?.length" :data="context.settlement_history" border><el-table-column prop="recorded_amount" label="累计登记"/><el-table-column label="结算性质" min-width="120"><template #default="{row}">{{natureLabel(row.settlement_nature)}}</template></el-table-column><el-table-column label="收款账户分配" min-width="240"><template #default="{row}"><div v-for="(allocation,index) in (row.allocations||[])" :key="index">{{allocation.account_snapshot?.account_name||allocation.account_snapshot?.account_holder||'历史账户'}} · {{natureLabel(allocation.account_snapshot?.nature)}} · {{allocation.amount}}</div><span v-if="!row.allocations?.length">未标识</span></template></el-table-column><el-table-column prop="reference_number" label="参考单号"/><el-table-column prop="date" label="日期"/><el-table-column prop="reason" label="原因"/><el-table-column label="付款凭证" min-width="260"><template #default="{row}"><div v-for="voucher in (row.attachments||[])" :key="voucher.id"><el-button link @click="previewVoucher(row,voucher)">{{voucher.file_name}}</el-button><el-button link @click="downloadVoucher(row,voucher)">下载</el-button></div><label v-if="canWrite" class="voucher-file-button" :class="{disabled:uploadingVoucherIds.has(row.id)||(row.attachments||[]).length>=20}">{{uploadingVoucherIds.has(row.id)?'上传中…':'上传凭证'}}<input type="file" aria-label="上传付款凭证" accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" :disabled="uploadingVoucherIds.has(row.id)||(row.attachments||[]).length>=20" @change="uploadVoucher(row,$event)"/></label><span v-if="!row.attachments?.length" class="hint">保存后上传 PDF / JPG / PNG</span></template></el-table-column></el-table></section>
    </div></template>
    <el-dialog v-model="voucherPreviewOpen" title="付款凭证" width="min(1000px,95vw)" @closed="clearVoucherPreview"><el-image v-if="voucherPreviewUrl&&voucherPreviewType.startsWith('image/')" :src="voucherPreviewUrl" alt="付款凭证" :preview-src-list="[voucherPreviewUrl]" fit="contain" style="max-width:100%;max-height:75vh;display:block;margin:auto;cursor:zoom-in"/><div v-else-if="voucherPreviewUrl" class="voucher-pdf"><p>PDF 凭证已读取，请在浏览器新窗口查看，或返回凭证列表下载。</p><a :href="voucherPreviewUrl" target="_blank" rel="noopener noreferrer">在新窗口查看 PDF</a></div></el-dialog>
  </section>
</template>
<script setup>
import {cockpitActorKey} from '../../utils/cockpitDraft';
const panelSection=ref('fee'),paymentVisited=ref(false),panelRoot=ref(null);
const panelHint=computed(()=>({fee:'维护费用项目、分摊方式与商品计费资料。',cost:'查看当前及历史商品成本明细。',payment:'登记付款、审批和账期信息。'})[panelSection.value]);
function changePanel(key){panelSection.value=key;paymentVisited.value=paymentVisited.value||key==='payment';panelRoot.value?.closest('.el-drawer__body')?.scrollTo({top:0,behavior:'smooth'});}
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import DocumentSkuV2 from './DocumentSkuV2.vue';
import DocumentProductImageV2 from './DocumentProductImageV2.vue';
import * as api from '../../api/supplyCostsV2';
import PurchaseContractV2 from './PurchaseContractV2.vue';
import PaymentLedgerV2 from './PaymentLedgerV2.vue';
import { natureLabel, validateAllocations } from '../../utils/payeeSettlement';
import * as voucherApi from '../../api/supplyChainV2';
import { fetchApiFile } from '../../api/request';
import { useAuthStore } from '../../stores/auth';
const props=defineProps({kind:{type:String,required:true},id:{type:[String,Number],required:true},version:{type:[String,Number],default:0},initialPanel:{type:String,default:'fee'},embedded:Boolean,quoteSuggestion:{type:String,default:null}}),emit=defineEmits(['updated']);
const auth=useAuthStore(),canWrite=computed(()=>!auth.authorizationStale&&auth.hasPermission('supply.v2.manage')),editable=computed(()=>canWrite.value&&context.value?.target?.fee_editable!==false),kindLabel=computed(()=>({shipment:'发货单',batch:'发运批次',inbound:'入库单'})[props.kind]||props.kind),settlementLabel=computed(()=>({unsettled:'未结算',partially_settled:'部分结算',settled:'已结算'})[context.value?.settlement?.status]||'未登记'),domesticModeLabel=computed(()=>({company_direct:'我司直接支付给承运商',supplier_advance:'供应商代垫，我司偿还',supplier_borne:'供应商自行承担'})[context.value?.target?.domestic_freight_settlement_mode]||'我司直接支付给承运商'),domesticPayeeName=computed(()=>context.value?.target?.domestic_freight_settlement_mode==='supplier_advance'?context.value?.target?.domestic_freight_payable_party_name||'供应商':context.value?.target?.domestic_freight_payable_party_name||'未指定承运商');
const domesticPaymentsOpen=ref(false);
const loading=ref(false),busy=ref(false),error=ref(''),context=ref(null),fee=reactive({amount:'',state:'estimated',method:'volume',volume_percent:'50',billed_cbm:'',notes:'',reason:''}),measurements=ref([]),feeItems=ref([]),breakdown=ref([]),settlement=reactive({recorded_amount:'',reference_number:'',date:'',notes:'',reason:'',payee_allocations:[]}),keys=new Map(),voucherUploadKeys=new Map(),savedSnapshot=ref(''),refreshPending=ref(false),selectedVersion=ref(null),uploadingVoucherIds=ref(new Set());
function snapshot(){return JSON.stringify({fee:{cost_currency:fee.cost_currency,cost_rate_date:fee.cost_rate_date,amount:fee.amount,state:fee.state,method:fee.method,volume_percent:fee.volume_percent,billed_cbm:fee.billed_cbm,notes:fee.notes,reason:fee.reason,item_breakdown:breakdown.value},measurements:measurements.value.map(m=>({shipment_line_id:m.shipment_line_id,volume_cbm:m.volume_cbm,weight_kg:m.weight_kg})),settlement:{recorded_amount:settlement.recorded_amount,reference_number:settlement.reference_number.trim(),date:settlement.date,notes:settlement.notes,reason:settlement.reason,payee_allocations:settlement.payee_allocations}});}
watch(breakdown, rows=>{if(['batch','inbound'].includes(props.kind)&&rows.length)fee.amount=rows.reduce((n,row)=>n+Number(row.amount||0),0).toFixed(4);},{deep:true});
const fieldErrors=ref({});
const lclQuote=computed(()=>{
  const reference=context.value?.freight_quote_reference;
  return props.kind==='batch' && reference?.load_type==='lcl' ? reference : null;
});
const lclAmount=computed(()=>{
  const quote=lclQuote.value;
  const volume=Number(fee.billed_cbm);
  if(!quote || !(volume>0) || quote.unit_price==null)return '';
  const total=Number(quote.unit_price)*volume*(quote.prices_include_tax ? 1 : 1+Number(quote.tax_percent)/100);
  return Number.isFinite(total) && total>0 ? total.toFixed(2) : '';
});
watch(lclAmount,(amount,previous)=>{
  if(!editable.value || context.value?.fee || breakdown.value.length)return;
  if(!fee.amount || fee.amount===previous)fee.amount=amount;
});
const dirty=computed(()=>!!savedSnapshot.value&&snapshot()!==savedSnapshot.value);
function unwrap(r){if(!r?.success){const e=new Error(r?.message||'请求失败');e.details=r?.data;throw e;}return r.data;}
const fieldLabels={amount:'费用金额',volume_percent:'体积分摊比例',billed_cbm:'计费体积',reason:'原因',recorded_amount:'累计已结算金额',reference_number:'参考单号',date:'日期',volume_cbm:'本行总体积',weight_kg:'本行总重量',notes:'备注'};
function showError(e,scope){
  const details=e.details||e.response?.data?.data;
  const messages=[];
  function visit(value,path=[]){
    if(Array.isArray(value)&&value.every(v=>typeof v==='string')){visit(value.join('；'),path);return;}
    if(value&&typeof value==='object'){Object.entries(value).forEach(([k,v])=>visit(v,[...path,k]));return;}
    if(value==null)return;
    let key=path.join('.'),label=fieldLabels[path.at(-1)]||path.at(-1)||'';
    if(path[0]==='measurements'){
      const row=measurements.value[Number(path[1])];
      key=`measurements.${row?.shipment_line_id}.${path[2]}`;
      label=`第 ${Number(path[1])+1} 行 ${row?.sku||''} ${label}`;
    }else if(fieldLabels[path[0]])key=`${scope}.${path[0]}`;
    else label='';
    if(key)fieldErrors.value[key]=String(value);
    messages.push(`${label?label+'：':''}${value}`);
  }
  if(details)visit(details);
  error.value=messages.length?messages.join('；'):e.message||'保存失败，请重试。';
}
function validateForm(scope){
  fieldErrors.value={};const messages=[];
  const fail=(key,label,message)=>{fieldErrors.value[key]=message;messages.push(`${label}：${message}`);};
  const number=(key,value,precision,label,required,integerDigits)=>{
    const raw=String(value??'').trim();
    if(!raw){if(required)fail(key,label,'请填写');return null;}
    try{const parsed=decimal(raw,precision,label,true);if(parsed.split('.')[0].replace(/^0+/,'').length>integerDigits)throw new Error(`整数部分最多 ${integerDigits} 位`);return Number(parsed);}
    catch(e){fail(key,label,e.message);return null;}
  };
  const required=(key,value,label,max)=>{if(!String(value??'').trim())fail(key,label,'请填写');else if(String(value).length>max)fail(key,label,`最多 ${max} 个字符`);};
  if(scope==='fee'){
    const amount=number('fee.amount',fee.amount,4,'费用金额',!(['batch','inbound'].includes(props.kind)&&breakdown.value.length),16);
    if(fee.reason.trim().length>10000)fail('fee.reason','费用维护原因','最多 10000 个字符');
    const percent=fee.method==='mixed'?number('fee.volume_percent',fee.volume_percent,2,'体积分摊比例',true,3):fee.method==='volume'?100:0;
    if(percent>100)fail('fee.volume_percent','体积分摊比例','不能超过 100%');
    if(props.kind!=='shipment')number('fee.billed_cbm',fee.billed_cbm,6,'计费体积',false,10);
    measurements.value.forEach((row,index)=>{
      for(const [name,label,needed] of [['volume_cbm','总体积',percent>0],['weight_kg','总重量',percent<100]]){
        const key=`measurements.${row.shipment_line_id}.${name}`,caption=`第 ${index+1} 行 ${row.sku} ${label}`;
        const value=number(key,row[name],6,caption,false,14);
        if(amount>0&&Number(row.quantity)>0&&needed&&!(value>0)&&!fieldErrors.value[key])fail(key,caption,'当前分摊方式需要大于 0 的本行总量');
      }
    });
  }else{
    number('settlement.recorded_amount',settlement.recorded_amount,4,'累计已结算金额',true,20);
    required('settlement.reference_number',settlement.reference_number,'参考单号',200);
    required('settlement.reason',settlement.reason,'结算登记原因',10000);
    const date=String(settlement.date||'');
    if(!/^\d{4}-\d{2}-\d{2}$/.test(date)||Number.isNaN(Date.parse(date))||new Date(date).toISOString().slice(0,10)!==date)fail('settlement.date','日期','请选择有效日期');
  }
  if(messages.length){error.value=messages.join('；');return false;}return true;
}
function idempotent(slot,body,run){const f=JSON.stringify(body);let p=keys.get(slot);if(!p||p.f!==f){p={f,key:api.createIdempotencyKey()};keys.set(slot,p);}return run(p.key).then(r=>{const d=unwrap(r);keys.delete(slot);return d;});}
function hydrate(data){context.value=data;feeItems.value=data.fee_item_options||[];const f=data.fee||{};breakdown.value=(f.item_breakdown||[]).map(row=>({...row,amount:String(row.amount)}));for(const row of breakdown.value){if(!feeItems.value.some(item=>String(item.id)===String(row.fee_item_id)))feeItems.value.push({id:row.fee_item_id,name:row.name,default_nature:row.nature,is_active:false});}Object.assign(fee,{cost_currency:f.cost_exchange?.currency||(data.fee?'':'CNY'),cost_rate_date:f.cost_exchange?.rate_date||'',amount:f.amount==null?'':String(f.amount),state:f.state||'estimated',method:f.method||'volume',volume_percent:f.volume_percent==null?'50':String(f.volume_percent),billed_cbm:f.billed_cbm==null?'':String(f.billed_cbm),notes:f.notes||'',reason:''});measurements.value=(data.measurements||[]).map(m=>({...m,volume_cbm:m.volume_cbm==null?'':String(m.volume_cbm),weight_kg:m.weight_kg==null?'':String(m.weight_kg)}));const s=data.settlement||{};Object.assign(settlement,{recorded_amount:s.recorded_amount==null?'':String(s.recorded_amount),reference_number:s.reference_number||'',date:s.date||'',notes:s.notes||'',reason:'',payee_allocations:(s.allocations||[]).map(row=>({...row,amount:String(row.amount)}))});refreshPending.value=false;selectedVersion.value=null;savedSnapshot.value=snapshot();
  const quotedAmount=data.freight_quote_reference?.reference_amount;
  if (props.kind==='batch' && !props.embedded && editable.value && !data.fee && data.freight_quote_reference?.load_type==='lcl' && quotedAmount!=null && Number(quotedAmount)>0) {
    fee.amount=String(quotedAmount);
  }
  emit('updated',data.target);}
let contextGeneration=0;
async function load(){const token=++contextGeneration,kind=props.kind,id=props.id;loading.value=true;error.value='';fieldErrors.value={};try{const data=unwrap(await api.fetchCostContext(kind,id));if(token===contextGeneration&&kind===props.kind&&id===props.id)hydrate(data);return token===contextGeneration&&kind===props.kind&&id===props.id;}catch(e){if(token===contextGeneration)error.value=e.message||'费用信息读取失败';return false;}finally{if(token===contextGeneration)loading.value=false;}}
watch(()=>[cockpitActorKey(auth.currentUser),auth.authorizationStale],clearVoucherPreview,{flush:'sync'});
onUnmounted(()=>{contextGeneration++;});
function decimal(v,precision,label,required=false){const s=String(v??'').trim();if(!s&&!required)return null;if(!new RegExp(`^\\d+(?:\\.\\d{1,${precision}})?$`).test(s))throw new Error(`${label}需为非负数且最多 ${precision} 位小数。`);return s;}
function feeTaxPreview(row){if(row.nature==='personal')return '对私：不拆税';if(row.tax_rate==null||row.tax_rate==='')return '税点未维护';const amount=Number(row.amount),rate=Number(row.tax_rate);if(!Number.isFinite(amount)||!Number.isFinite(rate)||rate<0||rate>100)return '请检查金额和税点';const tax=Math.round((amount-amount/(1+rate/100))*100)/100;return `含税 ${amount.toFixed(4)} · 税费约 ${tax.toFixed(2)} · 未税约 ${(amount-tax).toFixed(4)}（以保存结果为准）`;}
const hasActiveFeeItems = computed(() => feeItems.value.some(item => item.is_active !== false));
function addFeeItem(){breakdown.value.push({fee_item_id:'',amount:'0.0000',nature:'corporate'});}
function selectFeeItem(row){const item=feeItems.value.find(x=>String(x.id)===String(row.fee_item_id));if(item){row.nature=item.default_nature||'corporate';row.tax_rate=item.default_tax_rate??null;}}
function removeFeeItem(index){breakdown.value.splice(index,1);}
function methodLabel(value){return ({volume:'按体积',weight:'按重量',mixed:'体积与重量混合'})[value]||'—';}
function stageLabel(value){return ({shipped:'发货阶段',received:'入库阶段'})[value]||'—';}
function displayTime(value){if(!value)return '—';const date=new Date(value);return Number.isNaN(date.getTime())?'—':date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});}
async function confirmBatchFeeForPayment(){
  if (dirty.value || context.value.fee?.state!=='confirmed') {
    fee.state='confirmed';
    if (!await saveFee()) return;
    if (context.value.fee?.state!=='confirmed') return;
  }
  changePanel('payment');
}

function costLabel(state){return ({estimated:'暂估',confirmed:'已确认',recalculation_required:'待重算'})[state]||'尚未计算';}
function measurementPayload(){return measurements.value.map(row=>{const original=context.value.measurements.find(m=>m.shipment_line_id===row.shipment_line_id)||{};const value=(name,source,label)=>{const parsed=decimal(row[name],6,label);return row[source]==='manual_total'||String(row[name]??'')!==String(original[name]??'')?parsed:null;};return {shipment_line_id:row.shipment_line_id,volume_cbm:value('volume_cbm','volume_source','本行总体积'),weight_kg:value('weight_kg','weight_source','本行总重量')};});}
async function saveFee(sourceVersion){if(!editable.value||busy.value)return false;error.value='';try{if(['batch','inbound'].includes(props.kind)&&breakdown.value.length)fee.amount=breakdown.value.reduce((n,row)=>n+Number(row.amount||0),0).toFixed(4);if(!validateForm('fee'))return false;const body={expected_source_version:Number(typeof sourceVersion==='number'?sourceVersion:context.value.target.version),expected_version:Number(context.value.fee?.version||0),amount:decimal(fee.amount,4,'费用金额',true),state:fee.state,method:fee.method,volume_percent:fee.method==='mixed'?decimal(fee.volume_percent,2,'体积分摊比例',true):null,billed_cbm:props.kind==='shipment'?null:decimal(fee.billed_cbm,6,'计费体积'),notes:fee.notes,reason:fee.reason.trim(),measurements:measurementPayload(),...(fee.cost_currency?{cost_exchange:{currency:fee.cost_currency.toUpperCase(),...(fee.cost_rate_date?{rate_date:fee.cost_rate_date}:{})}}:{}),...(['batch','inbound'].includes(props.kind)?{item_breakdown:breakdown.value.map(x=>({fee_item_id:Number(x.fee_item_id),amount:decimal(x.amount,4,'分项金额',true),nature:x.nature,...('tax_rate' in x?{tax_rate:x.nature==='personal'?'0':x.tax_rate}:{} )}))}:{})};if(['batch','inbound'].includes(props.kind)&&body.item_breakdown.length){const sum=body.item_breakdown.reduce((n,x)=>n+Number(x.amount),0);body.amount=sum.toFixed(4);}if(fee.method==='mixed'&&Number(body.volume_percent)>100)throw new Error('体积分摊比例不能超过 100%。');busy.value=true;await idempotent('fee',body,k=>api.saveFee(props.kind,props.id,body,k));if(!await load()){error.value='费用已提交，最新分摊读取失败，请刷新核对后再离开。';return false;}const pendingFee=Number(context.value?.fee?.amount)>0&&!(context.value?.fee?.allocations||[]).length;if(pendingFee)ElMessage.warning(context.value?.fee?.allocation_pending_reason||'费用已保存，商品分摊待补齐。');else ElMessage.success('费用已保存，商品分摊已生成。');return true;}catch(e){showError(e,'fee');return false;}finally{busy.value=false;}}
async function calculate(){if(!canWrite.value||busy.value)return;const body={expected_source_version:Number(context.value.target.calculation_version),expected_input_fingerprint:context.value.input_fingerprint};busy.value=true;try{await idempotent('calculate',body,k=>api.calculateCost(context.value.target.calculation_kind,context.value.target.calculation_id,body,k));await load();ElMessage.success('成本已更新。');}catch(e){showError(e,'calculate');}finally{busy.value=false;}}
async function refreshAfterContractUpdate(){await load();}
async function recordSettlement(){if(!canWrite.value||!context.value?.settlement_supported||busy.value)return;error.value='';try{if(!validateForm('settlement'))return;const body={expected_source_version:Number(context.value.target.version),expected_version:Number(context.value.settlement?.version||0),recorded_amount:decimal(settlement.recorded_amount,4,'累计已结算金额',true),reference_number:settlement.reference_number.trim(),date:settlement.date,notes:settlement.notes,reason:settlement.reason.trim(),payee_allocations:validateAllocations(settlement.payee_allocations,settlement.recorded_amount)};busy.value=true;await idempotent('settlement',body,k=>api.recordSettlement(props.kind,props.id,body,k));await load();ElMessage.success('结算登记已保存。');}catch(e){showError(e,'settlement');}finally{busy.value=false;}}
async function uploadVoucher(row,event){const input=event?.target,file=input?.files?.[0];if(!file)return;if(!canWrite.value||!row?.id){ElMessage.error('请先保存结算登记后上传凭证。');input.value='';return;}if(file.size<=0||file.size>10*1024*1024||!(/\.(pdf|jpe?g|png)$/i.test(file.name))){ElMessage.error('请选择不超过10MB的 PDF、JPG 或 PNG 文件。');input.value='';return;}if((row.attachments||[]).length>=20){ElMessage.error('每条结算历史最多上传20个凭证。');input.value='';return;}const slot=`${row.id}:${file.name}:${file.size}:${file.lastModified}`;if(!voucherUploadKeys.has(slot))voucherUploadKeys.set(slot,voucherApi.createIdempotencyKey());uploadingVoucherIds.value=new Set([...uploadingVoucherIds.value,row.id]);try{const result=unwrap(await voucherApi.uploadSettlementVoucher(props.kind,props.id,row.id,file,voucherUploadKeys.get(slot)));voucherUploadKeys.delete(slot);row.attachments=[...(row.attachments||[]).filter(item=>item.id!==result.id),result];ElMessage.success('凭证已上传。');}catch(e){ElMessage.error(e.message||'凭证上传失败，可重试。');}finally{const next=new Set(uploadingVoucherIds.value);next.delete(row.id);uploadingVoucherIds.value=next;input.value='';}}
const voucherPreviewOpen=ref(false),voucherPreviewUrl=ref(''),voucherPreviewType=ref('');let previewGeneration=0;
function clearVoucherPreview(){previewGeneration++;voucherPreviewOpen.value=false;if(voucherPreviewUrl.value)URL.revokeObjectURL(voucherPreviewUrl.value);voucherPreviewUrl.value='';voucherPreviewType.value='';}
async function previewVoucher(row,voucher){if(auth.authorizationStale)return;const token=++previewGeneration;try{const path=`/api/internal/supply-chain/v2/costs/${props.kind}/${props.id}/settlements/${row.id}/vouchers/${voucher.id}/download/`;const result=await fetchApiFile(path);if(token!==previewGeneration)return;if(!result?.success||!result.blob)throw new Error(result?.message||'凭证读取失败');if(!['application/pdf','image/png','image/jpeg'].includes(voucher.media_type))throw new Error('凭证格式不支持预览');if(voucherPreviewUrl.value)URL.revokeObjectURL(voucherPreviewUrl.value);voucherPreviewUrl.value=URL.createObjectURL(new Blob([result.blob],{type:voucher.media_type}));voucherPreviewType.value=voucher.media_type;voucherPreviewOpen.value=true;}catch(e){if(token===previewGeneration)ElMessage.error(e.message||'凭证读取失败');}}
onUnmounted(clearVoucherPreview);
watch(() => [props.kind, props.id], () => {
  domesticPaymentsOpen.value = false;
  voucherPreviewOpen.value = false;
  clearVoucherPreview();
});
watch(() => [props.kind, props.id, props.initialPanel], () => {
  panelSection.value = props.initialPanel === 'payment' ? 'payment' : 'fee';
  paymentVisited.value = panelSection.value === 'payment';
}, {immediate: true});
async function downloadVoucher(row,voucher){const result=await voucherApi.downloadSettlementVoucher(props.kind,props.id,row.id,voucher.id,voucher.file_name);if(!result?.success)ElMessage.error(result?.message||'凭证下载失败。');}
async function loadVersion(sequence){error.value='';try{selectedVersion.value=unwrap(await api.fetchCostVersion(props.kind,props.id,sequence));}catch(e){error.value=e.message||'历史成本版本读取失败';}}
watch(()=>[props.kind,props.id],load);watch(()=>props.version,version=>{if(!context.value||String(version)===String(context.value.target?.version))return;if(dirty.value){refreshPending.value=true;return;}load();});onMounted(load);
defineExpose({editable, loading, validateForm, load,loadVersion,changePanel,panelRoot,addFeeItem,removeFeeItem,breakdown,feeItems,saveFee,calculate,recordSettlement,uploadVoucher,downloadVoucher,previewVoucher,context,fee,measurements,settlement,selectedVersion,refreshPending,dirty,fieldErrors});
</script>
<style scoped>
.panel-nav{position:sticky;top:0;z-index:3;display:flex;flex-wrap:wrap;gap:8px;background:white;padding:12px 0}.panel-nav{overflow-x:auto;flex-wrap:nowrap;white-space:nowrap;overscroll-behavior-x:contain}.panel-nav .el-button{margin-left:0;flex:0 0 auto}.section-hint{margin:0 0 8px}
.cost-panel{margin:18px 0}.spaced{margin-top:16px}.fee-form{margin-top:18px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px}.table-scroll{overflow-x:auto;margin:12px 0}.table-scroll :deep(.el-table){min-width:720px}.field-error{color:#b42318;font-size:12px;margin:4px 0}.hint{color:#64748b;font-size:12px}.fee-items{grid-column:1/-1;min-width:0;padding:12px;border:1px solid var(--el-border-color-light);border-radius:4px}
.fee-items h4{margin:0}
.fee-items-table{margin:10px 0}
.fee-items-actions{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.fee-items > .hint{margin:8px 0 0}
h4{margin:12px 0}.embedded-fees{border-top:1px solid var(--el-border-color-light);padding-top:4px}
.embedded-fees .fee-items{order:-2;padding:0;border:0}
.embedded-fees .fee-items h4{border-inline-start:4px solid var(--el-color-primary);padding-inline-start:8px;font-size:16px}
.embedded-fees .fee-items h4 + .hint{background:var(--el-color-primary-light-9);padding:8px 10px;border-radius:4px}
.embedded-fees .fee-items-actions{margin-bottom:4px}
.embedded-fees .fee-form{margin-top:12px}
.embedded-fees .fee-form>.grid{grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 20px}
.embedded-fees .fee-form :deep(.el-form-item){display:block;margin-bottom:4px;min-width:0}
.embedded-fees .fee-form :deep(.el-form-item__label){display:block;float:none;height:auto;line-height:1.4;padding:0;margin-bottom:5px;text-align:left}
.embedded-fees .fee-form :deep(.el-form-item__content){margin-left:0!important}
.embedded-fees .fee-measurements summary{cursor:pointer;font-weight:600;background:var(--el-fill-color-light);padding:9px 12px}
@media(max-width:680px){.embedded-fees .fee-form>.grid{grid-template-columns:minmax(0,1fr)}}
</style>

<style scoped>.voucher-file-button{position:relative;display:inline-flex;padding:5px 10px;margin:6px 0;border:1px solid #cbd5e1;border-radius:4px;color:#334155;font-size:12px;cursor:pointer;overflow:hidden}.voucher-file-button input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}.voucher-file-button:focus-within{outline:2px solid #2563eb;outline-offset:2px}.voucher-file-button.disabled{opacity:.55;cursor:not-allowed}</style>

<style scoped>.domestic-payment-section{margin-top:20px;padding:16px;border:1px solid #dce3ed;border-radius:6px}.domestic-payment-section summary{cursor:pointer;font-weight:600;color:#334155}</style>

<style scoped>.source-links{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}.source-links a{color:#2563eb;font-size:13px}</style>
