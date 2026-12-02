<template><section><h4>流水 {{entryId}} 付款凭证</h4><el-alert v-if="error" :title="error" type="error" :closable="false"/><el-button @click="load">刷新凭证</el-button><ul><li v-for="v in vouchers" :key="v.id"><el-button link @click="preview(v)">{{v.file_name}}</el-button><span v-if="v.inherited">（关联凭证）</span></li></ul><input v-if="canManage" type="file" multiple accept="image/jpeg,image/png" :disabled="busy" @change="select"/><div v-for="(item,i) in pending" :key="item.key"><img :src="item.url" style="width:80px;height:60px;object-fit:contain"/>{{item.file.name}}<el-button :disabled="busy" @click="remove(i)">移除</el-button></div><el-button v-if="canManage && pending.length" :loading="busy" @click="upload">上传 / 重试失败图片</el-button><el-dialog v-model="show" title="凭证预览" append-to-body><img :src="previewUrl" style="max-width:100%"/></el-dialog></section></template>
<script setup>
import {ref,watch,onBeforeUnmount} from 'vue';
import * as api from '../../api/supplyCostsV2';
const props=defineProps({entryId:[String,Number],canManage:Boolean});
const vouchers=ref([]),pending=ref([]),busy=ref(false),error=ref(''),show=ref(false),previewUrl=ref('');
function remove(i){URL.revokeObjectURL(pending.value[i].url);pending.value.splice(i,1)}
function clear(){while(pending.value.length)remove(0);if(previewUrl.value)URL.revokeObjectURL(previewUrl.value)}
async function load(){try{const r=await api.fetchSupplierDepositVouchers(props.entryId);if(!r?.success)throw Error(r?.message||'无权查看或加载失败');vouchers.value=r.data||[];error.value=''}catch(e){error.value=e.message}}
function select(e){const files=Array.from(e.target.files||[]);e.target.value='';if(files.some(f=>!['image/jpeg','image/png'].includes(f.type)||f.size>10485760)||pending.value.length+vouchers.value.length+files.length>20){error.value='仅支持JPG/PNG，每张最多10MB，最多20张';return}pending.value.push(...files.map(file=>({file,key:api.createIdempotencyKey(),url:URL.createObjectURL(file)})))}
async function upload(){if(busy.value||!props.canManage)return;busy.value=true;try{while(pending.value.length){const entryId=props.entryId;const item=pending.value[0];const r=await api.uploadSupplierDepositVoucher(entryId,item.file,item.key);if(!r?.success)throw Error(r?.message||'上传失败，请重试');if(props.entryId!==entryId)return;remove(0)}await load()}catch(e){error.value=e.message}finally{busy.value=false}}
async function preview(v){try{const result=await api.previewSupplierDepositVoucher(props.entryId,v.id);if(!result.success)throw Error(result.message);const blob=result.blob;if(previewUrl.value)URL.revokeObjectURL(previewUrl.value);previewUrl.value=URL.createObjectURL(blob);show.value=true}catch(e){error.value=e.message||'无权查看凭证'}}
watch(()=>props.entryId,()=>{clear();load()},{immediate:true});onBeforeUnmount(clear);
</script>
