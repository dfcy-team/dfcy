<script>
const drafts=new Map()
</script>
<script setup>
import ReviewCard from './ReviewCard.vue'
import { ElMessageBox, ElMessage } from 'element-plus'
import { ref, computed, watch, onBeforeUnmount, nextTick } from 'vue'
import { get, post, stamp, stages, actions, allowed, levels, states } from './reviewWorkspace'
const props=defineProps({ id:Number, initialPanel:String, followFirst:Boolean, nextId:Number, hasNextPage:Boolean, canSeekReply:Boolean })
const emit=defineEmits(['close','next','changed','seek'])
const categories=ref([]), brokenVideos=ref([])
const rosterPending=ref(null)
async function loadStaff(open){
  const current=row.value
  if(!open || !current?.manage || current.staff || rosterPending.value===current.id)return
  rosterPending.value=current.id
  try{
    const result=await get({view:'detail',review:current.id,roster:'only'})
    if(row.value===current)current.staff=result.staff
  }catch{
    if(row.value===current)owner.value=null
  }finally{
    if(rosterPending.value===current.id)rosterPending.value=null
  }
}
const panel=ref('回复')
const row=ref(), text=ref(''), note=ref(''), owner=ref(null), busy=ref(false), preview=ref(false)
const confirmation=ref(null)
watch([text,preview,()=>props.id],()=>{confirmation.value=null},{flush:'sync'})
async function prepareReply(){
  if(!text.value.trim() || busy.value)return
  const current=row.value, content=text.value.trim()
  preview.value=true
  confirmation.value=null
  busy.value=true
  try{
    const check=await post(current.store,'confirm-preview',{id:current.id,content})
    if(props.id!==current.id || !preview.value || text.value.trim()!==content)return
    if(check.review!==current.id || check.original!==current.text || check.stars!==current.stars ||
        check.product!==current.product || check.content!==content){
      changed.value=true
      ElMessage.warning('评价内容已变化，请重新加载')
      return
    }
    confirmation.value=check
  }finally{busy.value=false}
}
async function confirmReply(){
  const current=row.value, check=confirmation.value
  if(!check?.outbound || !check.proof || busy.value || changed.value || !current.manage)return
  busy.value=true
  try{
    try{
      await ElMessageBox.confirm([current.name+' · '+current.stars+' 星',current.text || '无文字评价',
        '公开回复内容：'+check.content,'仅向此条评价回复一次，发送后可能无法撤回。'].join('\n'),
        check.historical?'确认回复这条历史评价':'确认单条人工回复',
        {confirmButtonText:'确认公开回复',cancelButtonText:'取消',type:'warning'})
    }catch{return}
    if(props.id!==current.id || confirmation.value!==check || text.value.trim()!==check.content)return
    confirmation.value=null
    const result=await post(current.store,'reply',{id:current.id,content:check.content,proof:check.proof,confirmed:true})
    if(result.status==='sent')ElMessage.success('平台已确认回复')
    else ElMessage.warning('请核对平台回执，不要重复发送')
    emit('changed')
    if(props.id===current.id)await load()
  }finally{busy.value=false}
}
const restored=ref(false),cacheHint=ref(''),language=ref(''),sourceDraft=ref('')
const languages=computed(()=>[...new Set(['en','fil','ms','id','vi','th',...(row.value?.templates || []).map(t=>t.language)])])
const templates=computed(()=>(row.value?.templates || []).filter(t=>!language.value || t.language===language.value))
const chosenTemplate = computed(()=>templates.value.find(t=>t.content===text.value)?.content)
async function translateDraft(){
  const current=row.value, source=sourceDraft.value, target=language.value
  if(!current?.translation_enabled || !source.trim() || !target || busy.value)return
  if(text.value.trim() && !window.confirm('替换当前买家可见草稿？译文仍需人工核对。'))return
  const previous=text.value
  busy.value=true
  try{
    const result=await post(current.store,'translate-draft',{id:current.id,text:source,target})
    if(row.value===current && source===sourceDraft.value && target===language.value && previous===text.value){
      text.value=result.translated
      preview.value=false
    }
  }finally{busy.value=false}
}
async function checkCache(){
  const current=row.value
  if(!current?.manage || busy.value || current.removed_at || (current.chinese && !current.translation_enabled) || !current.text?.trim())return
  busy.value=true
  const n=++generation
  try{
    const result=await post(current.store,'translate',{ids:[current.id],...(current.chinese?{force:true}:{})})
    if(n!==generation)return
    if(result.failed){cacheHint.value='翻译失败，可重试，已有有效译文保留';return}
    if(result.unavailable){cacheHint.value='没有可复用的同店译文，首次翻译尚未授权';return}
    const latest=await get({view:'detail',review:current.id})
    if(n!==generation)return
    if(!latest.manage){text.value=note.value=sourceDraft.value='';drafts.delete(current.draft_key)}
    if(latest.issue?.version!==current.issue?.version || latest.text!==current.text)changed.value=true
    row.value=latest
    cacheHint.value=''
    emit('changed')
  }catch{if(n===generation)cacheHint.value='缓存核对失败，请重试'}
  finally{busy.value=false}
}
function keepDraft(){
  const current=row.value
  if(!current?.manage || !current.draft_key)return
  drafts.delete(current.draft_key)
  if(note.value || sourceDraft.value || text.value!==(current.suggestion || '')){
    drafts.set(current.draft_key,{text:text.value,note:note.value,source:sourceDraft.value,language:language.value})
    if(drafts.size>50)drafts.delete(drafts.keys().next().value)
  }
}
function discardDraft(){
  drafts.delete(row.value?.draft_key)
  sourceDraft.value=language.value=note.value=''
  text.value=row.value?.suggestion || ''
  restored.value=preview.value=false
}
function mayLeave(){
  return !busy.value && ((!note.value && !sourceDraft.value && text.value===(row.value?.suggestion || '')) ||
    window.confirm('是否离开并在本页面会话保留当前草稿？'))
}
const changed=ref(false), unavailable=ref(false)
let generation=0
async function load(){
  if(row.value?.id!==props.id){panel.value=props.initialPanel || (props.followFirst?"处理":"回复");keepDraft();brokenVideos.value=[]}
  const n=++generation
  cacheHint.value=sourceDraft.value=language.value=''
  changed.value=unavailable.value=false
  row.value=null
  preview.value=false
  note.value=''
  text.value=''
  owner.value=null
  let r
  try{r=await get({view:'detail',review:props.id,roster:'defer'})}
  catch{if(n===generation)unavailable.value=true;return}
  if(n!==generation)return
  row.value=r
  categories.value=[...(r.topics || [])]
  const saved=r.manage && drafts.get(r.draft_key)
  restored.value=!!saved
  sourceDraft.value=saved?.source || ''
  language.value=saved?.language || ''
  text.value=saved?.text ?? (r.suggestion || '')
  note.value=saved?.note || ''
  await nextTick()
  const focus=new URLSearchParams(location.search)
  if(!props.initialPanel && Number(focus.get('review'))===props.id){
    const target={product:'product',detail:'detail'}[focus.get('focus')] || 'follow'
    if(target==='follow'){panel.value='处理';await nextTick()}
    document.getElementById('review-'+target)?.scrollIntoView?.({block:'start'})
  }
}
watch(()=>props.id,load,{immediate:true})
const refresh=setInterval(async()=>{
  if(!row.value?.issue || busy.value || document.hidden)return
  const n=++generation
  try{
    const latest=await get({view:'detail',review:props.id,roster:row.value.staff || rosterPending.value===props.id?'full':'defer'})
    if(n!==generation || busy.value)return
    if(!latest.manage){drafts.delete(row.value.draft_key);sourceDraft.value=text.value=note.value='';owner.value=null}
    if(row.value?.issue?.version!==latest.issue?.version){
      owner.value=null
      changed.value=true
    }
    unavailable.value=false
    row.value=latest
  }catch{
    if(n===generation && !busy.value){row.value=null;unavailable.value=true}
  }
},15000)
onBeforeUnmount(()=>{keepDraft();generation++;clearInterval(refresh)})
async function retry(){
  const draft={id:props.id,text:text.value,note:note.value}
  await load()
  if(props.id===draft.id && (!row.value || row.value.manage)){
    text.value=draft.text || text.value
    note.value=draft.note
    changed.value=!!draft.note
  }
}
async function follow(operation,afterId){
  const r=row.value
  if(busy.value || changed.value)return
  busy.value=true
  try{
    await post(r.store,'follow',{id:r.id,version:r.issue?.version ?? 0,operation,previous_topics:operation==='classify'?r.topics:undefined,topics:operation==='classify'?categories.value:undefined,after_id:afterId,note:note.value,owner:owner.value})
    emit('changed')
    if(props.id===r.id){
      drafts.delete(r.draft_key)
      const draft=text.value, memo=note.value
      await load()
      if(props.id===r.id){
        text.value=draft
        if(['link_after','link_exchange','require_after','classify'].includes(operation))note.value=memo
      }
    }
  }finally{busy.value=false}
}
</script>
<template>
<el-drawer modal-class="review-preview-mask" :model-value="true" size="min(680px,100%)" title="评价详情与跟进" :before-close="done=>mayLeave() && done()" @close="emit('close')">
  <template #header="{ titleId, titleClass }">
    <div class="review-heading">
      <strong :id="titleId" :class="titleClass">评价详情</strong>
      <small v-if="row">{{row.name}} · {{row.site}} · {{row.reply_state}}</small>
    </div>
  </template>
  <p v-if="unavailable">详情暂不可用，请核对访问权限。<el-button @click="retry">重试</el-button></p>
  <p v-if="changed">跟进状态已变更，请核对最新内容。<el-button @click="changed=false">已核对</el-button></p>
  <section v-if="row" class="detail">
    <section class="review-summary">
    <div id="review-product" class="product-head" :class="{unpictured:!row.picture}">
      <el-image v-if="row.picture" :src="row.picture" fit="contain" style="width:64px;height:64px"/>
      <div><h3>{{row.title || row.product}} · {{row.sku}}</h3>
        <small>{{row.name}} · {{row.site}} · {{row.stars}} 星</small>
    <p>关联订单 ·
      <a v-if="row.order_id" :href="'/sales-management/orders?review_order='+row.order_id" target="_blank" rel="noopener">查看订单 {{row.linked_order}} · {{row.order_status}}</a>
      <span v-else>{{row.order_reason || '未关联可见订单'}}</span>
    </p>
      </div>
    </div>
    <p v-if="row.manage && (restored || note || sourceDraft || text!==(row.suggestion || ''))">
      {{restored?'已恢复本次会话的草稿':'离开后在本次页面会话保留草稿'}} · 刷新页面后清除
      <el-button link @click="discardDraft">丢弃草稿</el-button>
    </p>
    <div class="original">
    <div class="review-rating"><b>买家原评</b><span :aria-label="row.stars+' 星'">{{'★'.repeat(row.stars || 0)}}</span><time>{{stamp(row.posted)}}</time></div>
    <blockquote id="review-detail">{{row.text || '仅评分'}}</blockquote>
    <p>{{row.chinese?'中文译文 · '+row.chinese:row.translation}}</p>
    <p v-if="row.manage && row.platform!=='tiktok' && row.text?.trim() && (!row.chinese || row.translation_enabled) && !row.removed_at">
      <el-button link type="primary" :disabled="busy" @click="checkCache">{{row.translation_enabled?(row.chinese?'重新翻译':'翻译为中文'):row.translation==='翻译失败'?'重试同店缓存':'查找同店译文'}}</el-button>
      {{cacheHint || (row.translation_enabled?'同店优先复用有效译文':'仅核对已有缓存，未授权机器翻译')}}
    </p>
    <template v-for="src in row.videos" :key="src">
      <p v-if="brokenVideos.includes(src)">视频暂不可用 <el-button link @click="brokenVideos=brokenVideos.filter(url=>url!==src)">重试</el-button></p>
      <video v-else :src="src" controls preload="none" style="max-width:100%;max-height:320px" @error="brokenVideos.push(src)"/>
    </template>
    <el-image v-for="(src,i) in row.images" :key="src" :src="src" :preview-src-list="row.images" :initial-index="i" preview-teleported style="width:74px;height:74px"><template #error>图片失效</template></el-image>
    </div>
    </section>
    <div class="review-context">    <p>首次同步 {{stamp(row.first_seen_at)}} {{row.imported_history?'历史补录':''}} · {{row.reply_state}}</p>
    <p v-if="row.removed_at">平台已确认删除 · {{stamp(row.removed_at)}} · 仅保留历史快照</p>
    <p>{{row.topics?.join('、') || '未分类'}} · {{row.issue?.reasons?.join('、') || '无跟进风险'}}</p>
    </div>
    <nav class="detail-tabs" aria-label="评价操作">
      <button v-for="label in ['回复','处理','历史']" :key="label" :aria-pressed="panel===label" @click="panel=label">{{label}}</button>
    </nav>
    <div v-show="panel==='回复'">
    <article v-if="row.manage && row.platform!=='tiktok' && !row.removed_at && row.replied===false && !row.attempt">
      <p class="reply-context"><strong>人工回复预览</strong>　适用站点 {{row.site || '未提供'}} ·
        <template v-if="row.suggestion_trace?.template">建议模板 {{row.suggestion_trace.template}} · 优先级 {{row.suggestion_trace.priority}}</template>
        <template v-else>{{row.suggestion_trace?.reason || '暂无匹配建议'}}</template>
      </p>
      <div class="template-pickers">
      <el-select v-model="language" clearable placeholder="买家语言 · 全部模板" @change="preview=false">
        <el-option v-for="code in languages" :key="code" :value="code" :label="({en:'英语',fil:'菲律宾语',ms:'马来语',id:'印尼语',vi:'越南语',th:'泰语'})[code] || code"/>
      </el-select>
        <el-select aria-label="回复模板" :disabled="!templates.length" :placeholder="templates.length?'选择匹配模板':'当前站点和语言暂无模板'" :model-value="chosenTemplate" @change="value=>{text=value;preview=false}">
          <el-option v-for="(t,i) in templates" :key="i" :value="t.content" :label="[t.name,t.language,t.site || '通用站点'].join(' · ')"/>
        </el-select>
      </div>
      <fieldset class="draft-internal"><legend>内部校对</legend>
      <el-input v-model="sourceDraft" type="textarea" placeholder="中文草稿，仅供内部校对" maxlength="500"/>
      <el-button v-if="row.translation_enabled" :disabled="busy || !sourceDraft.trim() || !language" @click="translateDraft">翻译为选定买家语言</el-button>
      <small v-else>机器翻译尚未授权。请手工填写并核对下方买家可见文本，中文草稿不会自动带入。</small>
      </fieldset>
      <fieldset class="draft-public"><legend>买家可见回复</legend>
      <el-input v-model="text" type="textarea" :rows="4" maxlength="500" show-word-limit @input="preview=false"/>
      </fieldset>
      <blockquote v-if="preview">买家可见文本 · {{text}}</blockquote>
      <el-button type="primary" :disabled="busy || changed || !confirmation?.outbound || !confirmation?.proof"
        @click="confirmReply">{{confirmation?.historical?'确认单条历史回复':'确认单条回复'}}</el-button>
      <p v-if="confirmation">{{confirmation.historical?'历史评价仅限员工主动单条确认，不会自动补发。':''}}
        {{!confirmation.enabled?'人工回复已关闭，仅可预览':!confirmation.outbound?'系统保护中，仅可预览':'发送前将再次核对平台状态'}}</p>
    </article>
      <p v-else>{{row.reply_state}} · {{row.reply_reason || (row.manage?'当前评价不可直接回复':'仅有查看权限')}}</p>
    </div>
    <div v-show="panel==='处理'">
    <p>关联售后 · {{row.after_reason}}
      <a v-for="item in row.after_cases" :key="item.id" :href="'/sales-management/returns?review_case='+encodeURIComponent(item.source_key)" target="_blank" rel="noopener">
        查看售后 {{item.source_key}} · {{({pending:'待回仓',partial:'部分回仓',received:'已回仓',not_required:'无需回仓'})[item.return_status] || '待确认'}}
      </a>
    </p>
    <p>原平台商品 · {{row.product ? '当前站点的商品数据仅含标识，未提供可核验的商品地址' : '评价未关联平台商品标识'}}</p>
    <p>原平台订单 · {{row.order_reason || (row.order_id ? '已关联内部订单，未提供获授权的卖家后台地址' : '未关联可见订单')}}</p>
          <div v-if="row.manage && row.topic_options?.length">
            <b>商品问题</b>
            <el-select v-model="categories" multiple filterable :disabled="row.issue?.state==='resolved'" placeholder="可选多个问题">
              <el-option v-for="name in row.topic_options" :key="name" :label="name" :value="name"/>
            </el-select>
            <el-button v-if="row.issue?.state!=='resolved'" :disabled="busy || changed || !categories.length" @click="follow('classify')">保存分类</el-button>
          </div>
    <article id="review-follow" v-if="row.issue">
      <h3>{{levels[row.issue.level]}} · {{row.issue.reasons.join('、')}} · {{stages[row.issue.state]}}</h3>
      <p>{{row.issue.owner_name || '待分配'}} · 周期 {{row.issue.cycle}} · 截止 {{stamp(row.issue.due)}}</p>
      <p>发现 {{stamp(row.issue.found)}} · 起算 {{stamp(row.issue.started)}} · 解决 {{stamp(row.issue.resolved)}}</p>
      <template v-if="row.manage">
        <el-select v-if="row.issue.state!=='resolved'" v-model="owner" filterable placeholder="选择负责人" :loading="rosterPending===row.id" @visible-change="loadStaff">
          <el-option v-for="u in row.staff" :key="u.id" :value="u.id" :label="u.name+(u.bound?' · 已绑定':' · 未绑定飞书')"/>
        </el-select>
        <section>
          <b>订单售后</b>
          <el-tag v-if="row.needs_after">涉及售后</el-tag>
          <el-button v-else-if="['working','checking'].includes(row.issue.state)" :disabled="busy || changed" @click="follow('require_after')">标记涉及售后</el-button>
          <p v-for="item in row.exchanges" :key="'exchange'+item.id">
            换货登记 #{{item.id}} · {{item.status==='completed'?'已完成':'未完成'}}
            <el-tag v-if="row.exchange_id===item.id">已关联</el-tag>
            <el-button v-else-if="!row.exchange_id && ['working','checking'].includes(row.issue.state)" :disabled="busy || changed" @click="follow('link_exchange',item.id)">关联换货</el-button>
          </p>
          <p v-if="row.after_blocked" role="status">{{row.after_blocked}}</p>
          <p v-if="!row.after_cases?.length">未找到有权查看的同店同订单售后单</p>
          <p v-for="item in row.after_cases" :key="item.id">
            {{item.source_key}} · {{({pending:'待回仓',partial:'部分回仓',received:'已回仓',not_required:'无需回仓',unknown:'待确认',cancelled:'已取消',failed:'失败'})[item.return_status]}}
            <el-tag v-if="row.after_id===item.id">已关联</el-tag>
            <el-button v-else-if="!row.after_id && ['working','checking'].includes(row.issue.state)" :disabled="busy || changed" @click="follow('link_after',item.id)">关联售后</el-button>
          </p>
          <small v-if="row.needs_after">售后完成后仍需填写处理结果并手动结案。</small>
        </section>
        <el-input v-model="note" type="textarea" maxlength="2000" placeholder="内部备注、退回理由或解决说明"/>
        <el-button v-for="key in allowed[row.issue.state]" :key="key" :disabled="busy || changed || (key==='assign' && !owner) || (key==='resolve' && !!row.after_blocked) || (['return','note','resolve'].includes(key) && !note.trim())" @click="follow(key)">{{actions[key]}}</el-button>
      </template>
    </article>
    <ReviewCard v-if="row.card" :row="row"/>
    </div>
    <div v-show="panel==='历史'">
    <p>{{row.reply_state}} · {{row.response || '无历史回复'}}</p>
    <p v-if="row.receipt">{{row.receipt.automatic?'自动':'人工'}} · {{row.receipt.operator}} · {{stamp(row.receipt.created)}} · {{row.receipt.status}} · {{row.receipt.content}}</p>
    <h3>操作与通知轨迹</h3>
    <p v-for="e in row.events" :key="e.id">{{stamp(e.created)}} · {{e.actor}} · {{e.action}} · {{states[e.status]}} <span v-if="e.data.task">同步记录 #{{e.data.task}}</span> {{e.data.note}} <span v-if="e.action==='修正问题分类'">{{e.data.previous?.join('、')}} → {{e.data.topics?.join('、')}}</span> <span v-if="e.kind==='revision'">{{e.data.stars}} 星 · {{e.data.text}} {{e.data.chinese}} · {{e.data.image_count}} 图 {{e.data.video_count}} 视频</span> {{e.data.channel}} {{e.data.role}} {{e.data.name}} {{e.data.reason}}</p>
    </div>
  </section>
  <template #footer v-if="row">
    <div class="detail-actions">
    <small v-if="panel==='回复' && preview && !confirmation?.outbound">本次仅预览，未发送</small>
    <el-button type="primary" v-if="panel==='回复' && row.manage && row.platform!=='tiktok' && !row.removed_at && row.replied===false && !row.attempt" :disabled="!text.trim() || busy" @click="prepareReply">预览</el-button>
    <el-button v-if="canSeekReply" @click="mayLeave() && emit('seek')">下一条待回复</el-button>
    <el-button :disabled="!nextId && !hasNextPage" @click="mayLeave() && emit('next',nextId)">下一条</el-button>
    </div>
  </template>
</el-drawer>
</template>
<style scoped>
.template-pickers{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:10px;margin:10px 0}
.product-head{display:grid;grid-template-columns:auto minmax(0,1fr);gap:10px;align-items:center}
.product-head>div:last-child{min-width:0}
.product-head h3,.detail p{margin:5px 0}
.review-heading{display:flex;flex-wrap:wrap;gap:8px;align-items:center;color:#172942}
.review-heading strong{font-size:16px;font-weight:600}
.review-heading small,.reply-context{font-size:12px;color:#657991}
.reply-context strong{color:#172942}
.review-summary{padding:12px 14px}
.product-head{padding-bottom:10px;background:white}
.detail .original{border:1px solid #e1e8f2;border-radius:6px;margin:8px 0}
.detail-actions{justify-content:flex-end;border-top:1px solid #e1e8f2;padding-top:12px}
.detail-actions .el-button{height:32px;font-size:13px}
.detail-tabs{display:flex;gap:16px;border-bottom:1px solid #dbe5ef}
.detail-tabs button{border:0;background:none;padding:10px 16px;cursor:pointer}
.detail-tabs button[aria-pressed=true]{color:#135fc0;border-bottom:2px solid currentColor}
.detail fieldset{margin:12px 0;padding:8px 14px;border:1px solid #dbe5ef;border-radius:8px;min-width:0}
.detail legend{font-weight:600;color:#294861}
.detail article{padding:10px 0;margin:0}
.detail{font-size:13px;line-height:1.5;color:#183459;overflow-wrap:anywhere}
.review-summary{border-radius:8px;border:1px solid #dce5f1;background:white}
.review-summary .original{background:#f7f9fd;padding:12px 15px}
.review-summary .original blockquote{margin:6px 0}
.product-head.unpictured{grid-template-columns:1fr}
.review-rating,.detail-actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.review-rating span{color:#df8c12}
.review-rating time,.detail-actions small{margin-left:auto;font-size:12px;color:#64778b}
.detail-actions small{margin:0 auto 0 0}
.detail-actions .el-button{margin:0}
.review-context{display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;color:#64778b;font-size:12px;padding:6px 0}
.detail .original blockquote{margin:4px 0;background:none;padding:0}
.original>p:first-of-type{color:#255cc3}
.detail .draft-internal{background:#f8fafc}
.detail .draft-public{border-color:#a8c5fb}
.detail .draft-public legend{color:#1b55b1}
.detail-tabs button{font-weight:600;font-size:13px}
.template-pickers :deep(.el-select){width:100%;min-width:0}
.detail .el-textarea{margin:4px 0}
.detail h3{font-size:16px;overflow-wrap:anywhere}
.detail blockquote{margin:10px 0;background:#f4f7fa;white-space:pre-wrap;overflow-wrap:anywhere;padding:12px}
.detail a{margin-right:14px;color:#1469ce}

</style>
