<script setup>
import {computed,ref,watch,onBeforeUnmount} from 'vue'
import {get,stamp} from './reviewWorkspace'
import ReviewDetail from './ReviewDetail.vue'
const props=defineProps({event:Number,stores:String})
defineEmits(['close'])
const data=ref(),page=ref(1),error=ref(''),detail=ref()
const reason=computed(()=>{
  const {rule,action,topic}=data.value
  if(!rule)return '旧预览没有规则快照，不能按当前规则还原'
  const v=rule.limits
  return {
    集中差评:(v.burst_hours ?? 24)+' 小时内差评至少 '+v.burst+' 条',
    持续差评:(v.sustained_days ?? 7)+' 天内差评至少 '+v.sustained+' 条',
    差评率异常:(v.rate_days ?? 7)+' 天内至少 '+v.samples+' 条，差评率超过 '+v.percent+'%',
    低评分:'累计评分低于 '+v.score,
    评分下降:'近 '+(v.drop_days ?? 7)+' 天较前一等长期间下降至少 '+v.drop,
    同类投诉:(v.topic_days ?? 7)+' 天内 '+topic+' 至少 '+v.topic+' 条'
  }[action]
})
let sequence=0
async function load(){
  const id=++sequence
  data.value=detail.value=null
  error.value=''
  try{
    const response=await get({view:'evidence',event:props.event,stores:props.stores,page:page.value})
    if(id===sequence)data.value=response
  }catch(e){if(id===sequence)error.value=e.message}
}
watch(()=>[props.event,props.stores],()=>{page.value=1;load()},{immediate:true})
onBeforeUnmount(()=>sequence++)
</script>
<template>
  <el-drawer title="预警依据与原评" :model-value="true" size="min(740px,100%)" append-to-body @close="$emit('close')">
    <p v-if="error" role="alert">{{error}}</p>
    <section v-else-if="data">
      <h3>{{data.action}} · {{data.store_count}} 家授权店铺 · 规则版本 {{data.version ?? '未知'}}</h3>
      <p>{{reason}}</p>
      <template v-if="data.facts">
        <p v-if="data.action==='评分下降' && data.facts.previous && data.facts.samples && data.facts.drop!=null">
          上期 {{data.facts.previous}} 条<span v-if="data.facts.previous_points!=null">，均分 {{(data.facts.previous_points/data.facts.previous).toFixed(2)}}</span>
          · 本期<span v-if="data.rule?.current_start">从 {{stamp(data.rule.current_start)}} 起</span>
          {{data.facts.samples}} 条<span v-if="data.facts.points!=null">，均分 {{(data.facts.points/data.facts.samples).toFixed(2)}}</span>
          · 下降 {{data.facts.drop.toFixed(2)}} 分
        </p>
        <p v-else-if="data.facts.count!=null && data.facts.samples">差评 {{data.facts.count}} / {{data.facts.samples}} 条 · 差评率 {{(100*data.facts.count/data.facts.samples).toFixed(2)}}%</p>
        <p v-else-if="data.facts.samples && data.facts.points!=null">有效样本 {{data.facts.samples}} 条 · 均分 {{(data.facts.points/data.facts.samples).toFixed(2)}}</p>
        <p v-else-if="data.facts.count!=null">命中 {{data.facts.count}} 条</p>
      </template>
      <p v-if="data.rule">{{data.rule.source}} · {{data.rule.start?stamp(data.rule.start):'累计'}} 至 {{stamp(data.rule.end)}} · 北京时间</p>
      <p>{{stamp(data.created)}} 记录 · {{data.finished?stamp(data.finished)+' 结束 · '+data.recovery:'仍命中'}} · 仅预览</p>
      <p v-if="data.rule?.official">官方累计 {{data.rule.official}} 分，采集于 {{stamp(data.rule.collected)}}。平台未提供组成原评。</p>
      <p v-else-if="!data.sample_count">未保存组成样本，无法反查。</p>
      <p v-else>命中时的组成样本共 {{data.sample_count}} 条。打开原评可查看当前内容及变更记录。</p>
      <p v-for="r in data.rows" :key="r.id">
        <el-button link type="primary" @click="detail=r.id">查看原评 #{{r.id}}</el-button>
        {{stamp(r.posted)}} · 触发时 {{r.trigger_stars}} 星 · {{r.removed?'已删除':'当前 '+r.stars+' 星'}}
      </p>
      <el-pagination v-if="data.sample_count>30" v-model:current-page="page" :total="data.sample_count" :page-size="30" layout="prev,pager,next" @current-change="load"/>
    </section>
    <p v-else>正在核对访问权限和样本…</p>
    <ReviewDetail v-if="detail" :id="detail" @close="detail=null" @changed="load"/>
  </el-drawer>
</template>
