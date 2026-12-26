<template>
  <section class="overview">
    <el-button v-if="configure" type="primary" @click="edit()">新建计划</el-button>
    <el-button @click="load">刷新计划</el-button>
    <p>菲律宾当地时间 · 复制最近已结束的活动到最近空闲场次，仅预览。</p>
    <el-alert v-if="error" type="error" :title="error" />
    <el-table :data="rows" v-loading="busy">
      <el-table-column label="计划 / 版本"><template #default="{row}">{{row.name}} · v{{row.version}} {{row.legacy?'（旧计划）':''}}</template></el-table-column>
      <el-table-column label="店铺"><template #default="{row}">{{row.stores.map(s=>code(s.store_id)).join('、')}}</template></el-table-column>
      <el-table-column label="下次预览"><template #default="{row}">{{row.next_due_at ? new Date(row.next_due_at).toLocaleString('zh-CN',{timeZone:row.timezone}) : '—'}}</template></el-table-column>
      <el-table-column label="状态"><template #default="{row}">{{!row.managed?'待接管':row.enabled?'已启用':'已停用'}}</template></el-table-column>
      <el-table-column label="操作" width="240"><template #default="{row}">
        <el-button v-if="configure" link @click="edit(row)">编辑</el-button>
        <el-button v-if="configure" link :disabled="!row.enabled && (!row.managed || !execute)" @click="toggle(row)">{{row.enabled?'停用':'启用'}}</el-button>
        <el-button v-if="execute" link type="primary" :disabled="!row.managed" @click="run(row)">立即预览</el-button>
      </template></el-table-column>
    </el-table>
    <el-dialog v-model="open" title="执行计划 · 仅预览" width="640px">
      <el-form v-if="form" label-width="108px">
        <el-form-item label="名称"><el-input v-model="form.name" maxlength="100" /></el-form-item>
        <el-form-item label="授权店铺"><el-select v-model="ids" multiple @change="loadPeople">
          <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.code" :disabled="s.timezone!=='Asia/Manila'" />
        </el-select></el-form-item>
        <el-form-item label="来源与目标">最新已结束活动 → 最近空闲场次 · Asia/Manila</el-form-item>
        <el-form-item v-for="(m,i) in form.schedule" :key="i" label="预览时间">
          <el-date-picker v-model="m.day" value-format="YYYY-MM-DD" placeholder="留空表示每天" />
          <el-time-picker v-model="m.time" format="HH:mm" value-format="HH:mm" style="width:120px" />
          <el-checkbox v-model="m.enabled">启用</el-checkbox>
          <el-button link :disabled="form.schedule.length===1" @click="form.schedule.splice(i,1)">删除</el-button>
        </el-form-item>
        <el-form-item><el-button @click="form.schedule.push({day:null,time:'12:00',enabled:true})">增加时间</el-button></el-form-item>
        <el-form-item label="价格与库存"><el-checkbox v-model="override">覆盖店铺默认规则</el-checkbox></el-form-item>
        <template v-if="override">
          <el-form-item label="促销价减幅"><el-input-number v-model="rule.discount_percent" :min="1" :max="90" /> %</el-form-item>
          <el-form-item label="每 SKU 件数"><el-input-number v-model="rule.stock" :min="1" /></el-form-item>
          <el-form-item label="场次开始"><el-checkbox-group v-model="rule.hours"><el-checkbox v-for="h in [0,6,12,18]" :key="h" :label="h">{{h}} 点</el-checkbox></el-checkbox-group></el-form-item>
        </template>
        <el-form-item v-if="ids.length" label="单店例外">
          <el-select v-model="custom" multiple placeholder="所选店铺可单独调整规则" @change="initRules">
            <el-option v-for="id in ids" :key="id" :value="id" :label="code(id)" />
          </el-select>
        </el-form-item>
        <el-form-item v-for="id in custom.filter(i=>ids.includes(i))" :key="id" :label="code(id)">
          <div v-if="overrides[id]">
            减幅 % <el-input-number v-model="overrides[id].discount_percent" :min="1" :max="90" :precision="0" size="small" />
            件数 <el-input-number v-model="overrides[id].stock" :min="1" :precision="0" size="small" />
            <el-checkbox-group v-model="overrides[id].hours">
              <el-checkbox v-for="h in [0,6,12,18]" :key="h" :label="h">{{h}} 点</el-checkbox>
            </el-checkbox-group>
          </div>
        </el-form-item>
        <el-form-item label="通知对象"><el-select v-model="form.notification.mode">
          <el-option v-for="(label,key) in modes" :key="key" :label="label" :value="key" />
        </el-select></el-form-item>
        <el-form-item v-if="recipientKey" label="选择人员"><el-select v-model="form.notification[recipientKey]" multiple>
          <el-option v-for="p in people" :key="p.id" :label="p.name" :value="p.id" />
        </el-select></el-form-item>
      </el-form>
      <el-alert v-if="error" type="error" :title="error" />
      <template #footer><el-button @click="open=false">取消</el-button><el-button type="primary" :loading="busy" @click="save">保存计划</el-button></template>
    </el-dialog>
  </section>
</template>
<script setup>
import {computed,onMounted,ref} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';
import {batchRequest} from './lazadaBatchRequest';
const props=defineProps({stores:Array,configure:Boolean,execute:Boolean});
const emit=defineEmits(['created']);
const rows=ref([]), ids=ref([]), open=ref(false), form=ref(null), busy=ref(false), error=ref('');
const rule=ref({}), override=ref(false), people=ref([]);
const custom=ref([]), overrides=ref({});
function initRules(){
  for(const id of custom.value){
    if(overrides.value[id]) continue;
    const current=props.stores.find(s=>s.id===id)?.rule;
    const source=override.value ? rule.value : current;
    overrides.value[id]={discount_percent:source?.discount_percent ?? 5,stock:source?.stock ?? 5,
      hours:[...(source?.hours ?? [0,6,12,18])]};
  }
}
const modes={disabled:'关闭',owner:'店铺负责人',custom:'指定人员',fallback:'兜底人员'};
const recipientKey=computed(()=>({custom:'recipients',fallback:'fallback'})[form.value.notification.mode]);
const submit=batchRequest();
const code=id=>props.stores.find(s=>s.id===id)?.code || id;
async function action(fn) {
  if(busy.value) return;
  busy.value=true; error.value='';
  try { await fn(); } catch(e) { error.value=e.message || '操作未确认，请刷新'; }
  finally { busy.value=false; }
}
async function fetchRows(){ rows.value=(await flashRequest('lazada/plans/')).rows; }
function load(){ return action(fetchRows); }
defineExpose({load});
onMounted(load);
async function loadPeople(){
  people.value=[];
  const id=ids.value[0];
  if(!id) return;
  try {
    const data=await flashRequest('lazada/'+id+'/rules/','get',undefined,{automation:'1'});
    if(ids.value[0]===id) people.value=data.people;
  } catch(e){ error.value=e.message; }
}
function edit(row){
  error.value='';
  form.value=row ? JSON.parse(JSON.stringify(row)) : {name:'',stores:[],schedule:[{day:null,time:'09:00',enabled:true}]};
  form.value.notification={mode:'disabled',recipients:[],fallback:[],...form.value.notification};
  ids.value=form.value.stores.map(s=>s.store_id);
  override.value=!!Object.keys(form.value.rule_config || {}).length;
  rule.value={discount_percent:5,stock:5,hours:[0,6,12,18],...form.value.rule_config};
  overrides.value=Object.fromEntries(form.value.stores.filter(s=>Object.keys(s.rule_override || {}).length)
    .map(s=>[s.store_id,s.rule_override]));
  custom.value=ids.value.filter(id=>overrides.value[id]);
  open.value=true;
  loadPeople();
}
function save(){ return action(async()=>{
  const {id,name,version,schedule,notification}=form.value;
  const data={name,schedule,notification,timezone:'Asia/Manila',rule_config:override.value?rule.value:{},
    stores:ids.value.map(store_id=>({store_id,rule_override:custom.value.includes(store_id)?overrides.value[store_id]:{}}))};
  if(id) await flashRequest('lazada/plans/'+id+'/','patch',{...data,version});
  else await flashRequest('lazada/plans/','post',data);
  open.value=false;
  await fetchRows();
}); }
function toggle(row){ return action(async()=>{
  await flashRequest('lazada/plans/'+row.id+'/','patch',{version:row.version,enabled:!row.enabled});
  await fetchRows();
}); }
function run(row){ return action(async()=>emit('created',await submit({plan_id:row.id,version:row.version}))); }
</script>
