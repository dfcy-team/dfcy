import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const BASE_SHA256 = 'da2ae1b4ade713cee43348e0e07f591a29527f98e4d42393ac34b96eccec99c0';
const MARKER = 'a("section",Vn,[a("div",Cn,[e[90]||(e[90]=a("h3",null,"送样信息",-1))';

// Render only authorized API data in the task drawer. No pilot data goes into the asset.
function renderOutreachCyclePilot(h, cycle) {
  if (cycle?.source !== 'application_create_time') return null;
  const entries = [
    ['已发送建联人数', cycle.invited, '待核验'],
    ['样品申请人数', cycle.applications, '待采集'],
    ['审批通过人数', cycle.approved, '待核验'],
    ['达人回应率', cycle.creator_response_rate, '—'],
    ['样品通过率', cycle.sample_approval_rate, '—'],
    ['综合建联转化率', cycle.outreach_conversion_rate, '—'],
  ];
  return h('section', { class: 'detail-section', 'aria-label': '建联周期统计' }, [
    h('h3', null, '建联周期统计'),
    h('div', { class: 'detail-facts' }, entries.map(([label, value, empty]) =>
      h('div', { key: label }, [h('span', null, label), h('b', null, String(value ?? empty))]))),
    h('small', { class: 'detail-note' },
      `仅统计任务开始后至完成时的申请。${cycle.reviewed ? '审批已复核' : '首次采集'}：${cycle.observation_date ?? '—'}`),
    cycle.invited == null
      ? h('small', { class: 'detail-note' }, '缺少成功发送记录，回应率和综合转化率暂不计算。')
      : null,
  ]);
}

export { renderOutreachCyclePilot };

export function prepareOutreachCycleAsset(bytes) {
  if (createHash('sha256').update(bytes).digest('hex') !== BASE_SHA256) {
    throw new Error('The live task asset no longer matches the reviewed baseline');
  }
  const source = bytes.toString('utf8');
  if (source.split(MARKER).length !== 2 || source.includes('renderOutreachCyclePilot')) {
    throw new Error('The task drawer insertion point is not unique');
  }
  return source.replace(MARKER, 'renderOutreachCyclePilot(a,d.value.outreach_cycle),' + MARKER)
    + '\n' + renderOutreachCyclePilot.toString() + '\n';
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [input, output] = process.argv.slice(2);
  if (!input || !output) throw new Error('Usage: node <script> <baseline-asset> <staged-asset>');
  writeFileSync(output, prepareOutreachCycleAsset(readFileSync(input)), { flag: 'wx' });
}
