<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'
import { get, stamp } from './reviewWorkspace'
import ReviewCard from './ReviewCard.vue'

const props=defineProps({shops:Array, remaining:Function})
defineEmits(['history','close'])
const filters={all:'全部',open:'待处理',unassigned:'待分配',soon:'即将超时',late:'已超时',missing:'无人可通知',resolved:'已解决'}
const stage=ref('all'), page=ref(1), data=ref(), card=ref(null), admin=ref(false)
const error=ref(''), loading=ref(false)
let sequence=0, timer
async function filter(key,number=1){
  const n=++sequence
  stage.value=key
  page.value=number
  data.value=card.value=null
  error.value=''
  loading.value=true
  try{
    const condition=key==='missing'?{stage:'open',no_receiver:'1'}:{stage:key}
    const result=await get({view:'issues',stores:props.shops.map(s=>s.id).join(','),page:number,...condition})
    if(n===sequence)data.value=result
  }catch{if(n===sequence)error.value='预警列表不可用，请刷新并核对店铺权限'}
  finally{if(n===sequence)loading.value=false}
}
async function preview(row){
  if(!row.manage || !props.shops.some(s=>s.id===row.store && s.manage))return
  const n=++sequence
  loading.value=true
  error.value=''
  card.value=null
  try{
    const current=await get({view:'detail',review:row.id,stores:String(row.store)})
    if(n!==sequence)return
    if(current.id!==row.id || current.store!==row.store || !current.manage || !current.card)throw Error()
    card.value=current
  }catch{if(n===sequence)error.value='卡片不可用，请刷新并核对负责人和访问权限'}
  finally{if(n===sequence)loading.value=false}
}
onMounted(()=>{
  const shop=props.shops.find(s=>s.manage)
  if(shop)get({view:'config',store:shop.id}).then(r=>{admin.value=!!r.manage_feishu}).catch(()=>{admin.value=false})
  filter('all')
  timer=setInterval(()=>{
    if(document.hidden || loading.value)return
    if(card.value)preview(card.value)
    else filter(stage.value,page.value)
  },30000)
})
onBeforeUnmount(()=>{sequence++;clearInterval(timer)})
</script>

<template>
<el-dialog :model-value="true" title="预警中心" align-center width="min(1360px,96%)" @close="$emit('close')">
  <p>规则试算 · 不发送飞书通知。历史预览不会转成待发消息。</p>
  <div class="actions">
    <a v-if="admin" href="/integrations/feishu?tab=notification" target="_blank" rel="noopener">集成状态</a>
    <span v-else>请联系飞书管理员核对集成状态</span>
    <el-button @click="$emit('history','alert')">历史预览</el-button>
    <el-button @click="$emit('history','product_alert')">商品预警记录</el-button>
  </div>
  <div class="actions">
    <el-select :model-value="stage" aria-label="预警状态" style="width:170px" @change="filter($event)">
      <el-option v-for="(label,key) in filters" :key="key" :value="key" :label="label"/>
    </el-select>
    <span>当前范围 {{shops.length}} 家店 · 不限评价日期</span>
    <el-button :loading="loading" @click="filter(stage,page)">刷新</el-button>
  </div>
  <el-alert v-if="error" :title="error" type="warning" :closable="false"/>
  <template v-if="card">
    <el-button link @click="filter(stage,page)">返回预警列表</el-button>
    <ReviewCard :row="card"/>
  </template>
  <template v-else>
    <el-table max-height="54vh" v-loading="loading" :data="data?.rows || []" empty-text="当前范围暂无匹配的预警">
      <el-table-column label="店铺 / 评价" min-width="135"><template #default="{row}">{{row.name}} #{{row.id}}</template></el-table-column>
      <el-table-column label="商品" min-width="145"><template #default="{row}"><details><summary class="alert-title">{{row.title || row.product}}</summary>{{row.title || row.product}}</details>{{row.stars}} 星</template></el-table-column>
      <el-table-column label="负责人" min-width="108"><template #default="{row}">{{row.issue.owner_name || '待分配'}}</template></el-table-column>
      <el-table-column label="时限（北京）" min-width="165"><template #default="{row}">{{remaining(row.issue)}}<br>{{stamp(row.issue.due)}}</template></el-table-column>
      <el-table-column label="接收检查" min-width="126"><template #default="{row}">
        {{row.issue.state==='resolved'?'已停催':!row.manage?'只读':stage==='missing'?'无人可通知':!row.issue.owner?(row.issue.owner_name || '待分配'):!row.issue.bound?'负责人未绑定':'查看卡片核对'}}
      </template></el-table-column>
      <el-table-column label="操作" width="104"><template #default="{row}">
        <el-button link :disabled="!row.manage" @click="preview(row)">预览卡片</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-if="data?.count>30" :current-page="page" :page-size="30" :total="data.count" layout="total, prev, pager, next" @current-change="filter(stage,$event)"/>
  </template>
</el-dialog>
</template>
<style scoped>
.alert-title{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;cursor:pointer;color:var(--el-color-primary)}
.actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:14px 0}
.actions a{color:#1469ce}
</style>
