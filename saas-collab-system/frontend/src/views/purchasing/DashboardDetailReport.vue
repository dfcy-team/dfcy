<template>
  <el-dialog v-model="visible" :title="title" width="94%" @closed="invalidate">
    <el-form inline @submit.prevent="query">
      <el-form-item label="国家"><el-select v-model="filters.country_id" clearable><el-option v-for="c in countries" :key="c.id" :label="c.name" :value="c.id" /></el-select></el-form-item>
      <el-form-item label="供应商"><el-select v-model="filters.supplier_id" clearable filterable remote :remote-method="searchSuppliers" :loading="supplierLoading"><el-option v-for="s in supplierChoices" :key="s.id" :label="s.name" :value="s.id" /></el-select></el-form-item>
      <el-form-item label="单号/参考号"><el-input v-model="filters.search" clearable /></el-form-item>
      <el-form-item label="SKU/商品名称"><el-input v-model="filters.sku" clearable /></el-form-item>
      <el-form-item label="单据起止日期"><el-date-picker v-model="filters.document_from" type="date" value-format="YYYY-MM-DD" /><el-date-picker v-model="filters.document_to" type="date" value-format="YYYY-MM-DD" /></el-form-item>
      <el-button type="primary" @click="query">查询</el-button><el-button @click="reset">重置</el-button><el-button :disabled="loading || !!error" :loading="exporting" @click="download">导出 Excel</el-button>
    </el-form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div v-loading="loading">
      <p>合计：{{ count }} 行；{{ totals.documents ?? '—' }} 单；{{ totals.quantity ?? '—' }} {{ unit }}</p>
      <el-table :data="rows" :empty-text="loading ? '加载中…' : error ? '加载失败，请重试' : '暂无符合条件的明细'" max-height="500">
        <el-table-column v-for="c in columns" :key="c[0]" :label="c[1]" :prop="c[0]" min-width="130">
          <template #default="{row}"><el-button v-if="(c[0] === 'order_number' && row.order_id) || (c[0] === 'number' && row.pk)" link type="primary" @click="emit('open-document', {...row, report_stage:stage})">{{ row[c[0]] }}</el-button><DocumentProductImageV2 v-else-if="c[0] === 'image_url'" :image-path="row.image_url || ''" :alt="row.name || row.sku || '商品图片'" /><span v-else>{{ row[c[0]] ?? '—' }}</span></template>
        </el-table-column>
      </el-table>
    </div>
    <el-pagination v-model:current-page="page" :page-size="50" :total="count" layout="total, prev, pager, next" @current-change="load" />
    <template #footer><el-button @click="visible = false">关闭</el-button></template>
  </el-dialog>
</template>
<script setup>
import { computed, ref } from 'vue'
import DocumentProductImageV2 from '../../components/supply-chain/DocumentProductImageV2.vue'
const props = defineProps({ request: {type: Function, required:true}, endpoint: {type:String,required:true}, countries:{type:Array,default:()=>[]}, suppliers:{type:Array,default:()=>[]}, supplierSearch:{type:Function} })
const supplierChoices=ref([]),supplierLoading=ref(false);let supplierGeneration=0;
async function searchSuppliers(search=''){const token=++supplierGeneration;supplierLoading.value=true;try{const list=props.supplierSearch?await props.supplierSearch(search):props.suppliers;if(token===supplierGeneration)supplierChoices.value=list}catch(e){if(token===supplierGeneration)error.value=e.message||'供应商加载失败'}finally{if(token===supplierGeneration)supplierLoading.value=false}}
const emit = defineEmits(['open-document'])
const visible=ref(false), filters=ref({}), applied=ref({}), rows=ref([]), totals=ref({}), count=ref(0), page=ref(1), loading=ref(false), exporting=ref(false), error=ref(''), stage=ref('')
let defaults={}, generation=0
const titles={purchase_unshipped:'采购未发货',shipment_unallocated:'发货未分配',allocated_unshipped:'已分配未发运',in_transit:'运输中',arrived_port:'已到港',pending_receipt:'到仓待核对',pending_inbound_orders:'待核对入库单',overdue_eta:'到仓逾期',missing_eta:'缺少预计到仓日期'}
const title=computed(()=>titles[stage.value] || '明细报表')
const unit=computed(()=>'件')
const columns=[['image_url','商品图'],['country_name','国家'],['order_number','采购单号'],['reference_number','参考号'],['supplier_name','供应商'],['order_date','采购日期'],['due_date','交期'],['sku','SKU'],['legacy_sku','旧SKU'],['name','商品名称'],['original_qty','原始采购量'],['terminated_qty','终止量'],['current_qty','当前采购量'],['shipped_qty','已发量'],['report_quantity','本阶段数量'],['draft_qty','草稿占用'],['status','状态'],['number','批次/入库单号']]
function invalidate(){ generation++; loading.value=false; rows.value=[] }
function clean(v){return Object.fromEntries(Object.entries(v).filter(([,x])=>x!==''&&x!==null&&x!==undefined))}
async function load(){const token=++generation; loading.value=true; error.value=''; rows.value=[]; totals.value={};try{const response=await props.request({url:props.endpoint,method:'get',params:{...applied.value,limit:50,offset:(page.value-1)*50}});if(token!==generation)return;const data=response.data??response;rows.value=data.results;totals.value=data.totals;count.value=data.count}catch(e){if(token===generation)error.value=e.message||'明细加载失败'}finally{if(token===generation)loading.value=false}}
function query(){applied.value=clean({...filters.value,stage:stage.value});page.value=1;return load()}
function reset(){filters.value={...defaults};return query()}
function open(selectedStage,country){searchSuppliers();invalidate();stage.value=selectedStage;defaults=clean({country_id:country});visible.value=true;return reset()}
async function download(){exporting.value=true;try{const response=await props.request({url:props.endpoint,method:'get',params:{...applied.value,export:true},responseType:'blob'});const url=URL.createObjectURL(response.data??response);const a=document.createElement('a');a.href=url;a.download=`${title.value}.xlsx`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}catch(e){error.value=e.message||'导出失败'}finally{exporting.value=false}}
defineExpose({open})
</script>
