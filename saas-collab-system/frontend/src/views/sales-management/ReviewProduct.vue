<script setup>
import {ref,onMounted,onBeforeUnmount,computed} from 'vue'
import {ElMessageBox,ElMessage} from 'element-plus'
import {get,post,stamp,stages} from './reviewWorkspace'
import ReviewStats from './ReviewStats.vue'
import ReviewEvidence from './ReviewEvidence.vue'
import ReviewDetail from './ReviewDetail.vue'
const props=defineProps({scope:Object})
const emit=defineEmits(['back','mapped','filter'])
const mapping=ref(false)
async function mapSku(row,unlink){
  if(mapping.value)return
  const label=row.shop+' · '+row.product+' · '+row.sku
  let code=''
  try{
    if(!unlink)code=(await ElMessageBox.prompt(label+' 的全部原评将按此内部 SKU 及所属 SPU 统计。','关联评论规格',{
      inputPattern:/\S/,inputErrorMessage:'请输入完整内部 SKU 编码',inputPlaceholder:'内部 SKU 编码'
    })).value.trim()
  }catch{return}
  mapping.value=true
  try{
    const change={product:row.product,sku:row.sku,previous:row.internal || '',code}
    const impact=await post(row.store_id,'mapping',{...change,preview:true})
    const from=row.internal?'SPU '+impact.previous_spu+' / SKU '+row.internal:'未关联'
    const to=unlink?'未关联':'SPU '+impact.spu+' / SKU '+impact.sku
    try{
      await ElMessageBox.confirm(label+'，仅此店铺规格。'+from+' → '+to+'。影响 '+impact.affected+
        ' 条有效评价，跳过 '+impact.skipped+' 条已删除评价。原评保留。','预览关联影响',{confirmButtonText:'确认变更'})
    }catch{return}
    const result=await post(row.store_id,'mapping',{...change,proof:impact.proof})
    ElMessage.success('已重新归集 '+result.affected+' 条评价')
    emit('mapped')
    if(base.spu || base.mapped)emit('back')
    else {data.value=null;await load()}
  }catch(e){ElMessage.error(e.message)}
  finally{mapping.value=false}
}
const tab=ref('商品概览'),data=ref(),rows=ref(),error=ref(''),detail=ref(),page=ref(1),filter=ref({})
const allHistory=ref(false)
const cross=ref(false),evidence=ref(),historyPage=ref(1),crossPage=ref(1)
function historyChanged(){
  data.value=null
  load()
}
const base={...props.scope.key,stores:props.scope.stores,start:props.scope.range[0],end:props.scope.range[1]}
const title=computed(()=>data.value?.products.rows[0])
const score=n=>n==null?'—':n.toFixed(2)
let revision=0
async function load(){
  const id=++revision
  rows.value=null
  error.value=''
  try{
    if(!data.value){
      const result=await get({...base,view:'product',history_page:historyPage.value,cross_page:crossPage.value,cross_store:cross.value?'1':'0'})
      if(id!==revision)return
      data.value=result
    }
    if(['买家评价','差评与售后'].includes(tab.value)){
      const issues=tab.value==='差评与售后'
      const params={...base,stage:'all',...filter.value,view:issues?'issues':'list',page:page.value}
      if(issues && (allHistory.value || ['open','late'].includes(params.stage))){delete params.start;delete params.end}
      const result=await get(params)
      if(id===revision)rows.value=result
    }
  }catch(e){if(id===revision)error.value=e.message}
}
function change(name,params={}){
  tab.value=name
  allHistory.value=false
  filter.value={...params}
  page.value=1
  detail.value=null
  load()
}
onMounted(load)
onBeforeUnmount(()=>revision++)
</script>
<template>
<main class="product-review">
  <el-button @click="$emit('back')">返回原页面</el-button>
  <p v-if="base.topic">问题分类 · {{base.topic}} · 评价样本限此分类，平台官方累计评分按商品展示。</p>
  <el-alert v-if="error" type="error" :title="error" :closable="false"/>
  <el-button v-if="error" @click="load">重试</el-button>
  <template v-if="data">
    <section class="persistent-summary" :class="{pictured:title?.picture}">
      <div v-if="title?.picture"><el-image :src="title.picture" fit="contain" style="width:84px;height:84px"/>
      </div><div class="identity">
  <h2 :title="title?.title">商品评价详情 · {{title?.title || base.product || title?.code}}</h2>
  <p>{{scope.range.join(' 至 ')}} · 北京时间 · 仅在当前授权范围内统计</p>
      <p>商品编码 · {{title?.code || base.product || '未关联'}}</p>
      <p>累计评分来源 · {{data.rating?.source || '已同步评价加权'}} · {{data.rating?.at?'采集于 '+stamp(data.rating.at):'计算于 '+stamp(data.as_of)}} · 期间评分按有效原评加权</p>
      <details v-if="data.rating_history?.length"><summary>平台评分快照</summary>
        <p v-for="point in data.rating_history" :key="point.at">{{stamp(point.at)}} · {{point.source}} · {{point.value ?? '官方值不可用'}}</p>
      </details>
      <small v-else>暂无可用的单店官方累计评分，当前为系统统计。</small>
      <p v-for="item in data.abnormal" :key="item.store_id+item.product">{{item.product}} · {{item.labels.join('、')}}</p>
      </div>
      <div class="scores"><article v-for="[key,name] in [['lifetime','累计'],['week','近 7 天'],['month','近 30 天']]" :key="key">
        {{name}} <strong>{{score(key==='lifetime' ? data.rating?.value ?? data[key].avg : data[key].avg)}}</strong> 已同步 {{data[key].valid}} 条
        <span v-if="key!=='lifetime'"> · 前期 {{score(data[key].previous)}}</span>
      </article>
        <article>期间差评率 <strong>{{data.valid ? (100*data.low/data.valid).toFixed(1)+'%' : '—'}}</strong></article>
      </div>
    </section>
    <el-tabs :model-value="tab" @tab-click="pane=>change(pane.paneName)">
      <el-tab-pane v-for="name in ['商品概览','评价分析','买家评价','差评与售后']" :key="name" :name="name" :label="name"/>
    </el-tabs>
    <template v-if="tab==='商品概览'">
      <details open>
        <summary>每日星级分布 · 点击数量查看原评</summary>
        <el-table :data="data.trend" max-height="350">
          <el-table-column prop="date" label="日期"/><el-table-column prop="total" label="评价量"/>
          <el-table-column v-for="star in 5" :key="star" :label="star+' 星'"><template #default="{row}">
            <el-button link :disabled="!row.stars?.[star]" @click="change('买家评价',{start:row.date,end:row.date,stars:star})">{{row.stars?.[star] || 0}}</el-button>
          </template></el-table-column>
        </el-table>
      </details>
      <section v-if="base.spu && scope.stores.includes(',')">
        <el-switch v-model="cross" active-text="按当前授权店铺跨店试算 SPU 预警" @change="data=null;load()"/>
        <p v-if="cross">按各店差评定义试算，优先使用范围匹配的监控店阈值，否则使用所选店铺中 ID 最小店铺的阈值。历史仅显示已授权范围的监控预览。</p>
        <el-tag v-for="hit in data.cross_alerts" :key="hit.anchor+hit.name+hit.topic">{{hit.anchor}} · {{hit.name}} {{hit.topic}} {{hit.count || ''}}</el-tag>
        <p v-if="cross && !data.cross_alerts?.length">未命中或有效店铺不足两家</p>
      </section>
      <p v-if="data.master">关联仅用于评论统计，不改动刊登档案。未知平台规格不自动归集。</p>
      <el-table :data="title?.variants || []">
        <el-table-column prop="shop" label="店铺"/><el-table-column prop="product" label="平台商品"/>
        <el-table-column label="内部 SKU"><template #default="{row}">
          <a v-if="row.master_id" :href="'/products/master/'+row.master_id" target="_blank" rel="noopener">{{row.internal}} · 商品档案</a>
          <span v-else>{{row.internal || '未关联'}}</span>
        </template></el-table-column>
        <el-table-column label="平台 SKU"><template #default="{row}">{{row.sku || '未知规格'}}</template></el-table-column>
        <el-table-column v-if="data.master" label="评论归集"><template #default="{row}">
          <template v-if="row.can_map">
            <el-button link :disabled="mapping" @click="mapSku(row,false)">{{row.internal?'改关联':'关联 SKU'}}</el-button>
            <el-button v-if="row.internal" link :disabled="mapping" @click="mapSku(row,true)">解除关联</el-button>
          </template>
        </template></el-table-column>
      </el-table>
    </template>
    <template v-else-if="tab==='评价分析'">
      <div class="comparison-grid">
        <section class="shop-breakdown">
      <h3>平台与店铺小计</h3>
      <section v-for="group in data.by_platform" :key="group.platform">
        <el-button link type="primary" @click="change('买家评价',{product_platform:group.platform})">
          {{group.platform}} · {{group.total}} 条 · 均分 {{score(group.avg)}}
        </el-button>
        <el-button v-for="shop in data.by_store.filter(s=>s.platform===group.platform)" :key="shop.store_id"
          link @click="change('买家评价',{store_id:shop.store_id})">{{shop.store__code}} · {{shop.total}} 条 · 均分 {{score(shop.avg)}}</el-button>
      </section>
          <p v-if="!data.by_platform?.length">暂无可比较的店铺样本</p>
        </section>
        <section>
      <h3>规格比较</h3>
      <el-table :data="data.comparison">
        <el-table-column prop="platform" label="平台"/><el-table-column prop="store__code" label="店铺"/>
        <el-table-column label="规格"><template #default="{row}">{{row.sku || '未知规格'}}</template></el-table-column><el-table-column label="评分"><template #default="{row}">{{score(row.avg)}}</template></el-table-column>
        <el-table-column label="评价数"><template #default="{row}"><el-button link @click="change('买家评价',{store_id:row.store_id,product:row.product,sku:row.sku})">{{row.total}}</el-button></template></el-table-column>
      </el-table>
        </section>
        <section>
          <h3>问题分类</h3>
          <el-button v-for="(count,topic) in data.topics" :key="topic" link @click="change('买家评价',{topic})">{{topic}} · {{count}}</el-button>
          <p v-if="!Object.keys(data.topics || {}).length">当前范围暂无已识别问题</p>
        </section>
        <section>
      <h3>投诉关键词</h3><p><el-button v-for="(count,word) in data.keywords" :key="word" link type="primary"
        @click="change('买家评价',{keyword:word})">{{word}} · {{count}}</el-button></p>
          <p v-if="!Object.keys(data.keywords || {}).length">当前范围暂无投诉关键词</p>
        </section>
      </div>
      <ReviewStats trend-only :data="data" @drill="q=>change(q.stage?'差评与售后':'买家评价',q)" @product="q=>change('买家评价',q)"/>
    </template>
    <template v-else>
      <template v-if="tab==='差评与售后'">
        <details>
          <summary>商品预警历史 · 仅预览（当前页 {{(data.history?.length || 0)+(data.cross_history?.length || 0)}} 条）</summary>
        <p v-for="e in [...(data.cross_history || []),...(data.history || [])]" :key="e.id">
          {{stamp(e.created)}} · {{e.product || '跨店 SPU'}} · {{e.action}} {{e.topic}} · {{e.finished?'已结束':'仍命中'}}
          <el-button link type="primary" @click="evidence=e.id">命中依据与原评</el-button>
        </p>
        <div v-if="data.history_total>50">单店记录<el-pagination v-model:current-page="historyPage" :page-size="50" :total="data.history_total" layout="total,prev,pager,next" @current-change="historyChanged"/></div>
        <div v-if="data.cross_total>50">跨店记录<el-pagination v-model:current-page="crossPage" :page-size="50" :total="data.cross_total" layout="total,prev,pager,next" @current-change="historyChanged"/></div>
        </details>
      </template>
      <el-switch v-if="tab==='差评与售后'" v-model="allHistory" active-text="全部历史" inactive-text="所选期间"
        @change="page=1;load()"/>
      <p v-if="filter.keyword">命中关键词 · {{filter.keyword}}</p>
      <el-input v-model="filter.q" clearable placeholder="原文或译文" @keyup.enter="page=1;load()"/>
      <el-button v-if="tab==='买家评价'" @click="emit('filter',{...base,...filter})">在评论列表筛选这些评价</el-button>
      <el-button @click="page=1;load()">查询</el-button><el-button @click="change(tab)">重置</el-button>
      <section class="buyer-reviews">
        <el-empty v-if="rows && !rows.count" description="当前条件没有买家评价"/>
        <div v-for="row in rows?.rows" :key="row.id" class="buyer-row">
          <div>
            <b>{{row.stars}} 星 · {{row.name}} · {{stamp(row.posted)}}</b>
            <small> {{row.sku || '未知规格'}} · 负责人 {{row.issue?.owner_name || '—'}}</small>
            <p>{{row.text || '仅评分'}}</p>
            <p v-if="row.text">中文 · {{row.chinese || row.translation || '暂无译文'}}</p>
            <el-image v-for="(src,i) in row.images" :key="src" :src="src" :preview-src-list="row.images" :initial-index="i" preview-teleported fit="cover">
              <template #error>图片失效</template>
            </el-image>
            <el-button v-if="row.videos?.length" link @click="detail=row.id">查看视频 {{row.videos.length}}</el-button>
          </div>
          <aside v-if="tab==='差评与售后'">
            <template v-if="row.issue">{{stages[row.issue.state]}} · 截止 {{stamp(row.issue.due)}}
              <p>最近跟进 {{stamp(row.issue.last_follow)}}</p>
            </template>
            <span v-else>存量评价，暂无跟进记录</span>
          </aside>
          <el-button link type="primary" @click="detail=row.id">{{tab==='差评与售后'?'查看订单、售后与原评':'查看评价详情'}}</el-button>
        </div>
      </section>
      <el-pagination v-if="rows" v-model:current-page="page" :page-size="30" :total="rows.count" @current-change="load"/>
    </template>
  </template>
  <ReviewEvidence v-if="evidence" :event="evidence" :stores="base.stores" @close="evidence=null"/>
  <ReviewDetail v-if="detail" :id="detail" :follow-first="tab==='差评与售后'" @close="detail=null" @changed="load"/>
</main>
</template>
<style scoped>
.comparison-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-bottom:14px}
@media(max-width:950px){.comparison-grid{grid-template-columns:1fr}}
.shop-breakdown section{display:flex;flex-direction:column;align-items:flex-start;gap:6px;padding:8px 0;border-bottom:1px solid #e1e8f2}
.shop-breakdown :deep(.el-button){margin:0}
.comparison-grid>section{min-width:0;border:1px solid #dbe5ef;padding:12px;border-radius:8px}
.persistent-summary{display:grid;grid-template-columns:minmax(0,1fr) minmax(480px,45%);align-items:center;gap:16px;padding:12px 0;overflow-wrap:anywhere}
.persistent-summary.pictured{grid-template-columns:84px minmax(0,1fr) minmax(480px,45%)}
.identity{color:#566982;font-size:12px}
.identity h2{color:#12325c}
.product-review :deep(.el-table){font-size:13px;--el-table-header-bg-color:#f5f8fc}
.product-review :deep(.el-table th){font-size:12px;font-weight:500}
.product-review h3{font-size:14px;margin:6px 0 10px}
.persistent-summary p{margin:4px 0}
@media(max-width:1150px){.persistent-summary,.persistent-summary.pictured{grid-template-columns:1fr}.persistent-summary.pictured{grid-template-columns:84px 1fr}.scores{grid-column:1/-1}}

.product-review h2{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:8px 0;font-size:18px}
.buyer-row{display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:8px;border-top:1px solid #dce4ec;padding:14px 0}
.buyer-row>div{flex:1 1 340px;min-width:0}
.buyer-row aside{font-size:12px;color:#566982}
.buyer-row p{white-space:pre-wrap;margin:5px 0}
.buyer-row .el-image{width:62px;height:62px;margin-right:6px}
.product-review summary{cursor:pointer;padding:10px 0}
.product-review{padding:17px 19px;background:white;border:1px solid #e1e8f2;border-radius:8px;font:13px/1.55 "Microsoft YaHei UI","Microsoft YaHei",Arial,sans-serif;--el-color-primary:#285be7;color:#20334a;overflow-wrap:anywhere}
.scores{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;font-size:12px;color:#566982}
.scores article{background:white;padding:0}
.scores strong{display:block;font-size:26px;color:#132c48;margin:4px 0}
@media(max-width:600px){.scores{grid-template-columns:repeat(2,1fr)}}
article{flex:1;padding:10px;background:#f5f8fd;border-radius:8px}
strong{font-size:24px;margin:0 10px}
.el-input{max-width:320px;margin:10px}
.product-review :deep(.review-preview-mask){background:#10233f60}
</style>
