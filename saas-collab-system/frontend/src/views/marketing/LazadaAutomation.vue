<template>
  <el-dialog v-model="open" :title="store.code + ' · 定时计划与飞书通知'" width="min(760px,94vw)">
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <template v-if="form">
      <h3>定时计划（北京时间）</h3>
      <el-checkbox v-model="form.enabled">启用本站定时复制预览</el-checkbox>
      <p>站斧预览执行端按分钟领取。错过不补跑，定时预览不会提交闪购。</p>
      <div v-for="(s,i) in form.schedules" :key="i" class="line">
        <el-date-picker v-model="s.day" type="date" value-format="YYYY-MM-DD" placeholder="留空为每日" @change="s.enabled=false" />
        <el-time-picker v-model="s.time" format="HH:mm" value-format="HH:mm" @change="s.enabled=false" />
        <el-switch v-model="s.enabled" active-text="启用" />
        <el-button link type="danger" @click="form.schedules.splice(i,1)">删除</el-button>
      </div>
      <el-button @click="form.schedules.push({time:'08:00',day:null,enabled:false})">新增执行时间点</el-button>
      <h3>飞书通知</h3>
      <p>仅正式执行完成后通知。预览不发送消息。当前接收人（已保存）{{ actual }}</p>
      <el-radio-group v-model="form.mode">
        <el-radio value="disabled">关闭</el-radio><el-radio value="owner">店铺负责人</el-radio>
        <el-radio value="custom">自定义人员</el-radio><el-radio value="fallback">使用兜底</el-radio>
      </el-radio-group>
      <el-select v-if="form.mode==='custom'" v-model="form.recipients" filterable multiple placeholder="选择接收人">
        <el-option v-for="p in form.people" :key="p.id" :value="p.id" :label="p.name" />
      </el-select>
      <el-select v-if="form.mode!=='disabled'" v-model="form.fallback" filterable multiple placeholder="本站兜底人员">
        <el-option v-for="p in form.people" :key="p.id" :value="p.id" :label="p.name" />
      </el-select>
    </template>
    <template #footer>
      <el-button @click="open=false">取消</el-button>
      <el-button type="primary" :disabled="!form" :loading="busy" @click="save">保存设置</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import { computed, ref } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';
const open=ref(false), form=ref(null), store=ref({}), busy=ref(false), error=ref('');
const actual=computed(()=>form.value.people.filter(p=>form.value.actual.includes(p.id)).map(p=>p.name).join('、') || '无');
const path=id=>'lazada/'+id+'/rules/';
async function show(row) {
  if (busy.value) return;
  store.value=row;
  form.value=null;
  error.value='';
  open.value=busy.value=true;
  try { form.value=await flashRequest(path(row.id),'get',undefined,{automation:'1'}); }
  catch(e) { error.value=e.message || '读取配置失败'; }
  finally { busy.value=false; }
}
async function save() {
  if(busy.value || !form.value) return;
  const {version,enabled,schedules,mode,recipients,fallback}=form.value;
  busy.value=true;
  try {
    const saved=await flashRequest(path(store.value.id),'put',{automation:true,version,enabled,schedules,mode,recipients,fallback});
    store.value.scheduled=saved.enabled;
    store.value.notification=saved.mode;
    open.value=false;
  } catch(e) { error.value=e.message || '保存失败，请刷新配置'; }
  finally { busy.value=false; }
}
defineExpose({show});
</script>
<style scoped>
.line { display:flex; align-items:center; gap:10px; margin-bottom:10px; flex-wrap:wrap; }
.el-select { margin:10px 0; }
</style>
