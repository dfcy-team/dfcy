<template>
  <el-dialog v-model="open" :title="title" width="min(830px,94vw)" :close-on-click-modal="false"
    :show-close="!busy" :close-on-press-escape="!busy" append-to-body>
    <p>{{ activating ? '沿用原活动编号，启用前重新核对促销价、库存和规格。当前时段启用后可能立即生效。'
      : '暂停后保留活动编号、商品和时段。进行中的闪购将停止，未来场次可按原编号重新启用。' }}</p>
    <el-alert v-if="message" :title="message" type="warning" :closable="false" />
    <el-table :data="jobs" max-height="410">
      <el-table-column label="店铺 / 编号" min-width="155"><template #default="{row}">{{row.code}}<br>{{row.id}}</template></el-table-column>
      <el-table-column label="店铺当地时间" min-width="174"><template #default="{row}">{{row.start}}<br>{{row.end}}</template></el-table-column>
      <el-table-column label="SKU" prop="sku_count" width="75" />
      <el-table-column label="处理结果" min-width="175"><template #default="{row}">{{row.state}}
        <el-button v-if="row.unknown" link type="primary" :disabled="busy" @click="verify(row)">重新核对</el-button>
      </template></el-table-column>
    </el-table>
    <p v-if="finished">共 {{jobs.length}} 场，成功 {{jobs.filter(j=>j.done).length}} 场，失败 {{jobs.filter(j=>j.attempted&&!j.done&&!j.unknown).length}} 场，待核对 {{jobs.filter(j=>j.unknown).length}} 场，未处理 {{jobs.filter(j=>!j.attempted).length}} 场。</p>
    <template #footer>
      <el-button :disabled="busy" @click="open=false">{{ finished ? '关闭' : '取消' }}</el-button>
      <el-button v-if="ready" :disabled="busy" :type="activating?'success':'warning'" @click="apply">确认{{title}}</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import {ref,computed} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';
const emit=defineEmits(['changed']);
const open=ref(false), busy=ref(false), ready=ref(false), finished=ref(false);
const jobs=ref([]), activating=ref(false), message=ref('');
const title=computed(()=> (jobs.value.length>1?'批量':'')+(activating.value?'启用':'暂停')+'活动');
function request(j,op) {
  return flashRequest('lazada/'+j.storeId+'/transition/','post',{
    op,id:j.id,action:activating.value?'activate':'deactivate',batch:jobs.value.length>1,
    ...(op==='apply'?{ticket:j.ticket}:{})
  });
}
async function show(rows,on) {
  if (busy.value || !rows.length) return;
  activating.value=on;
  jobs.value=rows.map(r=>({...r,state:'未处理'}));
  message.value='';
  open.value=busy.value=true;
  ready.value=finished.value=false;
  try {
    for (const j of jobs.value) {
      j.state='核对中';
      try {
        const plan=await request(j,'review');
        if (plan.id!==j.id || plan.store!==j.storeId || plan.status!==j.status || plan.start!==j.start ||
            plan.end!==j.end || plan.count!==j.sku_count || !plan.ticket || (rows.length>1 && !plan.future)) {
          throw new Error('场次已变化或不符合批量条件，请刷新。');
        }
        j.ticket=plan.ticket;
        j.state='待确认';
      } catch(e) {
        j.state=e.message || '核对失败';
        j.unknown=e.response?.data?.code==='LAZADA_STATE_UNKNOWN';
        message.value='核对未通过，没有执行任何切换。';
        return;
      }
    }
    ready.value=true;
  } finally { busy.value=false; }
}
async function apply() {
  if (busy.value || !ready.value) return;
  ready.value=false;
  busy.value=true;
  try {
    for (const j of jobs.value) {
      j.attempted=true;
      j.state='执行并回查中';
      try {
        const result=await request(j,'apply');
        if (!result.verified || result.id!==j.id) throw new Error();
        j.done=true;
        j.state=activating.value?'已启用':'已暂停';
      } catch(e) {
        const status=e.response?.status;
        j.unknown=!status || status>=500 || e.response?.data?.code==='LAZADA_STATE_UNKNOWN';
        j.state=j.unknown?'结果待核对':(e.response?.data?.message || '操作被拒绝');
        message.value='后续活动已停止处理。请核对平台现状，不要重复提交。';
        break;
      }
    }
  } finally { finished.value=true; busy.value=false; emit('changed'); }
}
async function verify(j) {
  if (busy.value) return;
  busy.value=true;
  try {
    const result=await request(j,'verify');
    if (result.verified && result.id===j.id) {
      j.done=true; j.unknown=false; j.state='已回查确认'; emit('changed');
    }
  } catch { j.state='仍未确认，请查看平台'; }
  finally { busy.value=false; }
}
defineExpose({show});
</script>
