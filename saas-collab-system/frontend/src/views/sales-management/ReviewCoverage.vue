<script setup>
import { stamp } from './reviewWorkspace'
defineProps({data:Object})
</script>
<template>
  <div v-if="data?.sync_kind">
    <b>{{data.sync_kind}} · {{data.coverage_complete?'本轮查询结束':'查询未完成'}}</b>
    <p v-if="data.requested_from">请求区间 {{stamp(data.requested_from)}} 至 {{stamp(data.requested_until)}}（不含结束时刻）</p>
    <p v-if="data.earliest">本轮读到的有效评价发表时间 {{stamp(data.earliest)}} 至 {{stamp(data.latest)}} · 北京时间</p>
    <p v-else>本轮暂无有效样本，无法确定最早覆盖时间。</p>
    <p v-if="data.gap_from">上次同步至本次查询起点存在缺口 {{stamp(data.gap_from)}} 至 {{stamp(data.gap_until)}}，请核对平台历史。</p>
    <small>{{data.gap}}</small>
  </div>
</template>
