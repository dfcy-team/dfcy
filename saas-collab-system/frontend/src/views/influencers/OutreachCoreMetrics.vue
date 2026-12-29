<template>
  <section class="outreach-core" aria-label="建联核心数据">
    <header>
      <h3>建联核心数据</h3>
      <span v-if="metrics.daily_applications" class="snapshot-label">申请统计截至 {{ combined?.end ?? metrics.daily_applications.end }}</span>
    </header>
    <div class="metric-grid">
      <div class="metric" data-tone="sent">
        <span>建联发送成功总次数</span>
        <strong>{{ !sends ? '未同步' : sends.total == null ? (sends.pending || sends.invite_source ? '待核验' : '期内无记录') : sends.total + ' 次' }}</strong>
        <small>{{ sends && sends.total == null && !sends.pending && !sends.invite_source ? '下发日起，飞书无同店同商品记录' : '邀请函 + 私信，非去重人数' }}</small>
      </div>
      <div class="metric" data-tone="applications">
        <span>申请达人总数</span>
        <strong>{{ combinedMode ? (combined?.complete ? combined.people : combined ? '待核验' : '待采集') : metrics.daily_applications?.people ?? '待采集' }}</strong>
        <small v-if="combinedMode && combined?.complete">待审核 {{ combined.pending }} + 送样 {{ metrics.approved }} − 重合 {{ combined.overlap }}</small>
        <small v-else-if="combinedMode">待审核与有效送样合并去重，数据尚未核实</small>
        <small v-else>任务期全部状态 · 跨天去重</small>
        <small v-if="metrics.daily_applications?.awaiting_final">待补齐至任务完成时间，当前仅显示已核实人数</small>
        <small v-else-if="!combinedMode && metrics.daily_applications?.complete === false">未取全，仅显示已核实下限</small>
      </div>
      <div class="metric" data-tone="approved">
        <span>通过人数</span>
        <strong>{{ metrics.approved }}</strong>
        <small>系统有效送样达人去重</small>
      </div>
    </div>
    <details v-if="metrics.daily_applications" class="daily-applications" :key="metrics.daily_applications.start">
      <summary>每日申请人数 · 任务期新增去重 {{ metrics.daily_applications.people }} 人</summary>
      <p>{{ metrics.daily_applications.start }} 至 {{ metrics.daily_applications.end }}（北京）</p>
      <p v-if="growth.length">含全部申请状态。每位达人只在任务期内首次申请当天计入新增。</p>
      <p v-if="metrics.daily_applications.complete === false" class="partial">数据未取全，累计仅显示已核实下限，新增待核实。</p>
      <div v-if="growth.length" class="growth-scroll" tabindex="0">
        <table aria-label="任务期每日申请达人统计">
          <thead><tr><th scope="col">日期</th><th scope="col">累计人数</th><th scope="col">当天新增</th></tr></thead>
          <tbody>
            <tr v-for="row in growth" :key="row.date">
              <th scope="row">{{ row.date }}</th>
              <td>{{ metrics.daily_applications.complete === false ? (row.cumulative ? '≥' + row.cumulative : '待核实') : row.cumulative }}</td>
              <td>{{ row.new ?? '待核实' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <template v-else-if="metrics.daily_applications.lines">
        <p>历史报表仅有当日申请人数，无法确定跨天新增。</p>
        <pre tabindex="0" aria-label="历史每日申请人数">{{ metrics.daily_applications.lines }}</pre>
      </template>
    </details>
    <footer>
      <div><b>有效送样人数：{{ metrics.total }}</b><p v-if="combinedMode">申请总数合并本店本商品最近一次采集的待审核达人和本任务有效送样达人，含任务开始前申请且仍待审核的人，同一达人只算一次。</p><p v-else>按任务期申请创建时间统计，跨天、跨状态去重。</p></div>
      <div class="rate-grid">
        <div v-for="rate in rates" :key="rate.name">
          <span>{{ rate.name }}</span><b>{{ rate.value }}</b>
          <small>{{ rate.formula }}</small>
        </div>
      </div>
      <p v-if="verifiedCycle">同周期核验：{{ cycle.start_date }} 至 {{ cycle.end_date || '最近采集' }}，
        发送 {{ cycle.invited == null ? '待核验' : cycle.invited + ' 人' }}、申请 {{ cycle.applications }} 人、通过 {{ cycle.approved == null ? '待核验' : cycle.approved + ' 人' }}。
        按任务期申请统计，与上方待审核和送样合并人数可能不同。</p>
      <p v-else-if="metrics.sent != null">已发送建联人数：{{ metrics.sent }} 人，按成功收件人去重，不使用发送次数。</p>
      <p v-else-if="inviteOnly">本期仅有邀请函，按 TikTok 去重邀请 {{ sends.invited_people }} 人计算。</p>
      <p v-else-if="inviteReference">私信人数未核实，回应率和综合转化率仅以 TikTok 去重邀请 {{ sends.invited_people }} 人作参考，不代表全部渠道。</p>
      <p v-else>暂无同周期去重发送人数，发送次数不代替人数。</p>
      <p>分母为零或数据未核实显示「—」。申请可能含主动申请，并非都来自邀请。</p>
    </footer>
  </section>
</template>

<script setup>
import { computed } from 'vue';
const props = defineProps({ sends: Object, cycle: Object, metrics: { type: Object, required: true } });
const combinedMode = computed(() => Object.hasOwn(props.metrics.daily_applications ?? {}, 'combined'));
const combined = computed(() => props.metrics.daily_applications?.combined);
const verifiedCycle = computed(() => props.cycle?.applications != null);
const hasInvites = computed(() => props.sends?.invite_source === 'TikTok' && props.sends.invite_captured &&
  !props.sends.pending && !props.sends.running && props.sends.invited_people != null);
const inviteOnly = computed(() => hasInvites.value && props.sends.message === 0);
const inviteReference = computed(() => hasInvites.value && props.sends.message == null &&
  props.sends.total != null && props.sends.total === props.sends.invite && props.metrics.sent == null && !verifiedCycle.value);
const rates = computed(() => {
  const report = props.metrics.daily_applications;
  const cycle = verifiedCycle.value ? props.cycle : null;
  // Once the task cohort is known, never fill a missing count from another window.
  const sent = cycle ? cycle.invited : props.metrics.sent ??
    (inviteOnly.value || inviteReference.value ? props.sends.invited_people : null);
  const applicants = combinedMode.value ? combined.value : report;
  const applied = cycle ? cycle.applications :
    (applicants?.complete && !report?.awaiting_final ? applicants.people : null);
  const approved = cycle ? cycle.approved : props.metrics.approved;
  function rate(name, formula, numerator, denominator) {
    const valid = Number.isInteger(numerator) && numerator >= 0 && Number.isInteger(denominator) && denominator > 0;
    return { name, formula: valid ? numerator + ' ÷ ' + denominator : formula,
      value: valid ? (Math.round(numerator * 10000 / denominator) / 100).toFixed(2) + '%' : '—' };
  }
  return [
    rate(inviteReference.value ? '邀请回应率（参考）' : '达人回应率', '申请 ÷ 发送人数', applied, sent),
    rate('样品通过率', '通过 ÷ 申请', approved, applied),
    rate(inviteReference.value ? '邀请转化率（参考）' : '综合建联转化率', '通过 ÷ 发送人数', approved, sent)
  ];
});
const growth = computed(() => {
  const report = props.metrics.daily_applications;
  if (report?.growth?.length) return report.growth;
  if (!report?.complete || !report.lines) return [];
  // Legacy daily totals are additive only when they prove there was no overlap.
  const rows = [];
  let cumulative = 0;
  for (const line of report.lines.trim().split('\n').reverse()) {
    const match = line.trim().match(/^(\d{4}-\d{2}-\d{2})\s+(\d+)\s*人$/);
    if (!match) return [];
    const count = Number(match[2]);
    cumulative += count;
    rows.push({ date: match[1], cumulative, new: count });
  }
  return cumulative === Number(report.people) ? rows.reverse() : [];
});
</script>

<style scoped>
.daily-applications { margin-top: 12px; background: white; border: 1px solid #cfe5df; padding: 12px; border-radius: 9px; }
.daily-applications summary { color: #105c50; cursor: pointer; font-weight: 600; }
.daily-applications .partial { color: #925400; }
.growth-scroll { max-height: 232px; overflow: auto; margin-top: 10px; border: 1px solid #dce8e6; border-radius: 7px; }
.growth-scroll table { width: 100%; border-spacing: 0; font-size: 13px; font-variant-numeric: tabular-nums; }
.growth-scroll :is(th, td) { padding: 8px clamp(4px, 1vw, 12px); text-align: right; }
.growth-scroll th:first-child { text-align: left; }
.growth-scroll thead th { position: sticky; top: 0; background: #e5f3ef; color: #155e50; }
.growth-scroll tbody th { font-weight: 400; }
.growth-scroll tbody tr:nth-child(even) { background: #f5faf8; }
.growth-scroll td:last-child { color: #08765c; font-weight: 600; }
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
.rate-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)); gap: 8px; }
.rate-grid b { display: block; font-size: 17px; color: #155e50; font-variant-numeric: tabular-nums; }
.rate-grid small { color: var(--muted); }
footer { display: grid; gap: 7px; margin-top: 13px; padding: 12px 14px; border-left: 3px solid #2b7260; background: #f5f8fa; }
@media (max-width: 560px) {
  .metric-grid { grid-template-columns: 1fr; }
  .metric { grid-template-columns: 1fr auto; }
  .metric small { grid-column: 1 / -1; }
}
</style>
