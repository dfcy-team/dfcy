<template>
  <div class="draft-bar">
    <div class="draft-name">
      <strong>{{ current?.name || '新草稿' }}</strong>
      <span role="status" :class="{warning:problem}">{{ problem || (saving?'保存中…':dirty?'尚未保存':current?'已保存 · '+stamp(current.saved_at):'编辑后自动保存，保留 30 天') }}</span>
    </div>
    <div class="draft-actions">
      <el-button v-if="!current && recent && !filled" link type="primary" :disabled="locked" @click="restore(recent)">恢复草稿 · {{ recent.name }}（{{ stamp(recent.saved_at) }}）</el-button>
      <el-button :disabled="locked||!filled" @click="manual(false)">保存草稿</el-button>
      <el-button :disabled="locked||!filled" @click="manual(true)">另存为</el-button>
      <el-button :disabled="locked" @click="list(1,true)">我的草稿</el-button>
    </div>
    <el-dialog v-model="opened" title="我的草稿" width="min(680px,95vw)" append-to-body>
      <p>仅当前账号和平台可见，最后保存 30 天后过期。恢复不会同步活动或执行改价。</p>
      <p v-if="problem" class="warning">{{ problem }}</p>
      <p v-if="!items.length">本页暂无可用草稿</p>
      <div v-for="item in items" :key="item.id" class="draft-entry">
        <div><b>{{ item.name }}</b><div>{{ item.count }} 行 · {{ stamp(item.saved_at) }} 保存</div></div>
        <div><el-button :disabled="locked" @click="restore(item)">恢复</el-button>
          <el-button type="danger" link :disabled="locked" @click="remove(item)">删除</el-button></div>
      </div>
      <template #footer>
        <el-button :disabled="locked||page<=1" @click="list(page-1)">上一页</el-button> {{ page }}
        <el-button :disabled="locked||!more" @click="list(page+1)">下一页</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { ElMessageBox } from 'element-plus';
import { copyConfig, discountRequest } from '../../api/discounts';
import { hasSheetInput } from './discountSheet';

const props=defineProps({platform:String,rows:Array,stores:Array,disabled:Boolean});
const emit=defineEmits(['restore','loading']);
const current=ref(null), recent=ref(null), items=ref([]), page=ref(1), more=ref(false), opened=ref(false);
const saving=ref(false), loading=ref(false), problem=ref(''), dirty=ref(false);
const locked=computed(()=>props.disabled || saving.value || loading.value);
const filled=computed(()=>props.rows.some(hasSheetInput));
const platform=props.platform, isLz=platform==='lazada';
const stamp=s=>new Date(s).toLocaleString('zh-CN',{hour12:false});
const identity=item=>({id:item.id,revision:item.revision});
const reader=new AbortController();
const request=(path,options)=>discountRequest(platform,path,options.method==='post'?options:{...options,signal:reader.signal});
let timer, pending, stopped=false, last='', sequence=0, submittedRef;
function serialize(rows){
  return JSON.stringify(rows.map(r=>({
    store_id:r.store_id??'',activity_ids:isLz?[]:r.activity_ids||[],spu:r.spu||'',spec1:r.spec1||'',
    spec2:r.spec2||'',price:r.price||'',time_mode:r.time_mode||'keep',start:r.start||'',end:r.end||''
  })));
}
function errorText(e){
  return e?.response?.status===409?'草稿已在其他页面更新，请重新打开或另存为。':e.message||'草稿保存失败，请重试';
}
async function list(index=1,show=false){
  const turn=++sequence;
  try{
    const data=await request('workspace/',{params:{draft:'list',page:index}});
    if(stopped||turn!==sequence)return;
    items.value=data.rows||[];page.value=index;more.value=data.more;
    if(index===1)recent.value=items.value[0];
    if(show)opened.value=true;
  }catch(e){if(!stopped)problem.value=errorText(e);}
}
async function save(copyName){
  clearTimeout(timer);
  while(pending)await pending;
  if(stopped||!filled.value||(!dirty.value&&!copyName&&current.value))return;
  const text=serialize(props.rows);
  const name=copyName||current.value?.name||'快速改价 '+stamp(Date.now());
  const ref=!copyName&&current.value?identity(current.value):{};
  saving.value=true;
  pending=request('draft/',{method:'post',data:{action:'save',name,...ref,rows:JSON.parse(text)}}).then(data=>{
    if(!data?.id||!data.revision)throw new Error('草稿保存未确认，请重试');
    if(stopped)return;
    current.value=data;last=text;problem.value='';
    dirty.value=serialize(props.rows)!==last;
    if(opened.value)list(1);
  }).catch(e=>{if(!stopped)problem.value=errorText(e);throw e;})
    .finally(()=>{saving.value=false;pending=null;});
  await pending;
}
async function flush(){
  await save();
  if(stopped||!current.value||last!==serialize(props.rows))throw new Error('请等待草稿保存完成');
  return identity(current.value);
}
function auto(){
  clearTimeout(timer);
  if(dirty.value&&!stopped&&!loading.value)timer=setTimeout(()=>save().catch(()=>{}),1000);
}
watch(()=>serialize(props.rows),text=>{
  dirty.value=filled.value&&text!==last;
  auto();
});
async function manual(copy){
  let name;
  if(copy){
    try{
      const result=await ElMessageBox.prompt('请输入草稿名称','另存为',{inputPattern:/^.{1,60}$/,inputErrorMessage:'请输入 1 至 60 个字'});
      name=result.value.trim();if(!name)return;
    }catch{return;}
  }else dirty.value=true;
  await save(name).catch(()=>{});
}
async function restore(item){
  if(locked.value)return;
  if(filled.value){
    try{await ElMessageBox.confirm('恢复将替换表格中当前填写的内容，请先保存需要保留的修改。','恢复草稿');}catch{return;}
  }
  if(stopped||locked.value)return;
  clearTimeout(timer);
  loading.value=true;emit('loading',true);
  try{
    const {rows,...meta}=await request('workspace/',{params:{draft:item.id}});
    if(stopped)return;
    const catalog=new Map();
    for(const id of new Set(rows.map(r=>r.store_id).filter(Boolean))){
      const shop=props.stores.find(s=>s.id===id);
      if(!shop?.authorization?.read)throw new Error('草稿中的店铺不可用，请核对授权或加载更多店铺。');
      if(isLz)continue;
      const options=[];
      for(let p=1;p<=3;p++){
        const data=await request('activities/',{params:{store_id:id,quick:1,page:p,page_size:100}});
        if(stopped)return;
        options.push(...data.rows);
        if(!data.more)break;
        if(p===3)throw new Error('活动过多，请先在活动管理中核对');
      }
      catalog.set(id,options);
    }
    const next=rows.map(r=>{
      const row={...copyConfig({},[]),...r,activities:catalog.get(r.store_id)||[]};
      if(!isLz&&row.store_id){
        const missing=row.activity_ids.some(id=>!row.activities.some(a=>a.id===id));
        const stale=props.stores.find(s=>s.id===row.store_id)?.sync?.stale;
        if(missing||stale)row.activityError='活动已变化或过期，请双击活动重新核对';
      }
      return row;
    });
    current.value=meta;last=serialize(next);dirty.value=false;problem.value='';opened.value=false;
    emit('restore',next);
  }catch(e){problem.value=errorText(e);}
  finally{loading.value=false;auto();if(!stopped)emit('loading',false);}
}
async function remove(item){
  try{await ElMessageBox.confirm('删除草稿「'+item.name+'」？已填写的表格不会清空。','删除草稿',{type:'warning'});}catch{return;}
  if(stopped||locked.value)return;
  clearTimeout(timer);loading.value=true;
  try{
    await request('draft/',{method:'post',data:{action:'delete',...identity(item)}});
    if(current.value?.id===item.id){clearTimeout(timer);current.value=null;dirty.value=false;last='';}
    problem.value='';await list(1);
  }catch(e){problem.value=errorText(e);}
  finally{loading.value=false;auto();}
}
function submitted(id,ref){submittedRef={...ref,batch:id};}
function finished(batch){
  if(batch.status!=='succeeded'||batch.id!==submittedRef?.batch)return;
  if(current.value?.id===submittedRef.id && current.value.revision===submittedRef.revision){
    current.value=null;last='';problem.value='';
  }
  list();
}
function warnUnload(e){if(dirty.value||saving.value){e.preventDefault();e.returnValue='';}}
onMounted(()=>{list();window.addEventListener('beforeunload',warnUnload);});
onBeforeUnmount(()=>{
  window.removeEventListener('beforeunload',warnUnload);clearTimeout(timer);
  if(dirty.value&&!pending&&!loading.value&&!problem.value)save().catch(()=>{});
  stopped=true;reader.abort();
});
defineExpose({flush,submitted,finished});
</script>

<style scoped>
.draft-bar,.draft-actions,.draft-entry{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.draft-bar,.draft-entry{justify-content:space-between;padding:12px 14px;border-bottom:1px solid #e3eaf3}
.draft-bar{background:#f6f9fd;border-radius:8px 8px 0 0}
.draft-name{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;color:#223d60;overflow-wrap:anywhere}
.draft-name span,.draft-entry div div{font-size:12px;color:#60748d}
.draft-name .warning,.warning{color:#b54708}
.draft-actions :deep(.el-button+.el-button){margin-left:0}
.draft-entry>div:first-child{max-width:65%;overflow-wrap:anywhere}
</style>
