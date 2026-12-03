<template>
  <section class="doc-query">
    <el-alert type="info" :closable="false" show-icon :title="shipment ? '平台发货单按平台提供的仓库单号或客户参考单号查询；待平台单据同步接入后再填入真实单号。' : '时间范围使用华磊 WMS 原始时间格式；时区未确认。中转类型仅代表中转入库观察，完整调拨链路待补接口。'" />
    <el-form label-position="top">
      <el-form-item :label="shipment ? '仓库发货单号 / 客户参考单号（每行一个）' : '华磊入库单号（每行一个，可选）'"><el-input v-model="numbers" type="textarea" :rows="3" :disabled="!editable || saving" placeholder="输入真实单号；平台发货任务暂时留空" /></el-form-item>
      <template v-if="!shipment && !numbers.trim()"><el-form-item label="WMS 更新时间起点（YYYY-MM-DD HH:mm:ss）"><el-input v-model="start" :disabled="!editable || saving" /></el-form-item><el-form-item label="WMS 更新时间终点（YYYY-MM-DD HH:mm:ss）"><el-input v-model="end" :disabled="!editable || saving" /></el-form-item></template>
      <p v-if="!editable" class="hint">仅停用的手动任务可以修改查询范围。保存只更新范围，不会执行任务或启用调度。</p>
      <el-alert v-if="error" type="error" :closable="false" :title="error" /><el-button v-if="canManage" type="primary" :disabled="!editable" :loading="saving" @click="save">保存查询范围</el-button>
    </el-form>
  </section>
</template>
<script setup>
import { computed, ref, watch } from 'vue';import { requestApi } from '../api/request';
const props=defineProps({job:{type:Object,required:true},canManage:{type:Boolean,default:false}});const emit=defineEmits(['saved']);
const numbers=ref(''),start=ref(''),end=ref(''),saving=ref(false),error=ref('');const shipment=computed(()=>props.job.resource_type==='warehouse_platform_shipments');
const editable=computed(()=>props.canManage&&props.job.is_enabled===false&&props.job.status==='disabled'&&props.job.schedule_type==='manual');
function load(){const q=props.job.document_query_scope||{};numbers.value=(q.order_numbers||[]).join('\n');start.value=q.start_update_time||'';end.value=q.end_update_time||'';error.value='';}watch(()=>[props.job.id,props.job.updated_at],load,{immediate:true});
async function save(){error.value='';const refs=numbers.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);if(refs.length>50||new Set(refs).size!==refs.length){error.value='单号最多50个且不能重复。';return;}
const query=shipment.value?{order_numbers:refs}:refs.length?{order_numbers:refs,inbound_api_version:'new'}:{order_numbers:[],start_update_time:start.value.trim(),end_update_time:end.value.trim(),inbound_api_version:'new'};
if(!shipment.value&&!refs.length&&(!query.start_update_time||!query.end_update_time)){error.value='请提供入库单号或完整的 WMS 更新时间范围。';return;}saving.value=true;
try{const r=await requestApi({method:'put',url:`/api/internal/integrations/sync-jobs/${props.job.id}/document-query/`,data:{document_query:query,expected_updated_at:props.job.updated_at},noMockFallback:true});if(!r.success)throw new Error(r.message||'保存失败');emit('saved');}catch(e){error.value=e.response?.data?.message||e.message||'保存查询范围失败，请刷新后重试。';}finally{saving.value=false;}}
</script>
<style scoped>.doc-query{display:grid;gap:12px;margin:16px 0}.doc-query .el-form{margin-top:12px}.hint{color:var(--el-text-color-secondary);font-size:12px}</style>
