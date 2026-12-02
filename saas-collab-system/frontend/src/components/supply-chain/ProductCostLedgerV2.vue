<template>
  <section class="supply-cost-ledger">
    <el-radio-group v-model="mode" aria-label="成本台账模式" @change="onModeChange"><el-radio-button value="batch">批次成本</el-radio-button><el-radio-button v-if="canViewMonthlyLedger" value="period">期间成本</el-radio-button></el-radio-group>
    <p v-if="mode==='batch'">按来源批次追溯供应链成本，默认显示各来源最新版本；仅查询已生成的成本，不会自动重算。批次是发运来源，不代表会计期间。</p>
    <MonthlyCostLedger v-if="canViewMonthlyLedger" v-show="mode==='period'" embedded :initial-filters="monthlyFilters" />
    <el-alert v-if="mode==='batch'&&!allowed" title="需要供应链查看权限及对应数据范围。" type="info" :closable="false" />
    <template v-else-if="mode==='batch'">
      <el-form class="ledger-filters" inline @submit.prevent="search">
        <el-form-item label="SKU档案"><el-select v-model="draft.sku_id" clearable filterable remote :remote-method="v=>scheduleOptions('skus',v)" @visible-change="v=>v&&!options.skus.length&&loadOptions('skus')" placeholder="选择SKU档案"><el-option v-for="o in options.skus" :key="o.id" :value="o.id" :label="`${o.sku || o.legacy_sku_code} · ${o.name || ''}`" /></el-select><el-button v-if="optionPages.skus.more" @click="loadMore('skus')">加载更多SKU</el-button></el-form-item>
        <el-form-item label="SKU / 商品"><el-input v-model="draft.search" clearable placeholder="SKU 或商品名称（模糊查询）" @keyup.enter="search" /></el-form-item>
        <el-form-item label="国家"><el-select v-model="draft.country_id" clearable filterable remote :remote-method="v=>scheduleOptions('countries',v)" @visible-change="v=>v&&!options.countries.length&&loadOptions('countries')" placeholder="全部国家"><el-option v-for="o in options.countries" :key="o.id" :value="o.id" :label="`${o.name} (${o.country_code})`" /></el-select><el-button v-if="optionPages.countries.more" @click="loadMore('countries')">加载更多</el-button></el-form-item>
        <el-form-item label="仓库"><el-select :disabled="!draft.country_id" v-model="draft.warehouse_id" clearable filterable remote :remote-method="v=>scheduleOptions('warehouses',v)" @visible-change="v=>v&&!options.warehouses.length&&loadOptions('warehouses')" :placeholder="draft.country_id ? '全部仓库' : '请先选择国家'"><el-option v-for="o in options.warehouses" :key="o.id" :value="o.id" :label="`${o.name} (${o.country_code})`" /></el-select><el-button v-if="optionPages.warehouses.more" @click="loadMore('warehouses')">加载更多</el-button></el-form-item>
        <el-form-item label="发运批次"><el-select v-model="draft.batch_id" clearable filterable remote :remote-method="v=>scheduleOptions('batches',v)" @visible-change="v=>v&&!options.batches.length&&loadOptions('batches')" placeholder="全部批次"><el-option v-for="o in options.batches" :key="o.id" :value="o.id" :label="o.name" /></el-select><el-button v-if="optionPages.batches.more" @click="loadMore('batches')">加载更多</el-button></el-form-item>
        <el-form-item label="版本"><el-select v-model="draft.versions"><el-option label="最新版本" value="latest" /><el-option label="包含历史" value="all" /></el-select></el-form-item>
        <el-form-item><el-button type="primary" :disabled="loading" @click="search">查询</el-button><el-button :disabled="loading" @click="reset">重置</el-button></el-form-item>
      </el-form>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <el-alert v-if="optionError" :title="`筛选项加载失败：${optionError}，不影响已查询的列表。`" type="warning" :closable="false" />
      <div class="ledger-table">
        <el-table v-loading="loading" :data="rows" border row-key="id" :empty-text="queried ? '查询范围内尚无已计算的供应链成本' : '请选择条件后点击查询'">
          <el-table-column label="商品图片" width="112"><template #default="{row}"><DocumentProductImageV2 :image-path="row.image_preview_url || ''" :alt="`${row.sku || ''} 商品图片`"/></template></el-table-column><el-table-column label="SKU" min-width="190"><template #default="{row}"><DocumentSkuV2 :sku="row.sku" :legacy-sku-code="row.legacy_sku_code"/></template></el-table-column>
          <el-table-column label="入库单件成本" min-width="140"><template #default="{row}">{{ unitCost(row.received_unit_cost) }}</template></el-table-column>
          <el-table-column label="发运单件成本" min-width="140"><template #default="{row}">{{ unitCost(row.shipped_unit_cost) }}</template></el-table-column>
          <el-table-column label="状态 / 版本" min-width="165"><template #default="{row}">{{ stateLabel(row.status) }} · v{{ row.sequence }}{{ row.is_latest ? '' : ' · 历史' }}</template></el-table-column>
          <el-table-column label="货款结算性质" min-width="150"><template #default="{row}">{{natureLabel(row.goods_settlement_nature)}}</template></el-table-column><el-table-column label="运费结算性质" min-width="150"><template #default="{row}">{{natureLabel(row.freight_settlement_nature)}}</template></el-table-column><el-table-column prop="product_name" label="商品" min-width="170" />
          <el-table-column prop="country_code" label="国家" width="80" /><el-table-column label="仓库" min-width="140"><template #default="{row}">{{ row.warehouse_name || '未入库' }}</template></el-table-column>
          <el-table-column label="发运批次" min-width="200"><template #default="{row}">{{ row.batch_number || '集货前' }}</template></el-table-column>
          <el-table-column prop="shipment_number" label="发货单" min-width="180" />
          <el-table-column label="发货 / 实收" width="120"><template #default="{row}">{{ row.quantity }} / {{ row.received_quantity ?? '未核对' }}</template></el-table-column>
          <el-table-column label="操作" width="170"><template #default="{row}"><el-button link type="primary" @click="detail=row">构成</el-button><el-button link type="primary" @click="history(row)">历史版本</el-button></template></el-table-column>
        </el-table>
      </div>
      <el-pagination layout="total,prev,pager,next" :current-page="page" :page-size="20" :total="total" @current-change="changePage" />
      <el-drawer :model-value="!!detail" title="供应链商品成本构成" size="min(600px,96vw)" @close="detail=null" @update:model-value="v=>{if(!v)detail=null}">
        <el-descriptions v-if="detail" :column="1" border>
          <el-descriptions-item label="商品图片"><DocumentProductImageV2 :image-path="detail.image_preview_url || ''" :alt="`${detail.sku} 商品图片`"/></el-descriptions-item><el-descriptions-item label="商品"><DocumentSkuV2 :sku="detail.sku" :legacy-sku-code="detail.legacy_sku_code"/>{{ detail.product_name }}</el-descriptions-item>
          <el-descriptions-item label="来源">{{ detail.order_number }} / {{ detail.shipment_number }} / {{ detail.batch_number || '集货前' }}</el-descriptions-item>
          <el-descriptions-item label="货款结算性质（当前来源单据）">{{natureLabel(detail.goods_settlement_nature)}}</el-descriptions-item><el-descriptions-item label="运费结算性质（当前来源批次）">{{natureLabel(detail.freight_settlement_nature)}}</el-descriptions-item><el-descriptions-item label="结算说明">性质按来源单据当前累计结算展示；混合结算尚未分配到具体商品，不代表本SKU独立结算性质。</el-descriptions-item><el-descriptions-item label="状态">{{ stateLabel(detail.status) }} · v{{ detail.sequence }}{{ detail.is_latest ? '' : ' · 历史' }}</el-descriptions-item>
          <el-descriptions-item v-for="(label,key) in amounts" :key="key" :label="label">{{ value(detail[key]) }}</el-descriptions-item>
        </el-descriptions>
      </el-drawer>
    </template>
  </section>
</template>

<script setup>
import { natureLabel } from '../../utils/payeeSettlement';
import DocumentSkuV2 from './DocumentSkuV2.vue';
import DocumentProductImageV2 from './DocumentProductImageV2.vue';
import {computed, onUnmounted, reactive, ref, watch} from 'vue';
import {useAuthStore} from '../../stores/auth';
import {fetchSupplyProductCosts, fetchSupplyCostOptions} from '../../api/supplyCostsV2';

import {createCostOptionRequests} from '../../utils/costOptionRequests.mjs';
import MonthlyCostLedger from '../../views/products/MonthlyCostLedger.vue';

const optionRequests=createCostOptionRequests(fetchSupplyCostOptions);
const auth=useAuthStore();
const allowed=computed(()=>!auth.authorizationStale && auth.hasPermission('supply.v2.view'));
const canViewMonthlyLedger=computed(()=>!auth.authorizationStale&&auth.hasPermission('products.cost.view')&&auth.hasPermission('menu.products.inventory_cost_ledger.view'));
const mode=ref('batch'),monthlyFilters=reactive({month:'',warehouse:'',sku_id:'',search:''});
function onModeChange(value){if(value==='period'&&!canViewMonthlyLedger.value){mode.value='batch';return;}if(value==='period')Object.assign(monthlyFilters,{month:monthlyFilters.month||new Date().toISOString().slice(0,7),warehouse_id:draft.warehouse_id,sku_id:draft.sku_id,search:draft.search});}
const empty=()=>({search:'',sku_id:'',country_id:'',warehouse_id:'',batch_id:'',versions:'latest'});
const draft=reactive(empty()), applied=ref(empty()), options=reactive({countries:[],warehouses:[],batches:[],skus:[]});
const optionPages=reactive(Object.fromEntries(['countries','warehouses','batches','skus'].map(k=>[k,{search:'',offset:0,more:false}])));
const queried=ref(false);
const rows=ref([]),total=ref(0),page=ref(1),loading=ref(false),error=ref(''),optionError=ref(''),detail=ref(null);
let sequence=0;
const optionSequences={countries:0,warehouses:0,batches:0,skus:0};
const optionErrors=reactive({countries:'',warehouses:'',batches:'',skus:''});
const syncOptionError=()=>{optionError.value=Object.values(optionErrors).filter(Boolean).join('；');};
const amounts={goods_amount:'发货货值',collection_fee:'到集货点费用',freight_fee:'货运费用',clearance_fee:'实收清货费用',shipped_total:'发货总成本',received_goods_amount:'实收货值',received_collection_fee:'实收到仓费',received_freight_fee:'实收运费',received_total:'实收总成本',pending_total:'待处理成本'};
const value=v=>v===null||v===undefined?'未确定':v;
const unitCost = amount => amount == null || amount === '' ? '未确定' : Number(amount).toFixed(4);
const stateLabel=v=>({confirmed:'已确认',estimated:'暂估',recalculation_required:'待复算'})[v]||v;

async function load(){
  const current=++sequence;
  if(!allowed.value){rows.value=[];total.value=0;return;}
  loading.value=true;error.value='';detail.value=null;
  try{
    const params=Object.fromEntries(Object.entries(applied.value).filter(([,v])=>v!==''&&v!==null&&v!==undefined));
    const result=await fetchSupplyProductCosts({...params,limit:20,offset:(page.value-1)*20});
    if(current!==sequence||!allowed.value)return;
    if(!result?.success)throw new Error(result?.message||'商品成本查询失败');
    rows.value=Array.isArray(result.data)?result.data:[];total.value=Number(result.count||0);
  }catch(e){if(current===sequence){rows.value=[];total.value=0;error.value=e?.message||'商品成本查询失败';}}
  finally{if(current===sequence)loading.value=false;}
}
function scheduleOptions(kind,search=''){
  optionSequences[kind]++;
  if(allowed.value){optionPages[kind].search=search;optionPages[kind].offset=0;options[kind]=[];optionRequests.schedule(kind,search,loadOptions);}
}
async function loadOptions(kind,search=optionPages[kind].search,{append=false}={}){
  if(kind==='warehouses'&&!draft.country_id)return;
  const current=++optionSequences[kind];
  if(!allowed.value)return;
  try{
    const offset=append?optionPages[kind].offset:0;
    const result=await optionRequests.request(kind,search,{country_id:draft.country_id,warehouse_id:draft.warehouse_id},{offset});
    if(current!==optionSequences[kind]||!allowed.value)return;
    if(!result?.success)throw new Error(result?.message||'筛选项加载失败');
    const data=Array.isArray(result.data)?result.data:[];
    options[kind]=append?[...options[kind],...data]:data;
    optionPages[kind].offset=offset+data.length;optionPages[kind].more=Boolean(result.has_more ?? (Number(result.count)>optionPages[kind].offset));
    optionErrors[kind]='';syncOptionError();
  }catch(e){if(current===optionSequences[kind]){optionErrors[kind]=e?.message||'筛选项加载失败';syncOptionError();}}
}
function loadMore(kind){return loadOptions(kind,optionPages[kind].search,{append:true});}
function search(){queried.value=true;applied.value={...draft};page.value=1;return load();}
function reset(){Object.assign(draft,empty());applied.value=empty();page.value=1;queried.value=false;error.value='';optionError.value='';clear();}
function changePage(v){page.value=v;return load();}
function history(row){Object.assign(draft,{...empty(),sku_id:row.sku_id,search:row.sku,country_id:row.country_id,versions:'all'});return search();}
function clear(){optionRequests.clear();sequence++;rows.value=[];total.value=0;detail.value=null;loading.value=false;for(const kind of Object.keys(options)){optionSequences[kind]++;options[kind]=[];optionErrors[kind]='';optionPages[kind]={search:'',offset:0,more:false};}syncOptionError();}
watch(allowed,v=>{if(!v)clear();});
watch(canViewMonthlyLedger,v=>{if(!v&&mode.value==='period')mode.value='batch';});
watch(mode,value=>{if(value==='period'&&canViewMonthlyLedger.value)Object.assign(monthlyFilters,{warehouse_id:draft.warehouse_id,sku_id:draft.sku_id,search:draft.search});});
watch(()=>draft.country_id,(v,old)=>{if(v===old)return;draft.warehouse_id='';draft.batch_id='';for(const k of ['warehouses','batches']){optionRequests.cancel(k);options[k]=[];optionPages[k]={search:'',offset:0,more:false};optionSequences[k]++;}});
watch(()=>draft.warehouse_id,(v,old)=>{if(v===old)return;draft.batch_id='';optionRequests.cancel('batches');options.batches=[];optionPages.batches={search:'',offset:0,more:false};optionSequences.batches++;});
onUnmounted(clear);
defineExpose({draft,applied,rows,total,load,search,reset,history,changePage,detail});
</script>

<style scoped>
.supply-cost-ledger{min-width:0}.supply-cost-ledger>p{line-height:1.7;color:#64748b}.ledger-filters{display:flex;flex-wrap:wrap;gap:0 8px}.ledger-filters :deep(.el-input),.ledger-filters :deep(.el-select){width:200px}.ledger-table{max-width:100%;overflow-x:auto;margin:12px 0}.supply-cost-ledger :deep(.el-pagination){max-width:100%;flex-wrap:wrap}@media(max-width:680px){.ledger-filters :deep(.el-form-item){width:100%;margin-right:0}.ledger-filters :deep(.el-input),.ledger-filters :deep(.el-select){width:100%}}
</style>
