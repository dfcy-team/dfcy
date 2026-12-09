<template>
  <div class="assignee-picker">
    <div class="assignee-search">
      <label>搜索完成人
        <input v-model.trim="query" maxlength="80" placeholder="姓名或账号" :disabled="disabled"
          @keydown.enter.prevent="search" />
      </label>
      <button type="button" :disabled="disabled || busy" @click="search">{{ busy ? '加载中…' : '搜索' }}</button>
    </div>
    <small v-if="message" role="status">{{ message }}</small>
    <label>指定完成人（选填）
      <select :value="modelValue?.id ?? ''" :disabled="disabled" @change="selectPerson">
        <option value="">不指定，由处理人自行接收</option>
        <option v-for="person in options" :key="person.id" :value="person.id">
          {{ person.full_name ? `${person.full_name}（${person.username}）` : person.username }}
        </option>
      </select>
    </label>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { requestApi } from '../../api/request';

const props = defineProps({ modelValue: Object, url: { type: String, required: true }, disabled: Boolean });
const emit = defineEmits(['update:modelValue']);
const query = ref('');
const matches = ref([]);
const message = ref('');
const busy = ref(false);
let searchVersion = 0;
onMounted(search);
onUnmounted(() => { searchVersion++; });
const options = computed(() => {
  const selected = props.modelValue;
  return selected && !matches.value.some(person => person.id === selected.id)
    ? [selected, ...matches.value] : matches.value;
});

function selectPerson(event) {
  emit('update:modelValue', options.value.find(person => String(person.id) === event.target.value) ?? null);
}

async function search() {
  if (props.disabled || busy.value) return;
  const version = ++searchVersion;
  busy.value = true;
  message.value = '';
  matches.value = [];
  try {
    const result = await requestApi({ method: 'get', url: props.url, params: { assignee_q: query.value } });
    if (version !== searchVersion) return;
    if (!result.success) throw new Error('assignee search failed');
    matches.value = result.data.results;
    if (!matches.value.length) message.value = '没有找到有需求处理权限的账号。';
  } catch {
    if (version === searchVersion) message.value = '完成人搜索失败，请重试。';
  } finally {
    if (version === searchVersion) busy.value = false;
  }
}
</script>

<style scoped>
.assignee-picker { display: grid; gap: 7px; grid-column: 1 / -1; min-width: 0; }
.assignee-search { display: flex; align-items: end; gap: 8px; }
.assignee-search label { flex: 1; min-width: 0; }
label { display: grid; gap: 6px; }
input, select { width: 100%; padding: 8px; border: 1px solid var(--desk-line); border-radius: 5px; background: white; font: inherit; }
button { border: 0; border-radius: 5px; padding: 7px 12px; background: #115e50; color: white; cursor: pointer; white-space: nowrap; }
button:disabled { opacity: .55; cursor: default; }
</style>
