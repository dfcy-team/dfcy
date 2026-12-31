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
const allDates=ref(false)
const recentDates=computed(()=>[...(data.value?.trend || [])].filter(d=>d.total>0).sort((a,b)=>String(b.date).localeCompare(String(a.date))).slice(0,7))
const masterLinks=computed(()=>[...new Map((title.value?.variants || []).filter(v=>v.master_id).map(v=>[v.master_id,v.internal])).entries()])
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
  <div class="product-actions">
    <el-button link type="primary" @click="$emit('back')">返回原页面</el-button>
    <a v-if="masterLinks.length===1" :href="'/products/master/'+masterLinks[0][0]" target="_blank" rel="noopener">商品管理 ↗</a>
    <details v-else-if="masterLinks.length"><summary>商品管理</summary>
      <a v-for="[id,label] in masterLinks" :key="id" :href="'/products/master/'+id" target="_blank" rel="noopener">{{label}} ↗</a>
    </details>
    <small v-else>暂无可访问的关联商品档案</small>
  </div>
  <p v-if="base.topic">问题分类 · {{base.topic}} · 评价样本限此分类，平台官方累计评分按商品展示。</p>
  <el-alert v-if="error" type="error" :title="error" :closable="false"/>
  <el-button v-if="error" @click="load">重试</el-button>
  <template v-if="data">
    <section class="persistent-summary" :class="{pictured:title?.picture}">
      <div v-if="title?.picture"><el-image :src="title.picture" fit="contain" style="width:86px;height:86px"/>
      </div><div class="identity">
        <h2 :title="title?.title">{{title?.title || base.product || title?.code}}</h2>
      <p>{{title?.code || base.product || '未关联'}}　{{[...new Set(title?.variants?.map(v=>v.sku).filter(Boolean))].slice(0,5).join(' / ')}}</p>
      <span v-for="label in title?.labels" :key="label" class="product-risk">{{label}}</span>
      <details><summary>评分来源 · {{data.rating?.source || '已同步评价加权'}}</summary>
  <p>{{scope.range.join(' 至 ')}} · 北京时间 · 仅在当前授权范围内统计</p>

      <p>累计评分来源 · {{data.rating?.source || '已同步评价加权'}} · {{data.rating?.at?'采集于 '+stamp(data.rating.at):'计算于 '+stamp(data.as_of)}} · 期间评分按有效原评加权</p>
      <details v-if="data.rating_history?.length"><summary>平台评分快照</summary>
        <p v-for="point in data.rating_history" :key="point.at">{{stamp(point.at)}} · {{point.source}} · {{point.value ?? '官方值不可用'}}</p>
      </details>
      <small v-else>暂无可用的单店官方累计评分，当前为系统统计。</small>
      </details>
      </div>
      <div class="scores"><article v-for="[key,name] in [['lifetime',data.rating?.value!=null?'平台累计评分':'系统累计评分'],['week','近 7 天'],['month','近 30 天']]" :key="key">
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
      <div class="product-actions">
        <h3>历史评分与新增评价<small>{{allDates?'所选期间全部日期':'最近 7 个有记录的日期'}} · 已同步评价计算</small></h3>
        <el-button link type="primary" @click="allDates=!allDates">{{allDates?'最近 7 个有记录的日期':'全部日期'}}</el-button>
      </div>
      <el-table :data="allDates?data.trend:recentDates" :max-height="allDates?420:undefined">
          <el-table-column label="日期" min-width="200"><template #default="{row}">
            <el-button link type="primary" :disabled="!row.total" @click="change('买家评价',{start:row.date,end:row.date})">{{row.date}}</el-button>
          </template></el-table-column>
          <el-table-column prop="total" label="评价量"/>
          <el-table-column label="均分"><template #default="{row}">{{score(row.avg)}}</template></el-table-column>
          <el-table-column v-for="star in 5" :key="star" :label="star+' 星'"><template #default="{row}">
            <el-button link :disabled="!row.stars?.[star]" @click="change('买家评价',{start:row.date,end:row.date,stars:star})">{{row.stars?.[star] || 0}}</el-button>
          </template></el-table-column>
      </el-table>
      <h3>商品异常记录</h3>
      <small>当前筛选范围 · 按店铺或 SPU 聚合。历史记录仅供查看。</small>
      <p v-for="item in data.abnormal" :key="item.store_id+item.product">{{item.product}} · {{item.labels.join('、')}}</p>
      <div class="rule-links">
        <el-button v-for="e in [...(data.cross_history || []),...(data.history || [])].slice(0,6)" :key="e.id" @click="evidence=e.id">{{e.action}} · 查看规则</el-button>
        <el-button link type="primary" @click="change('差评与售后')">全部历史与售后</el-button>
      </div>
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
        <section>
          <h3>平台与店铺</h3>
          <table><tbody>
            <tr v-for="shop in data.by_store" :key="shop.store_id">
              <td><button @click="change('买家评价',{store_id:shop.store_id})">{{shop.platform}} · {{shop.store__code}}</button></td>
              <td>{{shop.total}} 条</td><td>{{score(shop.avg)}} 分<small>期间均分 · 已同步评价</small></td>
            </tr>
          </tbody></table>
          <p v-if="!data.by_store?.length">暂无可比较的店铺样本</p>
          <div class="platform-totals">
            <button v-for="group in data.by_platform" :key="group.platform" @click="change('买家评价',{product_platform:group.platform})">{{group.platform}} 小计 · {{group.total}} 条 · {{score(group.avg)}} 分</button>
          </div>
        </section>
        <section>
          <h3>SKU</h3>
          <table><tbody>
            <tr v-for="r in data.comparison" :key="JSON.stringify([r.store_id,r.product,r.sku])">
              <td><button @click="change('买家评价',{store_id:r.store_id,product:r.product,sku:r.sku})">{{r.sku || '未知规格'}}</button><small>{{r.platform}} · {{r.store__code}} · {{r.product}}</small></td>
              <td>{{r.total}} 条</td><td>{{score(r.avg)}} 分</td>
            </tr>
          </tbody></table>
          <p v-if="!data.comparison?.length">暂无规格数据</p>
        </section>
        <section v-for="[name,field,items] in [['问题分类','topic',data.topics],['高频投诉关键词','keyword',data.keywords]]" :key="field">
          <h3>{{name}}</h3>
          <table><tbody>
            <tr v-for="[label,count] in Object.entries(items || {}).sort((a,b)=>b[1]-a[1])" :key="label">
              <td><button @click="change('买家评价',{[field]:label})">{{label}}</button></td><td>{{count}} 条</td>
              <td>{{score(data[field+'_scores']?.[label])}} 分</td>
            </tr>
          </tbody></table>
          <p v-if="!Object.keys(items || {}).length">当前范围暂无{{name}}</p>
        </section>
      </div>
      <ReviewStats trend-only :data="data" @drill="q=>change(q.stage?'差评与售后':'买家评价',q)" @product="q=>change('买家评价',q)"/>
    </template>
    <template v-else>
      <div class="buyer-tools">
      <h3>{{tab==='买家评价'?'买家评价':'历史差评、售后及预警记录'}}</h3>
      <el-switch v-if="tab==='差评与售后'" v-model="allHistory" active-text="全部历史" inactive-text="所选期间"
        @change="page=1;load()"/>
      <p v-if="filter.keyword">命中关键词 · {{filter.keyword}}</p>
      <el-input v-model="filter.q" clearable placeholder="原文或译文" @keyup.enter="page=1;load()"/>
      <el-button v-if="tab==='买家评价'" @click="emit('filter',{...base,...filter})">在评论列表筛选这些评价</el-button>
      <el-button @click="page=1;load()">查询</el-button><el-button @click="change(tab)">重置</el-button>
      </div>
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
      <section class="buyer-reviews">
        <el-empty v-if="rows && !rows.count" description="当前条件没有买家评价"/>
        <div v-for="row in rows?.rows" :key="row.id" class="buyer-row">
          <div>
            <b>{{row.name}}　{{row.sku || '未知规格'}}</b>　<span class="rating-stars" :aria-label="row.stars+' 星'">{{'★'.repeat(row.stars || 0)}}</span>　{{stamp(row.posted)}}
            <small v-if="row.issue"> 负责人 {{row.issue?.owner_name || '—'}}</small>
            <p>{{row.text || '仅评分'}}</p>
            <p v-if="row.text">中文 · {{row.chinese || row.translation || '暂无译文'}}</p>
          </div>
          <div v-if="row.images?.length || row.videos?.length" class="buyer-media">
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
.comparison-grid>section{min-width:0;border:1px solid #e1e8f2;padding:12px 14px;border-radius:6px;background:#f8faff}
.comparison-grid h3{font-size:14px;font-weight:600;margin:0 0 8px}
.comparison-grid small{display:block;color:#708198;font-size:12px}
.comparison-grid table{border-collapse:collapse;width:100%;table-layout:fixed}
.comparison-grid td{padding:7px 6px;border-bottom:1px solid #e9eef5}
.comparison-grid td:nth-child(2){width:19%}
.comparison-grid td:last-child{width:39%}
.comparison-grid button{font:inherit;background:none;border:0;color:#285be7;cursor:pointer;overflow-wrap:anywhere;text-align:left}
.product-review small{display:block;font-size:12px;font-weight:400;color:#708198}
.rating-stars{color:#ca8010;letter-spacing:1px}
.product-actions,.rule-links,.platform-totals{display:flex;gap:9px;align-items:center;flex-wrap:wrap;justify-content:space-between}
.product-actions a{display:inline-block;padding:5px 10px;border:1px solid #d4deeb;border-radius:5px;text-decoration:none;color:inherit}
.rule-links,.platform-totals{justify-content:flex-start;margin:10px 0}
.product-risk{background:#fff3e2;color:#ac600e;font-size:12px;padding:2px 7px;border-radius:4px;margin-right:4px}
.persistent-summary{display:grid;grid-template-columns:minmax(0,1fr) minmax(480px,32%);align-items:center;gap:16px;padding:6px 0;overflow-wrap:anywhere}
.persistent-summary.pictured{grid-template-columns:86px minmax(0,1fr) minmax(480px,32%)}
.identity{color:#566982;font-size:12px}
.identity h2{color:#12325c}
.product-review :deep(.el-table){font-size:13px;--el-table-header-bg-color:#f5f8fc}
.product-review :deep(.el-table th){font-size:12px;font-weight:500}
.product-review h3{font-size:14px;margin:6px 0 10px}
.persistent-summary p{margin:4px 0}
@media(max-width:1150px){.persistent-summary,.persistent-summary.pictured{grid-template-columns:1fr}.persistent-summary.pictured{grid-template-columns:86px 1fr}.scores{grid-column:1/-1}}

.product-review h2{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:8px 0;font-size:18px}
.buyer-tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}
.buyer-tools h3{margin:0 auto 0 0}
.buyer-tools .el-input{width:200px}
.buyer-row .buyer-media{flex:0 1 auto;max-width:35%}
.buyer-row{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;border-top:1px solid #dce4ec;padding:10px 0;min-height:88px;box-sizing:border-box}
.buyer-row>div{flex:1 1 340px;min-width:0}
.buyer-row aside{font-size:12px;color:#566982}
.buyer-row p{white-space:pre-wrap;margin:2px 0}
.buyer-row .el-image{width:62px;height:62px;margin-right:6px}
.product-review summary{cursor:pointer;padding:4px 0}
.product-review .identity summary{padding:1px 0}
.product-review{padding:17px 19px;background:white;border:1px solid #e1e8f2;border-radius:8px;font:13px/1.55 "Microsoft YaHei UI","Microsoft YaHei",Arial,sans-serif;--el-color-primary:#285be7;color:#172942;overflow-wrap:anywhere}
.scores{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;font-size:12px;color:#566982}
.scores article{background:white;padding:0}
.scores strong{display:block;font:600 28px/1.5 Arial;color:#172942;margin:4px 0}
@media(max-width:600px){.scores{grid-template-columns:repeat(2,1fr)}}
article{flex:1;padding:10px;background:#f5f8fd;border-radius:8px}
strong{font-size:24px;margin:0 10px}
.el-input{max-width:320px;margin:10px}
.product-review :deep(.review-preview-mask){background:#10233f60}
</style>
