<template>
  <el-button @click="open">绑定管理</el-button>
  <el-dialog v-model="visible" title="站斧绑定管理" width="min(810px,94vw)" @closed="stop">
    <div class="summary">
      <el-tag :type="data.online ? 'success' : 'info'">{{ data.online ? '执行端在线' : '未收到近期心跳' }}</el-tag>
      <span>自动绑定{{ data.enabled ? '已开启' : '已关闭' }}</span>
      <el-button :disabled="busy" @click="change('scan')">重新检测</el-button>
    </div>
    <p>仅核对菲律宾站。开启后，执行端会为当前及新增授权店铺匹配站斧环境，卖家 ID 一致才绑定。不会开启计划或提交闪购。</p>
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <el-table :data="data.stores" empty-text="暂无可配置的菲律宾店铺">
      <el-table-column prop="code" label="店铺" width="100" />
      <el-table-column label="已绑定环境" min-width="160"><template #default="{row}">{{ row.shop || '未绑定' }}</template></el-table-column>
      <el-table-column label="身份核验" min-width="155"><template #default="{row}">
        <el-tag :type="row.state==='verified' ? 'success' : 'warning'">{{ states[row.state] || '待检测' }}</el-tag>
      </template></el-table-column>
      <el-table-column label="上次检测（北京）" width="180"><template #default="{row}">
        {{ row.checked ? new Date(row.checked*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}) : '—' }}
      </template></el-table-column>
    </el-table>
    <template #footer>
      <el-button @click="visible=false">关闭</el-button>
      <el-button type="primary" :disabled="busy || !data.stores.length" @click="change(data.enabled?'disable':'enable')">
        {{ data.enabled ? '关闭自动绑定' : '开启自动绑定' }}
      </el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import { ref, onUnmounted } from 'vue';
import { flashRequest } from '../../api/lazadaFlash';
const emit=defineEmits(['updated']);
const visible=ref(false), busy=ref(false), error=ref(''), data=ref({stores:[]});
const states={matched:'匹配成功，待开启',verified:'身份一致',missing:'找不到环境',duplicate:'环境重名',
  unauthorized:'请检查授权',mismatch:'卖家身份不一致',conflict:'已有绑定冲突',unverified:'请检查登录及身份'};
let timer;
function stop(){ clearTimeout(timer); }
onUnmounted(stop);
function open(){ visible.value=true; change(); }
async function change(op){
  if(busy.value) return;
  stop();
  busy.value=true;
  try {
    if(op) await flashRequest('lazada/bindings/','post',{op});
    const next=await flashRequest('lazada/bindings/');
    if(next.stores.some(row=>row.shop && !data.value.stores.find(old=>old.id===row.id)?.shop)) emit('updated');
    data.value=next;
    error.value='';
  } catch(e){ error.value=e.response?.data?.message || e.message; }
  finally {
    busy.value=false;
    if(visible.value) timer=setTimeout(()=>change(),10000);
  }
}
</script>
<style scoped>
.summary { display:flex; align-items:center; gap:12px; }
.summary button { margin-left:auto; }
p { line-height:1.65; color:var(--el-text-color-secondary); }
</style>
