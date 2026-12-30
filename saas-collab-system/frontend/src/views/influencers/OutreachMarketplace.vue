<template>
  <el-button type="primary" @click="open">筛选达人与建联</el-button>
  <el-dialog v-model="visible" append-to-body width="min(1100px, 96vw)" top="4vh"
    title="首次建联" :close-on-click-modal="false" :before-close="close">
    <div class="market" v-loading="busy">
      <header>
        <div><b>{{ task.store_name || task.store }}</b> · {{ task.task_no }}<br>
          商品 ID {{ task.external_product_id }}</div>
        <strong>已选 {{ selected.size }} / {{ plan.limit }} 人</strong>
      </header>
      <el-alert v-if="error" type="error" :title="error" :closable="false" />
      <el-tabs v-if="ready" v-model="tab">
        <el-tab-pane label="筛选达人" name="search">
          <div class="filters">
            <label>商品类目（任一）
              <el-select v-model="filters.categories" multiple collapse-tags filterable clearable
                :multiple-limit="20" placeholder="不限类目" @visible-change="loadCategories">
                <el-option v-for="c in categories" :key="c.id" :value="c.id" :label="c.label" />
              </el-select>
            </label>
            <label>关键词<el-input v-model="filters.keyword" maxlength="100" placeholder="达人或商品关键词" clearable /></label>
            <label>主要粉丝性别<el-select v-model="filters.gender">
              <el-option label="不限" value="" /><el-option label="女性" value="FEMALE" /><el-option label="男性" value="MALE" />
            </el-select></label>
            <label v-for="(name, key) in numbers" :key="key">{{ name }}
              <el-input-number v-model="filters[key]" :min="0" :max="key === 'skip' ? 1000 : 2000000000" :precision="0" controls-position="right" />
            </label>
            <div><el-checkbox v-model="filters.gmv">GMV 10K+</el-checkbox>
              <el-checkbox v-model="filters.sales">成交 1,000 件+</el-checkbox></div>
          </div>
          <div class="bar">
            <el-button type="primary" :disabled="busy" @click="search(false)">查找达人</el-button>
            <el-button :disabled="!rows.length" @click="pickAll">选中本页</el-button>
            <el-button v-if="cursor" @click="search(true)">下一页</el-button>
            <span>平台已查 {{ scanned }} 人 · 本页符合 {{ rows.length }} 人</span>
          </div>
          <p class="note">按店铺查找，排除已识别的黑名单账号。修改筛选会清空当前选择。预计发布率和历史联络等条件需在下一步核对。</p>
          <el-table :data="rows" max-height="340" :empty-text="scanned ? '本页没有符合条件的达人，可继续翻页' : '点击查找达人，获取 TikTok 实时结果'">
            <el-table-column width="48"><template #default="{ row }">
              <el-checkbox :model-value="selected.has(row.uid)" :aria-label="row.username"
                :disabled="!selected.has(row.uid) && selected.size >= plan.limit" @change="toggle(row)" />
            </template></el-table-column>
            <el-table-column label="达人账号" min-width="158"><template #default="{ row }"><b>@{{ row.username }}</b></template></el-table-column>
            <el-table-column label="主要类目" min-width="168"><template #default="{ row }">{{ row.categories.map(categoryName).join('、') || '未提供' }}</template></el-table-column>
            <el-table-column label="粉丝数" width="110"><template #default="{ row }">{{ count(row.followers) }}</template></el-table-column>
            <el-table-column label="均播" width="100"><template #default="{ row }">{{ count(row.views) }}</template></el-table-column>
            <el-table-column label="直播场均" width="110"><template #default="{ row }">{{ count(row.live) }}</template></el-table-column>
            <el-table-column label="GMV" min-width="130"><template #default="{ row }">{{ row.gmv == null ? '未提供' : row.currency + ' ' + count(row.gmv) }}</template></el-table-column>
          </el-table>
        </el-tab-pane>
        <el-tab-pane label="发送配置与名单" name="plan">
          <div class="filters">
            <label>建联方式<el-select v-model="plan.channel"><el-option label="私信" value="im" />
              <el-option label="邀请函" value="invite" /><el-option label="私信和邀请函" value="both" /></el-select></label>
            <label>计划建联人数上限<el-input-number v-model="plan.limit" :min="1" :max="500" :precision="0" /></label>
            <label>商品 ID（随任务）<el-input :model-value="task.external_product_id" readonly /></label>
          </div>
          <label>建联话术<el-input v-model="plan.message" type="textarea" :rows="4" maxlength="2000" show-word-limit placeholder="填写本次建联话术" /></label>
          <el-collapse>
            <el-collapse-item title="附加商品、话术与图片（可选）">
              <div class="filters">
                <label>第二个商品 ID<el-input v-model="plan.product2" maxlength="25" /></label>
                <label>第二条话术<el-input v-model="plan.message2" type="textarea" maxlength="2000" /></label>
                <label>图片地址<el-input v-model="plan.image" placeholder="https://" /></label>
              </div>
            </el-collapse-item>
            <el-collapse-item title="待人工核对的条件（仅保存，不参与自动筛选）">
              <div class="filters">
                <label>过滤近几天的消息<el-input-number v-model="plan.days" :min="0" :max="365" :precision="0" /></label>
                <label>预计发布率<el-input v-model="plan.posting" maxlength="30" /></label>
                <label>内容类型<el-select v-model="plan.content"><el-option value="all" label="全部" />
                  <el-option value="video" label="视频" /><el-option value="live" label="直播" /></el-select></label>
                <label>平均佣金率低于（%）<el-input-number v-model="plan.commission" :min="0" :max="100" :precision="2" placeholder="不限" /></label>
                <label>互动率不低于（%）<el-input-number v-model="plan.engagement" :min="0" :max="100" :precision="2" placeholder="不限" /></label>
                <div><el-checkbox v-model="plan.no_invite">90 天内未邀约</el-checkbox>
                  <el-checkbox v-model="plan.brand">品牌合作</el-checkbox></div>
              </div>
            </el-collapse-item>
          </el-collapse>
          <div class="bar"><b>已选达人 · {{ selected.size }}</b>
            <el-button link :disabled="!selected.size" @click="selected.clear()">清空</el-button></div>
          <div class="people"><el-tag v-for="c in selected.values()" :key="c.uid" closable @close="selected.delete(c.uid)">@{{ c.username }}</el-tag></div>
        </el-tab-pane>
      </el-tabs>
    </div>
    <template #footer>
      <div class="bar">
        <span class="note">仅保存草稿，不会发送私信或邀请函，不计入建联成功次数。</span>
        <el-button :disabled="busy" @click="close">关闭</el-button>
        <el-button v-if="tab === 'search'" type="primary" :disabled="!ready || busy" @click="tab = 'plan'">配置话术</el-button>
        <el-button v-else type="primary" :disabled="busy || !ready" @click="save">保存草稿</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { outreachMarketplace } from '../../api/influencers';

const props = defineProps({ task: { type: Object, required: true } });
const defaults = () => ({ keyword: '', categories: [], followers: 1000, gmv: true, sales: true, views: 100, live: 0, gender: '', skip: 0 });
const initial = () => ({ limit: 500, channel: 'im', message: '', message2: '', product2: '', days: 30, no_invite: false,
  posting: '优秀', commission: null, engagement: null, content: 'all', brand: false, image: '' });
const filters = reactive(defaults());
const plan = reactive(initial());
const numbers = { followers: '粉丝数至少', views: '每条视频平均播放至少', live: '每场直播观看至少', skip: '排除前几名' };
const visible = ref(false), busy = ref(false), ready = ref(false), tab = ref('search'), error = ref('');
const categories = ref([]), rows = ref([]), cursor = ref(''), scanned = ref(0);
const selected = reactive(new Map());
let revision = 0, contextToken = '';

function count(value) { return value == null ? '未提供' : Number(value).toLocaleString('zh-CN'); }
function categoryName(id) { return categories.value.find(c => c.id === id)?.label || id; }
function reset() {
  selected.clear();
  rows.value = [];
  cursor.value = '';
  scanned.value = 0;
}
watch(filters, reset, { flush: 'sync' });
async function call(action, payload = {}) {
  const response = await outreachMarketplace(props.task.id, action, payload);
  if (!response?.success) throw new Error(response?.message || '操作失败，请稍后重试');
  return response.data;
}
async function run(fn) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try { await fn(); } catch (e) { error.value = e.message || '请求失败'; }
  finally { busy.value = false; }
}
function open() {
  visible.value = true;
  tab.value = 'search';
  ready.value = false;
  reset();
  run(async () => {
    const draft = await call('load');
    contextToken = draft.context_token;
    if (draft.warning) ElMessage.warning(draft.warning);
    revision = draft.revision;
    Object.assign(filters, defaults(), draft.filters);
    Object.assign(plan, initial(), draft.plan);
    for (const key of ['commission', 'engagement']) if (plan[key] != null) plan[key] = Number(plan[key]);
    for (const row of draft.selected || []) selected.set(row.uid, row);
    ready.value = true;
    categories.value = await call('categories');
  });
}
function loadCategories(show) {
  if (show && !categories.value.length) run(async () => { categories.value = await call('categories'); });
}
function search(next) {
  run(async () => {
    const result = await call('search', { filters, cursor: next ? cursor.value : '' });
    rows.value = result.items;
    scanned.value = result.scanned;
    cursor.value = result.cursor;
  });
}
function toggle(row) {
  if (selected.has(row.uid)) selected.delete(row.uid);
  else if (selected.size < plan.limit) selected.set(row.uid, row);
}
function pickAll() {
  for (const row of rows.value) if (!selected.has(row.uid)) toggle(row);
}
function close() { if (!busy.value) visible.value = false; }
function save() {
  if (!plan.message.trim()) return ElMessage.warning('请填写建联话术');
  if (!plan.limit || selected.size > plan.limit) return ElMessage.warning('请核对计划人数上限');
  run(async () => {
    const draft = await call('save', { context_token: contextToken, revision, filters, plan, selected: Array.from(selected.values(), x => x.ticket) });
    revision = draft.revision;
    ElMessage.success('草稿已保存，尚未发送');
    visible.value = false;
  });
}
</script>

<style scoped>
.market { max-height: 68vh; overflow: auto; padding: 0 4px; }
header { background: linear-gradient(110deg,#e6f6f0,#f5faf7); padding: 14px 18px; color: #165e51; display:flex; align-items:center; justify-content:space-between; line-height:1.75; border-radius:10px; }
header strong { font-size: 17px; }
.filters { display:grid; grid-template-columns: repeat(auto-fit,minmax(min(215px,100%),1fr)); gap: 12px; margin: 12px 0; align-items:end; }
label { display:grid; gap:6px; font-size:13px; color:#445468; }
label :deep(.el-input-number) { width:100%; }
.bar,.people { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin: 12px 0; }
.bar .note { margin-right:auto; }
.note { font-size:12px; line-height:1.6; color:#64748b; }
.people { max-height:150px; overflow:auto; }
@media(max-width: 600px) { header { flex-direction:column; align-items:start; } }
</style>
