<template>
  <el-button @click="open">绑定管理</el-button>
  <el-dialog v-model="visible" title="站斧绑定管理" width="min(810px,94vw)" @closed="stop();code=''">
    <div class="summary">
      <el-tag :type="data.online ? 'success' : 'info'">{{ data.online ? '执行端在线' : '未收到近期心跳' }}</el-tag>
      <span>自动绑定{{ data.enabled ? '已开启' : '已关闭' }}</span>
      <el-button :disabled="busy" @click="change('scan')">重新检测</el-button>
    </div>
    <div class="device">
      <div>
        <strong>{{ data.device || '尚未配对桌面端' }}</strong>
        <small v-if="data.disabled">已停用</small>
        <small v-if="data.heartbeat">最近心跳（北京）{{ stamp(data.heartbeat) }}</small>
      </div>
      <el-button :disabled="busy" @click="deviceAction('issue')">
        {{ data.paired ? '迁移到新电脑' : '生成绑定码' }}
      </el-button>
      <el-button v-if="data.paired" :disabled="busy" type="danger" plain @click="deviceAction('disable')">停用设备</el-button>
    </div>
    <div v-if="code || data.pairing" class="pair">
      <code v-if="code">{{ code }}</code>
      <span>{{ code ? '请在目标电脑输入，10 分钟内有效，仅可使用一次。' : '已有待使用的绑定码，重新生成会使旧码失效。' }}</span>
      <el-button link :disabled="busy" @click="deviceAction('cancel')">作废绑定码</el-button>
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
import { ElMessageBox } from 'element-plus';
import { flashRequest } from '../../api/lazadaFlash';
const emit=defineEmits(['updated']);
const visible=ref(false), busy=ref(false), error=ref(''), data=ref({stores:[]});
const states={matched:'匹配成功，待开启',verified:'身份一致',missing:'找不到环境',duplicate:'环境重名',
  unauthorized:'请检查授权',mismatch:'卖家身份不一致',conflict:'已有绑定冲突',unverified:'请检查登录及身份'};
const code=ref('');
const stamp=value=>new Date(value*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
let timer;
async function deviceAction(op){
  if (busy.value) return;
  if (op!=='cancel') {
    const message=op==='disable' ? '停用后，该设备将无法再领取预览。需要重新配对才能恢复。' :
      '配对成功后，旧电脑将停止领取店铺核验和预览任务。请仅在可信电脑输入绑定码。';
    try { await ElMessageBox.confirm(message,'站斧执行端',{confirmButtonText:'确认',cancelButtonText:'取消'}); }
    catch { return; }
  }
  if(busy.value || !visible.value) return;
  stop();
  busy.value=true;
  try {
    const result=await flashRequest('lazada/device/','post',{op});
    code.value=result.code || '';
  } catch(e){
    error.value=e.response?.data?.message || e.message;
    return;
  } finally { busy.value=false; }
  await change();
}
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
    if(!next.pairing) code.value='';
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
.device,.pair {display:flex;align-items:center;gap:12px;margin-top:14px;padding:12px;background:var(--el-fill-color-light);border-radius:6px;flex-wrap:wrap;}
.device div {margin-right:auto;}
.device small {display:block;margin-top:5px;}
.pair code {font-size:16px;user-select:all;}
.summary { display:flex; align-items:center; gap:12px; }
.summary button { margin-left:auto; }
p { line-height:1.65; color:var(--el-text-color-secondary); }
</style>
