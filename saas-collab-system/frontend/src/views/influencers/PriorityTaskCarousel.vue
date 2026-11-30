<template>
  <section class="priority-carousel" aria-labelledby="priority-title">
    <div class="heading">
      <h2 id="priority-title">重点建联任务</h2>
    </div>
    <p v-if="error" role="status">未能加载重点任务，请刷新动态重试。</p>
    <ul v-else-if="visibleGroups.length" class="tasks">
      <li v-for="{ priority, label, task, position, count } in visibleGroups" :key="priority" class="task">
        <span class="badge" :data-priority="priority">{{ label }}</span>
        <div class="task-content" aria-live="polite">
          <strong>{{ task.task_no }}</strong>
          <span class="name" :title="task.task_name">{{ task.task_name || '—' }}</span>
        </div>
        <nav v-if="count > 1" :aria-label="`${label}任务翻页`">
          <button type="button" class="previous" :aria-label="`上一条${label}任务`" @click="move(priority, -1)"><span aria-hidden="true"></span></button>
          <span>{{ position + 1 }} / {{ count }}</span>
          <button type="button" class="next" :aria-label="`下一条${label}任务`" @click="move(priority, 1)"><span aria-hidden="true"></span></button>
        </nav>
      </li>
    </ul>
    <p v-else-if="loading || !normalError" role="status">{{ loading ? '正在加载重点任务…' : '暂无重点建联任务' }}</p>
    <p v-if="!error && normalError" role="status">未能加载普通任务，请刷新动态重试。</p>
  </section>
</template>

<script setup>
import { computed, reactive, watch } from 'vue';
const props = defineProps({
  groups: { type: Object, default: () => ({}) },
  loading: Boolean,
  error: Boolean,
  normalError: Boolean,
});
const labels = { urgent: '紧急', high: '高', normal: '普通' };
const cursors = reactive({ urgent: 0, high: 0, normal: 0 });
const visibleGroups = computed(() => Object.entries(labels).flatMap(([priority, label]) => {
  const tasks = props.groups[priority] || [];
  if (!tasks.length) return [];
  const position = Math.min(cursors[priority], tasks.length - 1);
  return [{ priority, label, task: tasks[position], position, count: tasks.length }];
}));
watch(() => Object.keys(labels).map(priority => props.groups[priority]?.length || 0), counts => {
  Object.keys(labels).forEach((priority, i) => {
    cursors[priority] = Math.min(cursors[priority], Math.max(0, counts[i] - 1));
  });
});
function move(priority, delta) {
  const group = visibleGroups.value.find(row => row.priority === priority);
  if (group?.count > 1) cursors[priority] = (group.position + delta + group.count) % group.count;
}
</script>

<style scoped>
.priority-carousel { min-width: 0; background: white; border: 1px solid #dce5ef; border-radius: 12px; padding: 12px; }
.heading, nav, .task, .task-content { display: flex; align-items: center; gap: 8px; }
.heading { justify-content: space-between; }
h2 { margin: 0; color: #155e50; font-size: 13px; }
nav { flex-shrink: 0; font-size: 12px; color: #64748b; }
button { background: #f5f8fc; color: #2459cf; border: 1px solid #dce5ef; border-radius: 5px; cursor: pointer; width: 26px; height: 26px; font-size: 18px; }
button { display: grid; place-items: center; }
button span { width: 0; height: 0; border-block: 4px solid transparent; }
.previous span { border-right: 6px solid currentColor; }
.next span { border-left: 6px solid currentColor; }
.tasks { list-style: none; padding: 0; margin: 5px 0 0; }
.task { font-size: 12px; min-height: 24px; animation: reveal .18s ease-out; }
.task strong, .badge { flex-shrink: 0; }
.task-content { min-width: 0; flex: 1; }
.name { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.badge { min-width: 32px; text-align: center; padding: 2px 4px; color: #b45309; background: #fff7ed; border-radius: 4px; }
.badge[data-priority="urgent"] { color: #b42318; background: #fff1f0; }
.badge[data-priority="normal"] { color: #3f6212; background: #f0fdf4; }
p { color: #64748b; font-size: 12px; }
@keyframes reveal { from { opacity: .4; transform: translateX(8px); } to { opacity: 1; transform: translateX(0); } }
@media(prefers-reduced-motion:reduce) { .task { animation: none; } }
</style>
