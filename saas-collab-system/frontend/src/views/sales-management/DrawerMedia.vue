<template>
  <section class="gc-media">
    <small v-if="!row.can_view_evidence">原图受权限保护，当前账号无法查看。</small>
    <section v-for="(title,g) in labels" :key="g" class="zone" @dragover.prevent @drop.prevent="add(g,$event.dataTransfer.files)" @paste="paste(g,$event)">
      <template v-if="g==='note'">
        <label v-if="editable">备注<textarea :value="note" maxlength="500" rows="2" :disabled="busy" placeholder="填写说明或粘贴图片，其他付款需填用途" @input="$emit('update:note',$event.target.value)"></textarea></label>
        <template v-else><b>备注</b><p>{{ note || '暂无文字备注' }}</p></template>
      </template>
      <div class="line"><b>{{ title }}</b><small>{{ count(g) }} {{ editable?'/ 10 ':'' }}张</small></div>
      <div class="grid">
        <div v-for="(item,i) in groups[g]" :key="item.key" class="tile">
          <button type="button" :title="'查看'+title+(i+1)" @click="view(g,i)">
            <img v-if="item.url" :src="item.url" :alt="title+(i+1)"><span v-else>{{ item.failed?'点击重试':'加载中' }}</span>
          </button>
          <div v-if="editable" class="manage">
            <button type="button" @click="swap(g,i)" :disabled="busy">替换</button>
            <button type="button" @click="remove(g,i)" :disabled="busy||last(g)" :title="last(g)?'已付款须保留一张付款截图':''">删除</button>
          </div>
        </div>
      </div>
      <label v-if="editable && count(g)<10" class="gc-dropzone" tabindex="0" @keydown.enter.prevent="$event.currentTarget.querySelector('input').click()">
        ＋ 添加{{ title }} · 拖入或 Ctrl+V 粘贴
        <input type="file" hidden multiple :disabled="busy" accept="image/png,image/jpeg,image/webp" @change="add(g,$event.target.files);$event.target.value=''">
      </label>
    </section>
    <small v-if="editable">每组最多 10 张，每张 ≤ 5 MB。图片随表单保存，请遮盖密码和验证码。</small>
    <el-dialog v-if="current" :model-value="true" :title="labels[gallery]+' · '+(index+1)+' / '+groups[gallery].length" append-to-body width="min(720px,94vw)" @close="gallery=''">
      <div style="overflow:auto;max-height:65vh;text-align:center"><img :src="current.url" style="cursor:zoom-in" :style="{width:zoom?'180%':'100%'}" @click="zoom=!zoom"></div>
      <template #footer><div class="line"><el-button :disabled="!index" @click="view(gallery,index-1)">上一张</el-button><a :href="current.url" :download="current.name">下载原图</a><el-button @click="zoom=!zoom">{{zoom?'还原':'放大'}}</el-button><el-button :disabled="index===groups[gallery].length-1" @click="view(gallery,index+1)">下一张</el-button></div></template>
    </el-dialog>
  </section>
</template>
<script setup>
import {ref,computed,onBeforeUnmount} from 'vue'
const props=defineProps(['row','read','editable','note','busy'])
const emit=defineEmits(['update:note','error','change','reading'])
const labels={payment:'付款截图',note:'备注图片'}
const groups=ref({payment:[],note:[]}),removed=[],gallery=ref(''),index=ref(0),zoom=ref(false)
const current=computed(()=>groups.value[gallery.value]?.[index.value])
const count=g=>groups.value[g].length+(!props.row.can_view_evidence&&g==='payment'?Number(props.row.evidence_count||0):0)
const last=g=>g==='payment'&&props.row.status==='registered'&&count(g)<=1
let disposed=false,loading=false
async function load(item){
  try{
    const image=await props.read(props.row.id,item.id)
    if(!disposed&&image&&!item.url)item.url=URL.createObjectURL(image)
  }catch{item.failed=true}
}
for(const g of Object.keys(labels)){
  const list=g==='payment'?props.row.evidence:props.row.note_images
  groups.value[g]=(props.row.can_view_evidence&&list||[]).map(f=>({...f,key:f.id}))
  groups.value[g].forEach(load)
}
async function view(g,i){
  const item=groups.value[g][i]
  if(!item.url)await load(item)
  if(!item.url)return emit('error','图片读取失败，请检查权限或刷新。')
  index.value=i;gallery.value=g;zoom.value=false
}
function remove(g,i){
  if(!props.editable||props.busy||loading||last(g))return
  const item=groups.value[g].splice(i,1)[0]
  if(item.id)removed.push({group:g,image_id:item.id,media_action:'remove'})
  if(item.url)URL.revokeObjectURL(item.url)
  emit('change')
}
function swap(g,i){
 const input=document.createElement('input')
 input.type='file';input.accept='image/png,image/jpeg,image/webp'
 input.onchange=()=>add(g,input.files,i)
 input.click()
}
function paste(g,e){
 if(e.clipboardData?.files.length){e.preventDefault();add(g,e.clipboardData.files)}
}
async function add(g,files,i){
 if(!props.editable||props.busy||loading||disposed)return
 loading=true;emit('reading',true)
 try{
  for(const f of Array.from(files)){
   if(i==null&&count(g)>=10)throw Error('每组最多 10 张')
   if(!['image/jpeg','image/png','image/webp'].includes(f.type)||f.size>5242880)throw Error('仅支持 5 MB 内的 JPG、PNG、WebP')
   const url=URL.createObjectURL(f),img=new Image()
   img.src=url
   try{await img.decode();if(img.width*img.height>20000000)throw Error()}
   catch{URL.revokeObjectURL(url);throw Error('图片无效或超过 2000 万像素')}
   if(disposed){URL.revokeObjectURL(url);return}
   const a=groups.value[g],old=a[i],item={id:old?.id,file:f,key:url,url,name:f.name}
   if(i==null)a.push(item)
   else{if(old.url)URL.revokeObjectURL(old.url);a.splice(i,1,item)}
   emit('change')
  }
 }catch(e){emit('error',e.message)}
 finally{loading=false;if(!disposed)emit('reading',false)}
}
function append(body){
 const ops=[...removed]
 for(const [group,list] of Object.entries(groups.value))for(const item of list)if(item.file){
  body.append('image'+ops.length,item.file)
  ops.push({group,image_id:item.id,media_action:item.id?'replace':'add'})
 }
 return ops
}
defineExpose({append,count})
onBeforeUnmount(()=>{disposed=true;for(const item of Object.values(groups.value).flat())if(item.url)URL.revokeObjectURL(item.url)})
</script>
<style scoped>
.zone{margin:18px 0}.line{display:flex;align-items:center;justify-content:space-between;gap:8px}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px;margin:9px 0}
.tile{position:relative;border-radius:8px;background:#f1f6fa;overflow:hidden}
.tile button{border:none;background:transparent;cursor:pointer;width:100%;padding:0;color:#235dc1}
.tile img{height:92px;width:100%;object-fit:contain;display:block}
.manage{position:absolute;bottom:0;display:flex;width:100%;opacity:0;background:#172941df}
.tile:is(:hover,:focus-within) .manage{opacity:1}.manage button{padding:5px 0;color:white;font-size:12px}
.manage button:disabled{opacity:.4;cursor:not-allowed}
@media(hover:none){.manage{opacity:1}}
.zone textarea{display:block;box-sizing:border-box;width:100%;padding:10px;margin:8px 0 12px;font:inherit;border-radius:8px;border:1px solid #d7dfeb}
.zone p{white-space:pre-wrap;overflow-wrap:anywhere}
.gc-dropzone{display:block;cursor:pointer;background:#f6f9ff;border:1px dashed #9abcf4;color:#225bc1;text-align:center;padding:16px 5px;border-radius:8px}
small{color:#64748b;line-height:1.6}
</style>
