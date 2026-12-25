<template>
  <div class="gc-proof">
    <img v-if="url" @click="zoom=!zoom" :style="zoom?'max-height:none;max-width:none;cursor:zoom-out':'cursor:zoom-in'" :src="url" :alt="'图片 '+(index+1)">
    <a v-if="url" :href="url" :download="row.evidence[index].name">下载原图</a><p v-else role="status">{{ error || '正在加载图片…' }}</p>
    <div v-if="row.evidence.length>1">
      <button :disabled="index===0" @click="index--">上一张</button>
      {{ index+1 }} / {{ row.evidence.length }}
      <button :disabled="index+1===row.evidence.length" @click="index++">下一张</button>
    </div>
  </div>
</template>
<script setup>
import { ref, watch } from 'vue';
const props=defineProps(['row','read']);
const zoom=ref(false),index=ref(0), url=ref(''), error=ref('');
watch(index, async (value, _, cleanup) => {
  let disposed=false;
  cleanup(() => { disposed=true; if(url.value) URL.revokeObjectURL(url.value); url.value=''; });
  error.value='';
  try {
    const blob=await props.read(props.row.id,props.row.evidence[value].id);
    if(!disposed && blob) url.value=URL.createObjectURL(blob);
  } catch { if(!disposed) error.value='凭证读取失败，请检查权限或稍后重试。'; }
}, {immediate:true});
</script>
<style scoped>
.gc-proof {overflow:auto;max-height:70vh;text-align:center;padding:12px 0}
img {max-width:100%;max-height:62vh;object-fit:contain}
button {padding:6px 10px;color:#2563eb;border:1px solid #d7dfec;border-radius:7px;background:white;margin:8px;cursor:pointer}
button:disabled {opacity:.45}
</style>
