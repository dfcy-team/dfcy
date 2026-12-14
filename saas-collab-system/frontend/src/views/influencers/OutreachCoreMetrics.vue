<template>
  <section class="outreach-core" aria-label="建联核心数据">
    <header>
      <h3>建联核心数据</h3>
      <span v-if="metrics.daily_applications" class="snapshot-label">申请统计截至 {{ metrics.daily_applications.end }}</span>
    </header>
    <div class="metric-grid">
      <div class="metric" data-tone="sent">
        <span>已发送建联人数</span>
        <strong>{{ metrics.sent ?? '待核验' }}</strong>
        <small>成功发送记录去重</small>
      </div>
      <div class="metric" data-tone="applications">
        <span>申请达人总数</span>
        <strong>{{ metrics.daily_applications?.people ?? '待采集' }}</strong>
        <small>本商品全部状态 · 跨天去重</small>
        <small v-if="metrics.daily_applications?.complete === false">未取全，仅显示已核实下限</small>
      </div>
      <div class="metric" data-tone="approved">
        <span>通过人数</span>
        <strong>{{ metrics.approved }}</strong>
        <small>系统有效送样达人去重</small>
      </div>
    </div>
    <details v-if="metrics.daily_applications" class="daily-applications" :key="metrics.daily_applications.start">
      <summary>每日申请人数 · 全期去重 {{ metrics.daily_applications.people }} 人</summary>
      <p>{{ metrics.daily_applications.start }} 至 {{ metrics.daily_applications.end }}（北京）</p>
      <p>按申请创建日去重，含待审核、通过、拒绝和取消。跨日可重复，不计入送样总人数。</p>
      <p v-if="!metrics.daily_applications.complete" class="partial">平台分页未取完，人数为下限；未核实不等于 0。</p>
      <pre tabindex="0" aria-label="按日期倒序排列的申请人数">{{ metrics.daily_applications.lines }}</pre>
    </details>
    <details v-if="metrics.pending_date" class="daily-applications" :key="metrics.pending_start">
      <summary>每日待审核人数 · 最近快照 {{ metrics.pending_review }} 人</summary>
      <p>任务开始于 {{ metrics.pending_start }} · 快照覆盖 {{ metrics.pending_days }}/{{ metrics.pending_expected_days }} 天</p>
      <p>仅统计申请创建于任务期间、在快照中处于待审核状态的达人。不与全部申请人数相加。</p>
      <p v-if="metrics.pending_days < metrics.pending_expected_days" class="partial">仅列出已有快照，缺失日期不计为 0。</p>
      <pre tabindex="0" aria-label="每日待审核人数">{{ metrics.pending_lines }}</pre>
    </details>
    <footer>
      <div><b>有效送样人数：{{ metrics.total }}</b><p>申请总数按任务期间的申请创建时间统计，同一达人跨天、跨状态只算一次。送样人数单独统计，不与申请人数相加。</p></div>
      <div v-if="metrics.conversion_rate"><b>综合建联转化率：{{ metrics.conversion_rate }}</b><p>通过人数 ÷ 已发送建联人数</p></div>
      <p v-else>发送人数或同周期证据尚未核实，不计算转化率。</p>
    </footer>
  </section>
</template>

<script setup>
defineProps({ metrics: { type: Object, required: true } });
</script>

<style scoped>
.daily-applications { margin-top: 12px; background: white; border: 1px solid #cfe5df; padding: 12px; border-radius: 9px; }
.daily-applications summary { color: #105c50; cursor: pointer; font-weight: 600; }
.daily-applications .partial { color: #925400; }
.daily-applications pre { max-height: 224px; overflow: auto; margin: 10px 0 0; background: repeating-linear-gradient(#f0f8f6 0 32px, white 32px 64px); padding-inline: 10px; font: 14px/32px Consolas, monospace; }
.outreach-core { --ink: #172b38; --muted: #4d6570; color: var(--ink); margin-top: 16px; padding: 14px; border: 1px solid #dce8e6; border-radius: 10px; background: linear-gradient(135deg, #edf8f5, #fafcfb); overflow-wrap: anywhere; }
header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
header h3 { margin: 0; font-size: 15px; color: #155e50; }
p { margin: 4px 0 0; color: var(--muted); line-height: 1.55; }
.snapshot-label { padding: 5px 9px; border-radius: 6px; background: #edf5f2; color: #23564b; font-size: 12px; }
.metric-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.metric { display: grid; gap: 5px; padding: 10px; border: 1px solid #dce8e6; border-radius: 9px; background: #f3f8f8; }
.metric[data-tone="applications"] { background: #fff8e9; border-color: #f1e1bc; }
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
