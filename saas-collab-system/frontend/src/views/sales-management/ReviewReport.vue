<script setup>
import {ref, watch, onBeforeUnmount} from 'vue'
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
let revision=0
async function load(){
  const current=++revision
  data.value=null
  error.value=''
  try{
    const params={view:'report',period:period.value,scope:scope.value}
    if(scope.value==='store')params.stores=String(store.value)
    const result=await get(params)
    if(current===revision)data.value=result
  }catch(e){if(current===revision)error.value=e.message}
}
watch([period,scope,store],load,{immediate:true})
onBeforeUnmount(()=>revision++)
</script>
<template>
  <el-radio-group v-model="period"><el-radio-button value="daily">昨日</el-radio-button><el-radio-button value="weekly">上周</el-radio-button></el-radio-group>
  <el-radio-group v-model="scope"><el-radio-button value="company">公司授权范围</el-radio-button><el-radio-button value="store">单店</el-radio-button><el-radio-button value="owner">我负责的跟进</el-radio-button></el-radio-group>
  <el-select v-if="scope==='store'" v-model="store" filterable>
    <el-option v-for="shop in shops" :key="shop.id" :label="shop.code+' · '+shop.name" :value="shop.id"/>
  </el-select>
  <el-button @click="load">重新计算</el-button>
  <el-alert v-if="error" :title="error" type="error"/>
  <article v-if="data">
    <p>{{data.start}} 至 {{data.end}} · 北京时间 · 数据截至 {{stamp(data.as_of)}}</p>
    <el-alert v-if="data.silent" title="本范围无新增，汇总静默，独立跟进提醒仍有效" :closable="false"/>
    <h3>新增 {{data.total}} 条 · 平均 {{data.avg?.toFixed(2) ?? '—'}} 分 · 差评 {{data.low}} 条</h3>
    <p>仅统计当前已同步数据，迟到评价重算后可见，不补发。</p>
    <div class="stars"><span v-for="n in 5" :key="n">{{n}} 星 · {{data.distribution[n] || 0}} 条 · {{rate(data.distribution[n],data.valid)}}</span></div>
    <p v-for="[key,name] in [['good','好评率'],['low','差评率']]" :key="key">{{name}} {{rate(data[key],data.valid)}} · 上期 {{rate(data.previous[key],data.previous.valid)}} · 变化 {{change(key)}}</p>
    <h3>店铺评分排名</h3>
    <p v-for="(s,i) in [...data.shops].reverse()" :key="s.store_id">{{i+1}} · {{s.store__code}} · {{s.total}} 条 · {{s.avg?.toFixed(2)}} 分 · 差评率 {{rate(s.low,s.valid)}}</p>
    <section v-for="[key,label] in [['top_low','差评最多商品前十'],['declines','评分下降最快商品前十']]" :key="key">
      <h3>{{label}}</h3>
      <p v-if="!data[key].length">无符合条件的商品</p>
      <p v-for="p in data[key]" :key="p.store_id+'-'+p.product">
        <el-button link @click="emit('product',{store_id:p.store_id,product:p.product},[data.start,data.end])">{{p.store__code}} · {{p.product}}</el-button>
        {{p.total}} 条 · {{p.avg.toFixed(2)}} 分 · 差评 {{p.low}} 条 {{rate(p.low,p.valid)}}
        <span v-if="p.prior"> · 上期 {{p.prior_n}} 条 {{p.prior.toFixed(2)}} 分</span>
      </p>
    </section>
    <h3>商品问题 · 同评可有多项</h3>
    <el-tag v-for="(n,name) in data.topics" :key="name">{{name}} {{n}}</el-tag>
    <h3>全部在办 {{data.open}} · 超时 {{data.overdue}}</h3>
    <p v-if="data.oldest_minutes!=null">最长超时 {{data.oldest_minutes}} 分钟（自然时间）</p>
    <h3>负责人处理情况</h3>
    <p v-for="r in data.owners" :key="r.issue__owner_id">{{r.issue__owner__full_name || (r.issue__owner_id?'员工':'待分配')}} {{r.issue__owner_id}} · 本期解决 {{r.done}} · 在办 {{r.active}} · 平均处理 {{r.minutes ?? '—'}} 工作分钟</p>
    <h3>异常商品</h3>
    <p v-for="p in data.abnormal" :key="p.store_id+'-'+p.product"><el-button link @click="emit('product',{store_id:p.store_id,product:p.product},[data.start,data.end])">{{p.product}} · {{p.labels.join('、')}}</el-button></p>
  </article>
</template>
<style scoped>
.el-radio-group,.el-select{margin:0 12px 12px 0}
.stars{display:flex;flex-wrap:wrap;gap:14px}
h3{border-top:1px solid #dbe4ed;padding-top:16px}
</style>
