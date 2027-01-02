<script setup>
import { Download, Refresh } from '@element-plus/icons-vue'
import ReviewEvidence from './ReviewEvidence.vue'
import ReviewCard from './ReviewCard.vue'
import ReviewCoverage from './ReviewCoverage.vue'
import { ref, computed, watch, onBeforeMount, onMounted, onBeforeUnmount, nextTick, inject } from 'vue'
import { routerKey } from 'vue-router'
import { get,post,date,stamp,beijingMinute,levels,stages,states,kinds,deliveryLabels } from './reviewWorkspace'
import { ElDialog, ElMessageBox, ElMessage } from 'element-plus'
import { downloadApiFile } from '../../api/request'
import ReviewAlerts from './ReviewAlerts.vue'
import ReviewConfig from './ReviewConfig.vue'
import ReviewReport from './ReviewReport.vue'
import ReviewProduct from './ReviewProduct.vue'
import ReviewStats from './ReviewStats.vue'
import ReviewDetail from './ReviewDetail.vue'
import ReviewSync from './ReviewSync.vue'

const tabs={stats:'评价概览',list:'评论列表',products:'商品评价',issues:'差评管理',templates:'评论设置'}
const sections={templates:'回复模板',rules:'自动回复规则',alerts:'差评预警与日历',logs:'操作日志'}
const searchShop=ref(''), showAll=ref(false)
const brands={shopee:'Shopee',lazada:'Lazada',tiktok:'TikTok Shop'}

const replies={open:'待回复',sent:'已回复',failed:'回复异常',blocked:'不可回复',unanswered:'未回复',unknown:'状态未知'}
const tab=ref('stats'), shops=ref([]), selected=ref([]), draft=ref([]), range=ref([date(29),date()])
const query=ref({}), page=ref(1), result=ref(), badge=ref(null), checked=ref([]), table=ref()
const loading=ref(false), error=ref(''), detail=ref(), sync=ref(false), batch=ref(), previous=ref(), alerts=ref(false)
const assigning=ref(), assignee=ref()
function canRecover(row){
  return row.kind==='sync' && row.status==='failed' && selected.value.includes(row.store_id)
    && shops.value.some(s=>s.id===row.store_id && s.manage && s.platform!=='tiktok')
}
async function assignDialog(){
  const n=generation, rows=[...checked.value]
  const groups=await Promise.all([...new Set(rows.map(r=>r.store))].map(async id=>{
    const data=await get({view:'config',store:id})
    const items=rows.filter(r=>r.store===id).map(r=>({id:r.id,version:r.issue.version}))
    return {id,name:shops.value.find(s=>s.id===id).name,staff:data.staff || [],items,owner:null}
  }))
  if(n!==generation || pending.value || !groups.length)return
  const staff=groups[0].staff.filter(u=>groups.every(g=>g.staff.some(candidate=>candidate.id===u.id)))
  assignee.value=null
  assigning.value={staff,groups}
}
async function assign(){
  if(busy.value)return
  busy.value=true
  try{
    const plan=assigning.value
    plan.results=(await Promise.all(plan.groups.map(async g=>{
      try{
        const response=await post(g.id,'assign',{items:g.items,owner:assignee.value || g.owner})
        return response.rows
      }catch{
        return g.items.map(i=>({id:i.id,reason:'未确认成功，请刷新并核对权限与版本'}))
      }
    }))).flat()
    await load(false)
  }finally{busy.value=false}
}
const moreFilterCount=computed(()=>['topic','owner_id','follow','level','owner'].filter(key=>query.value[key]).length)
function setInlineFilter(field,value){
  if(value===undefined)delete query.value[field]
  else query.value[field]=value
  if(field==='metric' && query.value.quick==='risk')delete query.value.quick
  apply()
}
const listStates=Object.entries({unanswered:'未回复',sent:'已回复',auto:'自动回复',manual:'人工回复',open:'待回复',failed:'回复异常',blocked:'不可回复',unknown:'状态未知'})
const inlineFilters=[
  ['stars','评价星级',[5,4,3,2,1].map(n=>[n,'一二三四五'[n-1]+'星'])],
  ['metric','评价类型',[['good','好评'],['neutral','中评'],['low','差评']]],
  ['content','评论内容',[['text','有文字'],['empty','无文字'],['images','有图片'],['videos','有视频']]],
  ['state','回复状态',Object.entries({...replies,manual:'人工回复',auto:'自动回复'})]
]
const offset=ref(0), now=ref(Date.now()), expanded=ref([]), busy=ref(false)
const config=computed(()=>['templates','rules','alerts'].includes(tab.value))
const store=computed(()=>shops.value.find(s=>s.id===selected.value[0]))
const canSetDefaults=ref(false), transport=ref(false)
const allStores=computed(()=>!platform.value && !draft.value.length)
const globalShop=computed(()=>canSetDefaults.value && allStores.value
  ? shops.value.find(s=>s.manage && s.platform!=='tiktok') : null)
const configStore=computed(()=>globalShop.value || (selected.value.length===1?store.value:null))
const currentShops=computed(()=>shops.value.filter(s=>selected.value.includes(s.id)))
const canExport=computed(()=>selected.value.length>0 && currentShops.value.length===selected.value.length &&
  currentShops.value.every(s=>s.can_export===true))
const management=computed(()=>currentShops.value.filter(s=>s.manage && s.platform!=='tiktok').length)
const readonlyReasons=computed(()=>[...new Set(currentShops.value.map(s=>s.readonly_reason).filter(Boolean))].join('、'))
const checkingAccess=ref(false), accessVersion=ref(0)
async function recheckAccess(){
  checkingAccess.value=true
  try{
    if(!await refreshScope())return
    if(!platform.value || groups.value.includes(platform.value)){
      const stillVisible=draft.value.filter(id=>options.value.some(s=>s.id===id))
      if(stillVisible.length!==draft.value.length)notice.value='授权范围已变化，请核对店铺'
      draft.value=stillVisible
    }else{
      platform.value=''
      draft.value=[]
    }
    selected.value=[...scope.value]
    beforeConfig=null
    accessVersion.value++
  }finally{checkingAccess.value=false}
}
const switchLabel=value=>value==null?'继承全局':value?'开启':'关闭'
const deliverySummary=computed(()=>{
  const rows=currentShops.value.filter(s=>s.platform!=='tiktok')
  if(!rows.length)return '当前范围无支持外发的平台'
  const enabled=[]
  for(const [key,label] of Object.entries(deliveryLabels)){
    const count=rows.filter(s=>s.delivery?.[key]).length
    if(count)enabled.push(label+' '+count+'/'+rows.length)
  }
  if(!enabled.length)return '外发关闭 · 买家回复与飞书通知仅可预览'
  return (transport.value?'外发开关已生效':'仅预览 · 外发保护中')+' · 已设置 '+enabled.join('、')
})
function setScopeData(response){
  shops.value=response.stores
  canSetDefaults.value=response.can_set_defaults===true
  transport.value=response.outbound===true
}
let scopeRequest=0
async function refreshScope(){
  const n=++scopeRequest
  try{
    const response=await get({})
    if(n!==scopeRequest)return false
    setScopeData(response)
    return true
  }
  catch{ElMessage.warning('权限及外发状态刷新失败，请重新加载页面')}
}
const productWarnings=['严重投诉','集中差评','持续差评','差评率异常','商品低评分','评分下降','同类质量问题']
const warningFilters=computed(()=>[...new Set([...productWarnings,...(result.value?.anomaly_types || [])])])
const platformOrder=['shopee','tiktok','lazada']
const groups=computed(()=>{
  const values=[...new Set(shops.value.map(s=>s.platform))]
  if(['list','products','issues'].includes(tab.value))values.sort((a,b)=>platformOrder.indexOf(a)-platformOrder.indexOf(b))
  return values
})
const count=computed(()=>result.value?.products?.count ?? result.value?.count ?? 0)
const listPanel=ref(null)
function openReview(id,panel){
  listPanel.value={id,panel}
  detail.value=id
}
watch(detail,id=>{if(id!==listPanel.value?.id)listPanel.value=null})
const nextId=computed(()=>{const rows=result.value?.rows || [];const i=rows.findIndex(r=>r.id===detail.value);return i<0 || tab.value==='logs'?null:rows[i+1]?.id})
const platform=ref(''), multi=ref(false), notice=ref('')
const options=computed(()=>shops.value.filter(s=>!platform.value || s.platform===platform.value))
const scope=computed(()=>draft.value.length ? draft.value : options.value.map(s=>s.id))
const appliedFilters=ref('')
const filters=computed(()=>JSON.stringify([query.value,range.value]))
const pending=computed(()=>scope.value.join()!==selected.value.join() || filters.value!==appliedFilters.value)
const suggestOpen=ref(false), suggestionIndex=ref(-1)
const matchingShops=computed(()=>{
  const term=searchShop.value.trim().toLowerCase()
  if(term)return options.value.filter(s=>[s.code,s.name,s.site].join(' ').toLowerCase().includes(term))
  return options.value
})
const visibleShops=computed(()=>showAll.value || searchShop.value.trim()?matchingShops.value:matchingShops.value.slice(0,10))
function suggest(){
  suggestOpen.value=true
  suggestionIndex.value=-1
}
function selectSuggestion(shop){
  if(!shop)return
  guard(()=>{
    suggestOpen.value=false
    searchShop.value=''
    chooseShop(shop.id)
  })
}
function shopKeys(event){
  if(event.isComposing)return
  if(event.key==='Escape'){suggestOpen.value=false;return}
  if(event.key==='Enter' && suggestOpen.value){
    event.preventDefault()
    selectSuggestion(matchingShops.value[Math.max(0,suggestionIndex.value)])
  }
  if(!['ArrowUp','ArrowDown'].includes(event.key))return
  event.preventDefault()
  if(!suggestOpen.value)suggest()
  const size=matchingShops.value.length
  if(!size)return
  if(suggestionIndex.value<0)suggestionIndex.value=event.key==='ArrowDown'?0:size-1
  else suggestionIndex.value=(suggestionIndex.value+(event.key==='ArrowDown'?1:-1)+size)%size
  nextTick(()=>document.getElementById('review-shop-'+suggestionIndex.value)?.scrollIntoView?.({block:'nearest'}))
}
const editor=ref(),alertEditor=ref()
async function guard(action){
  const current=alertEditor.value || editor.value
  if(current?.busy || checkingAccess.value)return
  if(current?.dirty && !(await current.leave()))return
  action()
}
const router=inject(routerKey,null)
const removeGuard=router?.beforeEach(()=>alertEditor.value?.leave() ?? editor.value?.leave() ?? true)
onBeforeUnmount(()=>removeGuard?.())
function shopLabel(shop){
  const duplicate=shops.value.some(s=>s.id!==shop.id && s.name===shop.name)
  return duplicate || searchShop.value.trim() ? [shop.code,shop.name,shop.site].filter(Boolean).join(' · ') : shop.code || shop.name
}
function chooseShop(id){
  draft.value=id==null?[]:!multi.value?[id]:draft.value.includes(id)?draft.value.filter(v=>v!==id):[...draft.value,id]
  apply()
}
function platformChanged(){
  searchShop.value=''
  showAll.value=false
  const valid=draft.value.filter(id=>options.value.some(s=>s.id===id))
  notice.value=valid.length===draft.value.length?'':'已清除不属于当前平台的店铺'
  draft.value=valid
  const message=notice.value
  apply()
  notice.value=message
}
function reset(){
  draft.value=[]
  platform.value=notice.value=''
  multi.value=showAll.value=false
  searchShop.value=''
  range.value=tab.value==='issues'?[]:[date(29),date()]
  query.value=tab.value==='issues'?{stage:'open',sort:'deadline'}:tab.value==='stats'?{sort:'avg'}:{}
  apply()
}
const hasNextPage=computed(()=>['list','issues'].includes(tab.value) && page.value*30<count.value &&
  result.value?.rows?.at(-1)?.id===detail.value)
async function nextReview(id){
  if(id){detail.value=id;return}
  if(!hasNextPage.value)return
  page.value++
  const current=detail.value
  await load(false)
  if(detail.value===current && result.value?.rows?.length)detail.value=result.value.rows[0].id
}
const issueStages={all:'全部',unassigned:'待分配',working:'跟进中',checking:'待复核',resolved:'已解决',archive:'历史归档'}
const issueShortcuts={all:'全部任务',mine:'我的待办',open:'待处理',soon:'即将超时',late:'已超时',elapsed24:'超时24小时',unassigned:'待分配',revoked:'需重新指派',no_receiver:'无人可通知',resolved:'已解决',archive:'历史归档'}
const activeShortcut=computed(()=>['mine','revoked','no_receiver'].find(k=>query.value[k]) || query.value.stage)
function selectIssue(key){
  const q={stage:key,sort:query.value.sort || 'deadline'}
  if(['mine','revoked','no_receiver'].includes(key)){
    q.stage='open'
    q[key]='1'
  }
  query.value=q
  range.value=[]
  apply()
}
const cohort=computed(()=>result.value?.cohort)
function caseDrill(stage,owner){
  query.value={...query.value,stage,owner_id:owner===null?'none':owner}
  apply()
}
const breakdown=computed(()=>result.value?.reply_counts)
const seeking=ref(false)
async function seekReply(){
  if(seeking.value || pending.value || !detail.value || tab.value!=='list')return
  const current=detail.value,n=generation
  seeking.value=true
  try{
    const target=await get({...listParams(),next_reply:current})
    if(n!==generation || current!==detail.value || pending.value)return
    if(!target.id)return ElMessage.info('当前筛选范围没有下一条待回复评价')
    if(page.value!==target.page){
      page.value=target.page
      await load(false)
      if(generation!==n+1 || current!==detail.value || pending.value)return
    }
    if(result.value?.rows?.some(r=>r.id===target.id))detail.value=target.id
    else ElMessage.warning('列表已变化，请刷新后重试')
  }catch(e){if(n===generation && current===detail.value)ElMessage.error(e.message)}
  finally{seeking.value=false}
}
function listParams(){
  const params={view:tab.value==='products'?'stats':tab.value,stores:selected.value.join(','),page:page.value,...query.value}
  if(tab.value==='products' && !params.sort)params.sort='anomaly'
  if(tab.value==='list' && !params.sort)params.sort='-posted'
  if(range.value?.length)Object.assign(params,{start:range.value[0],end:range.value[1]})
  return params
}
let generation=0, timer
async function load(reset=true){
  const n=++generation
  evidence.value=null
  appliedFilters.value=filters.value
  if(reset)page.value=1
  checked.value=[]
  expanded.value=[]
  table.value?.clearSelection?.()
  batch.value=null
  error.value=''
  result.value=null
  loading.value=false
  if(config.value || !selected.value.length)return
  const params=listParams()
  if(tab.value==='stats')params.overview='1'
  if(tab.value==='list')params.quick_counts='1'
  loading.value=true
  try{
    const data=await get(params)
    if(n!==generation)return
    result.value=data
    if(params.view==='issues' && data.handoff){
      const handoff=result.value.handoff
      if(!selected.value.some(id=>shops.value.some(s=>s.id===id && s.manage)))handoff.missing='无管理权限'
      else if(!handoff.actual)handoff.missing=0
      else if(params.no_receiver==='1')handoff.missing=data.count
      else {
        handoff.missing='…'
        get({...params,page:1,stage:'open',no_receiver:'1'}).then(summary=>{
          if(n===generation)handoff.missing=summary.count
        }).catch(()=>{if(n===generation)handoff.missing='统计失败'})
      }
    }
    if(data.badge!=null)badge.value=data.badge
    if(data.now){offset.value=Date.parse(data.now)-Date.now();now.value=Date.now()+offset.value}
  }catch(e){if(n===generation)error.value=e.message}
  finally{if(n===generation)loading.value=false}
}
let beforeConfig
const center=ref(false), evidence=ref(null)
async function checkReceipt(row){
  let answer
  try{
    answer=await ElMessageBox.prompt('请先到原平台或飞书核对，再登记结果。记录不会更改原始回执或重发。','核查回执 #'+Math.abs(row.id),
      {inputPattern:/^.{1,200}$/,inputErrorMessage:'请填写 1 至 200 字核查结果',confirmButtonText:'登记核查'})
  }catch{return}
  await post(row.store_id,'check-receipt',{id:Math.abs(row.id),kind:row.kind,note:answer.value})
  ElMessage.success('已登记，请在回执核查日志查看')
  await load(false)
}
const restoredArea=ref()
let logOrigin
function closeLogs(){
  if(tab.value!=='logs')return
  const origin=logOrigin
  logOrigin=null
  if(!origin)return change('rules')
  if(origin.selected.some(id=>!shops.value.some(s=>s.id===id))){
    change('rules')
    notice.value='店铺权限已变更，请重新选择范围'
    return
  }
  platform.value=origin.platform
  draft.value=origin.draft
  selected.value=origin.selected
  multi.value=origin.multi
  range.value=origin.range
  searchShop.value=''
  change(origin.tab,origin.query)
  beforeConfig=origin.beforeConfig
  restoredArea.value=origin.area
}
function logHistory(kind){guard(()=>{
  // Keep the drawer's shop scope when leaving single-store settings.
  if(tab.value!=='logs')logOrigin={tab:tab.value,area:editor.value?.area,query:{...query.value},range:range.value?.slice(),
    platform:platform.value,draft:[...draft.value],selected:[...selected.value],multi:multi.value,beforeConfig}
  if(config.value)beforeConfig=null
  change('logs',{kind})
})}
function change(key,criteria){
  restoredArea.value=undefined
  center.value=false
  sync.value=alerts.value=false
  detail.value=assigning.value=null
  if(!config.value && ['templates','rules','alerts'].includes(key)){
    beforeConfig={selected:selected.value,draft:draft.value,platform:platform.value,multi:multi.value}
  }else if(config.value && !['templates','rules','alerts'].includes(key) && beforeConfig){
    selected.value=beforeConfig.selected
    draft.value=beforeConfig.draft
    platform.value=beforeConfig.platform
    multi.value=beforeConfig.multi
    beforeConfig=null
  }
  tab.value=key
  query.value=criteria || (key==='issues'?{stage:'open',sort:'deadline'}:key==='stats'?{sort:'avg'}:{})
  previous.value=null
  if(key==='issues')range.value=[]
  else if(!range.value?.length)range.value=[date(29),date()]
  load()
}
function apply(){
  center.value=false
  const sameScope=selected.value.join()===scope.value.join()
  selected.value=[...scope.value]
  notice.value=''
  assigning.value=detail.value=batch.value=null
  alerts.value=sync.value=false
  if(!sameScope || (!query.value.topic && previous.value?.from!=='products'))previous.value=null
  load()
}
function handoffFilter(key){
  const q={...query.value}
  if(['mine','unassigned','no_receiver','revoked'].includes(key)){
    if(q[key])delete q[key]
    else q[key]='1'
    if(['resolved','all','unassigned'].includes(q.stage))q.stage='open'
  }else q.stage=q.stage===key?'open':key
  query.value=q
  apply()
}
const productScope=computed(()=>query.value.anomalies || (query.value.anomalous==='1'?'异常商品':query.value.group==='unmapped'?'未关联':'全部商品'))
function chooseProductScope(name){
  const q={...query.value}
  delete q.anomalous
  delete q.anomalies
  if(q.group==='unmapped')q.group='spu'
  if(name==='异常商品')q.anomalous='1'
  else if(name==='未关联')q.group='unmapped'
  else if(name!=='全部商品')q.anomalies=name
  query.value=q
  apply()
}
function quickFilter(key){
  const sort=query.value.sort
  query.value=key==='openable'?{state:'open'}:key==='low'?{metric:key}:key?{quick:key}:{}
  if(sort)query.value.sort=sort
  if(['open','late'].includes(key))range.value=[]
  else if(!range.value?.length)range.value=[date(29),date()]
  apply()
}
function changeBound(index,value){
  if(!value){
    if(tab.value!=='products')range.value=[]
    return
  }
  const bounds=range.value?.length?[...range.value]:[value,value]
  bounds[index]=value
  if(bounds[0]>bounds[1])bounds[1-index]=value
  range.value=bounds
}
function dates(n){range.value=n?[date(n-1),date()]:[];apply()}
const productPage=ref(null), reportOpen=ref(false)
const expandedProducts=ref([]),dimension=ref('sku')
function filterProduct(params){
  const {stores,...criteria}=params
  const y=productPage.value.scroll
  productPage.value=null
  drill(criteria,y,stores.split(',').map(Number))
}
const reviewsRoot=ref(null)
function scrollHost(){
  return reviewsRoot.value?.closest('#workspace-content') || document.scrollingElement || document.documentElement
}
function showProduct(key,period,alertLabel){
  const host=scrollHost()
  if(tab.value==='products' && query.value.topic && !period)key={...key,topic:query.value.topic}
  productPage.value={key,alertLabel,stores:key.store_id?String(key.store_id):selected.value.join(','),range:period || [...range.value],scroll:host.scrollTop}
  host.scrollTop=0
}
async function closeProduct(){
  const y=productPage.value.scroll
  productPage.value=null
  await nextTick()
  scrollHost().scrollTop=y
}
function remember(y){
  previous.value={from:tab.value,range:range.value,page:page.value,q:query.value,y,expanded:expandedProducts.value,
    selected:selected.value,draft:draft.value,platform:platform.value,multi:multi.value,parent:previous.value}
}
function topicProducts(topic){
  if(pending.value)return
  remember(scrollHost().scrollTop)
  query.value={topic,group:'platform',sort:'volume'}
  tab.value='products'
  load()
}
function shopProblems(id){
  if(pending.value || !selected.value.includes(id))return
  remember(scrollHost().scrollTop)
  draft.value=[id]
  selected.value=[id]
  query.value={problems:'1',group:'platform',sort:'low'}
  tab.value='products'
  load()
}
function drill(params,y=scrollHost().scrollTop,stores){
  if(tab.value==='products' && query.value.topic)params={topic:query.value.topic,...params}
  remember(y)
  if(stores?.length && stores.every(id=>shops.value.some(s=>s.id===id))){
    if(stores.some(id=>!options.value.some(s=>s.id===id)))platform.value=''
    draft.value=[...stores]
    selected.value=stores
  }
  query.value={...params}
  if(params.start){range.value=[params.start,params.end];delete query.value.start;delete query.value.end}
  tab.value=params.stage?'issues':'list'
  if(params.stage && !params.start)range.value=[]
  load()
}
async function back(){
  const p=previous.value
  tab.value=p.from
  query.value=p.q
  range.value=p.range
  page.value=p.page
  expandedProducts.value=p.expanded || []
  previous.value=p.parent
  selected.value=p.selected
  draft.value=p.draft
  platform.value=p.platform
  multi.value=p.multi
  await load(false)
  await nextTick()
  scrollHost().scrollTop=p.y
}
function remaining(i){
  if(i.state==='resolved')return '已解决'
  const delta=Date.parse(i.due)-now.value, m=Math.floor(Math.abs(delta)/60000)
  if(!delta)return "已到期"
  if(!m)return delta<0?"超时不足1分钟":"剩余不足1分钟"
  return (delta<0?'超时 ':'剩余 ')+Math.floor(m/60)+' 小时 '+m%60+' 分钟'
}
function progress(i){
  if(i.calendar_active || i.state==='resolved')return i.work_progress
  const start=Date.parse(i.started)
  return Math.min(100,Math.max(0,Math.floor(100*(now.value-start)/(Date.parse(i.due)-start))))
}
async function exportCurrent(){
  if(!canExport.value)return
  const n=generation
  const params=new URLSearchParams({view:tab.value==='products'?'stats':tab.value,stores:selected.value.join(','),export:'xlsx'})
  for(const [key,value] of Object.entries(query.value))if(value!=null)params.set(key,value)
  if(range.value?.length){params.set('start',range.value[0]);params.set('end',range.value[1])}
  const name=tabs[tab.value]
  try{
    await ElMessageBox.confirm(name+' · '+selected.value.length+' 家店铺 · '+(range.value?.join(' 至 ') || '不限日期')+' · 当前筛选共 '+count.value+' 条，下载时重新核验权限。','导出 Excel')
  }catch{return}
  if(n!==generation || pending.value || !canExport.value)return
  busy.value=true
  try{
    const response=await downloadApiFile('/api/internal/sales-management/reviews/?'+params.toString(),name+'.xlsx')
    if(!response.success)ElMessage.error(response.message || '导出失败')
  }finally{busy.value=false}
}
async function translateSelected(failedOnly=false){
  const n=generation, rows=checked.value.filter(r=>r.manage && r.platform!=='tiktok' && !r.chinese && r.text?.trim()
    && (!failedOnly || r.translation==='翻译失败'))
  const skipped=checked.value.length-rows.length
  busy.value=true
  try{
    let cached=0,copied=0,unavailable=0,translated=0,failed=0
    for(const id of new Set(rows.map(r=>r.store))){
      if(n!==generation)return
      const result=await post(id,'translate',{ids:rows.filter(r=>r.store===id).map(r=>r.id)})
      cached+=result.cached
      copied+=result.copied
      translated+=result.translated || 0
      failed+=result.failed || 0
      unavailable+=result.unavailable
    }
    if(n!==generation)return
    ElMessage.info('已有译文 '+cached+' 条，复用同店译文 '+copied+' 条，跳过 '+skipped+' 条，新译 '+translated+' 条，未完成 '+unavailable+' 条（其中失败 '+failed+' 条）')
    if(copied || translated || failed)await load(false)
  }finally{busy.value=false}
}
async function preview(recheck=false){
  const n=generation, rows=[...checked.value]
  busy.value=true
  try{
    const items=await Promise.all([...new Set(rows.map(r=>r.store))].map(async id=>{
      const group=rows.filter(r=>r.store===id)
      const reason=!group[0].manage?'只读':group[0].platform==='tiktok'?'接口未核实':''
      const prior=recheck===true?batch.value?.find(item=>item.id===id)?.list:null
      const previous=prior?.some(item=>item.fingerprint)?Object.fromEntries(prior.map(item=>[item.id,item.fingerprint])):undefined
      let list
      try{
        list=reason?group.map(r=>({id:r.id,reason})):(await post(id,'preview',{ids:group.map(r=>r.id),previous})).rows
      }catch{
        list=group.map(r=>({id:r.id,reason:'预览失败，请核对店铺权限或重试',fingerprint:previous?.[r.id]}))
      }
      return {id,shop:group[0].name,list,eligible:list.filter(r=>!r.reason).length}
    }))
    if(n===generation && !pending.value)batch.value=items
  }finally{busy.value=false}
}
// Start the authorized snapshot while Vue mounts the filters and charts.
onBeforeMount(initialize)
onMounted(()=>{
  timer=setInterval(()=>{
    now.value=Date.now()+offset.value
    if(tab.value==='issues' && !loading.value && !pending.value && !checked.value.length && !assigning.value && !document.hidden)load(false)
  },15000)
})
const shopsLoading=ref(false)
async function initialize(){
  if(shopsLoading.value)return
  shopsLoading.value=true
  error.value=''
  try{
    const p=new URLSearchParams(location.search)
    const initial=tab.value==='stats' && !p.has('review') && !platform.value && !draft.value.length
    const snapshot=filters.value
    const response=await get(initial?{initial:'1',start:range.value[0],end:range.value[1]}:{})
    setScopeData(response)
    selected.value=scope.value.slice()
    if(initial && response.overview && tab.value==='stats' && !platform.value && !draft.value.length && filters.value===snapshot){
      appliedFilters.value=snapshot
      result.value=response.overview
      badge.value=response.overview.badge
      return
    }
    if(p.has('review') && p.get('focus')==='product'){
      const source=await get({view:'detail',review:Number(p.get('review'))})
      if(!source.product || !selected.value.includes(source.store))throw Error('当前评价无可访问的商品')
      showProduct({store_id:source.store,product:source.product})
    }else if(p.has('review')){
      tab.value='issues'
      range.value=[]
      detail.value=Number(p.get('review'))
      query.value={stage:'all',review:detail.value}
    }
    await load()
  }catch(e){error.value=shops.value.length?e.message:'店铺列表加载失败，请重试'}
  finally{shopsLoading.value=false}
}
onBeforeUnmount(()=>{generation++;clearInterval(timer)})
</script>

<template>
<ReviewProduct v-if="productPage" :scope="productPage" @filter="filterProduct" @mapped="load(false)" @back="closeProduct"/>
<main v-show="!productPage" ref="reviewsRoot" class="reviews" :class="{compactIssues:tab==='issues',catalog:config || ['list','products','issues'].includes(tab)}">
  <header><h2>评论管理</h2>
    <small v-if="['list','products','issues'].includes(tab)">{{allStores?'全部授权店铺':'已选店铺'}} {{scope.length}} 家 · {{range?.length?(range[0]===date(29) && range[1]===date()?'近30天':range.join(' 至 ')):'不限日期'}}（北京时间）</small><span>{{deliverySummary}}</span>
    <el-button :disabled="pending || !selected.length" @click="reportOpen=true">日报与周报</el-button>
    <el-button v-if="!pending && result?.notification_gaps" type="warning" plain @click="logHistory('delivery')">
      飞书未通知或待核查 {{result.notification_gaps}} 条
    </el-button>
    <el-button :disabled="pending || !selected.length" @click="center=true">飞书预警</el-button>
  </header>
  <el-tabs :model-value="sections[tab]?'templates':tab" @tab-click="pane=>guard(()=>change(pane.paneName==='templates'?'rules':pane.paneName))">
    <el-tab-pane v-for="(name,key) in tabs" :key="key" :name="key" :label="name+(key==='issues' && badge!=null?' · '+badge:'')"/>
  </el-tabs>



  <component :is="tab==='logs'?ElDialog:'div'"
    v-bind="tab==='logs'?{modelValue:true,title:'操作日志与回执',width:'min(1440px,96%)',alignCenter:true,onClose:closeLogs}:{}">
    <div :class="{'log-panel':tab==='logs'}">
  <div v-if="!config" :class="{filters:['list','products','issues'].includes(tab)}">
  <div class="scope-row">
    <span v-if="!['list','products','issues'].includes(tab)">平台</span>
    <button v-for="g in ['',...groups]" :key="g" :data-platform="g" :aria-label="brands[g] || g || '全部平台'" :aria-pressed="platform===g" @click="guard(()=>{platform=g;platformChanged()})">
      <template v-if="brands[g] && ['list','products','issues'].includes(tab)"><i class="brand-mark" :class="g" aria-hidden="true">{{brands[g][0]}}</i>{{brands[g]}}</template>
      <span v-else-if="brands[g]" class="logo-frame" aria-hidden="true"><i :class="g"/></span>
      <span v-else>{{g || '全部'}}</span>
    </button>
  <details v-if="selected.some(id=>shops.some(s=>s.id===id && s.platform==='tiktok'))" class="platform-note">
    <summary>TikTok Shop · 暂不可同步或回复</summary>商品评价接口尚未核实，仅支持查看已有数据。
  </details>
  </div>
    <div v-if="tab==='issues'" class="scope-row">
      <span>快捷筛选</span>
      <button v-for="(label,key) in issueShortcuts" :key="key" :aria-pressed="activeShortcut===key" @click="selectIssue(key)">{{label}}</button>
    </div>
    <div v-if="tab==='list'" class="scope-row shortcuts">
      <span>快捷筛选</span>
      <button v-for="[key,label] in [['','全部评论'],['openable','待回复'],['low','新增差评'],['risk','风险评论'],['open','待处理'],['late','已超时']]"
        :key="key" :aria-pressed="(query.quick || (query.state==='open'?'openable':query.state) || query.metric || '')===key" @click="quickFilter(key)">{{label}}
        <small class="quick-count" v-if="!pending && result?.quick_counts">{{result.quick_counts[key || 'all']}}</small>
      </button>
      <small>待处理和已超时不限日期</small>
    </div>
  <div v-if="tab==='products'" class="scope-row">
    <span>商品筛选</span>
    <button v-for="name in ['全部商品','异常商品','未关联',...warningFilters]" :key="name"
      :aria-pressed="productScope===name" @click="chooseProductScope(name)">{{name}}</button>
  </div>
  <div class="scope-row">
    <span>店铺</span>
    <button :aria-pressed="!draft.length" @click="guard(()=>chooseShop(null))">全部</button>
    <button v-for="s in visibleShops" :key="s.id" :data-shop="s.id" :aria-pressed="draft.includes(s.id)"
      :title="[s.code,s.name,s.site,s.manage?'':'只读'].filter(Boolean).join(' · ')" @click="guard(()=>chooseShop(s.id))">
      <span :class="{'shop-code':s.code && !searchShop && ['list','products','issues'].includes(tab)}">{{s.code && !searchShop && ['list','products','issues'].includes(tab)?s.code:shopLabel(s)}}</span><span v-if="s.code && !searchShop && ['list','products','issues'].includes(tab) && shopLabel(s)!==s.code" class="shop-name">{{shopLabel(s).slice(s.code.length)}}</span>{{s.manage?'':' · 只读'}}
    </button>
    <small v-if="!suggestOpen && shops.length && !visibleShops.length">没有匹配的店铺</small>
    <button v-if="options.length>10 && !searchShop" @click="showAll=!showAll">{{showAll?'收起店铺':'展开全部店铺'}}</button>
    <div class="shop-search">
      <el-input v-model="searchShop" clearable placeholder="搜索店铺编码或名称" role="combobox" aria-autocomplete="list"
        aria-controls="review-shop-options" :aria-expanded="suggestOpen"
        :aria-activedescendant="suggestOpen && suggestionIndex>=0 && matchingShops.length?'review-shop-'+suggestionIndex:undefined"
        @focus="suggest" @input="suggest" @click="suggest" @keydown="shopKeys" @blur="suggestOpen=false"/>
      <div v-if="suggestOpen" id="review-shop-options" role="listbox" class="shop-options" @mousedown.prevent>
        <div v-for="(shop,index) in matchingShops" :id="'review-shop-'+index" :key="shop.id"
          role="option" :aria-selected="draft.includes(shop.id)" :class="{active:index===suggestionIndex}"
          @mouseenter="suggestionIndex=index" @click="selectSuggestion(shop)">
          {{shop.code}}　{{shop.name}}{{shop.manage?'':'（只读）'}} <span>{{shop.site}}</span>
        </div>
        <small v-if="!matchingShops.length">没有匹配的店铺</small>
      </div>
    </div>
    <button :aria-pressed="multi" @click="multi=!multi">{{multi?'退出多选':'多选'}}</button>
  </div>
  <template v-if="['list','issues'].includes(tab)">
    <div v-if="tab==='issues'" class="scope-row">
      <span>处理状态</span>
      <button v-for="(name,key) in issueStages" :key="key" :aria-pressed="(query.status || 'all')===key"
        @click="setInlineFilter('status',key==='all'?undefined:key)">{{name}}</button>
    </div>
    <div v-for="[field,label,values] in (tab==='issues'?inlineFilters.slice(0,1):inlineFilters)" :key="field" class="scope-row">
      <span>{{label}}</span>
      <button :aria-pressed="!query[field] && !(field==='metric' && query.quick==='risk')" @click="setInlineFilter(field)">全部</button>
      <button v-for="[key,name] in (field==='state' && tab==='list'?listStates:values)" :key="key" :aria-pressed="query[field]===key" @click="setInlineFilter(field,key)">{{field==='stars'?key+' 星':name}}</button>
      <button v-if="tab==='list' && field==='metric'" :aria-pressed="query.quick==='risk'" @click="delete query.metric;query.quick='risk';apply()">风险评论</button>
    </div>
  </template>
  <div class="review-tools">
    <strong v-if="['list','products','issues'].includes(tab)" class="advanced-title" title="时间按北京时间显示">高级筛选</strong>
    <details v-if="draft.length && (multi || draft.length>1)" class="shop-summary">
      <summary>已选 {{draft.length}} 家 · 查看明细</summary>
      <div v-for="s in options.filter(s=>draft.includes(s.id))" :key="s.id">
        {{s.code}} · {{s.name}} · {{s.site}} {{s.manage?'':'只读'}}
      </div>
    </details>

    <small v-if="notice">{{notice}}</small>
    <small v-if="pending">尚未查询，仍显示上次结果（{{selected.length===1?store?.name:selected.length+' 家店铺'}}）</small>
    <template v-if="!config">
      <template v-if="['list','products','issues'].includes(tab)">
        <select v-if="tab!=='products'" :value="query.date_field || 'posted'" aria-label="时间口径" @change="query.date_field=$event.target.value">
          <option value="posted">评价时间</option><option value="first_seen">首次同步</option><option v-if="tab==='issues'" value="found">事项新建时间</option>
        </select>
        <span v-else class="date-title" title="北京时间，按买家发表时间统计">评价时间</span>
        <select aria-label="日期范围" :value="range?.length?[1,2,7,30].find(n=>range[0]===date(n-1) && range[1]===date()) || 'custom':0" @change="dates(Number($event.target.value))">
          <option v-if="tab!=='products'" value="0">不限日期</option>
          <option v-for="n in [1,2,7,30]" :key="n" :value="n">{{n===1?'今天':'近'+n+'天'}}</option>
          <option value="custom" disabled>自定义</option>
        </select>
        <input type="date" aria-label="北京时间起日" :value="range?.[0] || ''" @change="changeBound(0,$event.target.value)" @keyup.enter="apply"/>
        至
        <input type="date" aria-label="北京时间止日" :value="range?.[1] || ''" @change="changeBound(1,$event.target.value)" @keyup.enter="apply"/>
      </template>
      <el-date-picker v-else v-model="range" type="daterange" value-format="YYYY-MM-DD" :clearable="!['stats','products'].includes(tab)" range-separator="至" start-placeholder="不限起日" end-placeholder="不限止日"/>
      <el-button v-if="!['list','products','issues'].includes(tab)" v-for="n in [1,2,7,30]" :key="n" @click="dates(n)">{{n===1?'今天':'近 '+n+' 天'}}</el-button>
      <small v-if="!['list','products','issues'].includes(tab)">北京时间</small>

    </template>
    <template v-if="['list','issues'].includes(tab)">
      <details><summary>更多筛选{{moreFilterCount?' ('+moreFilterCount+')':''}}</summary>
        <el-button v-if="tab==='list'" @click="range=[date(1),date(1)];query={metric:'low'};apply()">昨日低星</el-button>
        <el-input v-model="query.topic" clearable placeholder="问题分类全名" @keyup.enter="apply"/>
        <el-input v-model="query.owner_id" clearable placeholder="负责人 ID" @keyup.enter="apply"/>
        <el-select v-if="tab==='list'" v-model="query.follow" clearable placeholder="跟进状态">
          <el-option v-for="key in ['unassigned','working','checking','resolved']" :key="key" :label="stages[key]" :value="key"/>
        </el-select>
      <template v-if="tab==='issues'">
        <el-select v-model="query.level" clearable placeholder="风险等级"><el-option v-for="n in 4" :key="n" :label="levels[n]" :value="n"/></el-select>
        <el-input v-model="query.owner" clearable placeholder="负责人姓名" @keyup.enter="apply"/>
        <el-button @click="selectIssue('late24')">达到升级时限</el-button>
        <el-button :disabled="pending || selected.length!==1" @click="alerts=true">单店预警设置</el-button>
      </template>
      </details>
      <el-input class="search-review" v-model="query.q" clearable placeholder="商品名称 / 编码 / SKU / 订单号 / 评价内容"  @keyup.enter="apply"/>

    </template>
    <template v-if="tab==='products'">
      <el-input class="product-search" v-model="query.product_search" placeholder="商品名称 / 编码 / SKU / 平台商品" clearable @keyup.enter="apply"/>
      <el-select :model-value="query.anomalies?.split(',').filter(Boolean) || []" multiple clearable placeholder="同时命中的异常" @change="v=>{query.anomalies=v.join(',');apply()}">
        <el-option v-for="label in warningFilters" :key="label" :label="label" :value="label"/>
      </el-select>
    </template>
    <template v-if="tab==='logs'">
        <el-select v-model="query.kind" clearable placeholder="操作类型"><el-option v-for="(label,key) in kinds" :key="key" :value="key" :label="label"/></el-select>
        <el-input v-model="query.actor" placeholder="操作人" clearable/><el-input v-model="query.reason" placeholder="失败原因" clearable/>
        <el-select v-model="query.status" clearable placeholder="状态"><el-option v-for="(label,key) in states" :key="key" :value="key" :label="label"/></el-select>
    </template>
    <el-button type="primary" @click="apply">查询</el-button><el-button @click="guard(reset)">重置</el-button>
  </div>

  </div>
  <el-alert v-if="error" type="error" :title="error" :closable="false"/>
  <el-button v-if="error" @click="shops.length?load(false):initialize()">重试</el-button>
  <p v-if="shopsLoading && !shops.length">正在加载店铺…</p>
  <template v-else-if="!selected.length">
    <el-empty v-if="!error" :description="shops.length?'当前平台没有可见店铺':'暂无授权店铺，请联系管理员'"/>
    <el-button v-if="!error && !shops.length" @click="initialize">重新加载店铺</el-button>
  </template>
  <template v-else-if="config">
  <div v-if="!configStore || pending || checkingAccess" class="config-scope">
    <el-select filterable :class="{'global-scope':globalShop}" :model-value="globalShop?0:configStore?.id" placeholder="选择配置范围" @change="id=>guard(()=>{multi=false;platform='';chooseShop(id || null)})">
      <el-option v-if="canSetDefaults" :value="0" label="全局默认"/>
      <el-option v-for="s in shops" :key="s.id" :value="s.id" :label="[s.code,s.name,s.manage?'':'只读'].filter(Boolean).join(' · ')"/>
    </el-select>
    <span>可管理 {{management}} / {{currentShops.length}} 家店铺 {{readonlyReasons}}</span>
    <el-button link @click="guard(recheckAccess)">重新核对权限</el-button>
    <el-button @click="logHistory()">操作日志</el-button>
  </div>




    <p v-if="checkingAccess">正在核对权限…</p>
    <ReviewConfig v-else-if="configStore && !pending" ref="editor" :initial-area="restoredArea" navigate @section="key=>change(key)" @history="logHistory"
      :key="[globalShop?'defaults':configStore.id,accessVersion].join(':')" :store="configStore" :defaults-only="!!globalShop"
      :stores="shops" :tab="tab" @saved="refreshScope">
      <template #scope>
  <div class="config-scope">
    <el-select filterable :class="{'global-scope':globalShop}" :model-value="globalShop?0:configStore?.id" placeholder="选择配置范围" @change="id=>guard(()=>{multi=false;platform='';chooseShop(id || null)})">
      <el-option v-if="canSetDefaults" :value="0" label="全局默认"/>
      <el-option v-for="s in shops" :key="s.id" :value="s.id" :label="[s.code,s.name,s.manage?'':'只读'].filter(Boolean).join(' · ')"/>
    </el-select>
    <span>可管理 {{management}} / {{currentShops.length}} 家店铺 {{readonlyReasons}}</span>
    <el-button link @click="guard(recheckAccess)">重新核对权限</el-button>
    <el-button @click="logHistory()">操作日志</el-button>
  </div>
      </template>
    </ReviewConfig>
    <el-empty v-else :description="allStores && !canSetDefaults?'没有全局设置权限，请选择单店查看配置':'请选择单店，或切回全部平台、全部店铺维护全局默认'"/>
  </template>
  <section v-else v-loading="loading">
    <section v-if="tab==='issues' && cohort && !pending">
      <div class="scope-row">
        <b>差评处理完成率 {{cohort.total?(100*cohort.done/cohort.total).toFixed(1)+'%':'—'}}</b>
        <button @click="caseDrill('all')">期间新建 {{cohort.total}}</button>
        <button @click="caseDrill('resolved')">同批完成 {{cohort.done}}</button>
        <button @click="caseDrill('open')">同批在办 {{cohort.total-cohort.done}}</button>
        <button @click="caseDrill('late')">同批超时 {{cohort.late}}</button>
      </div>
      <small>按可管理店铺的事项创建时间归组，排除历史补录。重开仍属原批次，按当前状态和最近周期的工作日历计时。</small>
      <div class="scope-row" v-for="r in cohort.owners" :key="r.issue__owner_id ?? 'none'">
        <b>{{r.issue__owner__full_name || (r.issue__owner_id?'员工':'待分配')}} {{r.issue__owner_id}}</b>
        <button v-for="[key,label,field] in [['resolved','完成','done'],['open','在办','active'],['late','超时','late']]" :key="key"
          :aria-pressed="query.stage===key && query.owner_id===(r.issue__owner_id ?? 'none')" @click="caseDrill(key,r.issue__owner_id)">{{label}} {{r[field]}}</button>
        <small>已完成平均处理 {{r.minutes ?? '—'}} 工作分钟</small>
      </div>
    </section>
    <section v-if="tab==='issues' && result?.handoff" class="handover" aria-label="主管交班">
      <button v-for="key in ['unassigned','soon','late']" :key="key" :aria-pressed="activeShortcut===key" @click="handoffFilter(key)">
        {{issueShortcuts[key]}} <b>{{result.handoff[key]}}</b>
      </button>
      <button :aria-pressed="!!query.no_receiver" @click="handoffFilter('no_receiver')">无人可通知 <b>{{result.handoff.missing}}</b></button>
      <button class="late-day" :aria-pressed="query.stage==='elapsed24'" @click="handoffFilter('elapsed24')">超时 24 小时 {{result.handoff.elapsed24}}</button>
      <small>最早截止 {{beijingMinute(result.handoff.earliest)}}　最久超时 {{Math.floor((result.handoff.oldest || 0)/60)}} 小时（自然时间）</small>
      <details><summary>交班说明</summary>
        全部授权店铺未结案 {{badge}} · 当前筛选 {{count}} · 当前范围不限日期在办工单 {{result.handoff.actual}} · 未建单历史低星 {{result.handoff.legacy}}
        <p>角标含未建单的历史低星，完成率仅统计实际工单。24 小时按自然时间，升级按工作日历。</p>
        <button @click="selectIssue('revoked')">失权需改派 {{result.handoff.revoked}}</button>
        <button @click="selectIssue('late24')">达到升级时限 {{result.handoff.late24}}</button>
        <button v-if="result.handoff.backlog" @click="selectIssue('backlog')">待扫描 {{result.handoff.backlog}} · 最早 {{stamp(result.handoff.waiting_since)}}</button>
      </details>
      <el-button @click="query={date_field:'found',stage:'all'};range=[date(29),date()];apply()">处理完成率与时长</el-button>
    </section>
    <div v-if="query.topic && tab==='products'" class="review-tools">
      <el-tag closable @close="delete query.topic;apply()">问题分类 · {{query.topic}}</el-tag>
      <el-button link type="primary" @click="drill({topic:query.topic})">查看分类原评与跟进</el-button>
    </div>
    <div v-if="previous" class="review-tools"><el-button @click="back">返回原统计</el-button>统计明细 · {{query.metric || replies[query.state] || query.sku || query.product || query.spu || (query.problems?'差评或异常商品':'当前范围')}}</div>
    <section v-if="tab==='issues'" class="result-head">
      <h3>差评跟进 <strong>{{pending?'—':count}}</strong></h3>
      <select class="list-sort" aria-label="差评排序" :value="query.sort || 'deadline'" @change="query.sort=$event.target.value;apply()">
        <option value="deadline">最早截止</option><option value="-posted">最新评价</option><option value="stars">低星优先</option>
      </select>
      <span class="spacer"></span>
      <el-button @click="center=true">预警记录</el-button>
      <el-button @click="logHistory('issue')">操作记录</el-button>
      <el-button :icon="Download" :disabled="pending || busy || loading || !count || !canExport" @click="exportCurrent">导出 Excel</el-button>
      <el-button :icon="Refresh" type="primary" :disabled="pending || !currentShops.some(s=>s.manage && s.platform!=='tiktok')" @click="sync=true">同步评论</el-button>
    </section>
    <section v-if="['list','products'].includes(tab)" class="result-head" :class="{'products-head':tab==='products'}">
      <h3>{{tab==='list'?'评价记录':'商品评价　共'}} <strong>{{pending?'—':count}}</strong></h3>
      <small v-if="tab==='products'">个商品组</small>
  <div v-if="tab==='list' && breakdown && !pending" class="scope-row reply-summary">
    <button :aria-pressed="query.state==='open'" @click="query.state=query.state==='open'?'':'open';apply()">待回复 {{breakdown.open}}</button>
    <b>评论回复率 {{breakdown.denominator?(100*breakdown.sent/breakdown.denominator).toFixed(1)+'%':'—'}}</b>
    <details><summary>{{breakdown.sent}} / {{breakdown.denominator}} · 统计口径</summary>已回复 ÷ 可回复或已回复，统计不受回复状态筛选影响
    <button v-for="[key,label] in [['sent','已回复'],['reply_base','可回复或已回复'],['open','待回复'],['restricted','受限'],['unknown','状态未知']]"
      :key="key" :data-state="key" :aria-pressed="query.state===key" @click="query.state=query.state===key?'':key;apply()">
      {{label}} {{breakdown[key==='reply_base'?'denominator':key]}}
    </button>
    </details>
  </div>

      <select v-if="tab==='list'" class="list-sort" aria-label="评论排序" :value="query.sort || '-posted'" @change="query.sort=$event.target.value;apply()">
        <option value="-posted">最新评价</option><option value="stars">低星优先</option><option value="deadline">最早截止</option>
      </select>
      <span class="spacer"></span>
      <template v-if="tab==='products'">
        <el-select aria-label="商品分组" :model-value="query.group || 'spu'" @change="value=>{query.group=value;apply()}">
          <el-option v-for="[value,label] in [['spu','内部 SPU'],['sku','内部 SKU'],['platform','平台商品'],['unmapped','未关联']]" :key="value" :value="value" :label="label"/>
        </el-select>
        <el-select aria-label="商品排序" v-model="query.sort" placeholder="异常优先" clearable @change="apply">
          <el-option v-for="[value,label] in [['anomaly','异常优先'],['avg','低评分优先'],['low','低星数优先'],['rate','差评率优先'],['volume','评价数优先']]" :key="value" :value="value" :label="label"/>
        </el-select>
        <el-select aria-label="展开方式" v-model="dimension">
          <el-option value="sku" label="展开 SKU"/><el-option value="product" label="展开平台商品"/><el-option value="shop" label="展开店铺"/>
        </el-select>
      </template>
      <el-button v-if="tab==='list'" :disabled="pending" @click="result?.rows.filter(r=>r.manage && !r.removed_at && !r.issue && r.replied===false && !r.attempt && r.platform!=='tiktok').forEach(r=>table.toggleRowSelection(r,true))">选择可操作项</el-button>
    <el-button :icon="Download" :disabled="pending || busy || loading || !count || !canExport" :title="canExport?'':'部分店铺未获评论导出权限'" @click="exportCurrent">导出 Excel</el-button>
    <el-button v-if="tab==='list'" :icon="Refresh" type="primary" :disabled="pending || !shops.some(s=>selected.includes(s.id) && s.manage && s.platform!=='tiktok')" @click="sync=true">同步评论</el-button>
    </section>
    <div v-if="['list','issues'].includes(tab) && checked.length" class="review-tools">
      <template v-if="checked.length">本页已选 {{checked.length}} 条，翻页或切店清空
        <el-button link @click="table.clearSelection()">取消选择</el-button>
      </template>
      <el-button :disabled="pending" v-if="tab==='issues' && checked.length" @click="assignDialog">批量指派</el-button>

      <el-button v-if="tab==='list' && checked.length" :disabled="pending" :loading="busy" @click="translateSelected()">批量补译（优先复用同店缓存）</el-button>
      <el-button v-if="tab==='list' && checked.some(r=>r.translation==='翻译失败')" :disabled="pending || busy" @click="translateSelected(true)">仅重试失败项</el-button>
      <el-button :disabled="pending" v-if="checked.length" :loading="busy" @click="preview">批量回复预览（{{checked.length}}）</el-button>
    </div>
    <template v-if="['stats','products'].includes(tab)">
      <ReviewStats v-if="tab==='stats'?result?.trend:result?.products" :products-only="tab==='products'" :expanded-keys="expandedProducts" :dimension="dimension" @expand="keys=>expandedProducts=keys" @history="logHistory('product_alert')" :data="result" @drill="drill" @topic-products="topicProducts" @problems="shopProblems" @product="showProduct"/>
    </template>
    <template v-else-if="tab==='logs'">
      <el-table max-height="48vh" :data="result?.rows || []">
        <el-table-column type="expand"><template #default="{row}"><ReviewCoverage v-if="row.kind==='sync'" :data="row.data"/><p>结束 {{stamp(row.finished)}} · 周期 {{row.cycle || '—'}}</p><template v-if="row.kind==='alert' && row.status==='preview'">
          <p>{{row.data.channel}} · {{row.data.role}} {{row.data.name}} · {{row.data.reason}}</p>
          <ReviewCard v-if="row.data.card" :history="row.data.card"/>
          <p v-else>未提供历史快照，当前预览仅反映当前状态。</p>
        </template>
        <template v-else-if="row.kind==='config' && row.action?.includes('外发') && row.data.changed">
          <p v-for="key in row.data.changed" :key="key">{{deliveryLabels[key]}} · {{switchLabel(row.data.before[key])}} → {{switchLabel(row.data.after[key])}}</p>
        </template>
        <template v-else-if="row.kind==='config' && row.data.diff">
          <p>版本 {{row.data.version}} · 修改前 → 修改后</p>
          <p v-for="(values,field) in row.data.diff" :key="field">{{field}} · {{values[0] ?? '未设置'}} → {{values[1] ?? '未设置'}}</p>
        </template>
        <p v-else-if="row.kind==='translation' && row.data.cached!=null">已有 {{row.data.cached}} · 复用 {{row.data.copied}} · 无可用译文 {{row.data.unavailable}} · {{row.data.translated==null?'未调用外部服务':'新译 '+row.data.translated+' · 失败 '+row.data.failed}}</p>
        <template v-else><p v-for="(v,k) in row.data" :key="k">{{k}} · {{v}}</p></template></template></el-table-column>
        <el-table-column label="开始时间" min-width="170"><template #default="{row}">{{stamp(row.created)}}</template></el-table-column>
        <el-table-column prop="store" label="店铺"/><el-table-column prop="actor" label="操作人"/><el-table-column prop="action" label="事件"/>
        <el-table-column label="结果"><template #default="{row}">{{row.kind==='delivery' && row.status==='sent'?'已投递':states[row.status] || row.status}} {{row.data.reason}}
          <span v-if="row.checked">已核查 · {{row.checked}}</span>
          <el-button v-else-if="row.status==='unknown' && ['delivery','reply'].includes(row.kind) && shops.some(s=>s.id===row.store_id && s.manage)" link type="primary" @click="checkReceipt(row)">核查回执 #{{Math.abs(row.id)}}</el-button>
          <template v-if="row.kind==='product_alert' && row.data.product">
            {{row.data.product}} {{row.data.topic}} · {{row.finished?'已恢复':'仍命中'}}
            <span v-if="row.data.count"> · {{row.data.count}} 条</span>
            <span v-if="row.data.samples"> · 样本 {{row.data.samples}}</span>
            <span v-if="row.data.source"> · {{row.data.source}} {{(row.data.official ?? row.data.points/row.data.samples).toFixed(2)}}</span>
            <small v-for="(route,i) in row.data.routes" :key="i">{{route.channel}} · {{route.role}} · {{route.name}} · {{route.reason}}</small>
            <el-button link type="primary" :disabled="pending" @click="evidence=row.id">命中依据与原评</el-button>
            <span v-if="row.data.drop"> · 下降 {{row.data.drop.toFixed(2)}}</span>
          </template></template></el-table-column>
        <el-table-column label="操作"><template #default="{row}"><el-button v-if="row.review" link @click="detail=row.review">原评价</el-button>
          <el-button v-if="canRecover(row)" link @click="sync=row">恢复此店</el-button>
        </template></el-table-column>
      </el-table>
    </template>
    <el-table v-else class="review-grid" ref="table" :data="result?.rows || []" row-key="id" empty-text="当前范围没有评价" @selection-change="rows=>checked=rows">
      <el-table-column type="selection" width="70" :selectable="r=>tab==='list' || (r.manage && !!r.issue && r.issue.state!=='resolved')"/>
      <el-table-column label="商品信息" min-width="275">
        <template #default="{row:r}">
            <div class="cell-product">
              <el-image v-if="r.picture" :src="r.picture" fit="contain" :preview-src-list="[r.picture]" preview-teleported/>
              <div>
                <button class="review-title" :title="r.title || r.product" :disabled="pending || !r.product" @click="showProduct({store_id:r.store,product:r.product})">{{r.title || r.product || r.sku}}</button>
                <small>{{r.sku || '未知规格'}}{{r.variant?' · '+r.variant:''}}</small>
              </div>
            </div>
            <button class="order-link" @click="openReview(r.id,'订单')">订单与售后</button>
        </template>
      </el-table-column>
      <el-table-column label="买家评价 / 中文翻译" min-width="511">
        <template #default="{row:r}">
            <div class="review-grade">
              <span class="stars" :aria-label="r.stars+' 星'">{{'★'.repeat(r.stars)}}<span>{{'★'.repeat(Math.max(0,5-r.stars))}}</span></span>
              <span v-if="r.issue" class="review-tag alert" :title="levels[r.issue.level]">{{r.issue.reasons?.includes('严重投诉')?'严重投诉':'风险评论'}}</span>
              <small v-if="r.imported_history">历史导入</small><small v-if="r.removed_at">平台已删除</small>
              <small>#{{r.id}}</small>
            </div>
            <p class="review-text">{{r.text.length>150 && !expanded.includes(r.id)?r.text.slice(0,140)+'…':r.text || '仅评分，无文字'}} <button v-if="r.text.length>150" @click="expanded=expanded.includes(r.id)?expanded.filter(i=>i!==r.id):[...expanded,r.id]">{{expanded.includes(r.id)?'收起':'展开全文'}}</button></p>
            <p v-if="r.chinese" class="review-text translated">{{r.chinese}}</p>
            <button v-else-if="r.text" class="translation-link" @click="detail=r.id">{{r.translation || '查看译文'}}</button>
            <div v-if="r.images?.length || r.videos?.length || r.topics?.length" class="row-media">
              <el-image v-for="(src,i) in r.images" :key="src" :src="src" :preview-src-list="r.images" :initial-index="i" preview-teleported fit="contain"><template #error>失效</template></el-image>
              <button v-if="r.videos?.length" @click="detail=r.id">▷ 视频</button>
              <span class="review-tag" v-for="topic in r.topics" :key="topic">{{topic}}</span>
            </div>
        </template>
      </el-table-column>
      <el-table-column label="店铺 / 评价时间" min-width="192">
        <template #default="{row:r}">
          <b :title="r.name">{{r.store_code || r.name}}</b> {{r.manage?'':'只读'}}
          <small>{{brands[r.platform] || r.platform}} · {{r.site}}</small>
          <small :title="'首次同步 '+stamp(r.first_seen_at)">{{beijingMinute(r.posted)}}</small>
        </template>
      </el-table-column>
      <el-table-column :label="tab==='list'?'回复及处理状态':'回复与处理状态'" min-width="219">
        <template #default="{row:r}">
          <div class="reply-label">
          <span class="review-tag" :class="{sent:r.replied}" :title="r.reply_reason || r.response || r.reply_state">{{r.reply_method || (r.reply_state==='待回复'?'未回复':r.reply_state)}}</span>
          <details v-if="tab==='issues' && r.issue" class="case-info">
            <summary>{{levels[r.issue.level]}} · {{r.issue.historical?'历史归档':'时限'}}</summary>
            <small>截止 {{beijingMinute(r.issue.due)}}</small>
            <el-button link @click="openReview(r.id,'历史')">查看记录{{r.response?'与回复内容':''}}</el-button>
            {{r.issue.reasons?.join('、')}} · {{r.issue.owner?(r.issue.bound?'已绑定':'未绑定'):'待分配'}}
            <small>{{r.issue.notes}} 备注 · {{r.issue.notifications}} 条预警预览</small>
            <small v-if="r.issue.calendar_active">倒计时为自然时间，进度按工作时段</small>
          </details>
          </div>
            <div v-if="r.issue">{{r.issue.state==='working' && !r.issue.owner_name?'待分配':stages[r.issue.state]}} {{r.issue.owner_name}}
              <small v-if="r.issue.state!=='resolved'" :class="{overdue:now>=Date.parse(r.issue.due)}" :title="'截止 '+stamp(r.issue.due)">{{remaining(r.issue)}}</small>
              <small class="owner-missing" v-if="!r.issue.owner && r.issue.state!=='resolved'">负责人通知不可达</small>
            </div>
            <el-button v-if="r.response && tab==='list'" link @click="openReview(r.id,'历史')">查看已回复内容</el-button>

          <el-progress v-if="tab==='issues' && r.issue && r.issue.state!=='resolved'" :percentage="progress(r.issue)" :show-text="false" :stroke-width="3" :color="now>=Date.parse(r.issue.due)?'#bf4539':'#31857e'"/>
        </template>
      </el-table-column>
      <el-table-column label="操作" fixed="right" width="175">
        <template #default="{row}">
          <div v-if="tab==='list'" class="row-actions">
            <el-button type="primary" link @click="openReview(row.id,'回复')">{{row.manage && !row.removed_at && row.platform!=='tiktok' && row.replied===false && !row.attempt?'回复预览':'查看详情'}}</el-button>
            <el-button v-if="row.issue" type="primary" link @click="openReview(row.id,'处理')">{{row.manage?'处理差评':'处理记录'}}</el-button>
            <el-button link @click="openReview(row.id,'历史')">查看历史</el-button>
          </div>
          <div v-else class="row-actions">
            <el-button link type="primary" @click="openReview(row.id,'回复')">查看详情</el-button>
            <el-button link type="primary" @click="openReview(row.id,'处理')">{{row.manage?'处理差评':'处理记录'}}</el-button>
            <el-button link type="primary" @click="openReview(row.id,'订单')">查看订单</el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-if="tab!=='stats' && count" :disabled="pending" v-model:current-page="page" :total="count" :page-size="30" layout="total,prev,pager,next" @current-change="load(false)"/>
  </section>
  </div>
  </component>
  <ReviewAlerts v-if="center" :shops="shops.filter(s=>selected.includes(s.id))" :remaining="remaining" @close="center=false" @history="logHistory"/>
  <ReviewEvidence v-if="evidence" :event="evidence" :stores="selected.join(',')" @close="evidence=null"/>
  <ReviewDetail v-if="detail" :remaining="remaining" :id="detail" :initial-panel="listPanel?.id===detail?listPanel.panel:undefined" :follow-first="tab==='issues'" :next-id="nextId" :has-next-page="hasNextPage" :can-seek-reply="tab==='list' && !pending && !seeking" @seek="seekReply" @close="detail=null" @next="nextReview" @changed="load(false)"/>
  <el-dialog v-model="reportOpen" align-center width="min(1280px,96%)" title="日报与周报 · 仅预览" destroy-on-close>
    <ReviewReport v-if="reportOpen" :shops="shops.filter(s=>selected.includes(s.id))" @product="(key,period)=>{reportOpen=false;showProduct(key,period)}"/>
  </el-dialog>
  <ReviewSync v-if="sync" :stores="shops" :selected="sync===true?selected:[sync.store_id]" :failed="sync===true?undefined:sync" @close="sync=false" @done="load(false)" @logs="logHistory('sync')"/>
  <el-drawer v-model="alerts" :before-close="done=>guard(done)" title="差评预警设置" size="min(800px,100%)" destroy-on-close>
    <ReviewConfig ref="alertEditor" v-if="alerts && store" :store="store" :stores="shops" tab="alerts" @saved="refreshScope"/>
  </el-drawer>
  <el-dialog :model-value="!!assigning" title="批量指派 · 逐条核对版本" @close="assigning=null">
    <template v-if="assigning">
      <el-select v-if="assigning.staff.length" v-model="assignee" placeholder="选择所有目标店铺均有权限的负责人" filterable>
        <el-option v-for="u in assigning.staff" :key="u.id" :value="u.id" :label="u.name"/>
      </el-select>
      <p v-else>没有共同负责人，请按店铺分别选择。</p>
      <p v-for="g in assigning.groups" :key="g.id">{{g.name}} · {{g.items.length}} 条
        <el-select v-if="!assigning.staff.length" v-model="g.owner" filterable placeholder="选择本店负责人">
          <el-option v-for="u in g.staff" :key="u.id" :value="u.id" :label="u.name"/>
        </el-select>
      </p>
      <el-button :disabled="busy || !!assigning.results || (!assignee && assigning.groups.some(g=>!g.owner))" @click="assign">确认指派</el-button>
      <p v-for="r in assigning.results" :key="r.id">#{{r.id}} · {{r.reason || stages[r.state]}}</p>
    </template>
  </el-dialog>
  <el-dialog :model-value="!!batch" title="批量回复预览 · 禁止外发" @close="batch=null">
    <p>选中 {{checked.length}} · 可预览 {{batch?.reduce((n,g)=>n+g.eligible,0)}}</p>
    <section v-for="g in batch" :key="g.id"><b>{{g.shop}} · 可处理 {{g.eligible}} · 排除 {{g.list.length-g.eligible}}</b>
      <p v-for="r in g.list" :key="r.id">#{{r.id}} · {{r.language}} {{r.reason || r.content}}
        <small v-if="!r.reason && r.delay_minutes"> · 延迟 {{r.delay_minutes}} 分钟，仅预览，不会排队</small></p>
    </section>
    <el-button :loading="busy" :disabled="pending" @click="preview(true)">按最新状态复检</el-button>
    <el-button disabled>确认发送</el-button>
  </el-dialog>
</main>
</template>
<style scoped>
.scope-row{position:relative;display:flex;align-items:center;flex-wrap:wrap;gap:4px;padding:1px 0 1px 74px;font-size:13px}
.scope-row:has([data-platform]){border-bottom:1px solid var(--el-border-color-lighter);padding-bottom:6px;margin-bottom:4px}
.review-tools{display:flex;align-items:center;flex-wrap:wrap;gap:4px;margin:3px 0}
.scope-row button[data-shop]{max-width:100%;overflow-wrap:anywhere}
.scope-row>span{position:absolute;top:6px;left:0;font-weight:600;width:72px}
.scope-row button{display:inline-flex;align-items:center;gap:5px;padding:3px 7px;border:0;border-radius:4px;background:transparent;color:inherit;cursor:pointer}
.scope-row button:hover,.scope-row [aria-pressed=true]{background:var(--el-color-primary-light-9);color:var(--el-color-primary)}
.logo-frame{display:block;position:relative;width:106px;height:30px;overflow:hidden}
.logo-frame i{position:absolute;left:50%;top:50%;background:url('../../assets/integration-platforms.png') no-repeat;transform:translate(-50%,-50%) scale(var(--scale))}
.logo-frame .shopee{width:140px;height:45px;background-position:-85px -112px;--scale:.65}
.logo-frame .lazada{width:132px;height:35px;background-position:-89px -208px;--scale:.75}
.logo-frame .tiktok{width:171px;height:32px;background-position:-68px -1019px;--scale:.6}

.shop-search{position:relative;width:min(210px,100%)}
.scope-row button[data-shop]{max-width:145px;white-space:nowrap;overflow:hidden;display:inline-block;text-overflow:ellipsis}
.scope-row button[data-shop]:focus-visible{max-width:100%;white-space:normal}
.scope-row.reply-summary{padding:0}
.platform-note,.reply-summary details{font-size:12px;color:#58708c}
summary{cursor:pointer}
.config-scope{display:flex;align-items:center;flex-wrap:wrap;gap:10px;flex:1;background:white}.config-scope .el-select{width:164px}.config-scope .el-select.global-scope{width:96px}.config-scope span{margin-right:auto}
.handover{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;min-height:68px;margin-top:13px;background:white;border:1px solid #e1e8f2;border-radius:8px;padding:12px 19px}
.handover button:not(.el-button){background:none;border:0;font:inherit;color:inherit;padding:0;cursor:pointer}
.handover button[aria-pressed=true]{color:#285be7}
.handover small,.handover details,.case-info{font-size:12px;color:#708198}
.handover small{margin:auto}
.handover details[open]{flex-basis:100%}
.case-info{line-height:1.55}
.compactIssues .reply-label{display:flex;align-items:center;flex-wrap:wrap;gap:4px}
.compactIssues .case-info[open]{flex-basis:100%}
.compactIssues .case-info summary{cursor:pointer}
.compactIssues .result-head{padding-bottom:14px}
.handover button:not(.el-button){padding:0 6px}
.handover button.late-day{color:#c5433b}

.compactIssues.catalog .review-grid :deep(tr>:is(:nth-child(3),:nth-child(4),:nth-child(5)) .cell){padding-left:8px}
.compactIssues .review-grid :deep(.cell small.overdue){color:#c5433b}
.compactIssues :deep(.el-table td.el-table__cell){padding:5px 0}
.compactIssues .el-image{width:42px;height:36px}
.review-tools :deep(.el-button){padding:5px 8px;height:28px}
.shop-options{position:absolute;top:calc(100% + 4px);right:-38px;z-index:12;width:min(300px,76vw);box-sizing:border-box;max-height:min(184px,32vh);overflow:auto;background:white;border:1px solid #dbe4ed;border-radius:6px;padding:5px;box-shadow:0 8px 20px #162d491c}
.shop-options [role=option]{padding:4px 10px;overflow-wrap:anywhere;cursor:pointer}
.shop-options .active{background:#eef6ff}
.shop-options [aria-selected=true]{color:#1266bb;font-weight:600}
.log-entry{display:flex;justify-content:flex-end}
.log-panel{max-height:78vh;overflow:auto}
.reviews{padding:12px 16px;color:#25384d;background:white;font-size:14px;line-height:1.55}
header{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:8px}
header h2{font-size:21px;margin:0}
header span,small{color:#64778b}
header .el-button{margin-left:0}
header span{margin-right:auto}
.review-tools .el-select{width:126px}
.review-tools .el-input{width:min(205px,100%)}
.review-tools .el-button{margin:0}
.review-tools :deep(.el-date-editor){flex:0 1 250px}
.el-image{width:68px;height:52px;margin:4px 6px 0 0;border-radius:6px;vertical-align:middle}
.el-table p{margin:4px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.reviews :deep(.cell p){margin:3px 0}
.el-image.product-thumb{float:left;width:42px;height:42px;margin:0 6px 2px 0}
.product-thumb + .review-title{max-width:calc(100% - 48px)}
.review-title{max-width:100%;white-space:normal;text-align:left}
.review-title :deep(span){display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere}
.clamp{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.stars{color:#bd7306;letter-spacing:2px}
.el-pagination{justify-content:end;margin-top:16px}
.reviews :deep(.el-tabs__nav-wrap:after){height:1px}
.reviews :deep(.el-table th){background:#f3f6fa;color:#465a70}

.catalog{background:#f3f6fb;padding:0 0 14px;color:#172942;--el-color-primary:#285be7;font:13px/1.55 "Microsoft YaHei UI","Microsoft YaHei",Arial,sans-serif;font-variant-numeric:tabular-nums}
.filters{color:#12325c}
.catalog header{background:white;padding:6px 15px;margin:0}
.catalog h2{font-size:16px}
.catalog :deep(.el-tabs__header){background:white;padding:0 16px;margin-bottom:12px}
.filters,.result-head{background:white;border:1px solid #d6e2f4;border-radius:8px}
.filters{padding:6px 15px 10px;font-size:12px;color:#12325c;--el-border-color:#d4deeb;--el-border-radius-base:5px}
.filters .scope-row{font-size:12px;padding:0 0 0 76px;min-height:30px;align-items:flex-start;gap:3px}
.filters .scope-row>span{top:5px}
.filters .scope-row button[data-shop]:not(:focus-visible){max-width:96px}
.filters .scope-row:has([data-platform]){padding:0;align-items:center;min-height:42px;margin-bottom:5px;gap:18px}
.filters .scope-row [data-platform]{height:41px;border-radius:0;border-bottom:2px solid transparent;padding:0 1px;font-size:13px}
.filters .scope-row [data-platform][aria-pressed=true]{border-bottom-color:#285be7;background:linear-gradient(white,#eff5ff)}
.filters .platform-note{margin-left:auto}
.filters .advanced-title{width:69px;align-self:flex-start;padding-top:5px}
.filters .date-title{display:inline-flex;align-items:center;width:86px;height:29px;border:1px solid #c9d8ef;border-radius:5px;padding:3px 7px}
.filters .review-tools .el-select:nth-of-type(2){width:78px}
.filters .review-tools>.product-search{min-width:180px}
.result-head .list-sort{height:32px;font:inherit;color:inherit;border:1px solid #d4deeb;background:white;border-radius:5px;padding:5px 10px}
.reply-summary{color:#708198}
.reply-summary b{font-weight:400}
.filters .review-tools .search-review{flex:1;min-width:min(220px,100%)}
.filters .review-tools{min-height:31px;--el-border-color:#c9d8ef}
.filters .scope-row .shop-search :deep(.el-input__wrapper){height:29px;min-height:29px}
.filters .scope-row button{font:inherit}
.filters .scope-row button[data-shop]:not(:focus-visible){white-space:nowrap}
.filters [data-shop]:not(:focus-visible) .shop-name{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
.filters [data-shop]:focus-visible .shop-name{white-space:normal}
.filters .scope-row [aria-pressed=true]{font-weight:600;color:#075bef;background:#eaf3ff}
.filters .brand-mark{font:italic bold 11px/16px Arial;width:16px;border-radius:4px;color:white;text-align:center}
.brand-mark.shopee{background:#ee5228}
.brand-mark.lazada{background:#7329ce}
.brand-mark.tiktok{background:#17233a}
.filters .scope-row button[data-platform]{gap:5px;font-size:13px;font-weight:400;padding-top:.5px}
.filters .scope-row button[data-platform]:first-child{font-weight:600}
.shortcuts .quick-count{font-size:11px;color:#586f8b}
.filters .shortcuts button{gap:3px}
.filters .review-tools>details:not([open])>summary{list-style:none;color:#285be7;padding:2px 3px}
.filters .review-tools>select,.filters .review-tools>input{height:29px;background:white;font:inherit;color:inherit;padding:3px 7px;border:1px solid #c9d8ef;border-radius:5px}
.filters .review-tools>select{width:86px}
.filters .review-tools>input{width:119px}
.filters .review-tools>input:focus,.filters .review-tools>select:focus{outline-color:#285be7}
.filters .review-tools>.search-review :deep(.el-input__inner),.filters .review-tools>.product-search :deep(.el-input__inner){font:inherit;padding:0}
.filters .review-tools>.search-review :deep(.el-input__inner::placeholder),.filters .review-tools>.product-search :deep(.el-input__inner::placeholder){color:#757575}
.catalog .review-tools .search-review,.catalog .review-tools .product-search{flex:1}
.catalog .review-tools .el-select:nth-child(3){width:86px}
.catalog .review-tools :deep(.el-input__wrapper){border-radius:5px}
.catalog .review-tools :deep(.el-input__inner){font:inherit;color:#12325c}
.filters .scope-row{border-bottom-color:#e1e8f2}
.filters .review-tools :deep(.el-input__wrapper),.filters .review-tools :deep(.el-select__wrapper){height:29px;min-height:29px;padding:3px 7px}
.filters .review-tools :deep(.el-input__inner::placeholder){color:#757575}
.filters .review-tools :deep(.el-select__placeholder){color:#12325c}
.filters .review-tools>.el-button{margin:0;padding:5px 10px;font-weight:400}
.filters .review-tools>.el-button:not(.el-button--primary){color:#12325c}
.filters .review-tools>details:not([open]){order:1}
.filters .review-tools .el-select{width:86px}
.filters .shop-search{--el-input-border-color:#c9d8ef}
.filters .scope-row .shop-search :deep(.el-input__wrapper){min-height:24px;height:24px;padding:3px 7px}
.filters .review-tools{gap:7px;margin:7px 0 0}
.catalog :is(.filters,.result-head) :deep(.el-button:not(.is-link)),.filters :deep(.el-input__wrapper),.filters :deep(.el-select__wrapper),.filters :deep(.el-date-editor){font-size:12px;min-height:30px;height:30.6px}
.filters .shop-search{width:min(165px,100%);margin-top:.125px}
.filters .shop-options{border-color:#e1e8f2;border-radius:0;right:auto;left:0;top:100%;width:min(220px,65vw);max-height:min(280px,40vh);padding:6px;box-shadow:0 8px 22px #23375b29}
.filters .shop-options [role=option]{padding:3px 7px}
.filters .shop-options [role=option] span{float:right;color:#657991}
.result-head{display:flex;align-items:center;flex-wrap:wrap;gap:7px;margin-top:13px;padding:17px 19px 14px;border-bottom:0;border-radius:8px 8px 0 0}
.result-head .reply-summary{font-size:12px;gap:2px}
.result-head .el-select{width:144px}
.filters .product-search{flex:1;min-width:min(330px,100%)}
.result-head h3{font-size:16px;margin:0}
.catalog .result-head .el-button{margin:0;padding:5px 10px}
.catalog .result-head .el-button :deep(.el-icon){font-size:16px}
.result-head>.el-button:last-child{min-width:92px}
.filters .shortcuts button{padding-right:3px}
.filters .shortcuts .quick-count{font-variant-numeric:tabular-nums}
.filters .shortcuts>small{align-self:center}
.result-head strong{color:#255ccc}
.spacer{flex:1}
.result-head + .review-tools{margin:0;padding:0 18px 8px;background:white}
.catalog :deep(.el-table){font-size:13px;--el-table-header-bg-color:#f5f8fc;--el-table-border-color:#e9eef5}
.catalog :deep(th.el-table__cell){height:42px}
.catalog :deep(th.el-table__cell .cell){font-size:12px;font-weight:500;color:#566982}
.catalog :deep(.el-table td.el-table__cell){padding:11px 0}
.catalog :deep(.cell){font-size:13px;line-height:20px;overflow-wrap:anywhere}
.catalog :deep(.product-metrics td.el-table__cell){height:75px;padding:8px 0}
.catalog :deep(.product-metrics th.el-table__cell){height:41px}
.catalog :deep(.product-metrics tr>:nth-child(2) .cell){padding-left:4px}
.catalog :deep(.product-metrics tr>:nth-child(3) .cell){padding-left:11.4px}
.catalog :deep(.product-metrics tr>:nth-child(4) .cell){padding-left:11px}
.catalog :deep(.product-metrics tr>:is(:nth-child(5),:nth-child(6),:nth-child(8)) .cell){padding-left:10.3px}
.catalog :deep(.product-metrics tr>:nth-child(7) .cell){padding-left:13.6px}
.catalog :deep(.product-metrics tr>:nth-child(9) .cell){padding-left:10.25px}
.catalog :deep(.product-metrics tr>:last-child .cell){padding-left:12.5px}
.catalog :deep(.product-metrics .cell){line-height:1.55;padding:0 10px}
.catalog :deep(.product-metrics .el-button.is-link){padding:2px 0;font-size:13px;font-weight:400;line-height:1.55}
.catalog :deep(.product-metrics .el-table__body td){color:#172942}
.catalog :deep(.product-metrics),.catalog .review-grid{width:calc(100% - 40px)!important;margin-inline:20px}
.catalog .products-head{padding-bottom:14px}
.catalog .products-head .el-select{width:124px}
.catalog .products-head h3{font-size:16px}
.row-actions{display:grid;justify-items:start}
.catalog .review-grid :deep(.cell){color:#172942;line-height:1.55;padding:0 10px}
.review-grid small,.review-grid .order-link{display:block;font-size:12px;color:#708198;line-height:1.55}
.review-grid button:not(.el-button){border:0;background:transparent;font-family:inherit;cursor:pointer;padding:0}
.catalog .review-grid :deep(td.el-table__cell){padding:10.7px 0 11.3px}
.catalog .review-grid :deep(tr>:nth-child(2) .cell){padding-left:10.125px}
.catalog .review-grid :deep(tr>:is(:nth-child(3),:nth-child(4)) .cell){padding-left:9.93px}
.catalog .review-grid :deep(tr>:nth-child(5) .cell){padding-left:9.55px}
.catalog .review-grid :deep(tr>:nth-child(6) .cell){padding-left:9.66px}
.cell-product{display:flex;gap:9px;align-items:center;padding:2px 0;justify-content:center;width:fit-content;min-width:min(155px,100%);max-width:100%}
.cell-product>div{min-width:0}
.cell-product .el-image{width:48px;height:48px;flex:none;margin:0}
.cell-product button.review-title{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere;font-size:13px;line-height:1.55}
.review-grid .order-link{margin-top:13px}
.review-grid .review-grade{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.catalog .review-grid :deep(.cell p.review-text){margin:5px 0;line-height:1.55}
.review-text.translated{color:#486280}
.review-grid .review-tag{display:inline-block;background:#eef4ff;color:#2d5cc3;font-size:12px;border-radius:4px;padding:2px 7px;margin:2px 4px 2px 0}
.review-grid .owner-missing{color:#c67117}
.review-tag.alert{background:#ffefee;color:#d64743}
.review-tag.sent{background:#e8f8f1;color:#23835d}
.review-grid .row-media{display:flex;align-items:center;flex-wrap:wrap}
.row-media:has(.el-image){min-height:45.6px;align-items:flex-end}
.row-media:has(.el-image) .el-image{align-self:flex-start;border-radius:5px}
.row-media .el-image{width:34px;height:34px;margin:2px 3px}
.row-media button,.review-text button,.translation-link{color:#285be7;font-size:13px}
.review-grid .row-media button{padding:2px 3px;line-height:1.55}
.catalog .review-grid .stars{margin:0;font-weight:400}
.review-grid .row-actions .el-button{border:0;font-weight:400;line-height:1.55;padding:2px 3px}
.review-grid button:not(:disabled):hover{text-decoration:underline}
.row-actions .el-button{margin:0;font-size:13px}
.catalog .stars{font-size:16px;color:#ee9a11;letter-spacing:1px;margin-right:8px}
.catalog .stars span{color:#dce3ee}
.catalog .chinese-review small{font-size:13px;color:#486280}
.catalog .review-title{font-weight:600;color:#172942}
@media(max-width:1100px){.filters{padding:6px}.filters .scope-row{padding-left:66px}.filters .shop-options{left:auto;right:0}}
.reviews :deep(.review-preview-mask){background:#10233f60}
</style>
