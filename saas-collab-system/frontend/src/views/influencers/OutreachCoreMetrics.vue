<template>
  <section class="outreach-core" aria-label="建联核心数据">
    <header>
      <div>
        <strong>{{ task.task_no }} · {{ task.task_name || task.product_name_snapshot }}</strong>
        <p>{{ task.store_name || '店铺' }} · 商品 ID {{ task.external_product_id }}</p>
      </div>
      <span class="snapshot-label">{{ metrics.pending_date ? `待审核快照 ${metrics.pending_date}` : '待审核未采集' }}</span>
    </header>
    <div class="metric-grid">
      <div class="metric" data-tone="sent">
        <span>已发送建联人数</span>
        <strong>{{ metrics.sent ?? '待核验' }}</strong>
        <small>成功发送记录去重</small>
      </div>
      <div class="metric" data-tone="pending">
        <span>待审核申请人数</span>
        <strong>{{ metrics.pending_review ?? '待采集' }}</strong>
        <small>{{ metrics.pending_date && !metrics.pending_is_today ? '最近一次快照，不是今日数据' : '每天按达人去重，不计入总人数' }}</small>
      </div>
      <div class="metric" data-tone="approved">
        <span>通过人数</span>
        <strong>{{ metrics.approved }}</strong>
        <small>系统有效送样达人去重</small>
      </div>
    </div>
    <footer>
      <div><b>最终总人数：{{ metrics.total }}</b><p>只算系统送样达人，不把待审核人数加进去。取消和删除的送样不计入。</p></div>
      <div v-if="metrics.conversion_rate"><b>综合建联转化率：{{ metrics.conversion_rate }}</b><p>通过人数 ÷ 已发送建联人数</p></div>
      <p v-else>发送人数或同周期证据尚未核实，不计算转化率。</p>
    </footer>
  </section>
</template>

<script setup>
defineProps({ task: { type: Object, required: true }, metrics: { type: Object, required: true } });
</script>

<style scoped>
.outreach-core { --ink: #172b38; --muted: #4d6570; color: var(--ink); }
header { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }
header strong { font-size: 15px; }
p { margin: 4px 0 0; color: var(--muted); line-height: 1.55; }
.snapshot-label { padding: 5px 9px; border-radius: 6px; background: #edf5f2; color: #23564b; font-size: 12px; }
.metric-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.metric { display: grid; gap: 5px; padding: 14px; border: 1px solid #dce8e6; border-radius: 9px; background: #f3f8f8; }
.metric[data-tone="pending"] { background: #fff8e9; border-color: #f1e1bc; }
.metric[data-tone="approved"] { background: #ebf7ef; border-color: #d2e8d9; }
.metric span { font-weight: 600; }
.metric strong { font-size: 29px; font-variant-numeric: tabular-nums; line-height: 1.25; }
.metric small { color: var(--muted); line-height: 1.4; }
footer { display: grid; gap: 7px; margin-top: 13px; padding: 12px 14px; border-left: 3px solid #2b7260; background: #f5f8fa; }
@media (max-width: 560px) {
  .metric-grid { grid-template-columns: 1fr; }
  .metric { grid-template-columns: 1fr auto; }
  .metric small { grid-column: 1 / -1; }
}
</style>
