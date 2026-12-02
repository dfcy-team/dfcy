<template>
  <section aria-label="供应商群通知派发">
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-form label-width="150px" v-loading="loading">
      <el-form-item label="供应商群通知派发"><el-switch v-model="enabled" :disabled="!canEdit || saving || loading" active-text="开启" inactive-text="关闭" /></el-form-item>
      <el-form-item label="修改说明" v-if="canEdit"><el-input v-model="reason" maxlength="300" placeholder="填写开关调整原因" /></el-form-item>
      <el-form-item v-if="canEdit"><el-button type="primary" :loading="saving" :disabled="loading || !reason.trim()" @click="save">保存总开关</el-button></el-form-item>
    </el-form>
  </section>
</template>
<script setup>
import { onMounted, ref } from 'vue';
import { fetchSupplierDispatchSwitch, saveSupplierDispatchSwitch } from '../../api/supplyNotificationsV2';
const canEdit=ref(false);
const enabled=ref(false), version=ref(0), reason=ref(''), loading=ref(true), saving=ref(false), error=ref('');
async function load() {
  loading.value=true;
  try { const r=await fetchSupplierDispatchSwitch(); if(!r.success) throw new Error(r.message); enabled.value=r.data.enabled; version.value=r.data.version; canEdit.value=r.data.can_edit === true; }
  catch(e) { error.value=e.message || '读取派发开关失败'; }
  finally { loading.value=false; }
}
async function save() {
  saving.value=true; error.value='';
  try { const r=await saveSupplierDispatchSwitch({enabled:enabled.value,expected_version:version.value,reason:reason.value.trim()}); if(!r.success) throw new Error(r.message); enabled.value=r.data.enabled; version.value=r.data.version; reason.value=''; }
  catch(e) { error.value=e.message || '保存失败，请刷新后重试'; }
  finally { saving.value=false; }
}
onMounted(load);
</script>
