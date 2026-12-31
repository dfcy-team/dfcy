<script setup>
import ReviewCoverage from './ReviewCoverage.vue'
import { ref,onBeforeUnmount,nextTick } from 'vue'
import { get,post,date,states,stamp } from './reviewWorkspace'
const props=defineProps({ stores:Array, selected:Array, failed:Object })
const emit=defineEmits(['close','done','logs'])
const selectedShops=props.stores.filter(s=>props.selected.includes(s.id))
const excluded=selectedShops.filter(s=>!s.manage || s.platform==='tiktok')
const shops=selectedShops.filter(s=>!excluded.includes(s))
const ids=ref(shops.map(s=>s.id))
const dates=props.failed?.data?.window
const localDay=(value,adjust=0)=>new Date(Date.parse(value)+28800000+adjust).toISOString().slice(0,10)
const range=ref(dates?.length?[localDay(dates[0]),localDay(dates[1],-1)]:[date(6),date()])
const history=ref(!!dates?.length), busy=ref(false), jobs=ref([])
let active=true
onBeforeUnmount(()=>active=false)
async function sync(s,index,window,retryId){
  jobs.value[index]={storeId:s.id,shop:s.name,status:'提交中',data:{},window}
  const job=jobs.value[index], start=performance.now()
  try{
    const data=window?{...window}:{reuse_recent:true}
    if(retryId)data.retry=retryId
    const res=await post(s.id,window?'history':'sync',data)
    job.task=res.task
    job.accepted=((performance.now()-start)/1000).toFixed(2)
    job.status=res.state
    job.last=res.reused_at
    while(active && ['queued','running'].includes(job.status)){
      if(performance.now()-start>120000){job.status='仍在处理，请查看记录';break}
      await new Promise(resolve=>setTimeout(resolve,800))
      if(!active)return
      Object.assign(job,await get({view:'task',task:res.task}))
      if(job.data?.started && job.created)job.wait=((Date.parse(job.data.started)-Date.parse(job.created))/1000).toFixed(2)
      if(job.finished && job.data?.started)job.runtime=((Date.parse(job.finished)-Date.parse(job.data.started))/1000).toFixed(2)
    }
  }catch{job.status='结果未知，请查记录'}
  await nextTick()
  job.elapsed=((performance.now()-start)/1000).toFixed(2)
}
async function retry(job){
  const index=jobs.value.indexOf(job)
  const shop=shops.find(s=>s.id===job.storeId)
  if(busy.value || job.status!=='failed' || index<0 || !shop)return
  busy.value=true
  try{
    await sync(shop,index,job.window,job.task)
    if(active)emit('done')
  }finally{busy.value=false}
}
async function run(){
  if(busy.value)return
  jobs.value=[]
  busy.value=true
  const window=history.value?{start:range.value[0],end:range.value[1]}:null
  await Promise.all(shops.filter(s=>ids.value.includes(s.id)).map((shop,index)=>sync(shop,index,window,props.failed?.id)))
  busy.value=false
  if(active)emit('done')
}
</script>
<template>
<el-dialog title="同步评论" :model-value="true" width="min(720px,96%)" @close="emit('close')">
  <div class="sync-scroll">
  <p>已选 {{selectedShops.length}} 家 · 可同步 {{shops.length}} 家 · 不可同步 {{excluded.length}} 家 · 本次同步 {{ids.length}} 家</p>
  <el-select v-model="ids" multiple collapse-tags collapse-tags-tooltip filterable :disabled="busy"><el-option v-for="s in shops" :key="s.id" :label="s.name" :value="s.id"/></el-select>
  <details v-if="excluded.length">
    <summary>查看排除原因（{{excluded.length}}）</summary>
    <p v-for="s in excluded" :key="s.id">{{s.code}} {{s.name}} · {{s.platform==='tiktok'?'平台评价接口未核实':'仅有查看权限'}}，已排除</p>
  </details>
  <p><el-button :disabled="busy" @click="ids=shops.map(s=>s.id)">选中范围内全部可同步店铺</el-button>
  <el-switch v-model="history" :disabled="busy || !!failed" active-text="历史补同步" inactive-text="增量"/></p>
  <el-date-picker v-if="history" v-model="range" type="daterange" value-format="YYYY-MM-DD" :disabled="busy || !!failed" :clearable="false"/>
  <p>补同步限近七个北京时间自然日，受平台可查询范围限制。Lazada 增量五分钟内复用成功结果。</p>
  <article v-for="j in jobs" :key="j.storeId">
    <b>{{j.shop}} · {{states[j.status] || j.status}}</b> {{j.elapsed ? j.elapsed+' 秒' : ''}}
    <p v-if="j.task">记录 #{{j.task}} · 接口返回 {{j.accepted}} 秒
      <span v-if="j.wait"> · 排队 {{j.wait}} 秒</span><span v-if="j.runtime"> · 执行 {{j.runtime}} 秒</span>
    </p>
    <p v-if="j.data.read_ms!=null">读取及规格查询 {{(j.data.read_ms/1000).toFixed(2)}} 秒 · 入库及检测 {{(j.data.save_ms/1000).toFixed(2)}} 秒</p>
    <p v-if="j.window">补同步 {{j.window.start}} 至 {{j.window.end}} · 北京时间</p>
    <el-button v-if="j.status==='failed'" :disabled="busy" @click="retry(j)">仅重试此店</el-button>
    <p>最近成功 {{stamp(j.status==='success'?j.finished:j.last || j.data.last)}} · 读取 {{j.data.read ?? '—'}} · 新增 {{j.data.added ?? '—'}} · 更新 {{j.data.updated ?? '—'}} {{j.data.reason}}</p>
    <ReviewCoverage :data="j.data"/>
    <p v-if="j.data.products!=null">商品 {{j.data.products}} · 分页请求 {{j.data.history_calls}} · 详情请求 {{j.data.detail_calls}} · 限流 {{j.data.limits}} 次</p>
  </article>
  </div>
  <footer>
  <el-button @click="emit('close')">{{busy?'关闭窗口':'取消'}}</el-button>
  <el-button type="primary" :loading="busy" :disabled="!ids.length" @click="run">开始同步</el-button>
  <el-button @click="emit('logs')">查看同步记录</el-button>
  </footer>
</el-dialog>
</template>

<style scoped>
.sync-scroll{max-height:58vh;overflow:auto;padding:0 10px}
details{margin:10px 0;cursor:pointer}
footer{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px;padding-top:12px;border-top:1px solid #dee6ef}
footer .el-button{margin:0}
</style>
