<script setup>
import {computed,ref,onMounted,onBeforeUnmount} from 'vue';
const props=defineProps({data:Object});const emit=defineEmits(['select']);const hover=ref(null);
const viewport=ref(null),width=ref(1000),LEFT=68,RIGHT=78,TOP=36,BASE=222;
const buckets=computed(()=>props.data?.buckets||[]),plotWidth=computed(()=>width.value-LEFT-RIGHT);
function axis(maximum){const target=Math.max(1,maximum)*1.12/4,power=10**Math.floor(Math.log10(target));const step=([1,2,2.5,5,7.5,10].find(n=>n*power>=target)||10)*power;return {step,max:step*4,unit:step*4>=10000?10000:1}}
const quantityAxis=computed(()=>axis(Math.max(0,...buckets.value.map(b=>b.units)))),valueAxis=computed(()=>axis(Math.max(0,...buckets.value.map(b=>Number(b.value_rmb||0)))));
const x=i=>LEFT+plotWidth.value*(i+.5)/Math.max(1,buckets.value.length),yq=v=>BASE-v/quantityAxis.value.max*(BASE-TOP),yv=v=>BASE-Number(v)/valueAxis.value.max*(BASE-TOP);
const barWidth=computed(()=>Math.min(68,plotWidth.value/Math.max(1,buckets.value.length)*.48));
const inside=b=>BASE-yq(b.units)>=28,quantityY=b=>inside(b)?yq(b.units)+18:yq(b.units)-8;
const valueY=b=>Math.max(28,Math.min(yv(b.value_rmb)-14,quantityY(b)-23));
const tick=(v,a)=>(v/a.unit).toLocaleString('zh-CN',{maximumFractionDigits:2});
let observer;onMounted(()=>{const measure=()=>{width.value=Math.max(960,Math.round(viewport.value?.clientWidth||1000))};measure();observer=new ResizeObserver(measure);observer.observe(viewport.value)});onBeforeUnmount(()=>observer?.disconnect());
const money=v=>v==null?'—':`¥${Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
const segments=computed(()=>{const groups=[];let a=[];buckets.value.forEach((b,i)=>{if(b.value_rmb==null){if(a.length)groups.push(a.join(' '));a=[]}else a.push(`${x(i)},${yv(b.value_rmb)}`)});if(a.length)groups.push(a.join(' '));return groups});
</script>
<template><section class="age-chart">
<header class="chart-heading"><h2>库龄结构分布</h2><div class="legend"><span class="quantity-legend"><i/>库存数量</span><span class="value-legend"><i/>人民币货值</span></div><span class="axis-explanation">双轴独立刻度，同高度不代表相同占比</span></header>
<div ref="viewport" class="chart-viewport"><svg :viewBox="`0 0 ${width} 270`" :style="{width:width+'px'}" role="group" aria-label="库龄结构数量与人民币货值双纵轴图">
<text :x="LEFT" y="17" class="quantity-axis">库存数量（{{ quantityAxis.unit===10000?'万件':'件' }}）</text><text :x="width-RIGHT" y="17" text-anchor="end" class="value-axis">货值（人民币{{ valueAxis.unit===10000?'万元':'元' }}）</text>
<g v-for="n in [0,1,2,3,4]" :key="n"><line :x1="LEFT" :y1="BASE-n*(BASE-TOP)/4" :x2="width-RIGHT" :y2="BASE-n*(BASE-TOP)/4" stroke="#e0e7f0"/><text :x="LEFT-10" :y="BASE+4-n*(BASE-TOP)/4" text-anchor="end" class="quantity-axis">{{ tick(quantityAxis.step*n,quantityAxis) }}</text><text :x="width-RIGHT+10" :y="BASE+4-n*(BASE-TOP)/4" class="value-axis">{{ tick(valueAxis.step*n,valueAxis) }}</text></g>
<rect v-for="(b,i) in buckets" :key="'bar'+b.key" :x="x(i)-barWidth/2" :y="yq(b.units)" :width="barWidth" :height="BASE-yq(b.units)" fill="#1767ea" rx="3"/>
<polyline v-for="(points,i) in segments" :key="i" :points="points" fill="none" stroke="#ef821c" stroke-width="2.5"/>
<g v-for="(b,i) in buckets" :key="b.key" role="button" tabindex="0" :aria-label="`${b.label} ${b.units}件 ${money(b.value_rmb)}，查看明细`" @mouseenter="hover=b" @mouseleave="hover=null" @focus="hover=b" @blur="hover=null" @click="emit('select',b,$event)" @keydown.enter.prevent="emit('select',b,$event)" @keydown.space.prevent="emit('select',b,$event)">
<rect :x="x(i)-plotWidth/buckets.length/2+4" y="23" :width="plotWidth/buckets.length-8" height="233" fill="transparent"/>
<text :x="x(i)" :y="quantityY(b)" text-anchor="middle" :class="['quantity-label',{'inside-bar':inside(b)}]">{{ b.units.toLocaleString() }}件</text>
<template v-if="b.value_rmb!=null"><line v-if="yv(b.value_rmb)-valueY(b)>30" :x1="x(i)" :x2="x(i)" :y1="valueY(b)+5" :y2="yv(b.value_rmb)-7" stroke="#ef821c" stroke-dasharray="2 3"/><circle :cx="x(i)" :cy="yv(b.value_rmb)" r="4" fill="white" stroke="#ef821c" stroke-width="2.5"/><text :x="x(i)" :y="valueY(b)" text-anchor="middle" class="value-label">{{ money(b.value_rmb) }}</text></template>
<text :x="x(i)" y="246" text-anchor="middle">{{ b.label }}</text></g></svg></div>
<p class="chart-status" role="status">{{ hover ? `${hover.label}：库存 ${hover.units.toLocaleString()}件；已知成本货值 ${money(hover.value_rmb)}；缺失成本 ${hover.missing_cost_units||0}件` : '点击柱形或折线节点查看区间明细；支持键盘 Enter / 空格。' }}</p>
<p v-if="!buckets.some(b=>b.value_rmb!=null)" class="note">暂无已确认人民币货值</p><p class="note">缺失成本库存：{{ (data?.missing_cost_units||0).toLocaleString() }}件，未计入货值；数量仍计入库存。{{ data?.non_rmb_units ? `另有${data.non_rmb_units}件非人民币成本未折算。` : '' }}</p></section></template>
<style scoped>
.age-chart{margin:12px 0;padding:10px 16px;background:#fff;border:1px solid #dce5f2;border-radius:10px;min-width:0}.chart-heading{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:4px}.chart-heading h2{margin:0;font-size:17px}.legend{display:flex;gap:16px;font-size:12px}.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{display:inline-block;width:12px;height:10px;background:#1767ea;border-radius:2px}.value-legend i{height:3px;background:#ef821c}.axis-explanation{margin-left:auto;color:#64748b;font-size:12px}.quantity-legend,.quantity-axis{color:#1767ea;fill:#1767ea}.value-legend,.value-axis{color:#b95000;fill:#b95000}.chart-viewport{overflow-x:auto;overflow-y:hidden}svg{display:block;height:270px;font-size:12px;max-width:none}.quantity-label{fill:#155bd6;font-size:12px;font-weight:600;paint-order:stroke;stroke:#fff;stroke-width:3px;stroke-linejoin:round}.quantity-label.inside-bar{fill:#fff;stroke:#1767ea;stroke-width:3px;font-size:11px}.value-label{fill:#a94700;font-size:12px;paint-order:stroke;stroke:#fff;stroke-width:4px;stroke-linejoin:round}g[role=button]{cursor:pointer}g[role=button]:focus{outline:2px solid #1767ea;outline-offset:-2px}.chart-status{margin:0 0 4px;min-height:18px;color:#475569;font-size:12px}.note{margin:0;color:#64748b;font-size:12px}@media(max-width:1100px){.axis-explanation{margin-left:0}.chart-heading{gap:8px 16px}}
</style>
