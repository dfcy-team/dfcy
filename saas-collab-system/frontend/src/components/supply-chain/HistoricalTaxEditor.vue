<template>
 <el-button link type="primary" @click="open">维护历史税费</el-button>
 <el-dialog v-model="visible" title="维护历史税费" width="620px" :close-on-click-modal="false">
  <el-alert v-if="error" :title="error" type="error" :closable="false"/>
  <el-alert v-if="data && !data.can_manage" :title="data.blocked_reason || '本单暂不能维护历史税费。'" type="warning" :closable="false"/>
  <el-form label-position="top" :disabled="busy || !canEdit">
   <el-form-item label="本单税点（%）"><el-input v-model="form.tax_rate" @input="preview=null"/></el-form-item>
   <el-form-item label="对公未税计税金额"><el-input v-model="form.taxable_amount" @input="preview=null"/></el-form-item>
   <el-form-item label="对私金额"><el-input v-model="form.personal_amount" @input="preview=null"/></el-form-item>
   <el-form-item label="修改依据"><el-input v-model="form.reason" type="textarea" @input="preview=null"/></el-form-item>
  </el-form>
  <p v-if="preview">税额 {{preview.added_tax_amount}}；调整前应付 {{preview.previous_due_amount}}；调整后应付 {{preview.due_amount}}</p>
  <el-table :data="data?.history||[]"><el-table-column prop="sequence" label="版本"/><el-table-column prop="tax_rate" label="税点"/><el-table-column prop="reason" label="依据"/></el-table>
  <template #footer><el-button @click="visible=false">关闭</el-button><el-button :loading="busy" :disabled="!canEdit" @click="calculate">预览</el-button><el-button type="primary" :disabled="!preview||busy||!canEdit" @click="save">确认保存</el-button></template>
 </el-dialog>
</template>
<script setup>
import {ref,computed} from 'vue';
const unwrap=r=>{if(r?.success===false)throw new Error(r.message||'请求失败');return r?.data?.data??r?.data??r};
const props=defineProps({id:{type:Number,required:true},canManage:{type:Boolean,default:false},request:{type:Function,required:true}});const emit=defineEmits(['updated']);
const visible=ref(false),busy=ref(false),error=ref(''),data=ref(null),preview=ref(null),form=ref({});let requestKey='';
const canEdit=computed(()=>props.canManage && data.value?.can_manage===true);
const url=()=>`/api/internal/supply-chain/v2/costs/shipment/${props.id}/historical-tax/`;
async function run(fn){busy.value=true;error.value='';try{await fn()}catch(e){error.value=e.message||'操作失败'}finally{busy.value=false}}
async function open(){visible.value=true;preview.value=null;await run(async()=>{data.value=unwrap(await props.request(url()));const h=data.value.history[0];form.value={expected_source_version:data.value.source_version,expected_version:data.value.version,tax_rate:String(h?.tax_rate??data.value.summary.corporate_payment?.supplier_tax_rate??''),taxable_amount:String(h?.taxable_amount??''),personal_amount:String(h?.personal_amount??''),reason:''};requestKey=crypto.randomUUID()})}
async function calculate(){await run(async()=>{preview.value=unwrap(await props.request(url()+'?preview=1',{method:'POST',data:form.value}))})}
async function save(){await run(async()=>{unwrap(await props.request(url(),{method:'POST',data:form.value,headers:{'Idempotency-Key':requestKey}}));visible.value=false;emit('updated')})}
</script>
