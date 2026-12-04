<script setup>
import {computed,ref} from 'vue';
const props=defineProps({data:Object});const emit=defineEmits(['select']);const hover=ref(null);
const buckets=computed(()=>props.data?.buckets||[]),qmax=computed(()=>Math.max(1,...buckets.value.map(b=>b.units))*1.2),vmax=computed(()=>Math.max(1,...buckets.value.map(b=>Number(b.value_rmb||0)))*1.2);
const x=i=>100+i*140,yq=v=>300-v/qmax.value*230,yv=v=>300-Number(v)/vmax.value*230;
const money=v=>v==null?'—':`¥${Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
const segments=computed(()=>{const groups=[];let a=[];buckets.value.forEach((b,i)=>{if(b.value_rmb==null){if(a.length)groups.push(a.join(' '));a=[]}else a.push(`${x(i)},${yv(b.value_rmb)}`)});if(a.length)groups.push(a.join(' '));return groups});
</script>
<template><section class="age-chart"><h2>库龄结构分布 <small>数量与人民币货值</small></h2><p class="legend">🟦 库存数量　<span>━ 库存货值（人民币）</span></p>
<svg viewBox="0 0 920 355" role="group" aria-label="库龄结构数量与人民币货值双纵轴图"><text x="15" y="20">库存数量（件）</text><text x="765" y="20">货值（人民币元）</text><g v-for="n in [0,1,2,3,4]" :key="n"><line x1="55" :y1="300-n*57.5" x2="855" :y2="300-n*57.5" stroke="#e0e7f0"/><text x="50" :y="304-n*57.5" text-anchor="end">{{ Math.round(qmax*n/4).toLocaleString() }}</text><text x="860" :y="304-n*57.5">{{ Math.round(vmax*n/4).toLocaleString() }}</text></g>

<rect v-for="(b,i) in buckets" :key="'bar'+b.key" :x="x(i)-35" :y="yq(b.units)" width="70" :height="300-yq(b.units)" fill="#1767ea" rx="3"/>
<polyline v-for="(points,i) in segments" :key="i" :points="points" fill="none" stroke="#ef821c" stroke-width="3"/>
<g v-for="(b,i) in buckets" :key="b.key" role="button" tabindex="0" :aria-label="`${b.label} ${b.units}件 ${money(b.value_rmb)}，查看明细`" @mouseenter="hover=b" @mouseleave="hover=null" @focus="hover=b" @blur="hover=null" @click="emit('select',b,$event)" @keydown.enter.prevent="emit('select',b,$event)" @keydown.space.prevent="emit('select',b,$event)">
<rect :x="x(i)-45" y="35" width="90" height="285" fill="transparent"/>
<text :x="x(i)" :y="Math.max(50,yq(b.units)-7)" text-anchor="middle" fill="#155bd6">{{ b.units.toLocaleString() }}件</text>
<circle v-if="b.value_rmb!=null" :cx="x(i)" :cy="yv(b.value_rmb)" r="5" fill="white" stroke="#ef821c" stroke-width="3"/><text v-if="b.value_rmb!=null" :x="x(i)" :y="Math.max(33,yv(b.value_rmb)-24)" text-anchor="middle" fill="#b95000">{{ money(b.value_rmb) }}</text><text :x="x(i)" y="327" text-anchor="middle">{{ b.label }}</text></g></svg>
<p v-if="hover" role="status">{{ hover.label }}：库存 {{ hover.units }}件；已知成本货值 {{ money(hover.value_rmb) }}；缺失成本 {{ hover.missing_cost_units }}件</p>
<p v-if="!buckets.some(b=>b.value_rmb!=null)">暂无已确认人民币货值</p><p class="note">缺失成本库存：{{ data?.missing_cost_units||0 }}件，未计入货值；数量仍计入库存。{{ data?.non_rmb_units ? `另有${data.non_rmb_units}件非人民币成本未折算。` : '' }} 点击区间可查看明细。</p></section></template>
<style scoped>.age-chart{margin:16px 0;padding:16px;background:#fff;border:1px solid #dce5f2;border-radius:10px}.age-chart h2{margin:0;font-size:19px}.age-chart small{font-size:13px;color:#64748b}.legend{text-align:center}.legend span{color:#c85b00}svg{width:100%;min-width:700px;font-size:11px}.age-chart{overflow:auto}g[role=button]{cursor:pointer}g[role=button]:focus{outline:2px solid #1767ea}.note{color:#64748b;font-size:12px}</style>
