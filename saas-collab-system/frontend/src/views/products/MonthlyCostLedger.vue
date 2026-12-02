<template>
  <section class="monthly">
    <h1 v-if="!embedded">库存成本台账</h1>
    <p>期间成本：人民币月加权成本。按SPU汇总，展开查看SKU及仓库明细；未知金额显示“—”，不计作零成本。</p>
    <el-form inline @submit.prevent="search">
      <el-form-item label="月份"><el-date-picker v-model="filters.month" type="month" value-format="YYYY-MM" :clearable="false" /></el-form-item>
      <el-form-item label="仓库"><el-select v-model="filters.warehouse_id" clearable style="width:240px"><el-option v-for="w in warehouses" :key="w.id" :value="w.id" :label="`${w.name}（${w.country_code}）`" /></el-select></el-form-item>
      <el-form-item :label="canSelectSku ? 'SKU档案' : 'SKU ID'">
        <el-select v-if="canSelectSku" v-model="filters.sku_id" clearable filterable remote :remote-method="searchSkus" @visible-change="v => v && !skuOptions.length && searchSkus('')" placeholder="按SKU档案筛选">
          <el-option v-for="s in skuOptions" :key="s.id" :value="s.id" :label="`${s.sku || ''}${s.legacy_sku_code ? ' / ' + s.legacy_sku_code : ''} · ${s.name || ''}`" />
        </el-select>
        <el-input v-else v-model="filters.sku_id" clearable placeholder="输入精确SKU ID" />
      </el-form-item>
      <el-form-item label="SPU / 新旧SKU / 商品"><el-input v-model="filters.search" clearable placeholder="SPU、新SKU、旧SKU或商品名称" @keyup.enter="search" /></el-form-item>
      <el-button type="primary" :loading="loading" @click="search">查询</el-button>
      <el-button :disabled="!queried || loading || !allowed" @click="download(false)">下载缺失成本商品</el-button>
      <el-button :disabled="!queried || loading || !allowed" @click="download(true)">下载异常商品</el-button>
    </el-form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div class="ledger-layout">
      <aside class="category-sidebar category-panel" aria-label="商品分类选择">
        <div class="panel-heading"><div><strong>分类目录</strong><span class="panel-caption">{{ categories.length }} 个分类</span></div><el-button link class="all-categories" @click="chooseCategory('')">全部</el-button></div>
        <el-input v-model="categoryTerm" clearable placeholder="搜索分类编码或名称" aria-label="搜索分类编码或名称" />
        <el-tree ref="categoryTreeRef" class="category-tree" :data="categoryTree" node-key="id" :props="{label:'displayName',children:'children'}" :filter-node-method="filterCategory" :expand-on-click-node="false" :current-node-key="filters.category_id || null" default-expand-all highlight-current @node-click="node => chooseCategory(node.id)">
          <template #default="{data}"><div class="tree-node" :title="data.displayName"><span class="tree-node-copy"><span v-if="data.code" class="tree-node-code">{{ data.code }}</span><span class="tree-node-name">{{ data.name }}</span></span><span v-if="data.level" class="tree-node-level">L{{ data.level }}</span></div></template>
        </el-tree>
      </aside>
      <main class="ledger-main">
        <div class="result-heading"><strong>{{ selectedCategoryName }}</strong><span>{{ total }}个SPU · {{ skuTotal }}条SKU仓库明细</span></div>
        <el-alert v-if="queried && !loading && !error && !rows.length" title="当前条件下暂无月度记录。可切换类目、月份或仓库查询。" type="info" :closable="false" />
        <el-alert v-if="queried && !loading && !error" type="info" :closable="false" :title="adjustmentText()" />
        <el-alert v-if="queried && !loading && !error && anomalyText" :title="anomalyText" type="warning" :closable="false" />
        <el-table :data="rows" show-summary :summary-method="summaryRow" row-key="id" :expand-row-keys="expandedKeys" v-loading="loading" border @expand-change="onExpand">
          <el-table-column type="expand" width="45">
            <template #default="{row}">
              <div class="sku-details" v-loading="details[row.id]?.loading">
                <div class="detail-heading"><strong>{{ row.spu_name }} · SKU明细</strong><span>保留当前月份、仓库、类目及搜索条件</span></div>
                <el-alert v-if="details[row.id]?.error" :title="details[row.id].error" type="error" :closable="false" />
                <el-button v-if="details[row.id]?.error" size="small" @click="loadDetails(row.id, details[row.id]?.page || 1)">重试</el-button>
                <el-table :data="details[row.id]?.items || []" row-key="id" size="small" border empty-text="暂无匹配SKU明细">
                  <el-table-column v-for="c in columns" :key="c[0]" :prop="c[0]" :label="c[1]" :min-width="c[0] === 'product_name' ? 200 : 130">
                    <template #default="scope">{{ displayValue(scope.row[c[0]]) }}</template>
                  </el-table-column>
                </el-table>
                <el-pagination v-if="(details[row.id]?.total || 0) > 50" :current-page="details[row.id]?.page || 1" :total="details[row.id]?.total || 0" :page-size="50" layout="prev,pager,next,total" @current-change="value => loadDetails(row.id, value)" />
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="spu_name" label="商品 / SPU" min-width="275">
            <template #default="{row}"><strong>{{ row.spu_name }}</strong><div class="spu-codes">新SPU {{ row.spu_code }}<br />旧SPU {{ row.legacy_spu_code || '—' }}</div></template>
          </el-table-column>
          <el-table-column prop="category_name" label="类目" min-width="130" />
          <el-table-column prop="sku_count" label="SKU规格数" width="105" />
          <el-table-column prop="warehouse_count" label="仓库数" width="85" />
          <el-table-column v-for="c in summaryColumns" :key="c[0]" :prop="c[0]" :label="c[1]" min-width="150"><template #default="{row}">{{ displaySummaryValue(row,c[0]) }}</template></el-table-column>
          <el-table-column label="成本完整状态" min-width="140"><template #default="{row}"><span :class="{'cost-missing': row.missing_cost_count || row.excluded_negative_rows || Object.values(row.amounts_incomplete || {}).some(Boolean)}">{{ groupStatus(row) }}</span></template></el-table-column>
        </el-table>
        <el-pagination :current-page="page" :total="total" :page-size="20" layout="prev,pager,next,total" @current-change="changePage" />
        <p>按SPU分页；展开后按SKU仓库明细分页。SPU数量和金额汇总当前筛选结果，不合并不同SKU的单位成本。合计覆盖当前查询全部分页；虚拟商品不展示，负库存不计入合计，未知金额不当作零。异常可单独下载。</p>
      </main>
    </div>
  </section>
</template>
<script setup>
import {computed,onMounted,onUnmounted,reactive,ref,watch} from 'vue';
import {useRoute,useRouter} from 'vue-router';
import {useAuthStore} from '../../stores/auth';
import {requestApi} from '../../api/request';
import {fetchSupplyCostOptions} from '../../api/supplyCostsV2';
const props=defineProps({embedded:{type:Boolean,default:false},initialFilters:{type:Object,default:()=>({})}});
const route=useRoute(),router=useRouter(),auth=useAuthStore();
const allowed=computed(()=>!auth.authorizationStale&&auth.hasPermission('products.cost.view')&&auth.hasMenuPermission('menu.products.inventory_cost_ledger.view'));
const canSelectSku=computed(()=>allowed.value&&auth.hasPermission('supply.v2.view'));
const date=new Date(),defaultMonth=`${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}`;
const hasRouteSnapshot=()=>route.query.month!==undefined;
const fromQuery=()=>hasRouteSnapshot()?{month:String(route.query.month||defaultMonth),warehouse_id:route.query.warehouse||'',sku_id:route.query.sku||'',category_id:route.query.category||'',search:String(route.query.search||'')}:{month:String(props.initialFilters.month||defaultMonth),warehouse_id:props.initialFilters.warehouse_id||'',sku_id:props.initialFilters.sku_id||'',category_id:props.initialFilters.category_id||'',search:String(props.initialFilters.search||'')};
const filters=reactive(fromQuery()),applied=ref(fromQuery()),warehouses=ref([]),skuOptions=ref([]),rows=ref([]),page=ref(1),total=ref(0),skuTotal=ref(0),loading=ref(false),error=ref(''),adjustments=ref({}),queried=ref(false);
const querySummary=ref({});
const categories=ref([]),categoryTerm=ref(''),categoryTreeRef=ref(null),uncategorizedCount=ref(0),details=ref({}),expandedKeys=ref([]);
let generation=0,warehouseGeneration=0,skuGeneration=0,childRequest=0,pendingRouteSignature='';
const displayValue=value=>value===null||value===undefined||value===''?'—':value;
const columns=[['sku_code','新SKU'],['legacy_sku_code','旧SKU'],['product_name','商品名称'],['warehouse_name','仓库'],['opening_quantity','月初数量'],['opening_amount','月初金额'],['receipt_quantity','入库数量'],['receipt_amount','入库金额'],['sales_cost_amount','当期销售成本'],['historical_sold_adjustment','历史已售成本调整'],['other_in_quantity','其他入库数量'],['other_in_amount','其他入库金额'],['other_out_quantity','其他出库数量'],['unit_cost','月加权单价'],['outbound_quantity','出库数量'],['closing_quantity','月末数量'],['closing_amount','月末金额'],['status_label','核定状态'],['payment_status','付款状态'],['reason','待处理原因']];
const summaryColumns=[['opening_quantity','月初数量'],['opening_amount','月初金额'],['receipt_quantity','入库数量'],['receipt_amount','入库金额'],['sales_cost_amount','销售成本'],['historical_sold_adjustment','历史已售成本调整'],['other_in_quantity','其他入库数量'],['other_in_amount','其他入库金额'],['other_out_quantity','其他出库数量'],['outbound_quantity','出库数量'],['closing_quantity','月末数量'],['closing_amount','月末金额']];
const displaySummaryValue=(row,field)=>row[field]===null||row[field]===undefined?'—':row.amounts_incomplete?.[field]>0?`已知 ${displayValue(row[field])}`:displayValue(row[field]);
const groupStatus=row=>{const parts=[];if(row.excluded_negative_rows)parts.push(`排除负库存${row.excluded_negative_rows}条`);if(row.missing_cost_count)parts.push(`${row.missing_cost_count}条明细待补`);else if(Object.values(row.amounts_incomplete||{}).some(Boolean))parts.push('金额不完整');return parts.join('；')||'成本完整';};
const anomalyText=computed(()=>{const s=querySummary.value,parts=[];if(s.excluded_negative_rows)parts.push(`负库存异常${s.excluded_negative_rows}条，不计入合计`);if(s.unvalued_closing_rows)parts.push(`未估值库存${s.unvalued_closing_rows}条、${s.unvalued_closing_quantity}件，数量仍计入合计`);if(s.missing_cost_count)parts.push(`成本不完整${s.missing_cost_count}条；金额仅汇总已知部分`);return parts.join('；');});
function summaryRow({columns:tableColumns}){const s=querySummary.value;return tableColumns.map(c=>{if(c.property==='spu_name')return `查询结果合计（${s.spu_count??0}款）`;if(c.property==='category_name')return `有效明细 ${s.row_count??0}条`;if(c.property==='sku_count'||c.property==='warehouse_count')return s[c.property]??'—';if(summaryColumns.some(x=>x[0]===c.property))return displaySummaryValue(s,c.property);return '';});}
const selectedCategoryName=computed(()=>!filters.category_id?'全部类目':filters.category_id==='uncategorized'?'未分类':categories.value.find(c=>String(c.id)===String(filters.category_id))?.name||'所选类目');
const categoryTree=computed(()=>{
  const nodes=new Map(categories.value.map(c=>[String(c.id),{...c,displayName:`${c.code || ''} ${c.name}`.trim(),children:[]}])),roots=[];
  for(const node of nodes.values()){const parent=nodes.get(String(node.parent_id));if(parent&&parent!==node)parent.children.push(node);else roots.push(node);}
  const sort=list=>{list.sort((a,b)=>String(a.code||'').localeCompare(String(b.code||''),undefined,{numeric:true}));list.forEach(node=>sort(node.children));};sort(roots);
  if(uncategorizedCount.value||filters.category_id==='uncategorized')roots.push({id:'uncategorized',name:'未分类',displayName:'未分类',children:[]});return roots;
});
const filterCategory=(value,node)=>!value||node.displayName.toLocaleLowerCase().includes(value.trim().toLocaleLowerCase());
watch([categories,categoryTerm],()=>categoryTreeRef.value?.filter(categoryTerm.value),{flush:'post'});
function resetDetails(){details.value={};expandedKeys.value=[];}
function params(){return {month:applied.value.month,warehouse_id:applied.value.warehouse_id||undefined,sku_id:applied.value.sku_id||undefined,category_id:applied.value.category_id||undefined,search:applied.value.search.trim()||undefined};}
async function read(url='',query=params()){const r=await requestApi({method:'get',url:'/api/internal/products/costs/monthly/'+url,params:query,noMockFallback:true});if(r?.success===false)throw new Error(r.message||'请求失败');return r.data??r;}
const adjustmentText=()=>`历史调整（授权仓库范围汇总，不按当前类目或店铺分摊）：已分配库存 ${adjustments.value.inventory_amount??'0'} 元，已售 ${adjustments.value.sold_amount??'0'} 元；待处理 ${adjustments.value.pending_count??0} 笔。`;
async function load(){
  if(!allowed.value)return;const token=++generation;resetDetails();loading.value=true;error.value='';
  try{const d=await read('',{...params(),group_by:'spu',page:page.value});if(token!==generation||!allowed.value)return;querySummary.value=d.summary??{};rows.value=d.items??[];total.value=d.total??0;skuTotal.value=d.sku_total??0;categories.value=d.categories??[];uncategorizedCount.value=d.uncategorized_count??0;adjustments.value=d.historical_adjustments??{};}
  catch(e){if(token===generation){querySummary.value={};rows.value=[];total.value=0;skuTotal.value=0;error.value=e.message||'读取失败';}}
  finally{if(token===generation)loading.value=false;}
}
async function loadDetails(spuId,next=1){
  if(!allowed.value||!rows.value.some(r=>String(r.id)===String(spuId)))return;
  const epoch=generation,token=++childRequest;details.value={...details.value,[spuId]:{...(details.value[spuId]||{}),loading:true,error:'',page:next,token}};
  try{const d=await read('',{...params(),spu_id:spuId,page:next});if(epoch!==generation||details.value[spuId]?.token!==token||!allowed.value)return;details.value={...details.value,[spuId]:{loading:false,error:'',items:d.items||[],total:d.total||0,page:next,token}};}
  catch(e){if(epoch===generation&&details.value[spuId]?.token===token)details.value={...details.value,[spuId]:{...details.value[spuId],loading:false,error:e.message||'SKU明细读取失败'}};}
}
function onExpand(row,expanded){expandedKeys.value=expanded.map(r=>r.id);if(expandedKeys.value.includes(row.id)&&!details.value[row.id])loadDetails(row.id);}
async function syncQuery(){const q={...route.query};for(const [key,value] of [['month',filters.month],['warehouse',filters.warehouse_id],['sku',filters.sku_id],['category',filters.category_id],['search',filters.search.trim()]]){if(value)q[key]=String(value);else delete q[key];}pendingRouteSignature=JSON.stringify(q);await router.replace({query:q});}
async function search(){if(!allowed.value)return;queried.value=true;applied.value={...filters};page.value=1;await syncQuery();return load();}
async function chooseCategory(id){filters.category_id=id;return search();}
function changePage(next){page.value=next;return load();}
async function download(exceptions=false){if(!allowed.value)return;try{const d=await read('missing/',{...params(),...(exceptions?{exceptions:'1'}:{})});const u=URL.createObjectURL(new Blob(['\ufeff'+d.csv],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=u;a.download=`${exceptions?'异常商品':'缺失成本'}-${applied.value.month}.csv`;a.click();URL.revokeObjectURL(u);}catch(e){error.value=e.message||'下载失败';}}
async function searchSkus(search=''){if(!canSelectSku.value)return;const token=++skuGeneration;try{const r=await fetchSupplyCostOptions({kind:'skus',search,limit:30});if(token!==skuGeneration||!canSelectSku.value)return;if(r?.success===false)throw new Error(r.message||'SKU档案读取失败');skuOptions.value=r.data||[];}catch(e){if(token===skuGeneration)error.value=e.message||'SKU档案读取失败';}}
async function init(){if(!allowed.value)return;const token=++warehouseGeneration,initialGeneration=generation;try{const data=await read('warehouses/',{});if(token!==warehouseGeneration||!allowed.value)return;warehouses.value=data;}catch(e){if(token===warehouseGeneration&&initialGeneration===generation)error.value=e.message||'仓库读取失败';}if(token===warehouseGeneration&&initialGeneration===generation&&(!props.embedded||hasRouteSnapshot())){Object.assign(filters,fromQuery());applied.value={...filters};queried.value=true;await load();}}
watch(()=>route.query,()=>{const own=JSON.stringify(route.query)===pendingRouteSignature;pendingRouteSignature='';if(own)return;if(props.embedded&&!hasRouteSnapshot()){generation++;resetDetails();querySummary.value={};rows.value=[];total.value=0;skuTotal.value=0;queried.value=false;loading.value=false;return;}Object.assign(filters,fromQuery());applied.value={...filters};page.value=1;queried.value=true;load();},{deep:true});
watch(()=>props.initialFilters,value=>{if(props.embedded&&!queried.value)Object.assign(filters,{month:value.month||filters.month,warehouse_id:value.warehouse_id||'',sku_id:value.sku_id||'',category_id:value.category_id||'',search:value.search||''});},{deep:true});
watch(allowed,value=>{generation++;warehouseGeneration++;skuGeneration++;if(value)init();else{resetDetails();querySummary.value={};rows.value=[];warehouses.value=[];skuOptions.value=[];categories.value=[];total.value=0;skuTotal.value=0;queried.value=false;loading.value=false;}});
onMounted(init);onUnmounted(()=>{generation++;warehouseGeneration++;skuGeneration++;});
</script>
<style scoped>
.monthly{padding:24px;background:#fff;color:#25354b;min-width:0}.monthly h1{margin-top:0}.monthly p{font-size:13px;color:#64748b;line-height:1.6}.ledger-layout{display:flex;gap:20px;margin-top:18px;align-items:flex-start}.category-sidebar{width:260px;flex-shrink:0;border:1px solid #e1e7ef;border-radius:8px;padding:14px;box-sizing:border-box;max-height:75vh;overflow:auto;position:sticky;top:12px}.category-sidebar h2{font-size:16px;margin:0 0 12px}.category-tree{margin-top:4px}.category-row{display:flex;align-items:center;min-width:0}.category-item{display:block;flex:1;min-width:0;width:100%;text-align:left;border:0;background:transparent;color:#42536a;border-radius:5px;padding:9px;cursor:pointer;font:inherit;font-size:13px;overflow-wrap:anywhere}.category-item:hover{background:#f0f5fc}.category-item:focus-visible,.category-toggle:focus-visible{outline:2px solid #409eff;outline-offset:1px}.category-item.selected{background:#eaf1ff;color:#245de0;font-weight:600}.category-toggle{width:22px;flex-shrink:0;border:0;background:none;cursor:pointer;color:#64748b;padding:6px 0}.category-toggle-spacer{width:22px;flex-shrink:0}.all-categories{margin-top:10px}.ledger-main{flex:1;min-width:0}.result-heading,.detail-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}.result-heading span,.detail-heading span,.spu-codes{color:#64748b;font-size:12px}.spu-codes{line-height:1.7;margin-top:6px}.sku-details{padding:16px 20px;background:#f7f9fc;min-width:0}.cost-missing{color:#b45309}.el-pagination{margin-top:16px}.ledger-main>.el-alert{margin-bottom:12px}.category-empty{padding:0 8px}.panel-heading{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px}.panel-caption{display:block;font-size:12px;color:#94a3b8;margin-top:4px}.category-panel .category-tree{margin-top:12px}.tree-node{display:flex;align-items:center;justify-content:space-between;gap:6px;width:100%;min-width:0;font-size:13px}.tree-node-copy{display:flex;align-items:center;gap:6px;min-width:0}.tree-node-code{font-variant-numeric:tabular-nums;font-size:12px;color:#64748b;background:#f1f5f9;border-radius:4px;padding:1px 4px;flex-shrink:0}.tree-node-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.tree-node-level{border:1px solid #d9e2ec;color:#64748b;border-radius:4px;padding:0 4px;font-size:11px;line-height:18px;flex-shrink:0}.category-panel :deep(.el-tree-node__content){height:32px}.category-panel :deep(.el-tree-node.is-current>.el-tree-node__content){background:#eaf1ff;color:#245de0}.category-panel :deep(.el-tree){--el-tree-node-hover-bg-color:#f0f5fc;background:transparent}@media(max-width:900px){.ledger-layout{flex-direction:column}.category-sidebar{width:100%;position:static;max-height:260px}.ledger-main{width:100%}.monthly{padding:16px}.detail-heading{align-items:flex-start;flex-direction:column}}
.ledger-main :deep(.el-table__footer .cell){white-space:normal;line-height:1.5;font-weight:600}.ledger-main>.el-alert{margin-bottom:12px}</style>
