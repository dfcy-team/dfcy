<template>
  <div class="settings">
    <h2>库存设置</h2><el-card shadow="never" style="margin-bottom:20px"><template #header><strong>基本参数</strong></template><el-form inline><el-form-item label="库龄预警天数"><el-input-number v-model="ageDays" :min="1" :max="36500" :precision="0" /></el-form-item><el-form-item label="周转预警天数"><el-input-number v-model="turnoverDays" :min="1" :max="36500" :precision="0" /></el-form-item><el-form-item><el-button type="primary" :loading="basicSaving" :disabled="!basicLoaded" @click="saveBasic">保存参数</el-button></el-form-item></el-form></el-card>
    <el-card shadow="never">
      <template #header><div class="heading"><strong>业务自动提醒</strong><el-button type="primary" @click="edit()">新增提醒</el-button></div></template>
      <p class="hint">有库存无销售 SKU · 数据来源：库龄周转分析。保存后按设置周期自动检查。</p>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <el-table v-loading="loading" :data="items" empty-text="暂无自动提醒配置">
        <el-table-column prop="name" label="提醒名称" /><el-table-column label="状态" width="90"><template #default="{ row }">{{ row.enabled ? '已启用' : '已停用' }}</template></el-table-column>
        <el-table-column prop="days" label="无销售天数" /><el-table-column label="检查周期"><template #default="{ row }">每 {{ row.interval_hours }} 小时</template></el-table-column>
        <el-table-column label="渠道"><template #default="{ row }">{{ [row.feishu_enabled && '飞书', row.internal_enabled && '内部事件'].filter(Boolean).join('、') || '未设置' }}</template></el-table-column>
        <el-table-column prop="next_run_at" label="下次检查时间" /><el-table-column label="最近执行" min-width="180"><template #default="{row}"><span v-if="row.last_error" class="delivery-error">{{row.last_error}}</span><span v-else-if="row.delivery_status">已推送 {{row.delivery_status.sent || 0}} · 待推送 {{row.delivery_status.pending || 0}} · 失败 {{row.delivery_status.failed || 0}}</span><span v-else>尚未推送</span></template></el-table-column><el-table-column label="操作" width="80"><template #default="{ row }"><el-button link type="primary" @click="edit(row)">编辑</el-button></template></el-table-column>
      </el-table>
    </el-card>
    <el-dialog v-model="visible" title="自动提醒配置" width="600px">
      <el-form label-width="110px" @submit.prevent>
        <el-form-item label="名称" required><el-input v-model="form.name" maxlength="100" /></el-form-item>
        <el-form-item label="启用"><el-switch v-model="form.enabled" /></el-form-item>
        <el-form-item label="无销售天数"><el-select v-model="form.days"><el-option :value="30" label="30 天" /><el-option :value="90" label="90 天" /></el-select></el-form-item>
        <el-form-item label="国家" required><el-select v-model="form.country_codes" multiple><el-option v-for="c in countries" :key="c.country_code" :value="c.country_code" :label="c.name || c.country_code" /></el-select></el-form-item>
        <el-form-item label="检查周期" required><el-input-number v-model="period" :min="1" :max="unit === 'days' ? 365 : 8760" :precision="0" /><el-select v-model="unit" style="width:100px"><el-option value="hours" label="小时" /><el-option value="days" label="天" /></el-select></el-form-item>
        <el-form-item label="首次检查"><el-date-picker v-model="form.next_run_at" type="datetime" value-format="YYYY-MM-DDTHH:mm:ssZ" placeholder="留空由系统安排" /></el-form-item>
        <el-form-item label="提醒渠道" required><el-checkbox v-model="form.feishu_enabled">飞书</el-checkbox><el-checkbox v-model="form.internal_enabled">内部事件</el-checkbox></el-form-item>
        <el-form-item label="内部接收人" required><el-select v-model="form.recipients" multiple filterable><el-option v-for="u in users" :key="u.id" :value="u.id" :label="[u.first_name, u.last_name].filter(Boolean).join(' ') || u.username || String(u.id)" /></el-select></el-form-item>
      </el-form>
      <template #footer><el-button @click="visible = false">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存</el-button></template>
    </el-dialog>
  </div>
</template>
<script setup>
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { listReminders, reminderOptions, saveReminder, getInventorySettings, updateInventorySettings } from '../../api/inventoryReminders';
const items = ref([]), countries = ref([]), users = ref([]), loading = ref(false), saving = ref(false), visible = ref(false), error = ref(''), period = ref(24), unit = ref('hours');
const turnoverDays = ref(90); const ageDays = ref(180), basicSaving = ref(false), basicLoaded = ref(false);
const form = reactive({});
const unwrap = r => r?.data ?? r;
function edit(row) { Object.keys(form).forEach(k => delete form[k]); Object.assign(form, row ? { ...row, country_codes: [...row.country_codes], recipients: (row.recipient_ids || []).map(u => typeof u === 'object' ? u.id : u) } : { name: '', enabled: false, days: 30, country_codes: [], recipients: [], feishu_enabled: false, internal_enabled: true, next_run_at: null }); period.value = row?.interval_hours || 24; unit.value = 'hours'; visible.value = true; }
async function load() { loading.value = true; error.value = ''; try { const [a,b] = await Promise.all([listReminders(), reminderOptions()]); const data = unwrap(a), options = unwrap(b); items.value = data.results || data.items || data; countries.value = options.countries || []; users.value = options.recipients || options.users || []; } catch (e) { error.value = e.message || '加载失败，请重试'; } finally { loading.value = false; } }
async function save() { const hours = period.value * (unit.value === 'days' ? 24 : 1); if (!form.name.trim() || !form.country_codes.length || !form.recipients.length || (!form.feishu_enabled && !form.internal_enabled) || !Number.isInteger(hours) || hours < 1 || hours > 8760) { ElMessage.warning('请填写名称、国家、接收人、提醒渠道和有效周期（1–8760 小时）'); return; } saving.value = true; try { await saveReminder({ id: form.id, name: form.name.trim(), enabled: form.enabled, days: form.days, country_codes: form.country_codes, interval_hours: hours, next_run_at: form.next_run_at, feishu_enabled: form.feishu_enabled, internal_enabled: form.internal_enabled, recipient_ids: form.recipients }); visible.value = false; ElMessage.success('已保存'); await load(); } catch (e) { ElMessage.error(e.message || '保存失败'); } finally { saving.value = false; } }
async function saveBasic() { if (!Number.isInteger(turnoverDays.value) || turnoverDays.value < 1 || turnoverDays.value > 36500 || !Number.isInteger(ageDays.value) || ageDays.value < 1 || ageDays.value > 36500) { ElMessage.warning("预警天数须为1–36500的整数"); return; } basicSaving.value = true; try { await updateInventorySettings({ age_warning_days: ageDays.value, turnover_warning_days: turnoverDays.value }); ElMessage.success("基本参数已保存"); } catch(e) { ElMessage.error(e.message || "保存失败"); } finally { basicSaving.value = false; } }
onMounted(async () => { load(); try { const r = unwrap(await getInventorySettings()); ageDays.value = r.age_warning_days ?? 180; turnoverDays.value = r.turnover_warning_days ?? 90; basicLoaded.value = true; } catch(e) { ElMessage.error(e.message || "基本参数加载失败"); } });
</script>
<style scoped>.settings{padding:24px;background:#fff}.heading{display:flex;justify-content:space-between;align-items:center}.hint{color:#64748b;margin-top:0}.el-select{min-width:180px}</style>
