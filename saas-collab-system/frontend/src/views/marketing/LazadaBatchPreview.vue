<template>
  <el-dialog v-model="open" title="运行已选 · 站斧复制预览" width="min(840px,95vw)" :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
    <p>每店只核对最近一个空档。先检查来源、时段与商品，再确认下发。不会创建或激活活动。</p>
    <el-table :data="jobs">
      <el-table-column prop="code" label="店铺" width="100" />
      <el-table-column label="来源 / 当地开始时间" min-width="190"><template #default="{row}">{{ row.source || '—' }}<br>{{ row.start }}</template></el-table-column>
      <el-table-column label="可用 / 总 SKU" width="130"><template #default="{row}">{{ row.count || '—' }}</template></el-table-column>
      <el-table-column prop="state" label="核对结果" min-width="160" />
      <el-table-column label="操作" width="100"><template #default="{row}">
        <el-button link type="primary" :disabled="busy" @click="open=false; $emit('history',row.id)">查看结果</el-button>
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
defineEmits(['history']);
const open=ref(false), busy=ref(false), jobs=ref([]);
async function show(stores) {
  if (busy.value) return;
  open.value=busy.value=true;
  jobs.value=stores.map(({id,code,bound})=>({id,code,bound,state:'等待核对'}));
  try {
    for (const j of jobs.value) {
      if (!j.bound) { j.state='未绑定，跳过'; continue; }
      try {
        j.state='读取活动与库存';
        const path='lazada/'+j.id+'/';
        const {rows}=await flashRequest(path+'execution/');
        if (rows.some(t=>['pending','running','manual_required'].includes(t.status))) { j.state='有未完成任务，跳过'; continue; }
        const data=await flashRequest(path+'slots/','get',undefined,{overview:'1'});
        j.source=data.source;
        const next=data.slots.find(s=>s.recommended);
        if (next?.action==='review') {
          j.start=next.start;
          j.source=next.activity_ids[0];
          j.state='已暂停 · 请按原编号核对并恢复';
          continue;
        }
        j.start=next?.action==='ready'?next.start:undefined;
        if (!j.start || !j.source) { j.state='缺少来源或空档'; continue; }
        const plan=await flashRequest(path+'sku-preview/','get',undefined,{activity_id:j.source});
        j.count=plan.eligible+' / '+plan.rows.length;
        if (!plan.eligible || !plan.snapshot || plan.version!==data.version) { j.state='无可用规格或规则变化'; continue; }
        j.snapshot=plan.snapshot;
        j.ready=true;
        j.state='待确认 · '+(100-plan.discount)+'% × '+plan.stock+' 件';
      } catch(e) { j.state=e.message || '读取失败，跳过'; }
    }
  } finally { busy.value=false; }
}
async function queue() {
  if (busy.value) return;
  busy.value=true;
  try {
    for (const j of jobs.value.filter(j=>j.ready)) {
      j.ready=false;
      j.state='下发中';
      try {
        await flashRequest('lazada/'+j.id+'/execution/','post',{op:'draft',source:j.source,start:j.start,snapshot:j.snapshot});
        j.state='已下发，查看结果';
      } catch { j.state='未确认，请先查记录'; }
    }
  } finally { busy.value=false; }
}
defineExpose({show});
</script>
