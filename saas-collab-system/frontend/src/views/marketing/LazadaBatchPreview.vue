<template>
  <el-dialog v-model="open" title="店铺配置 · 站斧复制预览" width="min(840px,95vw)" :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
    <p>无历史商品明细时使用本店在售商品，仅预览一场。已接管店铺按计划场次逐场核对，前一场通过后再处理下一场。遇暂停场次需核对原编号，不会创建或启用活动。</p>
    <el-table :data="jobs">
      <el-table-column prop="code" label="店铺" width="100" />
      <el-table-column label="来源 / 当地开始时间" min-width="190"><template #default="{row}">{{ row.source==='catalog' ? '店铺在售商品' : row.source || '—' }}<br>{{ row.start }}</template></el-table-column>
      <el-table-column label="本次预览场数" width="115">
        <template #default="{row}">
          <el-select v-if="row.ready && row.maxCount>1" v-model="row.runCount" :disabled="busy" aria-label="本次预览场数">
            <el-option v-for="n in row.maxCount" :key="n" :value="n" :label="n+' 场'" />
          </el-select>
          <span v-else>{{ row.runCount }}</span>
        </template>
      </el-table-column>
      <el-table-column label="可用 / 总 SKU" width="130"><template #default="{row}">{{ row.count || '—' }}</template></el-table-column>
      <el-table-column prop="state" label="核对结果" min-width="160" />
      <el-table-column label="操作" width="100"><template #default="{row}">
        <el-button v-if="row.paused" link type="primary" :disabled="busy" @click="open=false;$emit('paused',row.id,row.source)">核对暂停活动</el-button>
        <el-button v-else link type="primary" :disabled="busy" @click="open=false; $emit('history',row.id)">查看结果</el-button>
      </template></el-table-column>
    </el-table>
    <template #footer>
      <el-button :disabled="busy" @click="open=false">关闭</el-button>
      <el-button type="primary" :loading="busy" :disabled="!jobs.some(j=>j.ready)" @click="queue">下发预览（不提交）</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import {ref} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';
import {batchRequest} from './lazadaBatchRequest';
const submit=batchRequest();
const emit=defineEmits(['history','created','paused']);
const open=ref(false), busy=ref(false), jobs=ref([]);
async function show(stores) {
  if (busy.value) return;
  open.value=busy.value=true;
  jobs.value=stores.map(({id,code,bound,preview_route})=>({id,code,bound,managed:preview_route==='v1',state:'等待核对'}));
  try {
    if (jobs.value.some(j=>j.managed) && jobs.value.some(j=>!j.managed)) {
      jobs.value.forEach(j=>{j.state='请将已接管和旧流程店铺分开预览';});
      return;
    }
    for (const j of jobs.value) {
      if (!j.managed && !j.bound) { j.state='未绑定，跳过'; continue; }
      try {
        j.state='读取活动与库存';
        const path='lazada/'+j.id+'/';
        const {rows}=j.managed ? {rows:[]} : await flashRequest(path+'execution/');
        if (rows.some(t=>['pending','running','manual_required'].includes(t.status))) { j.state='有未完成任务，跳过'; continue; }
        const data=await flashRequest(path+'slots/','get',undefined,{overview:'1'});
        j.maxCount=j.runCount=j.managed ? data.rule?.run_count || 1 : 1;
        j.source=data.source || (j.managed ? 'catalog' : null);
        const next=data.slots.find(s=>s.recommended);
        if (next?.action==='review') {
          j.paused=true;
          j.start=next.start;
          j.source=next.activity_ids[0];
          j.state='已暂停 · 请按原编号核对并恢复';
          continue;
        }
        j.start=next?.action==='ready'?next.start:undefined;
        if (!j.start || !j.source) { j.state='缺少来源或空档'; continue; }
        const plan=await flashRequest(path+'sku-preview/','get',undefined,{activity_id:j.source,...(j.managed ? {allow_catalog:'1'} : {})});
        if (j.managed && plan.source==='catalog') {
          j.source='catalog';
          j.runCount=j.maxCount=1;
        }
        j.count=plan.eligible+' / '+plan.rows.length;
        if (!plan.eligible || !plan.snapshot || plan.version!==data.version) { j.state='无可用规格或规则变化'; continue; }
        j.snapshot=plan.snapshot;
        j.ready=true;
        j.state='待确认 · '+(100-plan.discount)+'% × '+plan.stock+' 件';
      } catch(e) { j.state=e.message || '读取失败，跳过'; }
    }
  } finally { busy.value=false; }
}
function showFailure(job,error) {
  const response=error.response;
  if (response?.status>=400 && response.status<500) {
    const data=response.data;
    const reason=[data?.message,data?.detail,data?.[0],error.message].find(v=>typeof v==='string' && v.trim());
    job.state='下发失败：'+(reason || '请重新核对店铺授权、场次和库存');
    job.ready=false;
  } else {
    job.state='下发结果未确认，请先查看执行记录';
  }
}
async function queue() {
  if (busy.value || !jobs.value.some(j=>j.ready) || jobs.value.some(j=>j.ready &&
    (!Number.isInteger(j.runCount) || j.runCount<1 || j.runCount>j.maxCount))) return;
  busy.value=true;
  try {
    if (jobs.value.every(j=>j.managed)) {
      const stores=jobs.value.map(j=>({store_id:j.id,...(j.ready ? {source:j.source,start:j.start,snapshot:j.snapshot,run_count:j.runCount} : {skip:true})}));
      try {
        const id=await submit({stores});
        open.value=false;
        emit('created',id);
      } catch(e) { jobs.value.forEach(j=>showFailure(j,e)); }
      return;
    }
    for (const j of jobs.value.filter(j=>j.ready)) {
      j.ready=false;
      j.state='下发中';
      try {
        await flashRequest('lazada/'+j.id+'/execution/','post',{op:'draft',source:j.source,start:j.start,snapshot:j.snapshot});
        j.state='已下发，查看结果';
      } catch(e) { showFailure(j,e); }
    }
  } finally { busy.value=false; }
}
defineExpose({show});
</script>
