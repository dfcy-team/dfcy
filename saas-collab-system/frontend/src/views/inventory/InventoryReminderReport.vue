<template>
  <div class="report">
    <h2>有库存无销售 SKU 报表</h2>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-card v-loading="loading" shadow="never">
      <template #header><div class="heading"><span>{{ report.name || '自动提醒报表' }}</span><el-button :disabled="loading || !!error" :loading="exporting" @click="download">导出 CSV</el-button></div></template>
      <p>快照时间：{{ report.data_as_of || report.snapshot_at || report.generated_at || report.created_at || '—' }} · 无销售天数：{{ report.days ?? '—' }} 天</p>
      <el-descriptions v-if="report.summary" :column="2" border style="margin-bottom:16px"><el-descriptions-item v-for="(label, key) in summaryLabels" :key="key" :label="label">{{ report.summary[key] ?? '—' }}</el-descriptions-item></el-descriptions>

      <section v-if="reminderTasks.length" class="issues"><h3>提醒待办进度</h3><el-table :data="reminderTasks"><el-table-column prop="recipient_name" label="负责人" /><el-table-column prop="title" label="待办" /><el-table-column label="状态"><template #default="{ row }">{{ statusLabel(row.status) }}</template></el-table-column><el-table-column prop="due_at" label="截止时间" /><el-table-column label="操作"><template #default="{ row }"><el-button link type="primary" @click="openIssue(row.id)">查看处理进度</el-button></template></el-table-column></el-table></section>
      <p class="muted">库存按国家仓库展示，平台范围不重复累计库存。</p>
      <section class="issues">
        <div class="section-heading"><h3>按 SPU 发起处理</h3><div><el-button size="small" :loading="issuesLoading" @click="loadIssues()">刷新状态</el-button><el-button type="primary" :disabled="!selectedKeys.length || selectedKeys.length > 100 || issuesLoading" @click="openCreate">发起处理事件</el-button></div></div>
        <div class="selection-note">已选 {{ selectedKeys.length }} 个分组<span v-if="selectedKeys.length > 100" class="selection-error">；一次最多发起 100 个，请取消多余选择</span></div>
        <el-table ref="groupTable" :data="visibleGroups" row-key="key" v-loading="issuesLoading" @selection-change="onSelectionChange" empty-text="没有可处理的 SPU 分组">
          <el-table-column type="selection" width="48" :selectable="selectable" reserve-selection />
          <el-table-column type="expand"><template #default="{ row }"><el-table :data="row.rows || []" size="small" border><el-table-column prop="country_code" label="国家" /><el-table-column prop="sku_code" label="SKU" /><el-table-column prop="legacy_sku_code" label="旧 SKU" /><el-table-column prop="warehouse_name" label="仓库" /><el-table-column prop="on_hand" label="库存数量" /><el-table-column prop="product_name" label="商品名称" /></el-table></template></el-table-column>
          <el-table-column prop="owner_name" label="负责人" min-width="110" /><el-table-column prop="country_code" label="国家" width="90" /><el-table-column label="平台" min-width="130"><template #default="{ row }">{{ (row.platform_types || []).join('、') || '—' }}</template></el-table-column>
          <el-table-column prop="spu_code" label="SPU" min-width="130"><template #default="{ row }">{{ isUnmapped(row) ? '未关联SPU' : (row.spu_code || '—') }}</template></el-table-column>
          <el-table-column prop="legacy_spu_code" label="旧 SPU" min-width="130"><template #default="{ row }">{{ row.legacy_spu_code || '—' }}</template></el-table-column>
          <el-table-column prop="product_name" label="商品名称" min-width="160" show-overflow-tooltip />
          <el-table-column prop="sku_count" label="SKU 数" width="90" />
          <el-table-column prop="on_hand" label="库存数量" width="110" />
          <el-table-column label="处理状态" min-width="180"><template #default="{ row }"><template v-if="row.issue"><span :class="'status status--'+statusType(row.issue.status)">{{ statusLabel(row.issue.status) }}</span><span class="assignee">{{ row.issue.assignee_name || '未分配' }}</span></template><span v-else-if="row.handling_exists" class="status">已有处理事件</span><span v-else-if="row.can_select" class="status">待发起</span><span v-else class="muted">暂不可发起</span></template></el-table-column>
          <el-table-column label="操作" width="145" fixed="right"><template #default="{ row }"><el-button v-if="row.issue" link type="primary" @click="openIssue(row.issue.id)">查看处理进度</el-button></template></el-table-column>
        </el-table>
        <el-pagination v-model:current-page="groupPage" v-model:page-size="groupPageSize" :page-sizes="[20,50,100]" :total="groups.length" layout="total, sizes, prev, pager, next" style="margin-top:12px" />
      </section>

    </el-card>

    <el-dialog v-model="dialogVisible" title="发起处理事件" width="520px" :close-on-click-modal="false">
      <el-form label-width="110px"><el-form-item label="已选 SPU"><span>{{ selectedKeys.length }} 个分组</span></el-form-item><el-form-item label="负责人" required><el-select v-model="form.assignee_id" placeholder="选择负责人" filterable style="width:100%"><el-option v-for="person in assignees" :key="person.id" :label="assigneeLabel(person)" :value="person.id" /></el-select></el-form-item><el-form-item label="处理计划" required><el-input v-model="form.plan" type="textarea" :rows="3" maxlength="1000" show-word-limit placeholder="填写处理计划" /></el-form-item><el-form-item label="截止时间" required><el-date-picker v-model="form.due_at" type="datetime" value-format="YYYY-MM-DDTHH:mm:ssZ" placeholder="选择截止时间" style="width:100%" /></el-form-item></el-form>
      <template #footer><el-button @click="dialogVisible=false">取消</el-button><el-button type="primary" :loading="submitting" :disabled="!form.assignee_id || !form.plan.trim() || !form.due_at" @click="submitIssues">确认发起</el-button></template>
    </el-dialog>
  </div>
</template>
<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { ElMessage } from 'element-plus';
import { getReminderReport, exportReminderReport, getReminderReportIssues, createReminderReportIssues } from '../../api/inventoryReminders';
const route=useRoute(), report=ref({}), loading=ref(false), exporting=ref(false), error=ref('');
const reminderTasks=ref([]);
const groups=ref([]), assignees=ref([]), issuesLoading=ref(false), submitting=ref(false), selectedKeys=ref([]), dialogVisible=ref(false);
const groupTable=ref(null);
const groupPage=ref(1), groupPageSize=ref(20);
const visibleGroups=computed(()=>groups.value.slice((groupPage.value-1)*groupPageSize.value,groupPage.value*groupPageSize.value));
const form=reactive({ assignee_id:null, plan:'', due_at:'' });
const summaryLabels={ sku_count:'SKU 数', row_count:'明细行数', on_hand:'库存总量' };
const reportId=computed(()=>route.params.id);
let sequence=0, issuesSequence=0;
watch(reportId, async id=>{ const current=++sequence; loading.value=true; groupPage.value=1; error.value=''; report.value={}; groups.value=[]; reminderTasks.value=[]; selectedKeys.value=[]; dialogVisible.value=false; groupTable.value?.clearSelection(); try { const r=await getReminderReport(id); if(current===sequence) report.value=r?.data??r; } catch(e) { if(current===sequence) error.value=e.message||'报表不可访问或已失效'; } finally { if(current===sequence) loading.value=false; } loadIssues(current); },{immediate:true});
async function loadIssues(expected=sequence){ if(!reportId.value)return; const requestId=++issuesSequence; issuesLoading.value=true; try { const r=await getReminderReportIssues(reportId.value); if(expected!==sequence||requestId!==issuesSequence)return; const data=r?.data??r; groups.value=Array.isArray(data?.groups)?data.groups:[]; reminderTasks.value=Array.isArray(data?.reminder_tasks)?data.reminder_tasks:[]; assignees.value=Array.isArray(data?.assignees)?data.assignees:[]; const keep=selectedKeys.value.filter(key=>groups.value.some(g=>g.key===key&&selectable(g))); await nextTick(); if(expected!==sequence||requestId!==issuesSequence)return; groupTable.value?.clearSelection(); for(const group of groups.value)if(keep.includes(group.key))groupTable.value?.toggleRowSelection(group,true); selectedKeys.value=keep; if(groupPage.value>Math.max(1,Math.ceil(groups.value.length/groupPageSize.value)))groupPage.value=1; } catch(e) { if(expected===sequence&&requestId===issuesSequence){groups.value=[]; reminderTasks.value=[]; ElMessage.error(e.message||'处理事件状态加载失败');} } finally { if(expected===sequence&&requestId===issuesSequence) issuesLoading.value=false; } }
function isUnmapped(row){return !row.spu_id&&!row.spu_code&&!row.legacy_spu_code;}
function selectable(row){return !!row.can_select&&!row.issue&&!row.handling_exists&&!isUnmapped(row);}
function onSelectionChange(rows){const eligible=new Set(groups.value.filter(selectable).map(row=>row.key));selectedKeys.value=[...new Set(rows.map(row=>row.key).filter(key=>eligible.has(key)))];}
function assigneeLabel(person){return [person.full_name||person.username,person.department_name].filter(Boolean).join(' · ');}
function statusLabel(status){return ({pending:'待处理',processing:'处理中',confirming:'待确认',closed:'已关闭'})[String(status||'').toLowerCase()]||status||'处理中';}
function statusType(status){return ({closed:'success',cancelled:'info',overdue:'danger'})[String(status||'').toLowerCase()]||'warning';}
function openCreate(){ if(selectedKeys.value.length>100){ElMessage.warning('每次最多选择 100 个 SPU 分组');return;} form.assignee_id=null; form.plan=''; form.due_at=new Date(Date.now()+7*86400000).toISOString(); dialogVisible.value=true; }
async function submitIssues(){ if(!selectedKeys.value.length||selectedKeys.value.length>100||!form.assignee_id||!form.plan.trim()||!form.due_at)return; submitting.value=true; try { const r=await createReminderReportIssues(reportId.value,{group_keys:[...selectedKeys.value],assignee_id:form.assignee_id,plan:form.plan.trim(),due_at:form.due_at}); const data=r?.data??r; dialogVisible.value=false; selectedKeys.value=[]; ElMessage.success(`已创建 ${data?.created_count??data?.issues?.length??0} 个处理事件`); await loadIssues(); const first=data?.issues?.[0]; if(first?.id) openIssue(first.id); } catch(e){ElMessage.error(e.message||'发起处理事件失败');} finally{submitting.value=false;} }
function openIssue(issueId){window.dispatchEvent(new CustomEvent('open-event-tracking',{detail:{issueId}}));}
function handleIssueTrackingUpdated(){loadIssues();}
async function download(){exporting.value=true;try{const result=await exportReminderReport(reportId.value);const blob=result instanceof Blob?result:result.data;if(!(blob instanceof Blob))throw new Error('导出响应无效');const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='inventory-reminder-report.csv';a.click();URL.revokeObjectURL(url);}catch(e){ElMessage.error(e.message||'导出失败');}finally{exporting.value=false;}}
onMounted(()=>window.addEventListener('issue-tracking-updated',handleIssueTrackingUpdated));
onUnmounted(()=>window.removeEventListener('issue-tracking-updated',handleIssueTrackingUpdated));
</script>
<style scoped>.report{padding:24px;background:#fff}.heading,.section-heading{display:flex;justify-content:space-between;align-items:center}.issues{margin:20px 0 28px}.section-heading{margin-bottom:12px}.section-heading h3{margin:0;font-size:16px}.selection-note{margin:-4px 0 10px;color:#606266;font-size:13px}.selection-error{color:#f56c6c}.assignee{margin-left:8px;color:#606266}.muted{color:#909399}.status{display:inline-block;padding:2px 7px;border:1px solid #d9e3ed;border-radius:4px;background:#f4f7fa;font-size:12px}.status--success{color:#529b2e;background:#f0f9eb}.status--warning{color:#b88230;background:#fdf6ec}</style>
