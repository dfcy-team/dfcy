<template>
  <section class="overview">
    <div class="filters">
      <el-select v-model="filters.store_id" clearable placeholder="全部店铺"><el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.code" /></el-select>
      <el-input v-model.trim="filters.batch_id" clearable placeholder="批次号" style="width:135px" />
      <el-select v-model="filters.plan_id" clearable placeholder="全部计划"><el-option v-for="p in plans" :key="p.id" :label="p.name" :value="p.id" /></el-select>
      <el-select v-model="filters.trigger" clearable placeholder="触发方式"><el-option v-for="(v,k) in triggers" :key="k" :label="v" :value="k" /></el-select>
      <el-select v-model="filters.status" clearable placeholder="全部结果"><el-option v-for="(v,k) in labels" :key="k" :value="k" :label="v" /></el-select>
      <el-date-picker v-model="range" type="datetimerange" start-placeholder="应执行时间起" end-placeholder="截止时间（不含）" />
      <el-button @click="load">查询</el-button><el-button @click="filters={};range=null;load()">重置筛选</el-button>
    </div>
    <el-alert v-if="error" type="error" :title="error" />
    <el-table :data="rows.slice((listPage-1)*50,listPage*50)" v-loading="busy">
      <el-table-column label="批次 / 计划" min-width="190"><template #default="{row}"><el-button link type="primary" @click="show(row.id)">FL-{{row.id}}</el-button> · {{row.name}} {{row.version?'v'+row.version:''}}</template></el-table-column>
      <el-table-column label="触发"><template #default="{row}">{{triggers[row.trigger]}}</template></el-table-column>
      <el-table-column label="应执行时间（北京时间）" width="200"><template #default="{row}">{{new Date(row.due_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}}</template></el-table-column>
      <el-table-column label="返回场次 / 计划场次"><template #default="{row}">{{row.returned}} / {{row.slots ?? row.stores}}</template></el-table-column>
      <el-table-column prop="skipped" label="跳过" />
      <el-table-column prop="pending" label="待处理" />
      <el-table-column prop="difference_skus" label="差异 SKU" />
      <el-table-column label="结果"><template #default="{row}">{{resultLabel(row.status,row.live)}}</template></el-table-column>
      <el-table-column label="操作"><template #default="{row}"><el-button link type="primary" @click="show(row.id)">查看详情</el-button></template></el-table-column>
    </el-table>
    <el-pagination v-if="rows.length>50" :total="rows.length" :page-size="50" v-model:current-page="listPage" />
    <el-dialog :model-value="!!detail && !minimized" width="min(1100px,94vw)" title="执行详情" append-to-body @close="minimize">
      <template v-if="detail">
        <h3>FL-{{detail.id}} · {{detail.name}}　{{resultLabel(detail.status,detail.live)}}</h3>
        <el-button v-if="detail.parent_batch_id" link type="primary" @click="show(detail.parent_batch_id)">查看原批次 FL-{{detail.parent_batch_id}}</el-button>
        <p>已核验 {{detail.checked}} / {{detail.total}}　 一致 {{detail.consistent}}　 差异 {{detail.difference_skus}} 个 SKU（{{detail.difference_rows}} 条）　 待处理场次 {{detail.pending}}</p>
        <el-alert v-if="detail.progress_unavailable" title="暂时无法获取实时进度，以下为已保存结果" />
        <el-alert v-if="error" type="error" :title="error" />
        <el-button @click="minimize">收起</el-button>
        <el-button @click="show(detail.id)">刷新结果</el-button>
        <span>飞书通知 · {{({none:'未发送',pending:'待发送',failed:'失败',sent:'已发送'})[detail.notify_status] || '—'}}</span>
        <el-button v-if="execute && detail.can_notify" :disabled="busy" @click="retryNotice">重试通知</el-button>
        <el-button v-if="execute" type="primary" :disabled="!chosen.length || busy" @click="review">重新预览所选店铺</el-button>
        <el-popconfirm v-if="execute && detail.can_cancel" title="确认停止本批后续任务？已创建的活动不会撤销。" @confirm="cancel"><template #reference><el-button :disabled="busy">安全停止</el-button></template></el-popconfirm>
        <el-table :data="detail.tasks" row-key="id" @selection-change="v=>chosen=v">
          <el-table-column v-if="execute" type="selection" reserve-selection :selectable="t=>t.review" />
          <el-table-column prop="snapshot.code" label="店铺" />
          <el-table-column label="场次（店铺当地时间）" min-width="180"><template #default="{row}">第 {{row.ordinal}} 场 · {{row.snapshot.wire?.slot?.start?.slice(0,16).replace('T',' ') || '—'}}</template></el-table-column>
          <el-table-column v-if="detail.live" label="活动编号" prop="snapshot.activity_id" min-width="165" />
          <el-table-column label="结果"><template #default="{row}">{{row.cancel_requested && ['waiting','running'].includes(row.state)?'停止中':resultLabel(row.state,detail.live)}}</template></el-table-column>
          <el-table-column label="进度"><template #default="{row}">{{row.checked ?? row.counts.checked ?? '—'}} / {{row.counts.total ?? '—'}}</template></el-table-column>
          <el-table-column label="原因 / 步骤" min-width="160"><template #default="{row}">{{reasons[row.reason] || row.reason || row.step || '—'}}</template></el-table-column>
          <el-table-column label="操作" width="195"><template #default="{row}">
            <el-button link type="primary" @click="inspect(row,1)">快照与差异</el-button>
            <el-button v-if="row.task_link" link type="primary" @click="$router.push(row.task_link)">执行任务</el-button>
          </template></el-table-column>
        </el-table>
        <template v-if="task">
          <h4>{{task.snapshot.code}} · 店铺规则 v{{task.snapshot.rule.version}} · 促销价 × {{100-task.snapshot.rule.discount_percent}}% · 每 SKU {{task.snapshot.rule.stock}} 件</h4>
          <p v-if="task.snapshot.wire">来源 {{task.snapshot.wire.source==='catalog' ? '店铺在售商品' : task.snapshot.wire.source}} → {{task.snapshot.wire.slot.start}}</p>
          <el-table :data="diff.rows" empty-text="暂无已回传的差异明细">
            <el-table-column prop="sku_id" label="SKU" /><el-table-column prop="field" label="字段" />
            <el-table-column label="预期"><template #default="{row}">{{String(row.expected)}}</template></el-table-column>
            <el-table-column label="实测"><template #default="{row}">{{String(row.actual)}}</template></el-table-column>
          </el-table>
          <el-pagination v-if="diff.total>50" :total="diff.total" :page-size="50" :current-page="page" @current-change="p=>inspect(task,p)" />
          <el-table :data="[...(task.snapshot.wire?.rows || []),...(task.snapshot.excluded || [])]" max-height="320">
            <el-table-column prop="sku_id" label="SKU" /><el-table-column prop="promotion" label="促销价" />
            <el-table-column prop="price" :label="detail.live ? '闪购价' : '预览价'" /><el-table-column prop="available" label="可用库存" />
            <el-table-column prop="sku_quantity" label="参与件数" /><el-table-column prop="reason" label="排除原因" />
          </el-table>
        </template>
      </template>
    </el-dialog>
  </section>
</template>
<script setup>
import {ref,onMounted,onBeforeUnmount} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';
import {batchRequest} from './lazadaBatchRequest';
const props=defineProps({initialStore:Number,initial:Number,execute:Boolean,stores:Array});
const emit=defineEmits(['track']);
const listPage=ref(1),minimized=ref(false);
function track(){
  const d=detail.value;
  if(d) emit('track',{id:d.id,returned:d.returned,stores:d.slots ?? d.stores,pending:d.pending,minimized:minimized.value});
}
function minimize(){minimized.value=true;track();}
function retryNotice(){return action(async()=>{
  const id=detail.value.id;
  await flashRequest('lazada/batches/'+id+'/notify/','post',{});
  await show(id);
});}
const labels={deferred:'等待前一场',preparing:'准备中',waiting:'等待核验',running:'核验中',manual_required:'待人工',passed:'核验通过',
  differences:'存在差异',exception:'部分异常',skipped:'已跳过',expired:'已过期',failed:'失败',cancelled:'已取消'};
function resultLabel(state,live) {
  return (live && {waiting:'等待执行',running:'执行中',passed:'已创建并核验'}[state]) || labels[state];
}
const triggers={manual:'手动',scheduled:'定时',review:'复核'};
const reasons={PREVIOUS_STOPPED:"前一场未通过，未继续执行",NO_BINDING:'没有可用的店铺绑定',NO_CAPACITY:'等待空闲执行端',WAIT_TARGET:'等待指定执行端',
  RESULT_UNKNOWN:'提交结果未知，请核对平台，勿重复运行',LIVE_CONFIG_CHANGED:'正式开关或店铺配置已变更',ACCOUNT_LOCKED:'店铺正在核验',MODULE_PAUSED:'执行服务已暂停',FORBIDDEN:'请核对店铺授权和执行权限',
  LEASE_LOST:'执行端连接中断，请人工核对',ROUTE_CLOSED:'店铺尚未接管',AMBIGUOUS_SKU:'规格无法唯一识别',
  PREVIEW_UNAVAILABLE:'首次核对未通过，已跳过',DEADLINE_EXCEEDED:'已超过场次截止时间',NO_SOURCE:'无来源活动',NO_SKU:'无可用规格',STORE_DISABLED:'店铺运行已停用',PAUSED_ACTIVITY:'原场次已暂停，请在活动管理核对原编号',NO_SLOT:'无空闲场次',STALE_SNAPSHOT:'快照失效，请重新预览',
  SCOPE_CHANGED:'店铺授权或权限发生变化',ADAPTER_UNAVAILABLE:'执行服务暂不可用',READ_TIMEOUT:'读取超时',READ_FAILED:'读取失败',
  LOGIN_REQUIRED:'需要登录',RESULT_UNKNOWN:'结果待核实',PAGE_CHANGED:'后台页面变化'};
const filters=ref(props.initialStore ? {store_id:props.initialStore} : {}),range=ref(null),plans=ref([]),rows=ref([]),detail=ref(null),chosen=ref([]),task=ref(null);
const page=ref(1),diff=ref({}),error=ref(''),busy=ref(false);
const submit=batchRequest();
let timer, turn=0;
async function action(fn){
  if(busy.value) return;
  busy.value=true; error.value='';
  try { await fn(); } catch(e){ error.value=e.message || '请求未确认，请重试'; }
  finally { busy.value=false; }
}
async function list(){
  const params={...filters.value,from:range.value?.[0].toISOString(),to:range.value?.[1].toISOString()};
  rows.value=(await flashRequest('lazada/batches/','get',undefined,params)).rows;
}
function load(){ listPage.value=1; return action(list); }
defineExpose({load,show,minimize});
function reset(){ clearTimeout(timer); turn++; detail.value=task.value=null; chosen.value=[]; }

onBeforeUnmount(reset);
async function show(id,poll=false){
  if (!poll) minimized.value=false;
  if(detail.value?.id!==id) reset();
  const n=++turn;
  clearTimeout(timer);
  try {
    const data=await flashRequest('lazada/batches/'+id+'/');
    if(turn!==n) return;
    detail.value=data;
    track();
    const idx=rows.value.findIndex(r=>r.id===id);
    if(idx>=0) rows.value[idx]=data;
    if(data.pending) timer=setTimeout(()=>show(id,true),10000);
  } catch(e){ if(turn===n) error.value=e.message; }
}
function review(){ return action(async()=>{
  const id=await submit({parent_batch_id:detail.value.id,store_ids:[...new Set(chosen.value.map(t=>t.store_id))]});
  await show(id); await list();
}); }
function cancel(){ return action(async()=>{
  const id=detail.value.id;
  const result=await flashRequest('lazada/batches/'+id+'/cancel/','post',{});
  await show(id);
  if (result?.submission_started && detail.value?.id===id)
    error.value='已有场次进入提交阶段，无法撤回，请等待平台核验结果。';
}); }
function inspect(row,p){ return action(async()=>{
  const result=await flashRequest('lazada/store-tasks/'+row.id+'/differences/','get',undefined,{page:p});
  if(detail.value?.tasks.some(t=>t.id===row.id)){ task.value=row; diff.value=result; page.value=p; }
}); }
onMounted(()=>action(async()=>{
  if(props.initial) await show(props.initial);
  await list();
  plans.value=(await flashRequest('lazada/plans/')).rows;
}));
</script>
<style scoped>
.filters{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.filters .el-select{width:150px}
.el-table{margin-top:14px}
</style>
