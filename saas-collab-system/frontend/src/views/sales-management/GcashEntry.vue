<template>
  <el-drawer class="gc-entry" :title="resume?'补充草稿':'新增登记'" :model-value="true" size="min(540px, 100vw)" append-to-body
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" :before-close="close">
    <fieldset class="ge" :disabled="busy || !!draft">
      <b style="margin-bottom:-7px">费用项目</b>
      <div class="ge-grid" style="grid-template-columns:repeat(2,1fr)"><button v-for="(name, key) in {refund:'客户退款', commission:'达人佣金',other:'其他付款',brand:'品牌公共费用'}" :key="key"
        :aria-pressed="payload.type === key" @click="changeType(key)">{{ name }}</button></div>
      <template v-if="payload.type === 'refund'">
        <label>平台订单号（可后补）<input v-model.trim="number" placeholder="输入或粘贴完整订单号" @input="lookup"></label>
        <select v-if="matches.length > 1" v-model="order" aria-label="选择匹配店铺" @change="payload.currency = order.currency">
          <option disabled :value="null">请选择店铺</option><option v-for="m in matches" :key="m.id" :value="m">{{ m.code }}</option>
        </select>
        <div v-if="order" class="ge-info">
          <b>{{ order.code }}</b>　订单金额 {{ order.amount }} {{ order.currency }}<br>
          平台已退 {{ totals(order.platform) }}　GCash 已退 {{ totals(order.refunds) }}
          <div v-if="prior" class="ge-warning">此订单已有退款，请核对后登记。</div>
          <div v-if="over" class="ge-warning">同币种累计退款可能超过订单金额，请复核。</div>
        </div>
        <small v-else>{{ hint }}</small>
      </template>
      <template v-if="payload.type==='brand'">
        <label>费用归属品牌 *<select v-model="brand"><option value="" disabled>请选择品牌</option><option v-for="name in brands" :key="name">{{ name }}</option></select></label>
        <label>费用用途 *<select v-model="purpose"><option value="" disabled>请选择用途</option><option v-for="name in ['达人合作','社媒推广','样品费用','品牌营销','其他费用']" :key="name">{{ name }}</option></select></label>
        <small>单独计入品牌公共费用，可在详情中整笔归属店铺。</small>
      </template>
      <template v-else-if="payload.type!=='refund' || (!number || unmatched)">
        <label>店铺 *</label>
        <el-select v-model="shop" value-key="id" filterable remote :remote-method="search" :disabled="busy || !!draft" placeholder="搜索店铺代码" @change="payload.currency = shop.currency">
          <el-option v-for="s in shops" :key="s.id" :value="s" :label="s.code + ' · ' + s.name" />
        </el-select>
      </template>
      <div class="ge-grid">
        <label>付款金额 *<div style="display:flex"><input v-model.trim="payload.amount" inputmode="decimal" placeholder="本次付款总额"><select v-model="payload.currency" aria-label="付款币种" style="width:82px;flex:none"><option v-for="c in currencies" :key="c">{{ c }}</option></select></div></label>
        <label>付款日期 *<input type="date" v-model="payload.paid_at"></label>
      </div>
      <small v-if="resume">已保留原付款截图 {{ resume.evidence_count }} 张，原图片可从详情管理。下方仅展示本次新增图片。</small>
      <b>付款成功截图（确认必填）　{{ images.length }} / 10</b>
      <div class="ge-images">
        <div v-for="(image, i) in images" :key="image.hash"><button @click="preview = image.url"><img :src="image.url" :alt="'预览截图 ' + (i+1)"></button><button class="ge-del" aria-label="删除截图" @click="remove(i)">×</button></div>
      </div>
      <input type="file" ref="picker" hidden multiple accept="image/png,image/jpeg,image/webp" @change="add($event.target.files); $event.target.value=''">
      <button class="ge-drop" @click="picker.click()" @dragover.prevent @drop.prevent="add($event.dataTransfer.files)">
        <svg width="24" height="24" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none"><path d="M4 15v5h16v-5 M12 16V3 M6 9l6-6 6 6"/></svg><br>
        {{ reading ? '正在校验截图…' : '点击上传、拖入或 Ctrl+V 粘贴截图' }}<br>PNG / JPG / WebP，每张 ≤ 5 MB，请遮盖密码和验证码
      </button>
      <section @paste.stop="pasteNote" @dragover.prevent @drop.prevent="add($event.dataTransfer.files,true)">
      <label>备注<input v-model="payload.note" maxlength="500" :placeholder="payload.type==='other'?'请填支出用途':'选填，可粘贴备注图片'"></label>
      <div class="ge-images"><div v-for="(image,i) in notes" :key="image.hash"><button @click="preview=image.url"><img :src="image.url" alt="备注图片"></button><button class="ge-del" @click="remove(i,notes)">×</button></div></div>
      <input type="file" ref="notePicker" hidden multiple accept="image/png,image/jpeg,image/webp" @change="add($event.target.files,true);$event.target.value=''">
      <button @click="notePicker.click()">＋ 添加备注图片 {{ notes.length }} / 10 · 可拖入或粘贴</button>
      </section>
      <details><summary>补充信息 · 7 项均选填</summary>
        <div class="ge-grid"><label v-for="(name,key) in optional" :key="key">{{ name }}
          <select v-if="key === 'payment_method'" v-model="payload[key]"><option value="">请选择</option><option>GCash</option><option>银行卡</option></select>
          <input v-else v-model.trim="payload[key]" maxlength="180" autocomplete="off">
        </label></div>
      </details>
    </fieldset>
    <template #footer>
      <div style="text-align:left;margin-bottom:12px" role="status">
        <div v-if="error" style="color:#b43b27">{{ error }}</div>
        <div v-if="draft">草稿 #{{ draft.id }} · {{ uploaded }}/{{ images.length }} 张已上传，未确认前不入账</div>
        <span v-else>{{ message || '仅登记已完成的付款，确认后计入汇总。' }}</span>
      </div>
      <el-button :disabled="busy" @click="close">取消</el-button>
      <el-button :disabled="busy || reading" @click="submit(false,true)">保存草稿</el-button>
      <el-button :disabled="busy || reading" v-if="!resume" @click="submit(true)">确认登记并继续</el-button>
      <el-button type="primary" :loading="busy" :disabled="reading" @click="submit(false)">确认已付款并登记</el-button>
    </template>
    <el-dialog :model-value="!!preview" title="付款截图" append-to-body @close="preview=''"><img :src="preview" style="width:100%;max-height:70vh;object-fit:contain"></el-dialog>
  </el-drawer>
</template>
<script setup>
import { ref, computed, onBeforeUnmount, onMounted } from 'vue'
import { ElMessageBox } from 'element-plus'
const props = defineProps(['resume','call', 'currencies', 'optional'])
const emit = defineEmits(['close','saved'])
const base = '/api/internal/commerce/registrations/gcash/'
const options = params => props.call({url:base+'options/',params})
const fresh = () => ({type:'refund', amount:'', currency:'PHP', paid_at:new Date(Date.now()+28800000).toISOString().slice(0,10), note:'', payment_method:''})
const payload=ref(fresh()), number=ref(''), order=ref(null), matches=ref([]), shops=ref([]), shop=ref(null)
const busy=ref(false), reading=ref(false), images=ref([]), picker=ref(null), preview=ref(''), hint=ref(''), message=ref(''), error=ref('')
const brands=ref([]), brand=ref(''), purpose=ref(''), unmatched=ref(false)
const draft=ref(null), uploaded=ref(0)
let requestKey=crypto.randomUUID(), generation=0, timer, queue=[]
const totals = obj => Object.entries(obj).map(([c,a])=>a+' '+c).join('、') || '暂无记录'
const prior = computed(()=>Object.keys(order.value.refunds).length || Object.keys(order.value.platform).length)
const over = computed(()=>{
  const o=order.value, c=o.currency
  return c===payload.value.currency && Number(o.refunds[c]||0)+Number(o.platform[c]||0)+Number(payload.value.amount)>Number(o.amount)+0.000001
})
function changeType(key) {
  if (key===payload.value.type) return
  generation++; clearTimeout(timer); matches.value=[]; order.value=null; number.value=''; hint.value=''; shop.value=null
  payload.value.type=key; error.value=''
  unmatched.value=false
  if (key!=='brand') search('')
  else {
    const seq=generation
    options({brands:1}).then(data=>{
      if(seq!==generation)return
      brands.value=data.brands
      if(!brands.value.length)error.value='当前没有可用品牌，请核对商品档案'
    }).catch(e=>{if(seq===generation)error.value=e.message})
  }
}
async function search(text) {
  const seq=++generation
  try { const data=await options({store_search:text}); if(seq===generation) shops.value=data.stores }
  catch(e){ if(seq===generation) error.value=e.message }
}
function lookup(e) {
  const seq=++generation, value=e.target.value.trim()
  clearTimeout(timer); order.value=null; matches.value=[]; error.value=''; hint.value=value?'正在匹配店铺…':''
  unmatched.value=false;shop.value=null
  if (!value) return search('')
  timer=setTimeout(async()=>{
    try {
      const data=await options({match_order:value})
      if(seq!==generation)return
      matches.value=data.matches
      if(data.matches.length===1){order.value=data.matches[0];payload.value.currency=order.value.currency}
      hint.value=data.matches.length?'':'未匹配到订单，选择所属店铺后保留原号，标记为待关联。'
      if(!data.matches.length){unmatched.value=true;search('')}
    }catch(e){if(seq===generation)hint.value=e.message}
  },300)
}
const notes=ref([]),notePicker=ref(null)
function pasteNote(e){if(e.clipboardData.files.length){e.preventDefault();add(e.clipboardData.files,true)}}
function remove(i,group=images.value){URL.revokeObjectURL(group.splice(i,1)[0].url);error.value=''}
function clearImages(){while(images.value.length)remove(0);while(notes.value.length)remove(0,notes.value)}
async function add(files,note=false){
  if(busy.value || draft.value)return
  queue.push(...Array.from(files,file=>({file,note})))
  if(reading.value)return
  reading.value=true; error.value=''
  try{
    while(queue.length){
      const {file,note:isNote}=queue.shift(),group=isNote?notes.value:images.value
      if(group.length+(isNote?(props.resume?.note_images?.length||0):(props.resume?.evidence_count||0))>=10){queue=[];error.value='最多 10 张，超出部分未添加';break}
      if(!['image/jpeg','image/png','image/webp'].includes(file.type)||file.size>5242880){error.value='已跳过非 PNG/JPG/WebP 或超过 5 MB 的图片';continue}
      const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await file.arrayBuffer())),b=>b.toString(16).padStart(2,'0')).join('')
      if([...images.value,...notes.value].some(f=>f.hash===hash)){error.value='本次重复截图已跳过';continue}
      const url=URL.createObjectURL(file), img=new Image()
      img.src=url
      try{await img.decode();if(img.width*img.height>20000000)throw Error()}
      catch{URL.revokeObjectURL(url);error.value='已跳过无效或超过 2000 万像素的截图';continue}
      group.push({file,url,hash})
    }
  }catch{error.value='无法读取图片，请使用安全连接并重新选择。'}
  finally{reading.value=false}
}
function paste(e){if(e.clipboardData?.files.length){e.preventDefault();add(e.clipboardData.files)}}
async function close(){
  if(busy.value||reading.value)return
  if(notes.value.length||images.value.length||payload.value.amount||number.value||shop.value||payload.value.note||Object.keys(props.optional).some(k=>payload.value[k])){
    try{await ElMessageBox.confirm(draft.value?'请返回列表核对草稿及登记结果，避免重复提交。':'关闭将丢弃未提交的信息，确认关闭？','关闭登记')}catch{return}
  }
  emit('close')
}
defineExpose({busy, reading})
onMounted(()=>{
 document.addEventListener('paste',paste);search('')
 const r=props.resume
 if(r){
   payload.value={...fresh(),...r.payload}
   number.value=r.snapshot.draft_number||''
   if(number.value)lookup({target:{value:number.value}})
   else if(r.store_id)shop.value={id:r.store_id,code:r.store_code,name:r.store,currency:r.payload.currency}
 }
})
onBeforeUnmount(()=>{generation++;clearTimeout(timer);clearImages();document.removeEventListener('paste',paste)})
async function submit(again,saveOnly=false){
  if(busy.value||reading.value)return
  const p=payload.value
  const isBrand=p.type==='brand'
  if(props.resume&&isBrand)return error.value='品牌公共费用请单独新增'
  const partial=!isBrand&&(props.resume||saveOnly&&(!order.value&&!shop.value||!p.amount||!p.paid_at||p.type==='refund'&&number.value&&!order.value&&!unmatched.value))
  if(!saveOnly||!partial){
  if(isBrand && (!brand.value || !purpose.value))return error.value='请选择品牌和费用用途'
  if(p.type==='refund' && number.value && !order.value && !unmatched.value)return error.value='请完成订单匹配或选择订单所属店铺'
  if(!isBrand && !order.value && !shop.value)return error.value='请选择店铺'
  if(!/^\d+(\.\d+)?$/.test(p.amount)||!(Number(p.amount)>0)||!p.currency||!p.paid_at)return error.value='请核对付款金额、币种和日期'
  if(!saveOnly && !images.value.length&&!props.resume?.evidence_count)return error.value='请至少上传一张付款成功截图'
  }
  busy.value=true;error.value='';message.value=''
  const post=(path,data)=>props.call({url:base+path,method:'post',data,timeout:60000})
  try{
    if(!draft.value) draft.value=await post('',{...(partial?{partial:true,finish:!!props.resume&&!!(order.value||shop.value)&&!!p.amount&&!!p.paid_at,resume:props.resume?.id,version:props.resume?.version,number:number.value,has_images:!!(images.value.length+notes.value.length)}:{}),store_id:order.value?.store_id??shop.value?.id,order_id:order.value?.id??null,
      entry:isBrand?{brand:brand.value,purpose:purpose.value}:p.type==='refund'&&!order.value?{order_number:number.value}:undefined,
      payload:isBrand?{...p,type:'commission'}:p,idempotency_key:requestKey,evidence_hashes:images.value.length?images.value.map(f=>f.hash):undefined})
    let row=draft.value
    if(row.status==='draft'){
      while(uploaded.value<images.value.length+notes.value.length){
        const body=new FormData(); body.append('file',[...images.value,...notes.value][uploaded.value].file)
        if(uploaded.value>=images.value.length){
          body.append('media_action','add');body.append('group','note');body.append('version',row.version)
        }
        const updated=await post(row.id+'/evidence/',body)
        if(updated?.version)row=draft.value=updated
        uploaded.value++
      }
      if(!saveOnly)await post(row.id+'/register/',{version:row.version})
    }else if(row.status!=='registered')throw Error('登记状态已变化，请返回列表核对。')
    emit('saved')
    if(!again||props.resume){emit('close');return}
    generation++;clearImages();draft.value=null;uploaded.value=0;requestKey=crypto.randomUUID()
    unmatched.value=false;brand.value='';purpose.value='';search('');payload.value=fresh();number.value='';order.value=null;shop.value=null;matches.value=[];hint.value=''
    message.value='已登记 #'+row.id+'，可继续登记下一笔。'
  }catch(e){
    error.value=e.message||'提交失败，请核对服务器记录。'
    if(draft.value)emit('saved')
  }finally{busy.value=false}
}
</script>
<style scoped>
.ge{display:grid;gap:14px;border:none;padding:0;margin:0;font-size:14px;min-width:0;color:#273855}
.ge-grid{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:12px}
.ge input:not([hidden]),.ge select,.ge button{width:100%;min-width:0;border:1px solid #d4deeb;font:inherit;border-radius:7px;background:white;padding:9px;color:inherit}
.ge label input,.ge label select{margin-top:6px}.ge summary,.ge button{cursor:pointer}.ge summary{padding:10px 0;border-top:1px solid #e5eaf2}
.ge button[aria-pressed=true],.ge button.ge-drop,.ge-info{background:#f1f6ff;border-color:#6398ef;color:#235dc1}
.ge button.ge-drop{border-style:dashed;line-height:1.8;min-height:100px}.ge-info{padding:12px;line-height:1.8;border-radius:8px}.ge-warning{color:#995200}
.ge-images{display:grid;grid-template-columns:repeat(auto-fill,minmax(75px,1fr));gap:8px}.ge-images:empty{display:none}.ge-images div{position:relative}
.ge-images img{width:100%;height:68px;object-fit:contain}.ge-images button.ge-del{position:absolute;right:2px;top:2px;border-radius:50%;background:#334567;color:white;width:22px;padding:0}
</style>
