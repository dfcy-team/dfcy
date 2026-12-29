<script>
const drafts=new Map()
</script>
<script setup>
import { ref, watch, onBeforeUnmount, nextTick } from 'vue'
import { get, post, stamp, stages, actions, allowed, levels, states } from './reviewWorkspace'
const props=defineProps({ id:Number, nextId:Number, hasNextPage:Boolean })
const emit=defineEmits(['close','next','changed'])
const categories=ref([]), brokenVideos=ref([])
const row=ref(), text=ref(''), note=ref(''), owner=ref(null), busy=ref(false), preview=ref(false)
const restored=ref(false)
function keepDraft(){
  const current=row.value
  if(!current?.manage || !current.draft_key)return
  drafts.delete(current.draft_key)
  if(note.value || text.value!==(current.suggestion || '')){
    drafts.set(current.draft_key,{text:text.value,note:note.value})
    if(drafts.size>50)drafts.delete(drafts.keys().next().value)
  }
}
function discardDraft(){
  drafts.delete(row.value?.draft_key)
  note.value=''
  text.value=row.value?.suggestion || ''
  restored.value=preview.value=false
}
function mayLeave(){
  return !busy.value && ((!note.value && text.value===(row.value?.suggestion || '')) ||
    window.confirm('是否离开并在本页面会话保留当前草稿？'))
}
const changed=ref(false), unavailable=ref(false)
let generation=0
async function load(){
  if(row.value?.id!==props.id){keepDraft();brokenVideos.value=[]}
  const n=++generation
  changed.value=unavailable.value=false
  row.value=null
  preview.value=false
  note.value=''
  text.value=''
  owner.value=null
  let r
  try{r=await get({view:'detail',review:props.id})}
  catch{if(n===generation)unavailable.value=true;return}
  if(n!==generation)return
  row.value=r
  categories.value=[...(r.topics || [])]
  const saved=r.manage && drafts.get(r.draft_key)
  restored.value=!!saved
  text.value=saved?.text ?? (r.suggestion || '')
  note.value=saved?.note || ''
  await nextTick()
  const focus=new URLSearchParams(location.search)
  if(Number(focus.get('review'))===props.id){
    const target={product:'product',detail:'detail'}[focus.get('focus')] || 'follow'
    document.getElementById('review-'+target)?.scrollIntoView?.({block:'start'})
  }
}
watch(()=>props.id,load,{immediate:true})
const refresh=setInterval(async()=>{
  if(!row.value?.issue || busy.value || document.hidden)return
  const n=++generation
  try{
    const latest=await get({view:'detail',review:props.id})
    if(n!==generation || busy.value)return
    if(!latest.manage){text.value=note.value='';owner.value=null}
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
    await post(r.store,'follow',{id:r.id,version:r.issue.version,operation,topics:operation==='classify'?categories.value:undefined,after_id:afterId,note:note.value,owner:owner.value})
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
<el-drawer :model-value="true" size="min(650px,100%)" title="评价详情与跟进" :before-close="done=>mayLeave() && done()" @close="emit('close')">
  <p v-if="unavailable">详情暂不可用，请核对访问权限。<el-button @click="retry">重试</el-button></p>
  <p v-if="changed">跟进状态已变更，请核对最新内容。<el-button @click="changed=false">已核对</el-button></p>
  <section v-if="row" class="detail">
    <h3 id="review-product">{{row.title || row.product}} · {{row.sku}}</h3>
    <p>{{row.name}} · {{row.site}} · {{row.stars}} 星 · {{stamp(row.posted)}}</p>
    <p v-if="row.manage && (restored || note || text!==(row.suggestion || ''))">
      {{restored?'已恢复本次会话的草稿':'离开后在本次页面会话保留草稿'}} · 刷新页面后清除
      <el-button link @click="discardDraft">丢弃草稿</el-button>
    </p>
    <blockquote id="review-detail">{{row.text || '仅评分'}}</blockquote>
    <p>{{row.chinese || row.translation}}</p>
    <template v-for="src in row.videos" :key="src">
      <p v-if="brokenVideos.includes(src)">视频暂不可用 <el-button link @click="brokenVideos=brokenVideos.filter(url=>url!==src)">重试</el-button></p>
      <video v-else :src="src" controls preload="none" style="max-width:100%;max-height:320px" @error="brokenVideos.push(src)"/>
    </template>
    <el-image v-for="(src,i) in row.images" :key="src" :src="src" :preview-src-list="row.images" :initial-index="i" preview-teleported style="width:74px;height:74px"><template #error>图片失效</template></el-image>
    <p>关联订单 · {{row.linked_order || '未关联可见订单'}}</p>
    <p>{{row.reply_state}} · {{row.response || '无历史回复'}}</p>
    <p v-if="row.receipt">{{row.receipt.automatic?'自动':'人工'}} · {{row.receipt.operator}} · {{stamp(row.receipt.created)}} · {{row.receipt.status}} · {{row.receipt.content}}</p>
    <article id="review-follow" v-if="row.issue">
      <h3>{{levels[row.issue.level]}} · {{row.issue.reasons.join('、')}} · {{stages[row.issue.state]}}</h3>
      <p>{{row.issue.owner_name || '待分配'}} · 周期 {{row.issue.cycle}} · 截止 {{stamp(row.issue.due)}}</p>
      <p>发现 {{stamp(row.issue.found)}} · 起算 {{stamp(row.issue.started)}} · 解决 {{stamp(row.issue.resolved)}}</p>
      <template v-if="row.manage">
        <el-select v-if="row.issue.state!=='resolved'" v-model="owner" filterable placeholder="选择负责人">
          <el-option v-for="u in row.staff" :key="u.id" :value="u.id" :label="u.name+(u.bound?' · 已绑定':' · 未绑定飞书')"/>
        </el-select>
        <section>
          <div v-if="row.topic_options?.length">
            <b>商品问题</b>
            <el-select v-model="categories" multiple filterable :disabled="row.issue.state==='resolved'" placeholder="可选多个问题">
              <el-option v-for="name in row.topic_options" :key="name" :label="name" :value="name"/>
            </el-select>
            <el-button v-if="row.issue.state!=='resolved'" :disabled="busy || changed || !categories.length" @click="follow('classify')">保存分类</el-button>
          </div>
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
    <article v-if="row.card">
      <b>站内 / 飞书卡片预览 · 不投递</b>
      <h3>{{row.card.title}} · 未投递</h3>
      <p>飞书可接收 {{row.card.receivable}} 人 · {{row.card.blocked || '仅预览'}} · 生成于 {{stamp(row.card.generated)}}</p>
      <p>群通知及原卡片更新未启用，仅生成当前预览。<template v-if="row.manage_feishu">前往<a href="/integrations/feishu?tab=notification" target="_blank" rel="noopener">飞书协同</a>的通知规则核对销售评论。</template><template v-else>请联系飞书管理员核对销售评论规则。</template></p>
      <p v-if="!row.card.feishu">飞书系统入口待配置，仅显示站内预览。</p>
      <p v-if="!row.card.receivable && !row.card.blocked">请检查负责人绑定，或联系管理员核对飞书协同中的销售评论通知规则。</p>
      <p>生成时 {{row.card.countdown}} · 北京时间 · 评价于 {{stamp(row.card.posted)}}</p>
      <p>{{row.card.platform}} · {{row.card.product}} · {{row.card.sku}} · {{row.card.stars}} 星</p>
      <blockquote>{{row.card.text}} {{row.card.chinese}}</blockquote>
      <p>{{row.card.owner_name}} · {{stages[row.card.state]}} · 截止 {{stamp(row.card.due)}}</p>
      <p v-for="r in row.card.routes" :key="r.channel+(r.id || r.name)">{{r.channel}} · {{r.role}} · {{r.name}} · {{r.reason}}</p>
      <a v-for="(url,label) in row.card.links" :key="url" :href="url">{{label}}</a>
    </article>
    <article v-if="row.manage && row.platform!=='tiktok' && !row.removed_at && row.replied===false && !row.attempt && row.issue?.state!=='resolved'">
      <h3>人工回复预览</h3>
      <el-button v-for="t in row.templates" :key="t.name" @click="text=t.content;preview=false">{{t.name}} · {{t.language}}</el-button>
      <el-input v-model="text" type="textarea" :rows="4" maxlength="500" show-word-limit @input="preview=false"/>
      <blockquote v-if="preview">{{text}}</blockquote>
      <el-button :disabled="!text.trim()" @click="preview=true">预览</el-button>
      <el-button disabled>确认发送（禁发）</el-button>
    </article>
    <el-button :disabled="!nextId && !hasNextPage" @click="mayLeave() && emit('next',nextId)">下一条</el-button>
    <h3>操作与通知轨迹</h3>
    <p v-for="e in row.events" :key="e.id">{{stamp(e.created)}} · {{e.actor}} · {{e.action}} · {{states[e.status]}} <span v-if="e.data.task">同步记录 #{{e.data.task}}</span> {{e.data.note}} <span v-if="e.action==='修正问题分类'">{{e.data.previous?.join('、')}} → {{e.data.topics?.join('、')}}</span> <span v-if="e.kind==='revision'">{{e.data.stars}} 星 · {{e.data.text}} {{e.data.chinese}} · {{e.data.image_count}} 图 {{e.data.video_count}} 视频</span> {{e.data.channel}} {{e.data.role}} {{e.data.name}} {{e.data.reason}}</p>
  </section>
</el-drawer>
</template>
<style scoped>
.detail article{padding:14px 18px;margin:16px 0;border:1px solid #dbe5ef;border-radius:10px}
.detail h3{font-size:16px}
.detail blockquote{margin:10px 0;background:#f4f7fa;white-space:pre-wrap;overflow-wrap:anywhere;padding:12px}
.detail a{margin-right:14px;color:#1469ce}
.detail .el-textarea{margin:12px 0}
</style>
