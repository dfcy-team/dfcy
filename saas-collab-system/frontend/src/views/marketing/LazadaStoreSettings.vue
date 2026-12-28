<template>
      <el-dialog v-model="manageOpen" :title="manageTitle" width="min(680px,94vw)">
        <p>选择已授权店铺。{{ manageTitle==='新增店铺配置' ? '保存规则后生效，不会创建平台活动。' : '按店铺独立设置。' }}</p>
        <el-table :data="stores.filter(s=>manageTitle==='新增店铺配置' ? !s.rule?.version || s.run_state==='deleted' : (!s.preview_route || s.preview_route==='legacy') && s.run_state!=='deleted')">
          <el-table-column prop="code" label="店铺" />
          <el-table-column label="站斧"><template #default="{row}">{{ row.bound ? '已绑定' : '未绑定' }}</template></el-table-column>
          <el-table-column label="当前设置"><template #default="{row}">{{ manageTitle==='定时计划' ? (row.scheduled?'已启用':'关闭') : manageTitle==='飞书通知设置' ? modes[row.notification] || '关闭' : row.rule?.version ? '已配置' : '默认规则' }}</template></el-table-column>
          <el-table-column label="操作"><template #default="{row}">
            <el-button link type="primary" @click="manageOpen=false;$emit('choose',row,manageTitle)">设置</el-button>
          </template></el-table-column>
        </el-table>
      </el-dialog>
</template>
<script setup>
import {ref} from 'vue';
defineProps({stores:Array,modes:Object});
defineEmits(['choose']);
const manageTitle=ref(''), manageOpen=ref(false);
function show(title) { manageTitle.value=title; manageOpen.value=true; }
defineExpose({show});
</script>
