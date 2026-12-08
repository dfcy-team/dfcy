<template>
  <el-dialog :model-value="modelValue" title="管理SPU负责人" width="min(720px, 94vw)" :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" @update:model-value="closeDialog">
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div style="margin:16px 0;display:flex;gap:12px;align-items:center">
      <el-button :disabled="busy" @click="downloadTemplate">下载Excel模板</el-button>
      <label>导入Excel（最多500行）<input type="file" accept=".xlsx" :disabled="busy" @change="previewFile" /></label>
    </div>
    <div v-if="preview">
      <p>预检 {{ preview.rows?.length || 0 }} 行；请核对后确认导入。人员为空表示清空。</p>
      <el-table :data="preview.results || []" max-height="240"><el-table-column prop="row_number" label="行"/><el-table-column prop="spu_code" label="新SPU"/><el-table-column prop="legacy_spu_code" label="旧SPU"/><el-table-column prop="status" label="状态"/><el-table-column label="错误"><template #default="{row}">{{ (row.errors || []).join('；') }}</template></el-table-column></el-table>
      <el-button :disabled="!importValid || busy" :loading="importing" @click="importRows">确认导入</el-button>
    </div>
    <el-form label-width="90px">
      <el-form-item label="SPU"><el-select v-model="selected" :disabled="busy" filterable remote :remote-method="search" :loading="searching" placeholder="搜索新旧SPU编码或名称" style="width:100%" @change="load"><el-option v-for="item in spus" :key="item.id" :value="item.id" :label="label(item)" /></el-select></el-form-item>
      <el-form-item label="负责人"><el-select v-model="owners" multiple filterable :disabled="!loaded || loading || busy" style="width:100%"><el-option v-for="user in users" :key="user.id" :value="user.id" :label="user.name" /></el-select></el-form-item>
      <el-form-item label="组长"><el-select v-model="leader" filterable clearable :disabled="!loaded || loading || busy" style="width:100%"><el-option v-for="user in users" :key="user.id" :value="user.id" :label="user.name" /></el-select></el-form-item>
    </el-form>
    <template #footer><el-button :disabled="busy" @click="closeDialog(false)">关闭</el-button><el-button type="primary" :disabled="!loaded || loading || busy" :loading="saving" @click="save">保存</el-button></template>
  </el-dialog>
</template>
<script setup>
import { computed, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { fetchProductMasterList } from '../../api/products';
import { fetchAssignmentOptions, fetchSpuAssignment, saveSpuAssignment, downloadAssignmentTemplate, previewAssignmentImport, confirmAssignmentImport } from '../../api/productAssignments';
import { collectionRows } from '../../utils/businessResponse';
const props = defineProps({modelValue:Boolean});
const emit = defineEmits(['update:modelValue','saved']);
const selected=ref(null), spus=ref([]), users=ref([]), owners=ref([]), leader=ref(null), error=ref(''), searching=ref(false), loading=ref(false), saving=ref(false), loaded=ref(false);
const preview=ref(null), importing=ref(false);
const busy=computed(()=>saving.value || importing.value);
function closeDialog(value){if(!busy.value)emit('update:modelValue',value);}
const importValid=computed(()=>preview.value?.valid === true && preview.value?.rows?.length && !preview.value.error_count && !(preview.value.errors?.length) && !(preview.value.results || []).some(r=>r.errors?.length || r.status==='error'));
async function downloadTemplate(){if(busy.value)return;try{await downloadAssignmentTemplate();}catch(e){error.value=e.message || '模板下载失败';}}
async function previewFile(event){if(busy.value)return;const file=event.target.files?.[0];preview.value=null;if(!file)return;importing.value=true;error.value='';try{const r=await previewAssignmentImport(file);if(!r.success)throw Error(r.message);preview.value={...r.data,results:(r.data.results || []).map((row,index)=>({...r.data.rows[index],...row}))};}catch(e){error.value=e.message || 'Excel预检失败';}finally{importing.value=false;event.target.value='';}}
async function importRows(){if(busy.value || !importValid.value)return;importing.value=true;try{const r=await confirmAssignmentImport(preview.value.rows);if(!r.success)throw Error(r.message);ElMessage.success('导入成功');preview.value=null;emit('saved');if(selected.value)await load();}catch(e){error.value=e.message || '导入失败';}finally{importing.value=false;}}
let searchSeq=0, loadSeq=0;
const label = item => [item.spu_code,item.legacy_spu_code,item.product_name].filter(Boolean).join(' / ');
async function search(query='') {
  const seq=++searchSeq; searching.value=true;
  try { const result=await fetchProductMasterList({search:query.trim(),page:1,page_size:100}); if(seq!==searchSeq)return; if(!result.success)throw Error(result.message); spus.value=collectionRows(result.data); }
  catch(e){if(seq===searchSeq)error.value=e.message || 'SPU搜索失败，请重试';}
  finally{if(seq===searchSeq)searching.value=false;}
}
async function load(){
  const seq=++loadSeq; loaded.value=false; loading.value=true; error.value='';
  try{const result=await fetchSpuAssignment(selected.value); if(seq!==loadSeq)return; if(!result.success)throw Error(result.message); owners.value=result.data.owner_ids || []; leader.value=result.data.leader_id ?? null; for(const user of [...(result.data.owners||[]),result.data.leader].filter(Boolean))if(!users.value.some(x=>x.id===user.id))users.value.push(user); loaded.value=true;}
  catch(e){if(seq===loadSeq)error.value=e.message || '配置加载失败，请重新选择SPU重试';}
  finally{if(seq===loadSeq)loading.value=false;}
}
async function save(){if(!loaded.value || loading.value || busy.value)return;saving.value=true;error.value='';try{const result=await saveSpuAssignment(selected.value,{owner_ids:owners.value,leader_id:leader.value || null});if(!result.success)throw Error(result.message);ElMessage.success('负责人配置已保存');emit('saved');}catch(e){error.value=e.message || '保存失败，输入已保留';}finally{saving.value=false;}}
watch(()=>props.modelValue,async open=>{preview.value=null;if(!open){++loadSeq;++searchSeq;return;}selected.value=null;loaded.value=false;loading.value=false;owners.value=[];leader.value=null;error.value='';search();try{const result=await fetchAssignmentOptions();if(!result.success)throw Error(result.message);users.value=collectionRows(result.data);}catch(e){error.value=e.message || '人员加载失败，请关闭后重试';}});
</script>
