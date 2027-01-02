<script setup>
import ReviewFormula from './ReviewFormula.vue'
import { computed, ref } from 'vue'
const props = defineProps({ data: Object, productsOnly: Boolean, trendOnly: Boolean, expandedKeys:Array, dimension:String })
const emit = defineEmits(['drill','product','expand','history','problems','topicProducts'])
const allTopics=ref(false)
const identity=row=>JSON.stringify(productFilter(row))
const anomaly=ref('')
const labels=computed(()=>[...new Set((props.data.abnormal || []).flatMap(r=>r.labels))])
function grouped(row){
  if(!props.dimension || props.dimension==='sku')return row.variants
  const shops=props.dimension==='shop'
  const groups=new Map()
  for(const v of row.variants){
    const key=JSON.stringify([v.store_id,shops?'':v.product])
    const item=groups.get(key) || {store_id:v.store_id,shop:v.shop,product:shops?'':v.product,total:0}
    item.total+=v.total
    groups.set(key,item)
  }
  return [...groups.values()]
}
function variantFilter(row,v){
  const q={...productFilter(row),store_id:v.store_id}
  if(props.dimension!=='shop')q.product=v.product
  if(!props.dimension || props.dimension==='sku')q.sku=v.sku
  return q
}
const rate = (n, d) => d ? (100*n/d).toFixed(2)+'%' : '—'
const cards = computed(() => {
  const d = props.data
  return [['新增评价',d.total,{}],['平均评分',d.avg?.toFixed(2) ?? '—',{metric:'valid'}],
    ['好评率',rate(d.good,d.valid),{metric:'good'}],['新增差评',d.low,{metric:'low'}],
    ['全部在办',d.open,{stage:'open'}],['已超时',d.overdue,{stage:'late'}]]
})
function productFilter(r){
  if(r.spu)return {spu:r.spu}
  if(r.mapped)return {mapped:r.mapped}
  const key={store_id:r.shop_key,product:r.product_key}
  if(r.sku_key!=null)key.sku=r.sku_key
  return key
}
const subtitles=computed(()=>{
  const d=props.data
  return ['所选时段',d.valid+' 条有效评分',d.good+' 条好评','差评率 '+rate(d.low,d.valid),'不限发表日期','在办占比 '+rate(d.overdue,d.open)]
})
const mode=ref('total')
const star=computed(()=>mode.value.startsWith('star')?Number(mode.value.slice(4)):0)
const value=d=>star.value ? d.stars?.[star.value] || 0 : mode.value==='rate' ? (d.valid ? 100*d.low/d.valid : null) : d[mode.value]
const label=d=>star.value ? star.value+' 星 · '+value(d)+' 条' : value(d)==null?'—':mode.value==='total'?d.total:value(d).toFixed(2)+(mode.value==='rate'?'%':'')
const peak = computed(() => Math.max(1,...props.data.trend.map(d => value(d) ?? 0)))
const x=i=>props.data.trend.length===1?300:50+530*i/(props.data.trend.length-1)
const y=d=>150-130*value(d)/peak.value
const drillDay=d=>emit('drill',{start:d.date,end:d.date,...(star.value?{stars:star.value}:{metric:mode.value==='total'?undefined:'valid'})})
</script>
<template>
  <ReviewFormula v-if="!productsOnly"/>
  <section v-if="!productsOnly && !trendOnly" class="metrics">
    <button v-for="([label,value,query],i) in cards" :key="label" @click="emit('drill',query)">{{label}}<strong>{{value}}</strong><small>{{subtitles[i]}}</small></button>
  </section>
  <section v-if="!productsOnly" class="charts" :class="{solo:trendOnly}">
    <div><b class="trend-title">每日趋势</b>
      <el-radio-group v-model="mode" size="small"><el-radio-button value="total">评价数</el-radio-button><el-radio-button value="rate">差评率</el-radio-button><el-radio-button value="avg">平均分</el-radio-button>
        <template v-if="data.trend.some(d=>d.stars)"><el-radio-button v-for="n in 5" :key="n" :value="'star'+n">{{n}} 星</el-radio-button></template>
      </el-radio-group>
      <div class="trend">
        <svg viewBox="0 0 600 180" role="img" aria-label="每日评价趋势">
          <text v-for="n in [0,0.5,1]" :key="n" x="43" text-anchor="end" :y="154-130*n">{{+(n*peak).toFixed(1)}}{{mode==='rate'?'%':''}}</text>
          <path d="M50 20H580 M50 85H580 M50 150H580" stroke="#e4ebf5" fill="none"/>
          <defs><linearGradient id="review-trend-fill" x2="0" y2="1"><stop stop-color="#2867ce" stop-opacity=".18"/><stop offset="100%" stop-color="#2867ce" stop-opacity=".01"/></linearGradient></defs>
          <template v-for="(d,i) in data.trend" :key="d.date">
            <polygon v-if="i && value(d)!=null && value(data.trend[i-1])!=null" :points="[[x(i-1),150],[x(i-1),y(data.trend[i-1])],[x(i),y(d)],[x(i),150]].join(' ')" fill="url(#review-trend-fill)"/>
            <line v-if="i && value(d)!=null && value(data.trend[i-1])!=null" :x1="x(i-1)" :y1="y(data.trend[i-1])" :x2="x(i)" :y2="y(d)" stroke="#2867ce" stroke-width="2"/>
            <circle v-if="value(d)!=null" :cx="x(i)" :cy="y(d)" r="4" fill="#2867ce" tabindex="0" role="button"
              :aria-label="d.date+' '+label(d)" @click="drillDay(d)" @keydown.enter="drillDay(d)">
              <title>{{d.date}} · {{label(d)}}</title>
            </circle>
            <text v-if="i%Math.ceil(data.trend.length/6)===0" :x="x(i)" y="173" text-anchor="middle">{{d.date.slice(5)}}</text>
          </template>
        </svg>
      </div>
    </div>
    <template v-if="!trendOnly">
    <div><b>异常商品 · 当前未恢复</b>
      <el-button v-if="!data.comparison" data-history link type="primary" @click="emit('history')">查看所选期间触发记录（含已恢复）</el-button>
      <p v-if="!data.abnormal?.length">暂无异常记录</p>
      <div v-if="labels.length">
        <el-button link @click="anomaly=''">查看全部 {{data.abnormal.length}}</el-button>
        <el-button v-for="name in labels" :key="name" link :type="name===anomaly?'primary':''" @click="anomaly=name">{{name}} {{data.abnormal.filter(r=>r.labels.includes(name)).length}}</el-button>
        <small>同一店铺商品在合计中只计一次，可命中多个规则。</small>
      </div>
      <button class="rank" v-for="item in data.abnormal?.filter(r=>!anomaly || r.labels.includes(anomaly))" :key="item.store_id+'-'+item.product"
        @click="emit('product',{store_id:item.store_id,product:item.product})">
        <img v-if="item.picture" :src="item.picture" width="40" height="40" alt=""/>
        <div>{{item.title}}<small>{{data.shops.find(s=>s.store_id===item.store_id)?.store__code}} · {{item.product}}</small></div>
        <div class="risk">{{item.labels.join(' · ')}}<small>{{item.avg?.toFixed(2) ?? '—'}} 分 · 差评 {{item.low ?? 0}} 条</small></div>
      </button>
    </div>
    <div><b>店铺表现 · 较前期</b>
      <p v-if="!data.shops?.length">当前范围暂无样本</p>
      <div class="store-row" v-if="data.shops?.length"><small v-for="h in ['店铺','样本','均分','差评率','评分变化']" :key="h">{{h}}</small></div>
      <div v-for="s in data.shops" :key="s.store_id">
      <button class="rank store-row" @click="emit('drill',{store_id:s.store_id})">
        <b>{{s.store__code}}</b><span>{{s.total}}</span><span>{{s.avg?.toFixed(2)}}</span><span>{{rate(s.low,s.valid)}}</span>
        <span :class="{risk:s.change<0}">{{s.change==null?'—':(s.change>0?'+':'')+s.change.toFixed(2)}}</span>
      </button>
      <el-button v-if="!data.comparison" link type="primary" @click="emit('problems',s.store_id)">查看 {{s.store__code}} 问题商品</el-button>
      </div>
    </div>
    <div><b>商品问题</b>
      <el-button link type="primary" @click="allTopics=true">全部分类</el-button>
      <el-drawer v-model="allTopics" append-to-body size="min(640px,100%)" title="商品问题分析 · 全部分类">
        <p>仅统计已选店铺和日期。每类按评价去重，同一条评价可涉及多个问题。</p>
        <el-empty v-if="!Object.keys(data.topics || {}).length" description="当前范围暂无已识别问题"/>
        <div class="topic-row" v-for="(n,topic) in data.topics" :key="topic">
          <b>{{topic}}</b>
          <el-button v-if="!data.comparison" link type="primary" @click="emit('topicProducts',topic)">比较商品与规格</el-button>
          <el-button link @click="allTopics=false;emit('drill',{topic})">原评 {{n}} 条</el-button>
        </div>
      </el-drawer>
      <p v-if="!Object.keys(data.topics || {}).length">暂无已识别问题</p>
      <button class="rank" v-for="(n,topic) in data.topics" :key="topic" @click="emit('drill',{topic})">{{topic}} <progress :value="n" :max="Math.max(1,...Object.values(data.topics))"/><span>{{n}} 条</span></button>
    </div>
    </template>
  </section>
  <el-table class="product-metrics" v-if="productsOnly" :row-key="identity" :expand-row-keys="expandedKeys" @expand-change="(_,rows)=>emit('expand',rows.map(identity))" :data="data.products.rows" empty-text="当前范围暂无商品评价">
    <el-table-column type="expand" width="38">
      <template #default="{row}">
        <p class="period-summary">期间评分 {{row.avg?.toFixed(2) ?? '—'}}　好评率 {{rate(row.good,row.valid)}}　未回复 {{row.unanswered}}　累计评分来源 {{row.official!=null?'平台官方累计':'已同步评价加权'}}</p>
        <el-table :data="grouped(row)">
          <el-table-column prop="shop" label="店铺"/>
          <el-table-column v-if="dimension!=='shop'" prop="product" label="平台商品"/>
          <el-table-column v-if="!dimension || dimension==='sku'" prop="internal" label="内部 SKU"><template #default="{row:v}">{{v.internal || '未关联'}}</template></el-table-column>
          <el-table-column v-if="!dimension || dimension==='sku'" prop="sku" label="平台 SKU"><template #default="{row:v}">{{v.sku || '规格未知'}}</template></el-table-column>
          <el-table-column v-if="!dimension || dimension==='sku'" label="评分"><template #default="{row:v}">{{v.avg?.toFixed(2) ?? '—'}}</template></el-table-column>
          <el-table-column align="right" label="评价数"><template #default="{row:v}">
            <el-button link type="primary" @click="emit('drill',variantFilter(row,v))">{{v.total}}</el-button>
          </template></el-table-column>
        </el-table>
      </template>
    </el-table-column>
    <el-table-column label="商品 / SPU" min-width="271"><template #default="{row:r}">
      <div class="product-cell">
      <el-image v-if="r.picture" :src="r.picture" fit="contain" style="width:48px;height:48px"/>
      <el-button :title="r.title" class="product-link" link type="primary" @click="emit('product',productFilter(r))">
        <span class="product-caption">{{r.title || r.product_key || r.variants?.[0]?.product || '暂无商品名称'}}</span><small>{{r.code || [r.variants?.[0]?.shop,r.product_key,r.sku_key].filter(Boolean).join(' / ') || '未关联'}}</small>
      </el-button></div></template></el-table-column>
    <el-table-column label="累计评分" min-width="103"><template #default="{row}">
      <b>{{(row.official ?? row.all_avg)?.toFixed(2) ?? '—'}}</b><small class="rating-source" :title="row.official!=null?'平台官方累计':'已同步评价加权'">{{row.official!=null?'平台官方':'系统汇总'}}</small>
    </template></el-table-column>
    <el-table-column :min-width="field==='week_avg'?88:98" v-for="[field,name] in [['week_avg','近 7 天'],['month_avg','近 30 天']]" :key="field" :label="name">
      <template #default="{row}">
        <el-tooltip :content="name+'（北京时间，含今天） · '+(row[field.replace('_avg','_n')] || 0)+' 条有效评分'+(row[field]==null?'，暂无样本':'')">
          <span tabindex="0">{{row[field]?.toFixed(2) ?? '—'}}</span>
        </el-tooltip>
      </template>
    </el-table-column>
    <el-table-column label="7 天变化" min-width="100"><template #default="{row}">
      <span :class="{gain:row.change>0,loss:row.change<0}">{{row.change>0?'+':''}}{{row.change?.toFixed(2) ?? '—'}}</span>
    </template></el-table-column>
    <el-table-column label="新增评价" min-width="103"><template #default="{row:r}">
      <el-button link type="primary" @click="emit('drill',productFilter(r))">{{r.total}}</el-button>
    </template></el-table-column>
    <el-table-column label="差评数 / 率" min-width="130"><template #default="{row:r}">
      <el-button link @click="emit('drill',{metric:'low',...(productFilter(r))})">{{r.low}} / {{r.valid?(100*r.low/r.valid).toFixed(1)+'%':'—'}}</el-button>
    </template></el-table-column>
    <el-table-column label="异常" min-width="361"><template #default="{row}">
      <button v-for="label in row.labels" :key="label" class="risk-chip" :title="label+' · 查看商品预警历史及命中原评'" @click="emit('product',productFilter(row),undefined,label)">{{label}}</button><span v-if="!row.labels?.length">—</span>
    </template></el-table-column>
    <el-table-column label="操作" fixed="right" width="140"><template #default="{row}">
      <el-button link type="primary" @click="emit('product',productFilter(row))">详情</el-button>
    </template></el-table-column>
  </el-table>
</template>
<style scoped>
.product-metrics small{margin:0;display:block;font-size:12px;color:#708198;line-height:1.55}
.product-metrics .product-cell .product-link{font-size:13px;line-height:1.55;padding:0}
.period-summary{font-size:13px;color:#566982;margin:10px 20px}
.product-metrics .product-caption{font-weight:400;color:#172942}
.rating-source{display:block;line-height:16px;font-size:11px;color:#64778b}
.risk-chip{font:inherit;cursor:pointer;border:0;display:inline-block;padding:2px 7px;margin:2px 4px 2px 0;font-size:12px;color:#c67117;line-height:1.55;background:#fff3e2;border-radius:4px}
.gain{color:#087952}.loss{color:#c13c32}
.product-cell{display:flex;gap:9px;padding:2px 0;align-items:center;justify-content:center;width:fit-content;min-width:min(153px,100%);max-width:100%}
.product-cell .el-image{flex:none;border-radius:5px}
.product-cell .product-link{min-width:0;height:auto}
.product-cell :deep(.product-link>span){display:block;min-width:0;text-align:left;white-space:normal;overflow-wrap:anywhere}
.product-caption{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}

.topic-row{display:flex;align-items:center;gap:12px;padding:12px 0;border-bottom:1px solid #e4ebf3;flex-wrap:wrap}
.topic-row b{margin-right:auto;overflow-wrap:anywhere}
.trend-title{margin-right:12px;vertical-align:middle}
.metrics,.charts{display:grid;gap:10px;margin:10px 0;grid-template-columns:repeat(auto-fit,minmax(120px,1fr))}
.charts{grid-template-columns:minmax(0,2fr) minmax(230px,1fr)}
button{background:none;color:inherit;border:0;cursor:pointer}
.metrics button,.charts>div{padding:16px;background:white;border:1px solid #dee6ef;border-radius:10px;text-align:left}
button:hover{color:#1364c3;background:#eff6ff}
strong{display:block;font-size:24px;margin-top:10px}
.trend svg{width:100%;font-size:12px;fill:#64748b}
.trend circle{cursor:pointer}
.trend circle:hover,.trend circle:focus{stroke:#96c2ff;stroke-width:5px}
.charts.solo{grid-template-columns:1fr}
.charts>div{min-width:0}
.charts>div:not(:first-child){max-height:360px;overflow:auto}
.rank{display:flex;width:100%;justify-content:space-between;text-align:left;padding:12px 0;border-bottom:1px solid #edf1f7}
.rank{align-items:center;gap:10px;overflow-wrap:anywhere}
.rank img{object-fit:cover;border-radius:6px}
.product-link.el-button{display:flex;max-width:100%;height:auto;white-space:normal;text-align:left;line-height:1.5;overflow-wrap:anywhere}
.product-link :deep(span){min-width:0}
.rank div:first-of-type{flex:1}
small{display:block;color:#63738a;font-size:12px;margin-top:5px}
.store-row{display:grid;grid-template-columns:minmax(90px,2fr) repeat(4,1fr);gap:8px;width:100%;align-items:center}
.store-row span,.store-row small:not(:first-child){text-align:right}
.risk{color:#b5412e}
progress{width:50%;height:10px;accent-color:#3877cb}
@media(max-width:780px){.charts{grid-template-columns:1fr}}
</style>
