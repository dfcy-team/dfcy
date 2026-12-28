<template>
  <div>
    <el-button v-if="!historyOnly && !dialogOnly" link @click="refresh" :loading="reading">刷新站斧执行记录</el-button>
    <p v-if="historyError" role="alert">{{ historyError }}</p>
    <div v-if="historyOnly" class="history-filter">
      <el-select v-model="trigger" clearable placeholder="全部触发方式">
        <el-option label="手动" value="manual" /><el-option label="定时" value="scheduled" />
      </el-select>
      <el-select v-model="result" clearable placeholder="全部结果">
        <el-option v-for="s in statuses" :key="s" :value="s" :label="s" />
      </el-select>
      <el-input v-model.trim="lookup" clearable placeholder="任务号、活动 ID 或日期" style="width:220px" />
      <el-button link type="primary" @click="lookup=result=trigger=''">重置筛选</el-button>
      <small>匹配 {{ matches.length }} / {{ tasks.length }} 条</small>
    </div>
    <el-table v-if="historyOnly || tasks.length" :data="matches" :empty-text="reading?'正在读取…':'暂无执行记录'">
      <el-table-column label="任务 / 创建时间（北京）" min-width="212"><template #default="{row}">
        <el-button link type="primary" @click="detailError='';detail=row">#{{ row.id }}</el-button>　{{ beijing(row.created_at) }}
      </template></el-table-column>
      <el-table-column label="触发方式" width="95"><template #default="{row}">{{ row.scheduled?'定时':'手动' }}</template></el-table-column>
      <el-table-column label="操作类型" width="110"><template #default="{row}">{{ kind(row) }}</template></el-table-column>
      <el-table-column label="店铺" width="100"><template #default="{row}">{{ code || row.store || storeId }}</template></el-table-column>
      <el-table-column label="处理结果" min-width="200"><template #default="{row}">
        <el-tag :type="row.differences?'warning':tone[row.status] || 'info'">{{ statusLabel(row) }}</el-tag>
        <small v-if="row.verified">　{{ row.verified }} SKU</small>
      </template></el-table-column>
      <el-table-column label="场次开始（当地）" prop="start" min-width="166" />
      <el-table-column label="操作" width="85"><template #default="{row}">
        <el-button link type="primary" @click="detailError='';detail=row">详情</el-button>
      </template></el-table-column>
    </el-table>
    <div v-if="historyOnly" class="history-filter">
      <el-button :disabled="reading || page===1" @click="page--;refresh()">上一页</el-button>
      第 {{page}} 页 · 每页 50 条
      <el-button :disabled="reading || !more" @click="page++;refresh()">下一页</el-button>
    </div>
    <el-dialog :model-value="!!detail" @close="detail=null" title="执行详情" width="min(690px,94vw)" append-to-body>
      <el-descriptions v-if="detail" :column="2" border>
        <el-descriptions-item label="操作">{{ kind(detail) }}</el-descriptions-item>
        <el-descriptions-item label="完成时间（北京）">{{ beijing(detail.finished_at) }}</el-descriptions-item>
        <el-descriptions-item label="计划 SKU">{{ detail.planned ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="任务">#{{ detail.id }}</el-descriptions-item>
        <el-descriptions-item label="店铺">{{ code || storeId }}</el-descriptions-item>
        <el-descriptions-item label="创建时间（北京）">{{ beijing(detail.created_at) }}</el-descriptions-item>
        <el-descriptions-item label="当地开始时间">{{ detail.start }}</el-descriptions-item>
        <el-descriptions-item label="来源活动">{{ detail.source || '—' }}</el-descriptions-item>
        <el-descriptions-item label="目标活动">{{ detail.activity_id || '—' }}</el-descriptions-item>
        <el-descriptions-item label="核对 SKU">{{ detail.verified ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="库存差异">{{ detail.differences ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="结果">{{ statusLabel(detail) }}</el-descriptions-item>
        <el-descriptions-item label="飞书通知">{{ detail.notification || '—' }}</el-descriptions-item>
      </el-descriptions>
      <el-alert v-if="detailError" :title="detailError" type="warning" :closable="false" />
      <template #footer><el-button v-if="detail && !detail.transition" :loading="checking" @click="loadSnapshot">查看商品快照</el-button>
        <el-button @click="detail=null">关闭</el-button>
        <el-button type="primary" :loading="reading || checking" @click="recheck">{{detail?.transition && detail.status==="manual_required"?"重新核对原任务":"刷新记录"}}</el-button></template>
    </el-dialog>
    <el-dialog v-model="snapshotOpen" title="执行时商品快照" append-to-body width="min(890px,94vw)">
      <el-table :data="snapshotRows" max-height="420">
        <el-table-column prop="item_id" label="商品编号" />
        <el-table-column prop="seller_sku" label="商家 SKU" />
        <el-table-column prop="sku_id" label="SKU ID" />
        <el-table-column prop="promotion" label="促销价 ₱" />
        <el-table-column prop="price" label="计划闪购价 ₱" />
        <el-table-column prop="sku_quantity" label="计划库存" />
      </el-table>
    </el-dialog>
    <el-dialog v-model="open" title="站斧正式执行" width="min(780px, 94vw)" append-to-body
      :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
      <p>{{ labels[slot.action] }} · {{ slot.start }} 至 {{ slot.end }}</p>
      <p v-if="slot.activity_ids.length">目标活动 {{ slot.activity_ids[0] }}</p>
      <el-input v-model.trim="source" placeholder="输入完整来源活动 ID，新建请使用已结束活动" :disabled="busy || slot.action==='review'"
        @input="plan = null; confirmed = false" />
      <el-button @click="preview" :disabled="busy || !/^[0-9]{1,24}$/.test(source)">核对商品与价格</el-button>
      <el-alert v-if="error" type="error" :title="error" :closable="false" />
      <template v-if="plan">
        <p>{{ plan.store }} · {{ plan.rows.length }} 个 SKU · 促销价 × {{ 100 - plan.discount }}% · 每个 {{ plan.stock }} 件</p>
        <el-table :data="plan.rows" max-height="250">
          <el-table-column prop="seller_sku" label="商家 SKU" />
          <el-table-column prop="sku_id" label="SKU ID" />
          <el-table-column prop="promotion" label="促销价 ₱" />
          <el-table-column prop="price" label="闪购价 ₱" />
        </el-table>
        <p>正式提交后将按时生效。编辑会移除清单以外的规格。</p>
        <el-checkbox v-if="slot.action === 'review'" v-model="confirmed">确认先激活该暂停活动，再按清单编辑</el-checkbox>
        <el-button type="primary" :loading="busy" :disabled="slot.action === 'review' && !confirmed"
          @click="enqueue">确认下发并正式执行</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';

const props = defineProps({code:String, dialogOnly:Boolean, historyOnly:Boolean, storeId: {type: Number, required: true}});
const emit = defineEmits(['queued']);
const path = 'lazada/' + props.storeId + '/execution/';
const labels = {ready:'复制新建', check:'编辑待开始活动', review:'激活并编辑'};
const previewStates = {pending:'等待站斧',running:'核对中',success:'核对一致，未提交',failed:'核对未通过，未提交',cancelled:'已过期'};
const states = {pending:'等待站斧领取', running:'执行中', success:'已核实待开始', failed:'失败并已暂停',
  cancelled:'已取消', manual_required:'需人工核对，请勿重复提交'};
const open = ref(false), busy = ref(false), confirmed = ref(false), reading = ref(false);
const lookup = ref(''), result = ref('');
const trigger=ref(''), detail=ref(null);
const tone={success:'success',pending:'warning',running:'primary',failed:'danger',manual_required:'warning'};
function beijing(value) {
  return value ? new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}) : '—';
}
const page=ref(1),more=ref(false),snapshotOpen=ref(false),snapshotRows=ref([]),checking=ref(false),detailError=ref('');
const kind=t=>t.transition ? (t.transition==='activate'?'启用活动':'暂停活动') : t.preview?'复制预览':'正式执行';
async function loadSnapshot() {
  const id=detail.value.id;
  checking.value=true;
  detailError.value='';
  try {
    const data=await flashRequest(path,'get',undefined,{snapshot:id});
    if (id===detail.value?.id) {snapshotRows.value=data.rows; snapshotOpen.value=true;}
  } catch { detailError.value='读取快照失败'; }
  finally {checking.value=false;}
}
async function recheck() {
  const row=detail.value;
  if (!row?.transition || row.status!=='manual_required') return refresh();
  if (checking.value) return;
  checking.value=true;
  detailError.value='';
  try {
    await flashRequest('lazada/'+props.storeId+'/transition/','post',{op:'verify',id:row.activity_id});
    await refresh();
  } catch { detailError.value='仍待确认，未重复提交。'; }
  finally {checking.value=false;}
}
const statusLabel = t => t.transition ? (t.status==='success'?(t.transition==='activate'?'已启用':'已暂停'):t.status==='failed'?'平台拒绝':'待核对') : t.preview && t.differences ? '库存差异 '+t.differences+' 条' : (t.preview ? previewStates : states)[t.status] || t.status;
const statuses = computed(() => [...new Set(tasks.value.map(statusLabel))]);
const matches = computed(() => tasks.value.filter(t => (!result.value || statusLabel(t) === result.value)
  && (!trigger.value || Boolean(t.scheduled)===(trigger.value==='scheduled'))
  && [t.id,t.source,t.activity_id,t.start].some(v => String(v ?? '').includes(lookup.value))));
const slot = ref({activity_ids:[]}), source = ref(''), plan = ref(null), tasks = ref([]);
const error = ref(''), historyError = ref('');
let timer, disposed = false;
function show(row) {
  slot.value = row;
  error.value = '';
  source.value = row.action==='review' ? row.activity_ids[0] : '';
  confirmed.value = false;
  plan.value = null;
  open.value = true;
}
async function refresh() {
  if (reading.value || disposed) return;
  clearTimeout(timer);
  reading.value = true;
  historyError.value = '';
  try {
    const response=props.historyOnly ? await flashRequest(path,'get',undefined,{page:page.value}) : await flashRequest(path);
    tasks.value=response.rows;
    more.value=!!response.more;
    if (detail.value) detail.value=tasks.value.find(t=>t.id===detail.value.id) || null;
    if (!disposed && tasks.value.some(t => ['pending','running'].includes(t.status))) timer = setTimeout(refresh, 5000);
  } catch (e) {
    historyError.value = e.message || '读取执行记录失败';
  } finally { reading.value = false; }
}
async function preview() {
  busy.value = true;
  error.value = '';
  plan.value = null;
  confirmed.value = false;
  try {
    const result = await flashRequest(path, 'post', {op:'preview', source:source.value, start:slot.value.start});
    const s = result.slot;
    if (s.action !== slot.value.action || s.start !== slot.value.start || s.end !== slot.value.end ||
        s.activity_ids.join() !== slot.value.activity_ids.join()) throw new Error('场次已变化，请重新预览场次。');
    plan.value = result;
  } catch (e) {
    error.value = e.message || '无法核对商品';
  } finally { busy.value = false; }
}
async function enqueue() {
  const p = plan.value;
  if (busy.value || !p || (p.slot.action === 'review' && !confirmed.value)) return;
  busy.value = true;
  try {
    const task = await flashRequest(path, 'post', {op:'enqueue', ticket:p.ticket, store:p.store, source:p.source,
      start:p.slot.start, action:p.slot.action, targets:p.slot.activity_ids, count:p.rows.length,
      discount:p.discount, stock:p.stock, confirm_resume:confirmed.value});
    open.value = false;
    tasks.value = [task];
    emit('queued');
    await refresh();
  } catch (e) {
    error.value = (e.message || '下发未确认') + '，请先核对执行记录。';
    await refresh();
  } finally {
    plan.value = null;
    busy.value = false;
  }
}
onBeforeUnmount(() => { disposed = true; clearTimeout(timer); });
onMounted(() => { if (props.historyOnly) refresh(); });
defineExpose({show});
</script>
<style scoped>
.history-filter {display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0 0 14px}
.history-filter .el-select {width:180px}
</style>
