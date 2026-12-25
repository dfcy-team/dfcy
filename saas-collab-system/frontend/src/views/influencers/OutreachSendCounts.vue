<template>
  <section class="outreach-sends" aria-label="建联发送成功次数">
    <b>建联发送成功次数</b>
    <strong>{{ sends.total == null ? (sends.pending ? '待核验' : '未匹配') : sends.total + ' 次' }}</strong>
    <span>邀请函 {{ sends.invite ?? '—' }} · 私信 {{ sends.message ?? '—' }}</span>
    <small v-if="sends.window_start">统计 {{ sends.window_start }} 至 {{ sends.window_end || sends.captured.slice(0, 10) }}</small>
    <small v-if="sends.pending">另有 {{ sends.pending }} 条待核，未计入</small>
    <small v-if="sends.running">部分记录运行中，显示当前进度</small>
    <small>同步 {{ sends.captured }}（北京） · 非去重人数</small>
  </section>
</template>

<script setup>
defineProps({ sends: { type: Object, required: true } });
</script>

<style scoped>
.outreach-sends { display: flex; align-items: baseline; gap: 6px 12px; flex-wrap: wrap; padding: 12px; margin: 12px 0; background: #f2faf7; border: 1px solid #d4e9e2; border-radius: 8px; }
.outreach-sends strong { color: #136c5c; font-size: 18px; }
.outreach-sends small { flex-basis: 100%; color: #526575; }
</style>
