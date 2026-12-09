<template>
  <div>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <div v-show="step===1">
      <p>已采集选区内容。确认说明后，选择办理人发起跟踪。</p>
      <el-button @click="$emit('reselect')">重新选择页面区域</el-button>
      <el-input v-model="description" type="textarea" :rows="5" maxlength="12000" show-word-limit placeholder="选区明细或跟踪说明，可编辑" />
      <template v-if="previewUrl">
        <el-image class="region-preview" :src="previewUrl" :preview-src-list="[previewUrl]" preview-teleported fit="contain" alt="已确认的选区截图，点击放大" />
        <p>截图已确认，点击图片可放大查看。</p>
      </template>
      <el-button type="primary" :disabled="!canContinue || (!description.trim() && !image)" @click="next">下一步：选择办理人</el-button>
    </div>
    <div v-show="step===2">
      <el-button :disabled="formRef?.busy || formRef?.hasSavedIssue" @click="step=1">返回采集内容</el-button>
      <IssueForm v-if="visitedForm" ref="formRef" :context="context" :candidates="candidates" :initial-description="description" :initial-screenshot="image" :hide-capture="true" :requirement-draft="requirementDraft" @description-change="description=$event" @created="$emit('created',$event)" />
    </div>
  </div>
</template>
<script setup>
import {ref,watch,onBeforeUnmount} from 'vue';
import IssueForm from './IssueForm.vue';
const props=defineProps({context:Object,candidates:Object,screenshotEnabled:{type:Boolean,default:true},canContinue:{type:Boolean,default:false},initialImage:{type:Blob,default:null},initialDescription:{type:String,default:''},initialRedacted:{type:Boolean,default:false},requirementDraft:Object});
defineEmits(['created','reselect']);
const formRef=ref(null),visitedForm=ref(false),step=ref(1),description=ref(props.initialDescription),image=ref(props.initialImage),previewUrl=ref(''),error=ref('');
watch(()=>props.initialDescription,(value,previous)=>{
  // Keep user-written notes when a new region is selected; replace the previous auto-extracted part only.
  if(description.value===previous)description.value=value;
  else if(previous && description.value.includes(previous))description.value=description.value.replace(previous,value);
  else if(value)description.value=[description.value,value].filter(Boolean).join('\n');
});
watch(()=>props.initialImage,value=>{image.value=value;if(props.initialRedacted)description.value='';if(previewUrl.value)URL.revokeObjectURL(previewUrl.value);previewUrl.value=value?URL.createObjectURL(value):'';},{immediate:true});
function next(){if(!props.canContinue){error.value='请等待办理人选项加载成功';return;}if(!description.value.trim()&&!image.value)return;error.value='';visitedForm.value=true;step.value=2;}
onBeforeUnmount(()=>{if(previewUrl.value)URL.revokeObjectURL(previewUrl.value);});
</script>
<style scoped>.el-textarea{margin:12px 0}.el-button{margin-top:10px}.region-preview{display:block;max-width:100%;max-height:340px;margin-top:12px;border:1px solid #d4deec}p{font-size:13px;color:#64748b}</style>
