<script setup>
import ReviewFormula from './ReviewFormula.vue'
import { computed, ref, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { get, post, levels, stamp, deliveryLabels } from './reviewWorkspace'
const areas={base:'基础设置',reply:'回复管理',topics:'问题分类',alerts:'预警设置',clock:'处理时限',notice:'飞书通知'}
const emit=defineEmits(['section','history','saved'])
const root=ref(null)
const props = defineProps({ store:Object, stores:Array, tab:String, navigate:Boolean, defaultsOnly:Boolean, initialArea:String })
const addingTopic=ref(false)
const fallbackTopic=name=>['无内容差评','其他'].includes(name)
function renameTopic(previous, input){
  const name=input.value.trim()
  const alerts=cfg.value.alerts
  if(name===previous){input.value=previous;return}
  if(!alerts.topic_rules[previous].length && !fallbackTopic(name)){
    input.value=previous
    ElMessage.warning('改为普通分类前，请先填写关键词')
    return
  }
  if(!name || name in alerts.topic_rules){
    input.value=previous
    ElMessage.warning('分类名称不能为空或重复')
    return
  }
  alerts.topic_rules=Object.fromEntries(Object.entries(alerts.topic_rules).map(([key,terms])=>[key===previous?name:key,terms]))
  if(alerts.topic_levels[previous]){
    alerts.topic_levels[name]=alerts.topic_levels[previous]
    delete alerts.topic_levels[previous]
  }
}
const eventLimits={
  '集中差评':[['burst_hours','窗口（小时）',8784],['burst','≥（条）',100000]],
  '持续差评':[['sustained_days','窗口（天）',366],['sustained','≥（条）',100000]],
  '差评率异常':[['rate_days','窗口（天）',366],['percent','>（%）',100],['samples','最低样本量',100000]],
  '低评分':[['score','<（分）',5]],
  '评分下降':[['drop_days','窗口（天）',366],['drop','较前期下降 ≥（分）',4]],
  '同类投诉':[['topic_days','窗口（天）',366],['topic','≥（条）',100000]]
}
function setRating(n, selected){
  for(const key of ['stars','good']){
    const values=cfg.value.alerts[key].filter(value=>value!==n)
    if(key===selected)values.push(n)
    cfg.value.alerts[key]=values.sort()
  }
}
const activeArea=ref(props.initialArea || '')
const area=computed(()=>props.tab==='templates'?'reply':props.tab==='rules'?(activeArea.value==='reply'?'reply':'base'):['topics','clock','notice'].includes(activeArea.value)?activeArea.value:'alerts')
async function locate(area){
  activeArea.value=area==='rules' || area.startsWith('rule-')?'reply':area
  const target=area==='reply'?'templates':area==='base' || area==='rules' || area.startsWith('rule-')?'rules':'alerts'
  emit('section',target)
  await nextTick()
  const node=root.value?.querySelector('[data-area="'+area+'"]')
  if(area.startsWith('rule-'))node?.scrollIntoView?.({block:'nearest'})
  node?.focus?.({preventScroll:true})
}
const globalMode=ref(false)
const sections=ref([]), destinations=ref([]), planned=ref(null)
watch([sections,destinations],()=>{planned.value=null},{deep:true})
async function copySections(confirm){
  const id=props.store.id
  const payload={version:cfg.value.version,sections:[...sections.value],targets:[...destinations.value],confirm}
  if(confirm)payload.versions=Object.fromEntries(planned.value.filter(r=>!r.reason).map(r=>[r.id,r.version]))
  busy.value=true
  try{
    const res=await post(id,'copy',payload)
    if(id===props.store.id)planned.value=res.rows
  }finally{busy.value=false}
}
const newTopic=ref(''), productKey=ref(''), productOwner=ref(null)
const cfg = ref(), busy = ref(false), sample = ref(''), stars = ref(5), trial = ref(), target = ref(), copy = ref()
const words = s => [...new Set(s.normalize('NFKC').toLowerCase().split(/[,，\n]/).map(v=>v.trim().replace(/\s+/g,' ')).filter(Boolean))]
const editable = computed(()=>props.store.manage && props.store.platform !== 'tiktok')
const related = t => cfg.value.rules.map((r,i)=>({r,i})).filter(({r})=>t.name && (r.template===t.name || r.alternatives?.includes(t.name)))
const references = t => related(t).length
const valid = computed(()=>cfg.value.templates.filter(t=>t.enabled !== false))
const trialStart=ref('')
watch([trialStart,sample,stars],()=>{trial.value=null})
const fields={stars:'差评星级',good:'好评星级',interval:'同步间隔（小时）',sync_minutes:'同步间隔（分钟）',hour:'同步小时',
  recheck_hours:'复查周期',templates:'模板',rules:'回复规则',topic_rules:'问题分类',negative:'风险词',severe:'严重投诉词',
  product_limits:'商品阈值',event_rules:'预警事件',hours:'处理时限',severe_hours:'严重投诉时限',calendar:'工作日历',
  threshold:'临期阈值',repeat:'重复间隔',escalation_hours:'升级时限',reports_enabled:'报告开关',report_time:'日报时间',
  weekly_day:'周报星期',weekly_time:'周报时间',report_scopes:'报告范围',channels:'通知渠道',recipients:'订阅人',
  owner:'负责人',supervisor:'主管',auto_assign:'自动分配'}
const showValue=v=>v==null?'未设置':typeof v==='boolean'?(v?'启用':'停用'):typeof v==='object'?JSON.stringify(v):v
const saved=ref('')
const changedSections=computed(()=>{
  if(!globalMode.value || !cfg.value || !saved.value)return []
  const before=JSON.parse(saved.value)
  const value=(d,key)=>JSON.stringify(key in d?d[key]:d.alerts[key])
  return Object.entries(cfg.value.section_fields).filter(([,keys])=>keys.some(k=>value(before,k)!==value(cfg.value,k))).map(([k])=>k)
})
const deliveryDirty=computed(()=>!!saved.value && !!cfg.value &&
  JSON.stringify(cfg.value.delivery)!==JSON.stringify(JSON.parse(saved.value).delivery))
function stateLabel(value) {
  if(value==null)return '继承'
  return value ? (cfg.value.transport_enabled?'已生效':'已配置开启 · 系统保护中') : '关闭'
}
function impact(key) {
  const before=JSON.parse(saved.value).delivery[key]
  const after=cfg.value.delivery[key]
  if(before===after)return ''
  const count=globalMode.value ? (props.stores||[]).filter(s=>s.platform!=='tiktok' && !s.delivery_overrides?.includes(key)).length : 1
  const label=v=>v==null?'继承':v?'开启':'关闭'
  return '待保存 '+label(before)+' → '+label(after)+' · 影响 '+count+' 店'
}
const dirty=computed(()=>!!cfg.value && JSON.stringify(cfg.value)!==saved.value)
watch(cfg,()=>{trial.value=null;planned.value=null;copy.value=null},{deep:true,flush:'sync'})
function protect(event){
  if(!dirty.value)return
  event.preventDefault()
  event.returnValue=''
}
onMounted(()=>window.addEventListener('beforeunload',protect))
onBeforeUnmount(()=>window.removeEventListener('beforeunload',protect))
let asking=false
async function leave(){
  if(asking || busy.value)return false
  if(!dirty.value)return true
  asking=true
  try{
    try{
      await ElMessageBox.confirm('当前范围有未保存配置。关闭弹窗或按 Esc 取消离开。','未保存配置',{
        distinguishCancelAndClose:true,confirmButtonText:'保存并继续',cancelButtonText:'放弃修改'})
    }catch(action){
      if(action!=='cancel')return false
      cfg.value=JSON.parse(saved.value)
      return true
    }
    try{await submit(false);return !dirty.value}
    catch(e){ElMessage.error(e.message);return false}
  }finally{asking=false}
}
defineExpose({leave,dirty,busy,area})
async function reload(){
  if(await leave())await load()
}
let generation = 0
async function changeScope(next){
  if(next===globalMode.value || !await leave())return
  busy.value=true
  try{await load(next)}
  finally{busy.value=false}
}
async function load(next=globalMode.value){
  const n=++generation
  const data=await get({view:'config',store:props.store.id,...(next?{mode:'defaults'}:{})})
  if(n!==generation)return
  globalMode.value=next
  sections.value=[]
  destinations.value=[]
  planned.value=null
  cfg.value=copy.value=trial.value=target.value=null
  data.alerts.channel_rules ||= {}
  data.alerts.topic_levels ||= {}
  data.alerts.event_rules ||= {}
  data.alerts.product_owners ||= {}
  saved.value=JSON.stringify(data)
  cfg.value=data
}
watch(()=>props.store.id,()=>{cfg.value=null;return load(props.defaultsOnly)},{immediate:true})
function addTemplate(){cfg.value.templates.push({name:'',language:'en',content:'',enabled:true})}
function addRule(){cfg.value.rules.push({template:'',alternatives:[],language:'',content_mode:'text',delay_minutes:0,stars:[5],enabled:false,include:[],exclude:[],priority:100})}
function setIntervalMinutes(minutes){
  cfg.value.sync_minutes=minutes<60?minutes:null
  if(minutes>=60)cfg.value.interval=minutes/60
}
async function inherit(mode){
  const name=mode==='defaults'?'更新全部继承店铺的默认配置':'恢复所选区域的全局默认值'
  const id=props.store.id
  const chosen=mode==='defaults'?changedSections.value:sections.value
  const controls=mode==='defaults' && deliveryDirty.value
  if(!chosen.length && !controls)return
  const payload=JSON.parse(JSON.stringify({...cfg.value, mode, sections:chosen, update_delivery:controls}))
  const warning=chosen.includes('reply')?'。回复规则继承后停用。':'。'
  try{await ElMessageBox.confirm(name+' · '+[...chosen.map(k=>areas[k]),...(controls?['外发开关']:[])].join('、')+warning,'确认配置范围',{
    confirmButtonText:mode==='defaults'?'更新继承店铺':'恢复本店继承',cancelButtonText:'取消'
  })}catch{return}
  if(id!==props.store.id || busy.value)return
  busy.value=true
  try{
    const result=await post(id,'configure',payload)
    ElMessage.success(chosen.length?'已更新 '+result.updated+' 家店铺':'已保存全局外发设置')
    emit('saved')
    if(id===props.store.id)await load()
  }finally{busy.value=false}
}
async function submit(test){
  if(busy.value || !editable.value)return
  if(globalMode.value && !test)return inherit('defaults')
  busy.value=true
  try{
    const {templates,rules,auto_enabled,scheduled,alerts,interval,sync_minutes,hour,version}=cfg.value
    const data=await post(props.store.id,test?'trial':'configure',{templates,rules,auto_enabled,scheduled,alerts,interval,sync_minutes,hour,version,delivery:cfg.value.delivery,defaults_version:cfg.value.defaults_version,stars:stars.value,text:sample.value,trial_start:trialStart.value,trial_proof:trial.value?.trial_proof})
    if(test)trial.value=data
    else {ElMessage.success('配置已保存');emit('saved');await load()}
  }finally{busy.value=false}
}
async function plan(){
  const id=target.value, source=cfg.value
  const dest=await get({view:'config',store:id})
  if(target.value!==id || source!==cfg.value)return
  const rules=props.tab==='rules'
  const names=new Set(dest.templates.map(t=>t.name))
  const templates=source.templates.map(t=>({...t,enabled:false,conflict:names.has(t.name)}))
  const missing=rules ? source.rules.filter(r=>!dest.templates.some(t=>t.name===r.template && t.enabled!==false)) : []
  copy.value={id,dest,rules,templates,missing,items:source.rules.map(r=>({...r,enabled:false}))}
}
async function applyCopy(){
  const c=copy.value
  if(!c || busy.value || c.missing.length)return
  await ElMessageBox.confirm('仅追加到目标店铺，新配置默认停用，保留已有配置。','确认复制')
  if(copy.value!==c)return
  busy.value=true
  try {
    const data=JSON.parse(JSON.stringify(c.dest))
    if(c.rules)data.rules.push(...c.items)
    else data.templates.push(...c.templates.filter(t=>!t.conflict))
    await post(c.id,'configure',data)
    copy.value=null
    ElMessage.success('已复制')
  }finally{busy.value=false}
}
</script>
<template>
<section v-if="cfg" ref="root" class="rc" :class="{settings:navigate}">
  <el-radio-group v-if="cfg.can_set_defaults && editable && !defaultsOnly" :model-value="globalMode" @change="changeScope" :disabled="busy">
    <el-radio-button :value="false">单店设置</el-radio-button>
    <el-radio-button :value="true">全局默认</el-radio-button>
  </el-radio-group>

  <header v-if="navigate"><strong>评论设置</strong><slot name="scope"/>
    <b v-if="dirty">未保存</b>
    <el-button :disabled="busy" @click="reload" :title="'重新加载版本 '+(globalMode?cfg.defaults_version:cfg.version)">重新加载</el-button>
    <el-button type="primary" :disabled="!editable || busy || (globalMode && !changedSections.length && !deliveryDirty)" @click="submit(false)">保存配置</el-button>
  </header>
  <header v-else> {{globalMode?'全局默认':store.name}} · {{editable?'可管理':'只读'}} · 版本 {{globalMode?cfg.defaults_version:cfg.version}} <b v-if="dirty">未保存</b> · {{stamp(cfg.updated)}}</header>
  <nav v-if="navigate" aria-label="设置区域">
    <button type="button" v-for="(label,key) in areas" :key="key" :aria-pressed="area===key" @click="locate(key)">{{label}}</button>

    <el-button v-if="!globalMode" link @click="emit('history','reply')">历史回复记录</el-button>
  </nav>
  <div v-if="navigate" class="source-note">

    {{areas[area]}} · {{globalMode?'全局默认，仅影响继承该区域的店铺，保留各店覆盖。回复规则继承后停用。':cfg.overrides?.includes(area)?'单店覆盖':cfg.default_sections?.includes(area)?'继承全局默认':'系统默认'}}
    <span>版本 {{globalMode?cfg.defaults_version:cfg.version}}　</span>
    <span v-if="globalMode">变更区域 {{changedSections.map(k=>areas[k]).concat(deliveryDirty?['外发开关']:[]).join('、') || '无'}}</span>
  </div>

  <details v-if="!globalMode">
    <summary>官方接口与限制 · {{store.platform}} · {{store.site || '站点未提供'}}</summary>
    <p v-if="store.platform==='lazada'">按已知订单商品查询评价历史和详情。增量五分钟内可复用成功结果，缺失商品无法据此证明没有评价。回复资格以平台明确返回的状态为准。</p>
    <p v-else-if="store.platform==='shopee'">按官方评价列表分页读取。覆盖范围以本次成功读取的分页为准；未返回更早记录时，不能断言历史已完整。</p>
    <p v-else>尚未核实商品评价读取与回复权限，此平台不可同步或回复。</p>
    <p>历史补录限近七个北京时间自然日。图片、视频与订单仅在接口返回且有权访问时展示。当前禁发，只能预览。</p>
    <p>2026-12-30 核对接入状态。未核实官方累计评分与主动删除信号，评分回退至已同步评价加权平均。缺少评价不视作删除。</p>
  </details>
  <el-form :disabled="!editable || busy" label-position="top">
    <fieldset v-if="editable && cfg.overrides && !globalMode">
      <legend>生效来源 · 选择需要更新的区域</legend>
      <el-checkbox-group v-model="sections">
        <el-checkbox v-for="(label,key) in areas" :key="key" :value="key">{{label}} · {{cfg.overrides.includes(key)?'单店覆盖':cfg.default_sections.includes(key)?'继承全局':'系统默认'}}</el-checkbox>
      </el-checkbox-group>
      <el-button :disabled="dirty || !sections.length || sections.some(key=>!cfg.default_sections.includes(key))" @click="inherit('restore')">恢复继承</el-button>
      <div class="line">
        <el-select multiple filterable collapse-tags v-model="destinations" placeholder="批量复制目标店铺">
          <el-option v-for="s in stores.filter(s=>s.id!==store.id)" :key="s.id" :label="s.code+' · '+s.name+(s.manage?'':' · 只读')" :value="s.id"/>
        </el-select>
        <el-button :disabled="!sections.length || !destinations.length" @click="copySections(false)">预览已保存配置的差异</el-button>
        <el-button v-if="planned?.some(r=>!r.reason && !r.saved)" @click="copySections(true)">确认复制有效店铺</el-button>
      </div>
      <details v-for="r in planned" :key="r.id" :open="!!r.differences">
        <summary>{{stores.find(s=>s.id===r.id)?.code}} · {{r.reason || (r.saved?'已保存':'待确认')}} · {{r.changed.map(k=>areas[k]).join('、')}}</summary>
        <p v-for="d in r.differences" :key="d.field" style="overflow-wrap:anywhere">
          {{fields[d.field] || d.field}} · {{showValue(d.before)}} → {{showValue(d.after)}}
        </p>
        <template v-if="r.receivers">
          <div v-for="[key,title] in [['before','复制前'],['after','复制后']]" :key="key">
            <b>{{title}} · 首次预警接收检查</b>
            <p v-for="(p,i) in r.receivers[key]" :key="i">{{p.name}} {{p.id?'#'+p.id:''}} · {{p.role}} · {{p.channel}} · {{p.reason || '可接收，仅预览'}}</p>
          </div>
        </template>
      </details>
    </fieldset>
      <template v-if="tab==='rules' && (!navigate || area==='base')">
      <div v-if="navigate" class="ratings"><b>星级定义</b>
        <label v-for="n in 5" :key="n">{{n}} 星
          <select :disabled="!editable || busy" :value="cfg.alerts.stars.includes(n)?'stars':cfg.alerts.good.includes(n)?'good':'neutral'" @change="setRating(n,$event.target.value)">
            <option value="stars">差评</option><option value="neutral">中评</option><option value="good">好评</option>
          </select>
        </label>
      </div>
      <template v-else>
      <el-form-item label="差评星级"><el-checkbox-group v-model="cfg.alerts.stars"><el-checkbox v-for="n in 5" :key="n" :value="n" :disabled="cfg.alerts.good.includes(n)">{{n}} 星</el-checkbox></el-checkbox-group></el-form-item>
      <el-form-item label="好评星级"><el-checkbox-group v-model="cfg.alerts.good"><el-checkbox v-for="n in 5" :key="n" :value="n" :disabled="cfg.alerts.stars.includes(n)">{{n}} 星</el-checkbox></el-checkbox-group></el-form-item>
      <p>未选中的星级计入中评。命中投诉词的评价保留原星级。</p>
      </template>
      </template>
    <template v-if="!navigate || area==='base'">
      <div :class="{'sync-grid':tab==='rules'}" data-area="base" tabindex="-1">
        <div v-if="tab==='rules'" class="sync-policy">
          <b>同步策略</b>
          <label>自动增量
            <el-select :model-value="cfg.sync_minutes || cfg.interval*60" @change="setIntervalMinutes">
              <el-option v-for="n in [5,10,15,60,180,1440]" :key="n" :value="n" :label="n<60?String(n):n/60+' 小时'"/>
            </el-select>
            {{cfg.sync_minutes?'分钟':''}}
            <el-switch v-if="!globalMode" v-model="cfg.scheduled" active-text="定时同步"/>
          </label>
          <label v-if="!cfg.sync_minutes">北京时间起始小时 <el-input-number v-model="cfg.hour" :min="0" :max="23"/></label>
          <label>评价变更复查 <el-input-number v-model="cfg.alerts.recheck_hours" :controls="false" :min="1" :max="168"/> 小时</label>
          <label>官方评分更新 <span>平台接口待核实</span></label>
          <span>首次接入历史补录不触发待办、预警或自动回复</span>
          <span>定时复查 · Lazada 最近 7 天，Shopee 按可查分页读取</span>
        </div>
        <div :class="{'platform-info':tab==='rules'}">
          <template v-if="tab==='rules'">
          <b>接口与平台说明</b>
          <p>按平台授权读取，未返回评价不能认定为删除。官方累计评分不可用时展示已同步评价均分。</p>
          <p>历史评价仅限人工逐条确认，重新启用不会自动补发。</p>
          </template>
    <fieldset v-if="cfg.delivery">
      <details :open="!navigate">
      <summary>外发开关 · {{globalMode?'全局默认':'单店设置'}} · {{cfg.transport_enabled?'按已保存开关执行':'系统保护中，仅预览'}} · 已修改 {{deliveryDirty?'是':'否'}}</summary>
      <p><template v-if="!cfg.transport_enabled">当前仅可预览。设置开启不会发送消息或创建待发任务。</template>自动任务不补发历史内容。人工回复历史评价需逐条确认。</p>
      <div v-for="(label,key) in deliveryLabels" :key="key" class="line">
        <b>{{label}}</b>
        <el-radio-group :model-value="cfg.delivery[key] ?? 'inherit'" @change="value=>cfg.delivery[key]=value==='inherit'?null:value" :aria-label="label">
          <el-radio-button v-if="!globalMode" value="inherit">继承全局</el-radio-button>
          <el-radio-button :value="false">关闭</el-radio-button>
          <el-radio-button :value="true">开启</el-radio-button>
        </el-radio-group>
        <span>{{globalMode?'全局默认':cfg.delivery[key]==null?'继承全局':'单店覆盖'}} · 已保存 {{stateLabel(JSON.parse(saved).delivery[key] ?? cfg.delivery_defaults[key])}}</span>
        <strong v-if="deliveryDirty">{{impact(key)}}</strong>
      </div>
      </details>
    </fieldset>
          <ReviewFormula/>
        </div>
      </div>
      </template>
    <template v-if="navigate?area==='reply':tab==='rules'">
      <div class="config-tools">
        <span v-if="globalMode">全局规则继承后停用，需在单店试算后启用</span>
        <el-switch v-if="!globalMode" v-model="cfg.auto_enabled" active-text="好评自动规则（仅试算）"/>
        <el-button @click="addRule">新增规则</el-button>
        <el-button type="primary" @click="submit(true)">试算最近 120 条</el-button>
      </div>

      <article class="rule-row" v-for="(r,i) in cfg.rules" :key="i" :data-area="'rule-'+i" tabindex="-1">
        <div class="line"><el-switch v-model="r.enabled" :disabled="globalMode" active-text="启用"/>
          <el-checkbox-group v-model="r.stars"><el-checkbox v-for="n in [4,5]" :key="n" :value="n">{{n}} 星</el-checkbox></el-checkbox-group>
          <el-select v-model="r.content_mode" placeholder="旧规则 · 仅评分需确认">
            <el-option label="有文字" value="text"/><el-option label="无文字" value="empty"/><el-option label="全部内容" value="all"/>
          </el-select>
          <el-select v-model="r.template" placeholder="选择模板"><el-option v-for="t in valid" :key="t.name" :value="t.name" :label="t.name+' · '+t.language"/></el-select>
          <el-select v-model="r.language" placeholder="目标语言"><el-option v-for="lang in [...new Set(valid.map(t=>t.language))]" :key="lang" :value="lang"/></el-select>
          <el-select v-model="r.alternatives" multiple collapse-tags collapse-tags-tooltip placeholder="其他候选模板"><el-option v-for="t in valid.filter(t=>t.name!==r.template)" :key="t.name" :value="t.name" :label="t.name+' · '+t.language"/></el-select>
          延迟分钟 <el-input-number v-model="r.delay_minutes" :min="0" :max="1440"/>
          优先级 <el-input-number v-model="r.priority" :min="1" :max="999"/>
          <el-button @click="cfg.rules.splice(i,1)">删除</el-button></div>
        <div class="risk-words">        <el-form-item v-for="key in ['include','exclude']" :key="key" :label="key==='include'?'包含任一词':'排除任一词'">
          <el-input  :model-value="r[key].join(', ')" @change="v=>r[key]=words(v)" placeholder="用逗号或换行分隔"/>
        </el-form-item></div>
      </article>

    </template>
    <template v-if="tab==='templates' || (navigate && area==='reply')">

      <div class="config-tools" data-area="reply" tabindex="-1">
        <strong>回复模板</strong>
        <el-button @click="addTemplate">新增模板</el-button>
      </div>
      <article class="template-row" v-for="(t,i) in cfg.templates" :key="i">
        <div class="template-grid">
          <el-input v-model="t.name" placeholder="模板名称" maxlength="60" :disabled="!!references(t)"/>
          <el-input v-model="t.site" maxlength="10" placeholder="全部站点"/>
          <el-select v-model="t.language" filterable allow-create placeholder="语言"><el-option v-for="lang in ['en','fil','ms','id','th','vi','zh']" :key="lang" :value="lang"/></el-select>
        <el-input v-model="t.content" type="textarea" :rows="2" aria-label="模板内容" maxlength="500" show-word-limit/>
          <el-switch v-model="t.enabled" aria-label="启用模板" :disabled="!!references(t)"/>
          <el-button :disabled="!!references(t)" @click="cfg.templates.splice(i,1)">删除</el-button>

        <details class="template-info">
          <summary>引用 {{references(t)}} 条 · 效果预览</summary>
          <blockquote>{{t.content}}</blockquote>

          <p v-for="{r,i:index} in related(t)" :key="index">
            <el-button link type="primary" @click="locate('rule-'+index)">规则 {{index+1}} · 优先级 {{r.priority}}</el-button>
            {{r.enabled?'已启用':'已停用'}} · {{r.stars.join('、')}} 星 · {{r.language || '沿用模板语言'}}
          </p>
        </details>
        </div>

      </article>
      <small>有规则引用时须先解除引用才能改名、停用或删除。风险或排除词优先转人工，优先级数字越小越优先。</small>
    </template>
    <template v-else-if="tab==='alerts'">

      <div class="line" v-if="!navigate || area==='notice' || (area==='alerts' && !globalMode)">
      <template v-if="!navigate || area==='alerts'">
      <el-switch v-if="!globalMode" v-model="cfg.alerts.enabled" active-text="预警预览"/>

      </template>
      <template v-if="!navigate || area==='notice'">
        <el-checkbox-group v-model="cfg.alerts.channels"><el-checkbox value="internal">站内</el-checkbox><el-checkbox value="feishu">飞书</el-checkbox></el-checkbox-group>
      </template>
      </div>
      <template v-if="!navigate || area==='notice'">
      <div class="line"><el-form-item v-for="[key,label] in [['owner','默认负责人'],['supervisor','主管'],['recipients','其他接收人']]" :key="key" :label="label">
        <el-select v-model="cfg.alerts[key]" filterable clearable :value-on-clear="null" :multiple="key==='recipients'">
          <el-option v-for="u in cfg.staff" :key="u.id" :value="u.id" :label="u.name+(u.bound?' · 飞书已绑定':' · 未绑定')"/>
        </el-select></el-form-item></div>
      </template>

      <template v-if="!navigate || area==='notice'">
      <fieldset class="report-settings" data-area="notice" tabindex="-1">
        <legend>汇总预览 · 北京时间</legend>
        <el-switch v-model="cfg.alerts.reports_enabled" active-text="定时生成汇总预览（北京时间）"/>
        <el-form-item label="日报"><el-time-picker v-model="cfg.alerts.report_time" value-format="HH:mm" format="HH:mm" :clearable="false"/></el-form-item>
        <el-form-item label="周报">
          <el-select v-model="cfg.alerts.weekly_day" style="width:110px">
            <el-option v-for="n in 7" :key="n" :value="n" :label="'周'+'一二三四五六日'[n-1]"/>
          </el-select>
          <el-time-picker v-model="cfg.alerts.weekly_time" value-format="HH:mm" format="HH:mm" :clearable="false"/>
        </el-form-item>
        <el-checkbox-group v-model="cfg.alerts.report_scopes" :min="1">
          <el-checkbox value="company">主管授权范围</el-checkbox><el-checkbox value="store">本店</el-checkbox>
          <el-checkbox value="owner">各负责人在授权店铺的评价</el-checkbox>
        </el-checkbox-group>
        <p>无新增时静默。记录仅用于核对，不投递或补发。</p>
      </fieldset>
      <section class="routing" v-if="cfg.channel_events?.length">
        <h4>通知事件 · 渠道与接收人</h4>
        <div v-for="event in cfg.channel_events" :key="event" class="route-line">
          <b>{{event}}</b>
          <el-checkbox-group :model-value="cfg.alerts.channel_rules[event] ?? cfg.alerts.channels"
            @update:model-value="channels=>cfg.alerts.channel_rules[event]=channels">
            <el-checkbox value="internal">站内</el-checkbox><el-checkbox value="feishu">飞书</el-checkbox>
          </el-checkbox-group>
          <template v-if="cfg.events.includes(event)">
          <el-select multiple filterable :model-value="cfg.alerts.event_rules[event]?.recipients ?? cfg.alerts.recipients"
            placeholder="指定接收人" @update:model-value="ids=>cfg.alerts.event_rules[event]={enabled:cfg.alerts.event_rules[event]?.enabled ?? true,recipients:ids}">
            <el-option v-for="u in cfg.staff" :key="u.id" :value="u.id" :label="u.name+' #'+u.id+(u.bound?'':' · 未绑定')"/>
          </el-select>
          <el-button v-if="cfg.alerts.event_rules[event]" @click="delete cfg.alerts.event_rules[event]">恢复默认</el-button>
          </template>
          <span v-else>按当前负责人、主管或报告范围核对</span>
          <span>{{cfg.alerts.channel_rules[event] ? '独立渠道' : '继承渠道'}} ·
            {{!(cfg.alerts.channel_rules[event] ?? cfg.alerts.channels).length?'未选渠道':cfg.alerts.event_rules[event]?.enabled===false?'事件已关闭':'仅预览'}}</span>
          <el-button v-if="cfg.alerts.channel_rules[event]" link @click="delete cfg.alerts.channel_rules[event]">恢复渠道继承</el-button>
        </div>
      </section>
      </template>
      <template v-if="!navigate || area==='alerts'">
      <fieldset class="event-settings" data-area="alerts" tabindex="-1">
        <legend>预警聚合范围　<span class="default-aggregate" v-if="globalMode" title="跨店 SPU 请在单店设置">店内平台商品</span>
          <span v-else>{{cfg.alerts.cross_stores?.length?'跨店 SPU':'店内平台商品'}}</span>
        </legend>
      <el-form-item label="跨店 SPU 监控" v-if="editable && !globalMode">
        <el-select multiple filterable clearable v-model="cfg.alerts.cross_stores" placeholder="默认仅本店，选择参与监控的其他店铺" :disabled="cfg.cross_restricted">
          <el-option v-for="s in stores.filter(s=>s.manage && s.id!==store.id && s.platform!=='tiktok')" :key="s.id" :value="s.id" :label="s.code+' · '+s.name"/>
        </el-select>
        <p v-if="cfg.cross_restricted">您没有完整店铺权限，请联系管理员调整监控范围。</p>
        <p v-else>参与店铺均须启用预警。按各店差评口径汇总，使用本店阈值，仅向有全部店铺权限的人员生成预览。</p>
      </el-form-item>
        <div class="event-line" v-for="event in cfg.events" :key="event">
          <label>
            <input type="checkbox" :aria-label="event" :checked="cfg.alerts.event_rules[event]?.enabled ?? true" :disabled="!editable || busy"
              @change="cfg.alerts.event_rules[event]={enabled:$event.target.checked,recipients:cfg.alerts.event_rules[event]?.recipients ?? [...cfg.alerts.recipients]}">
            {{event==='低评分'?'商品低评分':event==='同类投诉'?'同类质量问题':event}}
          </label>
          <span v-if="event==='新增差评'">按星级定义命中，保留原始评分</span>
          <span v-else-if="event==='严重投诉'">{{cfg.alerts.severe.join(',') || '未设置严重投诉关键词'}}</span>
          <div class="event-values" v-else-if="cfg.alerts.product_limits">
            <label v-for="[key,label,max] in eventLimits[event]" :key="key" :class="{window:label.startsWith('窗口'),minimum:key==='samples'}">
              {{label.split('（')[0]}}
              <input type="number" v-model.number="cfg.alerts.product_limits[key]" :aria-label="event+label"
                :disabled="!editable || busy" :max="max" :min="max<=5?0.01:key==='percent'?0:1" :step="max<=5?0.01:1">
              {{label.split('（')[1]?.slice(0,-1)}}
            </label>
          </div>
        </div>
        <div v-if="!globalMode" class="line">
          <el-input v-model.trim="productKey" maxlength="240" placeholder="平台商品 ID"/>
          <el-select v-model="productOwner" filterable placeholder="商品负责人">
            <el-option v-for="u in cfg.staff" :key="u.id" :label="u.name+' #'+u.id" :value="u.id"/>
          </el-select>
          <el-button :disabled="!productOwner || !productKey || productKey==='__proto__'"
            @click="cfg.alerts.product_owners[productKey]=productOwner;productKey=''">设置负责人</el-button>
        </div>
        <p v-for="(id,key) in cfg.alerts.product_owners" :key="key">{{key}} · {{cfg.staff.find(u=>u.id===id)?.name || '需重新指派'}}
          <el-button link @click="delete cfg.alerts.product_owners[key]">移除</el-button>
        </p>
      </fieldset>
      </template>
      <template v-if="!navigate || area==='topics'">
      <section v-if="cfg.alerts.topic_rules" class="topics-editor" data-area="topics" tabindex="-1">
        <div class="topic-tools">
          <label>严重投诉关键词　<input :disabled="!editable || busy" :value="cfg.alerts.severe.join(',')" @change="e=>cfg.alerts.severe=words(e.target.value)"></label>
        <label class="extra-risk">普通风险词
          <input :disabled="!editable || busy" :value="cfg.alerts.negative.join(',')" @change="e=>cfg.alerts.negative=words(e.target.value)" placeholder="逗号分隔">
        </label>
          <el-button @click="addingTopic=!addingTopic">{{addingTopic?'取消添加':'＋ 添加分类'}}</el-button>
        </div>
        <div v-if="addingTopic" class="topic-tools">
          <el-input v-model.trim="newTopic" maxlength="30" placeholder="新分类名称"/>
          <el-button :disabled="!newTopic || newTopic in cfg.alerts.topic_rules || Object.keys(cfg.alerts.topic_rules).length>=30"
            @click="cfg.alerts.topic_rules[newTopic]=fallbackTopic(newTopic)?[]:[newTopic];newTopic='';addingTopic=false">新增分类</el-button>
        </div>
        <div class="topic-line" v-for="(terms,label) in cfg.alerts.topic_rules" :key="label">
          <input :disabled="!editable || busy" maxlength="30" aria-label="分类名称" :value="label" @change="renameTopic(label,$event.target)">
          <input :disabled="!editable || busy" :aria-label="label+'关键词'" :value="terms.join(',')" :placeholder="fallbackTopic(label)?'未命中关键词时自动归类':'关键词用逗号分隔'" @change="e=>cfg.alerts.topic_rules[label]=words(e.target.value)">
          <select :disabled="!editable || busy" :value="cfg.alerts.topic_levels[label] || ''" :aria-label="label+'分类风险'"
            @change="e=>e.target.value?cfg.alerts.topic_levels[label]=e.target.value:delete cfg.alerts.topic_levels[label]">
            <option value="">普通</option><option value="normal">风险</option><option value="severe">严重</option>
          </select>
          <el-button @click="delete cfg.alerts.topic_rules[label];delete cfg.alerts.topic_levels[label]">移除</el-button>
        </div>

      </section>
      </template>
      <template v-if="!navigate || area==='alerts'">

      <fieldset v-if="cfg.alerts.product_limits">
        <details><summary>预警计算口径</summary>
          <p>默认按店铺和平台商品分别计算，跨店 SPU 请在单店设置。</p>
          <p>集中差评按最近若干小时滚动计算。其他天数含今天，按北京时间自然日计算。评分下降与前一等长期间比较。</p>
        </details>

      </fieldset>
      </template>
      <template v-if="!navigate || area==='clock'">
      <div class="clock-owners">
        <el-checkbox v-model="cfg.alerts.auto_assign">自动分配</el-checkbox>
        <label v-for="[key,label] in [['owner','默认负责人'],['supervisor','主管']]" :key="key">{{ label }}
          <el-select v-model="cfg.alerts[key]" :aria-label="label" filterable clearable :value-on-clear="null">
            <el-option v-for="u in cfg.staff" :key="u.id" :value="u.id" :label="u.name+(u.bound?' · 飞书已绑定':' · 未绑定')"/>
          </el-select>
        </label>
      </div>
      <div class="line time-limits" data-area="clock" tabindex="-1">
        <label>严重投诉 <el-input-number v-model="cfg.alerts.severe_hours" :controls="false" :min="1" :max="168"/> 小时</label>
        <label v-for="n in 4" :key="n">{{ ['一星','二星','三星','高星风险'][n-1] }} <el-input-number v-model="cfg.alerts.hours[n-1]" :controls="false" :min="1" :max="168"/> 小时</label>
      </div>
      <div class="line time-limits clock-escalation">
        <label>临期百分比 <el-input-number v-model="cfg.alerts.threshold" :controls="false" :min="1" :max="99"/></label>
        <label>超时重复间隔（小时） <el-input-number v-model="cfg.alerts.repeat" :controls="false" :min="1" :max="48"/></label>
        <label>升级时长（工作小时） <el-input-number v-model="cfg.alerts.escalation_hours" :controls="false" :min="1" :max="720"/></label>
      </div>
      <el-form-item label="北京时间工作日历">
        <el-switch :model-value="!!cfg.alerts.calendar" active-text="按工作时段" inactive-text="连续计时"
          @change="on=>cfg.alerts.calendar=on?{days:[1,2,3,4,5],slots:[['09:00','18:00']],holidays:[],extra:[]}:null"/>
      </el-form-item>
      <template v-if="cfg.alerts.calendar">
        <el-checkbox-group v-model="cfg.alerts.calendar.days"><el-checkbox v-for="n in 7" :key="n" :value="n">周{{'一二三四五六日'[n-1]}}</el-checkbox></el-checkbox-group>
        <div class="line" v-for="(slot,i) in cfg.alerts.calendar.slots" :key="i">
          <el-time-picker v-model="cfg.alerts.calendar.slots[i]" is-range format="HH:mm" value-format="HH:mm" :clearable="false"/>
          <el-button :disabled="cfg.alerts.calendar.slots.length===1" @click="cfg.alerts.calendar.slots.splice(i,1)">移除时段</el-button>
        </div>
        <el-button :disabled="cfg.alerts.calendar.slots.length>=12" @click="cfg.alerts.calendar.slots.push(['18:00','20:00'])">增加时段</el-button>
        <el-form-item v-for="key in ['holidays','extra']" :key="key" :label="key==='holidays'?'节假日':'调休上班'">
          <el-date-picker type="dates" value-format="YYYY-MM-DD" :model-value="cfg.alerts.calendar[key]" @update:model-value="v=>cfg.alerts.calendar[key]=v || []"/>
        </el-form-item>
      </template>

      </template>
      <p v-if="!navigate || area==='clock'">新案从首次同步入库起按店铺工作日历计时，存量案件保留原截止时间。历史回补不触发通知。关闭通知仍保留低星跟进。</p>
      <template v-if="!navigate || area==='notice'">
      <p>飞书连接、身份绑定和通知规则由<a v-if="cfg.manage_feishu" href="/integrations/feishu?tab=notification" target="_blank" rel="noopener">飞书协同</a><span v-else>飞书管理员</span>维护。此处仅预览，不创建消息或重试任务。</p>
      <p>群通知待核实机器人授权与成员范围，暂不可用。未取得已发消息标识，原卡片更新不可用，处理状态以本页为准。</p>
      </template>
    </template>
    <details v-if="(navigate && ['reply','clock','alerts'].includes(area)) || (!navigate && tab!=='templates')" :open="!navigate || area==='clock' || !!trial" class="trial-panel">
      <summary>评价试算与预警预览</summary>
      <p>首次同步时间（北京时间）<el-date-picker v-model="trialStart" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="留空使用当前时间"/></p>
      <p v-if="trial?.clock">首次同步 {{stamp(trial.clock.start)}} · 临期 {{stamp(trial.clock.warning)}} · 截止 {{stamp(trial.clock.due)}} · 超时升级 {{stamp(trial.clock.escalation)}}</p>
      <div class="line"><el-input-number v-model="stars" :min="1" :max="5"/> 星
        <el-input v-model="sample" placeholder="输入试算评价"/><el-button @click="submit(true)">规则试算与最近 120 条预览</el-button></div>
      <details v-if="trial?.batch" open>
        <summary>最近 {{trial.batch.rows.length}} 条有效评价 · 自动规则命中 {{trial.batch.hits}} 条 · 拦截 {{trial.batch.rows.length-trial.batch.hits}} 条</summary>
        <p>按当前草稿模拟评价发表时的规则，仅预览，不补发。</p>
        <div style="max-height:300px;overflow:auto">
          <p v-for="r in trial.batch.rows" :key="r.id">#{{r.id}} · {{stamp(r.posted)}} · {{r.stars}} 星 · {{r.reason || (r.template+' · '+r.content)}}</p>
        </div>
      </details>
      <p v-if="trial?.trace">{{trial.trace.template ? '命中模板 '+trial.trace.template+' · 优先级 '+trial.trace.priority : trial.trace.reason}}</p>
      <p v-if="trial">{{levels[trial.level] || '无风险'}} · {{trial.reasons.join('、')}} · {{trial.owner || '待分配'}} · {{trial.hours ? trial.hours+' 小时' : '无时限'}} · {{({manual:'转人工',auto:'命中自动规则，已禁发',confirm:'需确认',skip:'不可回复'})[trial.mode]}} · {{trial.suggestion}}</p>
      <p v-for="r in trial?.routes" :key="r.channel+(r.id || r.name)">{{r.name}} · {{r.role}} · {{r.channel}} · {{r.reason}}</p>
    </details>
    <div v-if="!navigate || (tab!=='alerts' && !globalMode)" class="line"><template v-if="!navigate"><el-button type="primary" :disabled="globalMode && !changedSections.length && !deliveryDirty" @click="submit(false)">{{globalMode?'确认全局变更':'保存配置'}}</el-button><el-button @click="reload">重新加载</el-button></template>
      <template v-if="tab!=='alerts' && !globalMode">
        <el-select v-model="target" placeholder="复制到店铺" @change="copy=null"><el-option v-for="s in stores.filter(s=>s.manage && s.id!==store.id && s.platform!=='tiktok')" :key="s.id" :value="s.id" :label="s.name"/></el-select>
        <el-button :disabled="!target" @click="plan">复制预览</el-button>
      </template>
    </div>

    <article v-if="copy">
      <template v-if="copy.rules">追加 {{copy.items.length}} 条停用规则。缺少启用模板 {{copy.missing.map(r=>r.template).join('、') || '无'}}</template>
      <template v-else><p v-for="t in copy.templates" :key="t.name">{{t.name}} · {{t.conflict?'同名跳过':'以停用状态追加'}}</p></template>
      <el-button :disabled="!!copy.missing.length" @click="applyCopy">确认复制</el-button>
    </article>
  </el-form>
  <ReviewFormula v-if="navigate && area!=='base'"/>
</section>
<slot v-else name="scope"/>
</template>
<style scoped>
.settings{padding:17px 19px 18px;background:#fff;border:1px solid #e1e8f2;border-radius:8px;color:#273956;font:13px/1.55 "Microsoft YaHei UI","Microsoft YaHei",sans-serif}
.settings header{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.settings header strong{font-size:16px}
.settings header :deep(.el-button){font:inherit;border-color:#d3dfef;margin:0;height:32px;padding:0 10px}
.settings header :deep(.el-button--primary){border-color:transparent}
.trial-panel summary,.settings fieldset summary{cursor:pointer}
.rc.settings nav{gap:18px;border-bottom:1px solid #e1e8f2;padding:0;margin:13px 0}
.settings nav button:not(.el-button){background:none;color:inherit;border:0;border-bottom:3px solid transparent;font:inherit;font-weight:400;cursor:pointer;height:39px;padding:8px 1px}
.settings nav button[aria-pressed=true]{font-weight:600;color:#285be7;border-color:currentColor}
.source-note{background:#eef5ff;color:#25529c;padding:9px 12px;margin-bottom:13px;border-radius:5px}
.ratings{display:flex;gap:13px 22px;flex-wrap:wrap;margin:13px 0}
.ratings b{width:100%;font-size:14px}
.ratings select{font:inherit;border:1px solid #d7dfeb;border-radius:4px;height:32px;width:70px;margin-left:12px;background:white;padding:0 10px;color:inherit}
.sync-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr));gap:12px;margin-bottom:13px}
.sync-grid>div{padding:14px;background:#f7f9fd;border:1px solid #e1e8f2;border-radius:6px}

.rc nav{display:flex;flex-wrap:wrap;gap:6px;padding:8px 0}
.rc nav .el-button{margin:0;white-space:normal;height:auto}
.rc article{padding:16px;border:1px solid #dae3ed;border-radius:10px;margin:14px 0}
.line{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:14px 0}
.line .el-input,.line .el-select{width:220px}
blockquote{white-space:pre-wrap;margin:12px 0;color:#526984}

.settings fieldset{min-width:0;margin:10px 0;padding:0;border:0}
.settings legend{font-weight:600;margin-bottom:8px}
.topic-line,.event-line,.route-line,.risk-words,.report-settings{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:0 0 10px}
.topic-line b,.event-line b,.route-line b{width:140px}
.topic-line :deep(.el-input),.risk-words :deep(.el-form-item){flex:1;min-width:170px}
.topic-line :deep(.el-select){width:112px}
.event-line,.time-limits,.report-settings{background:#f7f9fd;border:1px solid #e1e8f2;border-radius:6px;padding:7px 14px}
.event-line label{display:flex;align-items:center;gap:9px}
.settings .event-settings{margin:0;display:grid;grid-template-columns:minmax(0,1fr);gap:13px}
.settings .event-settings legend{float:left;font-weight:400;min-height:32px;display:flex;align-items:center;margin:0}
.rc .event-line{min-height:47px;box-sizing:border-box;display:grid;grid-template-columns:148px minmax(0,1fr);gap:14px;align-items:center;padding:12px 14px;border:1px solid #e1e8f2;background:#f8faff;border-radius:6px;margin:0}
.default-aggregate{border:1px solid #d3dfef;background:white;border-radius:4px;padding:5px 12px}
.event-values{display:flex;flex-wrap:wrap;align-items:center;gap:9px}
.event-line>label{display:block}
.event-line>label input{accent-color:#285be7;vertical-align:middle}
.event-values .window,.event-values .minimum{gap:0}
.event-values .window input,.event-values .minimum input{margin-left:4px}
.event-line input[type=number]{width:78px;height:32px;box-sizing:border-box;border:1px solid #d3dfef;border-radius:4px;font:inherit;color:inherit;padding:0 10px}
@media(max-width:1150px){.rc .event-line{grid-template-columns:1fr}}
.event-line :deep(.el-input-number){width:106px}
.time-limits :deep(.el-input-number){width:78px}
.time-limits :deep(.el-form-item),.report-settings :deep(.el-form-item){margin:0}
.route-line :deep(.el-select){width:260px}
.route-line :deep(.el-checkbox){margin-right:12px}
.route-line{border-bottom:1px solid #edf1f7;padding:4px 0;margin:0}

.rc .template-row,.rc .rule-row{padding:10px 14px;margin:10px 0;background:#f7f9fd;border-color:#e1e8f2;border-radius:6px}
.template-grid{display:grid;grid-template-columns:164px 98px 132px minmax(180px,1fr) auto auto auto;align-items:center;gap:10px}
.template-grid :deep(.el-select),.template-grid :deep(.el-input){width:100%}
.template-row details{font-size:12px;color:#526586}
.rule-row .line :deep(.el-select){width:138px}
.rule-row .line :deep(.el-input-number){width:102px}
@media(max-width:1250px){.template-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.template-grid :deep(.el-textarea){grid-column:1/-1}}

.config-tools{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:13px 0}
.config-tools>:first-child{margin-right:auto}
.rc .rule-row{margin:13px 0;padding:0;border:none;background:transparent}
.rc .rule-row .line{margin:0 0 13px}
.rc .rule-row .risk-words :deep(.el-form-item){margin-bottom:0}
.rc .template-row{padding:12px 14px;margin:13px 0}
.template-info[open]{grid-column:1/-1}
.template-info summary{cursor:pointer;color:#285be7}
.template-grid :deep(.el-textarea__inner){min-height:54px}

.sync-grid>div{min-height:250px}
.sync-policy{display:flex;align-items:start;flex-direction:column;gap:13px}
.sync-grid b{font-size:14px}
.sync-policy label{display:flex;gap:10px;align-items:center;flex-wrap:wrap;min-height:32px}
.sync-policy label :deep(.el-select),.sync-policy label :deep(.el-input-number){width:84px}
.platform-info :deep(summary){cursor:pointer;border:1px solid #dce5f1;text-align:center;padding:6px;background:#fff;border-radius:5px}
.platform-info :deep(details[open] summary){color:#285be7}

.clock-owners,.clock-owners label,.time-limits label{display:flex;gap:6px;align-items:center}
.clock-owners{flex-wrap:wrap;margin-bottom:13px}
.clock-owners :deep(.el-select){width:142px}
.time-limits.clock-escalation{background:transparent;padding:0;border:0}
.topics-editor{display:flex;flex-direction:column;gap:13px;color:#172942;font-family:"Microsoft YaHei UI","Microsoft YaHei",Arial,sans-serif}
.topic-tools{line-height:1.55;display:flex;align-items:center;gap:9px}
.topic-tools button{margin-left:auto}
.topic-tools .extra-risk{margin-left:12px;gap:10px}
.topic-tools{flex-wrap:wrap}
.topic-tools>label{display:flex;align-items:center;flex-wrap:wrap;min-width:0}
.topic-tools input{width:310px;max-width:100%}
.topics-editor .topic-line{display:grid;grid-template-columns:174px minmax(0,1fr) 70px 48px;gap:9px;margin:0}
.topics-editor input,.topics-editor select,.topics-editor :deep(.el-button){box-sizing:border-box;border:1px solid #d4deeb;border-radius:5px;font:inherit;color:inherit;height:auto;line-height:1.55;min-height:32px;background:white;padding:5px 10px;min-width:0}
.topics-editor input:disabled,.topics-editor select:disabled{background:#f4f6fa}
@media(max-width:1100px){.topics-editor .topic-line{grid-template-columns:115px minmax(0,1fr) 70px 48px}}
</style>
