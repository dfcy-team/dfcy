<template>
  <section aria-label="历史解析版本" class="versions">
    <h3>历史解析版本</h3>
    <p v-if="job.status === 'review'">原版仍然有效。请对比候选版后决定，采用不会自动登记。</p>
    <div v-for="item in job.revisions" :key="item.id">
      <el-button link type="primary" :disabled="busy" @click="load(item.id, 1)">对比解析版本 {{ item.version }} · {{ states[item.state] }}</el-button>
      <span>{{ item.reason }}</span>
    </div>
    <template v-if="detail">
      <p>新增 {{ detail.counts.added || 0 }} · 移除 {{ detail.counts.removed || 0 }} · 变更 {{ detail.counts.changed || 0 }} · 更正 {{ detail.counts.correction || 0 }} · 待核 {{ detail.counts.review || 0 }} · 未变 {{ detail.counts.unchanged || 0 }}</p>
      <p v-for="side in ['before', 'after']" :key="side">
        {{ side === 'before' ? '原版' : '候选版' }} · {{ detail[side].applied_rule?.name }} {{ detail[side].applied_rule?.record_version }}
        · 总额 {{ detail[side].file_total ?? '待核' }} · 差额 {{ detail[side].processing_difference ?? '待核' }}
        · 有效 {{ detail[side].counts?.valid || 0 }} · 异常 {{ detail[side].counts?.error || 0 }}
      </p>
      <table>
        <thead><tr><th>变化</th><th>原版</th><th>候选版</th></tr></thead>
        <tbody><tr v-for="(line, i) in detail.results" :key="i">
          <td>{{ labels[line.change] }}</td>
          <td v-for="row in [line.before, line.after]" :key="row === line.before ? 'before' : 'after'">
            <template v-if="row">{{ row.sheet }} 第 {{ row.row }} 行 · {{ row.order }} · {{ row.amount }} {{ row.currency }}
              · {{ archiveLabel('stores', row.store) }} / {{ archiveLabel('warehouses', row.warehouse) }}
              · {{ row.error || row.risk || '正常' }}</template>
            <template v-else>—</template>
          </td>
        </tr></tbody>
      </table>
      <el-pagination v-if="detail.pages > 1" layout="prev, pager, next" :page-count="detail.pages" :current-page="page" @current-change="load(detail.id, $event)" />
      <div v-if="detail.state === 'review' && job.summary.candidate?.id === detail.id">
        <el-input v-model="reason" placeholder="采用或放弃原因（必填）" maxlength="500" />
        <el-button :disabled="busy || !reason.trim()" @click="decide('reject_revision')">放弃候选版</el-button>
        <el-button :disabled="busy || !reason.trim()" type="primary" @click="decide('adopt_revision')">采用候选版</el-button>
      </div>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<script setup>
import { ref } from 'vue';

const props = defineProps({ job: Object, api: Function, url: String, archiveLabel: Function, busy: Boolean });
const emit = defineEmits(['decide']);
const states = { review: '待决定', adopted: '已采用', rejected: '已放弃' };
const labels = { correction:'单独更正', review:'重新复核', added: '新增', removed: '移除', changed: '变更', unchanged: '未变' };
const detail = ref(null), page = ref(1), reason = ref(''), error = ref('');
let sequence = 0;
async function load(id, number) {
  const request = ++sequence;
  error.value = '';
  if (id !== detail.value?.id) reason.value = '';
  detail.value = null;
  try {
    const result = await props.api({ url: props.url, params: { revision: id, page: number } });
    if (sequence === request) { detail.value = result; page.value = number; }
  } catch (e) { if (sequence === request) error.value = e.message || '版本读取失败'; }
}
function decide(operation) {
  if (!reason.value.trim() || props.busy) return;
  emit('decide', { operation, version: props.job.version, revision: detail.value.id, reason: reason.value.trim() });
}
</script>

<style scoped>
.versions { padding: 12px; border: 1px solid var(--el-border-color); margin: 12px 0; }
table { width: 100%; table-layout: fixed; border-collapse: collapse; }
td, th { text-align: left; padding: 6px; overflow-wrap: anywhere; border-bottom: 1px solid var(--el-border-color); }
th:first-child { width: 56px; }
</style>
