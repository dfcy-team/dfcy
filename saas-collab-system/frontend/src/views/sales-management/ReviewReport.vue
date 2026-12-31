<script setup>
import {ref, watch, onBeforeUnmount} from 'vue'
import ReviewDetail from './ReviewDetail.vue'
import {get,stamp} from './reviewWorkspace'
const props=defineProps({shops:Array})
const emit=defineEmits(['product'])
const period=ref('daily'),scope=ref('company'),store=ref(props.shops[0]?.id),data=ref(),error=ref('')
const rate=(n,d)=>d?(100*(n || 0)/d).toFixed(2)+'%':'—'
function change(key){
  const d=data.value
  if(!d.valid || !d.previous.valid)return '—'
  return (100*(d[key]/d.valid-d.previous[key]/d.previous.valid)).toFixed(2)+' 个百分点'
}
const employee=ref(),details=ref(),detail=ref(),page=ref(1),criteria=ref(),loading=ref(false)
const ranking=ref('avg')
function params(){
  const query={view:'report',period:period.value,scope:scope.value}
  if(scope.value==='store')query.stores=String(store.value)
  if(scope.value==='owner' && employee.value)query.employee=employee.value
  return query
}
let revision=0
async function drill(key,value,number=1){
  if(!data.value)return
  const current=++revision
  const filter=['product','incident'].includes(key)?{product:value.product,store_id:value.store_id}
    :key==='store_low'?{store_id:value}:{[key]:value}
  if(number===1)details.value=detail.value=null
  criteria.value={key,value}
  loading.value=true
  page.value=number
  error.value=''
  try{
    const result=await get({...params(),report_start:data.value.start,drill:key,...filter,page:number})
    if(current===revision)details.value=result
  }catch(e){if(current===revision)error.value=e.message}
  finally{if(current===revision)loading.value=false}
}
async function load(){
  const current=++revision
  data.value=detail.value=details.value=null
  loading.value=false
  error.value=''
  try{
    const result=await get(params())
    if(current===revision)data.value=result
  }catch(e){if(current===revision)error.value=e.message}
}
watch([period,scope,store,employee],load,{immediate:true})
onBeforeUnmount(()=>revision++)
</script>
<template>
  <el-radio-group v-model="period"><el-radio-button value="daily">昨日</el-radio-button><el-radio-button value="weekly">上周</el-radio-button></el-radio-group>
  <el-radio-group v-model="scope"><el-radio-button value="company">公司授权范围</el-radio-button><el-radio-button value="store">单店</el-radio-button><el-radio-button value="owner">我负责的跟进</el-radio-button></el-radio-group>
  <el-select v-if="scope==='store'" v-model="store" filterable>
    <el-option v-for="shop in shops" :key="shop.id" :label="shop.code+' · '+shop.name" :value="shop.id"/>
  </el-select>
  <template v-if="scope==='owner'">
    <small>仅计入所选员工当前负责且在授权店铺内的跟进事项。</small>
    <el-select v-if="employee || data?.employees?.length" v-model="employee" clearable filterable placeholder="本人">
      <el-option v-for="r in data?.employees" :key="r.id" :value="r.id" :label="r.name+' #'+r.id"/>
    </el-select>
  </template>
  <el-button @click="load">重新计算</el-button>
  <el-drawer :model-value="!!details" title="报告明细" append-to-body @close="details=null">
    <template v-if="details">
      <p>{{['open','late','incident'].includes(criteria.key)?'当前未结案，不限发表期':data.start+' 至 '+data.end}} · {{details.count}} 条</p>
      <p v-for="r in details.rows" :key="r.id">
        <el-button link @click="detail=r.id">查看原评 #{{r.id}}</el-button> {{r.store__code}} · {{r.product}} · {{r.stars}} 星 · {{stamp(r.posted)}}
      </p>
      <el-pagination :disabled="loading" :current-page="page" :total="details.count" :page-size="30" layout="prev,pager,next" @current-change="n=>drill(criteria.key,criteria.value,n)"/>
    </template>
  </el-drawer>
  <ReviewDetail v-if="detail" :id="detail" @close="detail=null" @changed="load"/>
  <el-alert v-if="error" :title="error" type="error"/>
  <article v-if="data">
    <p>{{data.start}} 至 {{data.end}} · 上期 {{data.prior_start}} 至 {{data.prior_end}} · 北京时间 · 数据截至 {{stamp(data.as_of)}}</p>
    <el-alert v-if="data.silent" title="本范围无新增，汇总静默，独立跟进提醒仍有效" :closable="false"/>
    <details>
      <summary>飞书汇总卡片预览 · {{data.silent?'无新增，静默':'仅预览，不投递'}}</summary>
      <p>{{data.start}} 至 {{data.end}} · 均分 {{data.avg?.toFixed(2) ?? '—'}} · 好评率 {{rate(data.good,data.valid)}} · 差评 {{data.low}} · 在办 {{data.open}}</p>
      <p>主要问题 {{Object.entries(data.topics).sort((a,b)=>b[1]-a[1]).slice(0,3).map(([k,n])=>k+' '+n).join('、') || '无'}}</p>
      <a href="#review-report-full">完整报告</a> · <a href="#review-report-issues">处理异常</a>
    </details>
    <div class="report-columns"><section>
    <h3 id="review-report-full"><el-button link :disabled="!data.total" @click="drill('total')">新增 {{data.total}} 条</el-button> · 平均 {{data.avg?.toFixed(2) ?? '—'}} 分 · 差评 {{data.low}} 条</h3>
    <p>仅统计当前已同步数据，迟到评价重算后可见，不补发。</p>
    <el-button link v-for="p in data.platforms" :key="p.platform" @click="drill('platform',p.platform)">{{p.platform}} · {{p.total}} 条</el-button>
    <p v-for="[key,name] in [['good','好评率'],['low','差评率']]" :key="key">{{name}} {{rate(data[key],data.valid)}} · 上期 {{rate(data.previous[key],data.previous.valid)}} · 变化 {{change(key)}}</p>
    </section>
    <div class="stars"><el-button link v-for="n in 5" :key="n" :disabled="!data.distribution[n]" @click="drill('stars',n)">{{n}} 星 <progress :value="data.distribution[n] || 0" :max="data.valid || 1"/> {{data.distribution[n] || 0}} 条 · {{rate(data.distribution[n],data.valid)}}</el-button></div>
    </div>
    <h3>店铺排名</h3>
    <el-radio-group v-model="ranking"><el-radio-button value="avg">均分</el-radio-button><el-radio-button value="total">评价数</el-radio-button><el-radio-button value="low">差评数</el-radio-button></el-radio-group>
    <p v-for="(s,i) in [...data.shops].sort((a,b)=>b[ranking]-a[ranking] || a.store_id-b.store_id)" :key="s.store_id">{{i+1}} · <el-button link @click="drill('store_id',s.store_id)">{{s.store__code}} · {{s.total}} 条</el-button> · {{s.avg?.toFixed(2)}} 分 · 差评率 {{rate(s.low,s.valid)}}
      <el-button link :disabled="!s.low" @click="drill('store_low',s.store_id)">问题商品原评 {{s.low}}</el-button>
    </p>
    <div class="report-columns">
    <section v-for="[key,label] in [['top_low','差评最多商品前十'],['declines','评分下降最快商品前十']]" :key="key">
      <h3>{{label}}</h3>
      <p v-if="!data[key].length">无符合条件的商品</p>
      <p v-for="p in data[key]" :key="p.store_id+'-'+p.product">
        <el-button link @click="drill('product',p)">{{p.store__code}} · {{p.product}}</el-button>
        <el-button v-if="scope!=='owner'" link @click="emit('product',{store_id:p.store_id,product:p.product},[data.start,data.end])">商品详情</el-button>
        {{p.total}} 条 · {{p.avg.toFixed(2)}} 分 · 差评 {{p.low}} 条 {{rate(p.low,p.valid)}}
        <span v-if="p.prior"> · 上期 {{p.prior_n}} 条 {{p.prior.toFixed(2)}} 分</span>
      </p>
    </section>
    </div>
    <h3>商品问题 · 同评可有多项</h3>
    <el-button link v-for="(n,name) in data.topics" :key="name" @click="drill('topic',name)">{{name}} {{n}}</el-button>
    <h3>不受发表期限制 · <el-button link :disabled="!data.open" @click="drill('open')">全部在办 {{data.open}}</el-button> · <el-button link :disabled="!data.overdue" @click="drill('late')">超时 {{data.overdue}}</el-button></h3>
    <p v-if="data.oldest_minutes!=null">最长超时 {{data.oldest_minutes}} 分钟（自然时间）</p>
    <h3>负责人处理情况</h3>
    <p v-for="r in data.owners" :key="r.issue__owner_id">{{r.issue__owner__full_name || (r.issue__owner_id?'员工':'待分配')}} {{r.issue__owner_id}} · 本期解决 {{r.done}} · 在办 {{r.active}} · 平均处理 {{r.minutes ?? '—'}} 工作分钟</p>
    <h3 id="review-report-issues">异常商品</h3>
    <p v-for="p in data.abnormal" :key="p.store_id+'-'+p.product">店铺 #{{p.store_id}} · {{p.product}} · {{p.labels.join('、')}}
      <el-button link :disabled="!p.pending" @click="drill('incident',p)">在办 {{p.pending}}</el-button>
      <el-button v-if="scope!=='owner'" link @click="emit('product',{store_id:p.store_id,product:p.product},[data.start,data.end])">商品详情</el-button>
    </p>
  </article>
</template>
<style scoped>
.el-radio-group,.el-select{margin:0 12px 12px 0}
article{max-height:62vh;overflow:auto}
.report-columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(380px,100%),1fr));gap:14px}
.report-columns>section,.stars{border:1px solid #dce5ef;border-radius:8px;padding:12px}
.stars{display:grid;align-content:center;justify-items:start;gap:8px}
.stars .el-button{margin:0}
.stars progress{margin:0 10px;width:clamp(70px,13vw,200px);accent-color:#2867ce}
h3{border-top:1px solid #dbe4ed;padding-top:16px}
</style>
