<template>
  <el-dialog v-model="open" top="5vh" :close-on-click-modal="!sending" :close-on-press-escape="!sending" :show-close="!sending" :title="(code || '') + ' · 场次与 SKU 预览'" width="min(1210px, 94vw)">
    <p>来源活动 {{ activity }}　<span v-if="slot">店铺当地时间 · {{ slot.start }} 至 {{ slot.end }} · 复制预览</span></p>
    <p v-if="loading">正在读取活动和商品库存…</p>
    <el-alert v-else-if="error" type="error" :title="error" :closable="false" />
    <template v-else-if="data">
      <div class="summary">共 {{ data.rows.length }} 个 SKU　 <strong>参加 {{ selected.length }}</strong>　 可用 {{ data.eligible }} 个　 排除 {{ data.rows.length-data.eligible }} 个　 ·　促销价 × {{ 100-data.discount }}% · 每个 SKU {{ data.stock }} 件　 ·　 PHP · 限购 0 为不限</div>
      <div class="filters">
        <el-input v-model.trim="query" clearable placeholder="商品编号 / SKU 编号 / 商家 SKU" />
        <el-select v-model="item" clearable placeholder="全部商品">
          <el-option v-for="id in items" :key="id" :label="String(id)" :value="id" />
        </el-select>
        <el-select v-model="scope" aria-label="参加状态">
          <el-option label="全部状态" value="all" /><el-option label="可参加" value="ready" /><el-option label="已排除" value="excluded" />
        </el-select>
        <template v-if="slot">
          <el-button @click="bulkOpen=!bulkOpen">批量编辑</el-button>
          <el-button link type="primary" @click="selectFiltered(true)">筛选结果全部参加</el-button>
          <el-button link type="primary" @click="selectFiltered(false)">筛选结果全部取消</el-button>
        </template>
      </div>
      <div v-if="bulkOpen && slot" class="filters">
        <el-input-number v-model="bulk.price" :min="0.01" :precision="2" placeholder="闪购价" />
        <el-input-number v-model="bulk.quantity" :min="1" :precision="0" placeholder="活动库存" />
        <el-input-number v-model="bulk.limit" :min="0" :precision="0" placeholder="限购，0 不限" />
        <el-button @click="applyBulk">应用到筛选内已选规格</el-button>
      </div>
      <el-table :data="filtered.slice((page-1)*20,page*20)" max-height="min(420px,45vh)">
        <el-table-column v-if="slot" label="参加" width="70">
          <template #default="{row}"><el-checkbox v-model="row.selected" :disabled="!!row.reason" /></template>
        </el-table-column>
        <el-table-column label="商品编号" min-width="155">
          <template #default="{row,$index}">{{row.item_id}}
            <div v-if="slot && (!$index || filtered[(page-1)*20+$index-1]?.item_id!==row.item_id) && eligibleFor(row.item_id).length">
              <el-button type="primary" link @click="toggleItem(row.item_id)">{{allSelected(row.item_id)?'取消该商品全部规格':'全选该商品规格'}}</el-button>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="规格 / SKU" min-width="172"><template #default="{row}">{{ row.seller_sku }}<br><small>{{ row.sku_id }}</small></template></el-table-column>
        <el-table-column prop="available" label="可用库存" width="95" />
        <el-table-column prop="promotion" label="促销价 ₱" width="105" />
        <el-table-column label="闪购价 ₱" width="122">
          <template #default="{row}">
            <el-input v-if="slot && row.selected" v-model="row.price" type="number" step="0.01" />
            <span v-else>{{ row.price }}</span>
          </template>
        </el-table-column>
        <el-table-column label="活动库存" width="104">
          <template #default="{row}">
            <el-input v-if="slot && row.selected" v-model="row.quantity" type="number" />
            <span v-else>{{ row.quantity }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="slot" label="限购" width="92">
          <template #default="{row}"><el-input v-if="row.selected" v-model="row.limit" type="number" /></template>
        </el-table-column>
        <el-table-column label="结果" min-width="160">
          <template #default="{row}"><el-tag :type="row.reason?'warning':row.selected?'success':'info'">{{ row.reason || (row.selected?'已参加':'未参加') }}</el-tag></template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="filtered.length > 20" v-model:current-page="page" :total="filtered.length"
        :page-size="20" layout="total, prev, pager, next" />
      <p v-if="invalid" role="alert">所选闪购价须低于促销价，活动库存不得超过可用库存，限购须在 0 至活动库存之间。</p>
      <p v-if="slot">手工修改只用于本次预览。只核对复制页的价格和库存，核对后自动关闭，不会提交或激活。</p>
      <p v-if="slot && !bound">该店铺未绑定可用的站斧执行端，仅显示 API 预览。</p>
      <div v-if="detailRow && ['SUSPEND','ONGOING','NOT_START'].includes(detailRow.status)" class="footer">
        <el-button :type="detailRow.status==='SUSPEND'?'success':'warning'" @click="open=false;emit('transition',detailRow)">{{detailRow.status==='SUSPEND'?'启用':'暂停'}}</el-button>
      </div>
      <div v-if="slot" class="footer">
        <el-button :disabled="sending" @click="open=false">取消</el-button>
      <el-button v-if="bound" type="primary" :loading="sending" :disabled="!selected.length || invalid || !data.snapshot"
        @click="queueDraft">站斧复制核对（不提交）</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

import {batchRequest} from './lazadaBatchRequest';
const submit=batchRequest();
const props = defineProps({ managed:Boolean, code:String, bound: Boolean, storeId: {type: Number, required: true} });
const open = ref(false), loading = ref(false), activity = ref(''), error = ref(''), data = ref(null);
const emit = defineEmits(['queued','created','transition']);
const query = ref(''), scope = ref('all'), slot = ref(null), sending = ref(false);
const page = ref(1), item=ref(null);
const items=computed(()=>[...new Set((data.value?.rows || []).map(r=>r.item_id))]);
watch([scope, query, item], () => { page.value = 1; });
const filtered = computed(() => (data.value?.rows || []).filter(r =>
  (!item.value || item.value===r.item_id) && (scope.value === 'all' || (scope.value === 'excluded') === Boolean(r.reason))
  && [r.item_id, r.sku_id, r.seller_sku].some(v => String(v || '').toLowerCase().includes(query.value.toLowerCase()))));
const bulkOpen=ref(false), bulk=ref({});
const selected=computed(()=>(data.value?.rows || []).filter(r=>r.selected && !r.reason));
const invalid=computed(()=>selected.value.some(r=>!(Number(r.price)>0 && Number(r.price)<Number(r.promotion))
  || !/^\d+(\.\d{1,2})?$/.test(String(r.price)) || !Number.isInteger(Number(r.quantity))
  || !(Number(r.quantity)>0 && Number(r.quantity)<=r.available) || !Number.isInteger(Number(r.limit))
  || r.limit === '' || Number(r.limit)<0 || Number(r.limit)>Number(r.quantity)));
function selectFiltered(on) { filtered.value.forEach(r=>{ if(!r.reason) r.selected=on; }); }
function applyBulk() {
  for(const row of filtered.value.filter(r=>r.selected)) {
    for(const key of ['price','quantity','limit']) if(bulk.value[key]!=null) row[key]=bulk.value[key];
  }
}
let generation = 0;
async function queueDraft() {
  if (!props.bound || invalid.value || !selected.value.length || sending.value || !slot.value || !data.value?.snapshot) return;
  const turn = generation;
  sending.value = true;
  try {
    const edited=selected.value.length!==data.value.eligible || selected.value.some(r=>
      String(r.price)!==r.originalPrice || Number(r.quantity)!==Number(data.value.stock) || Number(r.limit)!==0);
    const selection=selected.value.map(r=>({item_id:r.item_id,sku_id:r.sku_id,price:String(r.price),
      quantity:Number(r.quantity),limit:Number(r.limit)}));
    if (props.managed) {
      if (selection.some(r=>r.limit)) throw new Error('批次预览暂不支持限购设置');
      const id=await submit({stores:[{store_id:props.storeId,source:activity.value,start:slot.value.start,
        snapshot:data.value.snapshot,...(edited ? {selection} : {})}]});
      if (turn===generation) { open.value=false; emit('created',id); }
      return;
    }
    await flashRequest('lazada/' + props.storeId + '/execution/', 'post', {
      op:'draft', ...(edited ? {selection} : {}), source:activity.value, start:slot.value.start, snapshot:data.value.snapshot,
    });
    if (turn === generation) { open.value = false; emit('queued'); }
  } catch (e) {
    if (turn === generation) error.value = (e.message || '预览任务未确认') + '，请先查看执行记录。';
  } finally { sending.value = false; }
}
const detailRow=ref(null);
function eligibleFor(itemId) { return data.value.rows.filter(r=>r.item_id===itemId && !r.reason); }
function allSelected(itemId) { return eligibleFor(itemId).every(r=>r.selected); }
function toggleItem(itemId) {
  const on=!allSelected(itemId);
  eligibleFor(itemId).forEach(r=>{r.selected=on;});
}
async function show(id, target = null, version, row=null) {
  detailRow.value=row;
  page.value = 1;
  item.value=null;
  query.value = '';
  scope.value = 'all';
  slot.value = target;
  bulkOpen.value=false;
  bulk.value={};
  const turn = ++generation;
  activity.value = id;
  open.value = loading.value = true;
  error.value = '';
  data.value = null;
  try {
    const result = await flashRequest('lazada/' + props.storeId + '/sku-preview/', 'get', undefined, {activity_id: id});
    if (target && version !== result.version) throw new Error('规则已变化，请重新预览。');
    if (turn === generation) data.value = {...result,rows:result.rows.map(r=>({...r,selected:!r.reason,
      originalPrice:String(r.price),limit:0}))};
  } catch (e) {
    if (turn === generation) error.value = e.message || '预览失败';
  } finally {
    if (turn === generation) loading.value = false;
  }
}
defineExpose({show});
</script>

<style scoped>
.footer {display:flex;justify-content:flex-end}
.summary {padding:14px;background:#eff5ff;border-radius:6px;color:#435a7a}
.summary strong {color:#008962}
small {color:#71839c}
.el-select {max-width:140px}

.filters { display:flex; flex-wrap:wrap; align-items:center; gap:12px; margin:12px 0; }
.filters > .el-input {width:300px;}
.el-select { width:160px; }
</style>
