<template>
  <section class="crm" :class="{ wide }" @keydown.esc="wide = false">
    <header>
      <el-button link @click="$emit('back')">‹ 建联任务</el-button>
      <h2>建联 CRM</h2>
      <el-radio-group v-model="channel" :disabled="busy" @change="switchChannel" aria-label="建联渠道">
        <el-radio-button value="im">私信建联</el-radio-button>
        <el-radio-button value="invite">邀请函</el-radio-button>
      </el-radio-group>
      <span class="muted">{{ error && !rows.length ? '读取未完成' : rows.length + ' 条记录 · ' + stores.length + ' 家可见店铺' }}</span>
      <div class="spacer" />
      <el-button :loading="busy" @click="load">刷新</el-button>
      <el-button @click="wide = !wide">{{ wide ? '退出全屏' : '全屏' }}</el-button>
      <el-button v-if="canManage" type="primary" :disabled="busy || !columns.length" @click="edit()">新增{{ invite ? '邀请函' : '私信计划' }}</el-button>
    </header>
    <nav>
      <el-radio-group v-model="q.status" size="small">
        <el-radio-button v-for="(name,key) in tabs" :key="key" :value="key">{{ name }}</el-radio-button>
      </el-radio-group>
      <el-select v-if="saved.length" placeholder="个人视图" size="small" style="width:150px" @change="restore">
        <el-option v-for="v in saved" :key="v.name" :value="v.name" :label="v.name" />
      </el-select>
      <el-button size="small" @click="saveView">＋ 保存视图</el-button>
      <span class="muted">飞书记录只读，复制为计划不会发送消息。</span>
    </nav>
    <div class="tools">
      <el-popover trigger="click" width="260">
        <template #reference><el-button size="small">字段配置</el-button></template>
        <el-checkbox-group v-model="shown" class="choices">
          <el-checkbox v-for="c in columns" :key="c.name" :value="c.name"
            :disabled="shown.length === 1 && shown.includes(c.name)">{{ c.label || c.name }}</el-checkbox>
        </el-checkbox-group>
      </el-popover>
      <el-popover trigger="click" width="260">
        <template #reference><el-button size="small" :type="q.measure ? 'primary' : 'default'">数值筛选</el-button></template>
        <el-select v-model="q.measure" placeholder="选择指标" clearable>
          <el-option v-for="k in metrics" :key="k" :value="k" :label="k" />
        </el-select>
        <el-input v-model="q.min" type="number" placeholder="最小值（含）" />
        <el-input v-model="q.max" type="number" placeholder="最大值（含）" />
      </el-popover>
      <el-button size="small" :disabled="busy || !!error || !filtered.length" @click="download">导出 CSV</el-button>
      <el-select v-model="q.density" size="small" style="width:104px">
        <el-option v-for="d in ['紧凑','标准','宽松']" :key="d" :value="d" :label="d+'行高'" />
      </el-select>
      <el-select v-model="q.fixed" size="small" style="width:105px">
        <el-option v-for="n in [0,1,2,3]" :key="n" :value="n" :label="n ? '冻结前'+n+'列' : '不冻结'" />
      </el-select>
      <el-select v-model="q.shop" filterable clearable placeholder="全部店铺" size="small" style="width:162px">
        <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.name" />
      </el-select>
      <el-select v-model="q.category" filterable clearable placeholder="全部类目" size="small" style="width:144px">
        <el-option v-for="v in categories" :key="v" :value="v" :label="v" />
      </el-select>
      <el-input v-model="q.keyword" placeholder="搜索商品 ID、话术、下发人" clearable size="small" style="width:220px" />
      <el-button size="small" @click="q = defaults()">重置</el-button>
    </div>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <div v-if="!error || rows.length" class="summary">
      <span v-if="error || busy">仅统计已加载记录</span>
      <strong>{{ filtered.length }} 条匹配</strong>
      <span>计划建联 {{ total('建联次数') }} 次</span>
      <span>已记录成功 {{ total('发送成功次数') }} 次</span>
      <span>成功次数未填 {{ missing }} 条</span>
      <span class="spacer" />北京时间 · {{ busy ? '正在加载 ' + rows.length + ' 条' : '按创建时间倒序' }}
    </div>
    <el-table :data="pageRows" border stripe row-key="id" :class="q.density" size="small"
      :height="wide ? 'calc(100vh - 235px)' : 'max(340px, calc(100vh - 360px))'"
      :empty-text="busy ? '正在读取…' : error ? '查询未完成' : '暂无匹配记录'">
      <el-table-column type="index" :index="(page-1)*size+1" label="#" width="56" fixed />
      <el-table-column v-for="(c,i) in visible" :key="c.name" :label="c.label || c.name" :fixed="i < q.fixed"
        :width="width(c)" show-overflow-tooltip>
        <template #default="{row}">
          <span v-if="!cell(row,c.name)" class="muted">—</span>
          <template v-else-if="c.multi"><span v-for="v in row.fields[c.name]" :key="v" class="pill">{{ v }}</span></template>
          <span v-else :class="{shop:c.name==='店铺名', success:c.name==='发送成功次数', pill:c.options.length}">{{ cell(row,c.name) }}{{ c.name.endsWith('百分百') ? '%' : '' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" fixed="right" :width="canManage ? 118 : 70">
        <template #default="{row}">
          <el-button link type="primary" @click="edit(row, false, true)">查看</el-button>
          <el-button v-if="canManage" link type="primary" @click="edit(row, !!row.source)">{{ row.source ? '复制' : '编辑' }}</el-button>
        </template>
      </el-table-column>
    </el-table>
    <footer>
      <span>{{ visible.length }} / {{ columns.length }} 个字段</span>
      <el-pagination v-model:current-page="page" v-model:page-size="size" :page-sizes="[25,50,100]"
        :total="filtered.length" size="small" layout="total, sizes, prev, pager, next" />
    </footer>
    <el-drawer v-model="open" append-to-body :close-on-click-modal="false" size="min(780px, 100vw)"
      :title="(readonly ? '查看' : form.id ? '编辑' : '新增') + (invite ? '邀请函' : '私信计划')">
      <div v-if="invite" class="summary">
        <strong>定向邀请</strong><span>佣金 {{ form.fields.佣金百分百 || '—' }}%</span>
        <span>广告佣金 {{ form.fields.广告佣金百分百 || '—' }}%</span>
        <span>有效期 {{ form.fields.邀约有效期 || '—' }} 天</span>
      </div>
      <section v-if="invite" class="invite-preview">
        <strong>邀请函预览 · {{ stores.find(s => s.id === form.store)?.name || '未选店铺' }}</strong>
        <div>商品 ID：{{ form.fields.商品ID || '未填写' }} · 计划 {{ form.fields.建联次数 || '—' }} 次</div>
        <p>{{ form.fields.邀约内容 || '填写邀约内容后在这里预览' }}</p>
        <small>保存仅创建或更新计划，不会向达人发送邀请。</small>
      </section>
      <el-form label-position="top" class="fields" :disabled="readonly || saving">
        <el-form-item label="店铺名" required>
          <el-select v-model="form.store" filterable>
            <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.name" :disabled="s.status !== 'active'" />
          </el-select>
        </el-form-item>
        <el-form-item v-for="c in editable" :key="c.name" :label="c.label || c.name"
          :required="required.includes(c.name)" :class="{full:isMessage(c.name) || c.name==='商品类目'}">
          <el-select v-if="c.options.length" v-model="form.fields[c.name]" :multiple="c.multi" filterable clearable
            :placeholder="c.name==='是否过滤X天内的消息' ? '留空不限制聊天天数' : '请选择'">
            <el-option v-for="o in c.options" :key="o" :value="o" :label="o" />
          </el-select>
          <el-input v-else-if="c.name.endsWith('百分百')" v-model="form.fields[c.name]" inputmode="decimal" placeholder="例如 7 表示 7%"><template #append>%</template></el-input>
          <el-input v-else v-model="form.fields[c.name]" :type="isMessage(c.name) ? 'textarea' : 'text'"
            :autosize="{minRows:3,maxRows:8}" :maxlength="isMessage(c.name) ? 2000 : 1000" />
        </el-form-item>
      </el-form>
      <template v-if="readonly">
        <p v-for="c in columns.filter(c => c.readonly && c.name !== '店铺名')" :key="c.name">{{ c.name }}：{{ cell(form,c.name) || '—' }}</p>
        <p>来源：{{ form.source || '系统计划' }}</p>
      </template>
      <template #footer>
        <el-button :disabled="saving" @click="open=false">关闭</el-button>
        <el-button v-if="readonly && canManage" @click="edit(form,true)">复制为计划</el-button>
        <el-button v-if="!readonly" type="primary" :loading="saving" @click="save">保存计划，不发送</el-button>
      </template>
    </el-drawer>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { useAuthStore } from '../../stores/auth';
import { fetchCrmPage, saveCrmRow } from '../../api/influencers';
import { cell, csv, filterRows } from './outreachCrm';

defineProps({ canManage: Boolean });
defineEmits(['back']);
const auth = useAuthStore();
const user = auth.currentUser || {};
const channel = ref('im');
const invite = computed(() => channel.value === 'invite');
const required = computed(() => ['商品ID','建联次数', ...(invite.value ? ['邀约内容','佣金百分百','邀约有效期'] : ['建联话术'])]);
const isMessage = key => key.startsWith('建联话术') || key === '邀约内容';
const storage = computed(() => ['outreach-crm:v1',user.tenant_id || user.tenant?.id || user.tenant,user.id,channel.value].join(':'));
const tabs = { all:'全部', local:'系统计划', done:'已完成', open:'未完成', missing:'未回填' };
const defaults = () => ({ keyword:'', shop:null, category:'', measure:'', min:'', max:'', status:'all', density:'标准', fixed:2 });
const q = ref(defaults()), shown = ref([]), saved = ref([]);
const columns = ref([]), rows = ref([]), stores = ref([]), page = ref(1), size = ref(50);
const busy = ref(false), error = ref(''), wide = ref(false);
const open = ref(false), saving = ref(false), readonly = ref(false), form = ref({ fields:{} });
const visible = computed(() => columns.value.filter(c => shown.value.includes(c.name)));
const editable = computed(() => columns.value.filter(c => !c.readonly));
const categories = computed(() => columns.value.find(c => c.name === '商品类目')?.options || []);
const metrics = computed(() => [...columns.value.filter(c => c.numeric).map(c => c.name), '发送成功次数']);
const filtered = computed(() => filterRows(rows.value, q.value));
const pageRows = computed(() => filtered.value.slice((page.value-1)*size.value, page.value*size.value));
const missing = computed(() => filtered.value.filter(r => !cell(r,'发送成功次数')).length);
watch([q, size], () => { page.value = 1; }, { deep:true });
function width(c) {
  if (isMessage(c.name)) return 300;
  if (c.multi) return 210;
  if (['商品ID','商品ID2','创建时间','店铺名','任务名称'].includes(c.name)) return 182;
  return Math.max(110,c.name.length*14+26);
}
function total(key) {
  const values = filtered.value.map(r => r[key === '建联次数' ? 'planned' : 'success']).filter(n => n != null);
  return values.length ? values.reduce((a,b) => a+b,0).toLocaleString() : '—';
}
async function load() {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  page.value = 1;
  let index = 1;
  const timedOut = e => /timeout|超时/i.test(e?.message || '');
  try {
    const byId = new Map();
    for (;; index++) {
      let res;
      try {
        res = await fetchCrmPage(index, channel.value);
        if (!res.success) throw new Error(res.message);
      } catch (e) {
        if (!timedOut(e)) throw e;
        res = await fetchCrmPage(index, channel.value, 30000);
      }
      if (!res.success) throw new Error(res.message);
      const data = res.data;
      if (index === 1) {
        columns.value = data.columns;
        if (!shown.value.length) shown.value = data.columns.map(c => c.name);
        stores.value = data.stores;
      }
      for (const row of data.items) byId.set(row.id, row);
      rows.value = [...byId.values()];
      if (!data.more) break;
      if (!data.items.length) throw new Error('分页数据不完整');
    }
  } catch (e) {
    if (!timedOut(e)) rows.value = [];
    const detail = timedOut(e) ? '读取超时' : e.message || '读取失败';
    const retained = !rows.value.length ? '' : index === 1 ? '，保留上次结果' : '，仅显示部分记录';
    error.value = `第 ${index} 页${detail}${retained}，请点击刷新重试`;
  } finally { busy.value = false; }
}
function edit(row, copy=false, view=false) {
  readonly.value = view;
  if (view) form.value = row;
  else {
    const fields = {};
    const initial = { 建联次数:'500', 粉丝数:'1000', GMV:['10K+'], 成交件数:['1000+'], 平均每个视频的播放量:'100',
      预计发布率:'优秀', 内容类型:'全部', 过去90天未邀约的达人:'否', 是否过滤X天内的消息:'30', 排除前多少名达人:'0', 邀约有效期:'15' };
    for (const c of editable.value) {
      const v = (row ? row.fields : initial)[c.name];
      fields[c.name] = c.multi ? [...(v || [])] : (v ?? '');
    }
    form.value = { fields, store:row?.store || q.value.shop };
    if (row && !copy) Object.assign(form.value, {id:row.id, version:row.version});
  }
  open.value = true;
}
async function save() {
  if (saving.value || readonly.value) return;
  if (!form.value.store || required.value.some(k => !form.value.fields[k]?.trim())) {
    return ElMessage.warning('请填写店铺及所有必填项');
  }
  saving.value = true;
  try {
    const fields = Object.fromEntries(Object.entries(form.value.fields).map(([k,v]) => [k,v ?? '']));
    const res = await saveCrmRow({...form.value, channel:channel.value, fields});
    if (!res.success) throw new Error(res.message);
    open.value = false;
    ElMessage.success('计划已保存，未发送');
    await load();
  } catch (e) { ElMessage.error(e.message || '保存失败'); }
  finally { saving.value = false; }
}
async function saveView() {
  try {
    const {value} = await ElMessageBox.prompt('保存筛选条件、字段、行高和冻结列，仅此浏览器可见', '保存个人视图',
      { inputPattern:/^.{1,32}$/, inputErrorMessage:'请输入 1 至 32 个字符' });
    const view = {name:value, query:{...q.value}, shown:[...shown.value]};
    const list = [...saved.value.filter(v => v.name !== value), view].slice(-20);
    localStorage.setItem(storage.value, JSON.stringify(list));
    saved.value = list;
  } catch (e) { if (e instanceof Error) ElMessage.error('浏览器未允许保存视图'); }
}
function restore(name) {
  const view = saved.value.find(v => v.name === name);
  if (!view) return;
  q.value = {...defaults(), ...view.query};
  shown.value = [...view.shown];
}
function download() {
  const url = URL.createObjectURL(new Blob([csv(filtered.value,visible.value.map(c => c.name))],{type:'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = invite.value ? '建联CRM-邀请函.csv' : '建联CRM-私信.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function switchChannel() {
  rows.value = [];
  stores.value = [];
  q.value = defaults();
  shown.value = [];
  columns.value = [];
  try { saved.value = JSON.parse(localStorage.getItem(storage.value) || '[]'); } catch { saved.value = []; }
  load();
}
onMounted(switchChannel);
</script>

<style scoped>
.invite-preview { margin:12px 0 18px; padding:14px; border:1px solid #c9e3de; border-radius:8px; background:#f5faf9; line-height:1.65; overflow-wrap:anywhere; }
.invite-preview strong { color:#11695e; }
.invite-preview p { white-space:pre-wrap; margin:8px 0; }
.crm { min-width:0; background:#fff; border:1px solid #dbe3eb; border-radius:9px; overflow:hidden; --ink:#14384a; color:var(--ink); font-size:12px; }
.wide { position:fixed; inset:0; z-index:1998; overflow:auto; }
header,nav,footer,.tools,.summary { display:flex; gap:8px; align-items:center; flex-wrap:wrap; padding:10px 14px; }
header { border-bottom:1px solid #dbe3eb; }
h2 { font-size:16px; margin:0 10px; }
.spacer { flex:1; }
nav { background:#f3f6fa; }
.muted,footer { color:#617585; }
.tools :deep(.el-button),header :deep(.el-button) { margin-left:0; }
.summary { margin:0 12px 8px; background:linear-gradient(100deg,#e5f6f3,#f1f6fb); color:#215468; gap:14px; border-radius:5px; }
.crm :deep(.el-table th) { background:#eaf1f8; color:#233f55; }
.crm :deep(.紧凑 td) { padding:1px 0; }
.crm :deep(.宽松 td) { padding:11px 0; }
.pill,.shop { display:inline-block; background:#e9effe; color:#315687; padding:0 7px; border-radius:10px; margin-right:3px; }
.pill:nth-child(2n),.shop { background:#dcf3ed; color:#136452; }
.success { color:#147760; font-weight:700; }
footer { justify-content:space-between; overflow:auto; }
.choices { display:grid; max-height:54vh; overflow:auto; }
.fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 14px; }
.full { grid-column:1 / -1; }
@media(max-width:670px) { .fields { grid-template-columns:1fr; } .crm { overflow:auto; } .summary { gap:5px; } }
</style>
