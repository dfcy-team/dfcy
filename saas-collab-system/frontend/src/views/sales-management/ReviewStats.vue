<script setup>
import { computed } from 'vue'
const props = defineProps({ data: Object })
const emit = defineEmits(['drill'])
const rate = (n, d) => d ? (100*n/d).toFixed(2)+'%' : '—'
const cards = computed(() => {
  const d = props.data
  return [['评论总数',d.total,{}],['好评率',rate(d.good,d.valid),{metric:'good'}],['差评率',rate(d.low,d.valid),{metric:'low'}],
    ['未回复',d.unanswered,{state:'unanswered'}],['平均评分',d.avg?.toFixed(2) ?? '—',{metric:'valid'}],['状态未知',d.unknown,{state:'unknown'}]]
})
const peak = computed(() => Math.max(1,...props.data.trend.map(d => d.total)))
</script>
<template>
  <section class="metrics">
    <button v-for="[label,value,query] in cards" :key="label" @click="emit('drill',query)">{{label}}<strong>{{value}}</strong></button>
  </section>
  <section class="charts">
    <div><b>每日评价 · 好评 / 低星</b>
      <div class="trend">
        <div v-for="d in data.trend" :key="d.date">
          <button v-for="key in ['good','low']" :key="key" :class="key" :style="{height: 105*d[key]/peak+'px'}"
            :title="d.date+' · '+d[key]" @click="emit('drill',{metric:key,start:d.date,end:d.date})">{{d[key] || ''}}</button>
          <button @click="emit('drill',{start:d.date,end:d.date})">{{d.date.slice(5)}}</button>
        </div>
      </div>
    </div>
    <div><b>星级分布</b>
      <button v-for="n in [5,4,3,2,1]" :key="n" class="dist" @click="emit('drill',{stars:n})">{{n}} 星
        <progress :value="data.distribution[n] || 0" :max="data.total || 1"/> {{data.distribution[n] || 0}}</button>
    </div>
  </section>
  <el-table :data="data.products.rows">
    <el-table-column label="商品 / SKU" min-width="240"><template #default="{row:r}">
      <el-button link type="primary" @click="emit('drill',r.mapped ? {mapped:r.mapped} : {store_id:r.shop_key,product:r.product_key,sku:r.sku_key})">
        {{r.title}} {{r.mapped ? '内部 SKU #'+r.mapped : [r.shop_key,r.product_key,r.sku_key].join(' / ')}}
      </el-button></template></el-table-column>
    <el-table-column prop="total" label="评价数"/>
    <el-table-column label="评分"><template #default="{row}">{{row.avg?.toFixed(2) ?? '—'}}</template></el-table-column>
    <el-table-column label="好评率"><template #default="{row}">{{rate(row.good,row.valid)}}</template></el-table-column>
    <el-table-column label="差评率"><template #default="{row}">{{rate(row.low,row.valid)}}</template></el-table-column>
    <el-table-column label="低星"><template #default="{row:r}">
      <el-button link @click="emit('drill',{metric:'low',...(r.mapped ? {mapped:r.mapped} : {store_id:r.shop_key,product:r.product_key,sku:r.sku_key})})">{{r.low}}</el-button>
    </template></el-table-column><el-table-column prop="unanswered" label="未回复"/>
  </el-table>
</template>
<style scoped>
.metrics,.charts{display:grid;gap:12px;margin:16px 0;grid-template-columns:repeat(auto-fit,minmax(120px,1fr))}
.charts{grid-template-columns:minmax(0,2fr) minmax(230px,1fr)}
button{background:none;color:inherit;border:0;cursor:pointer}
.metrics button,.charts>div{padding:16px;background:white;border:1px solid #dee6ef;border-radius:10px;text-align:left}
button:hover{color:#1364c3;background:#eff6ff}
strong{display:block;font-size:24px;margin-top:10px}
.trend{display:flex;overflow:auto;height:145px}
.trend div{display:flex;flex:1;flex-direction:column;justify-content:end;align-items:center}
.trend button{padding:0;min-width:44px}
.trend .good,.trend .low{color:white;background:#168775;overflow:hidden}
.trend .low{background:#ce5948}
.dist{display:flex;align-items:center;gap:10px;margin-top:10px;width:100%}
progress{flex:1;accent-color:#168775}
</style>
