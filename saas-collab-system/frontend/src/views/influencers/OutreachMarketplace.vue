<template>
  <el-button type="primary" @click="open">筛选达人与建联</el-button>
  <el-dialog v-model="visible" append-to-body width="min(1100px, 96vw)" top="4vh"
    title="首次建联" :close-on-click-modal="false" :before-close="close">
    <div class="market" v-loading="busy">
      <header>
        <div><b>{{ task.store_name || task.store }}</b> · {{ task.task_no }}<br>
          商品 ID {{ task.external_product_id }}</div>
        <strong>已选 {{ selected.size }} / {{ available }} 人 · 本任务已受理邀请 {{ accepted }}</strong>
      </header>
      <el-alert v-if="error" type="error" :title="error" :closable="false" />
      <div v-if="ready" class="bar">
        <el-button :disabled="busy" @click="loadPlans">读取同店同商品邀请函</el-button>
        <el-select v-if="plans.length" v-model="chosen" style="width:310px" placeholder="选择 CRM 计划">
          <el-option v-for="r in plans" :key="r.id" :value="r.id"
            :label="(r.fields.任务名 || '邀请函') + ' · #' + r.id + ' · ' + (r.fields.佣金百分百 || '—') + '%'" />
        </el-select>
        <el-button v-if="chosen" :disabled="busy" @click="applyPlan">套用并试筛</el-button>
      </div>
      <el-alert v-if="ready && plan.channel !== 'im' && plan.rate != null && plan.rate < 1000"
        type="warning" :closable="false" title="低于 10% 将按原佣金试发，以平台回执为准。不会自动调整佣金。" />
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
            <label>预计发布率<el-select v-model="filters.post_rate">
              <el-option v-for="(label, key) in postRates" :key="key" :value="key" :label="label" />
            </el-select></label>
            <div><el-checkbox v-model="filters.no_invite">90 天内未邀约</el-checkbox></div>
            <div><el-checkbox v-model="filters.gmv">GMV 10K+</el-checkbox>
              <el-checkbox v-model="filters.sales">成交 1,000 件+</el-checkbox></div>
          </div>
          <div class="bar">
            <el-button type="primary" :disabled="busy" @click="search(false)">查找达人</el-button>
            <el-button :disabled="!rows.length" @click="pickAll">选中本页</el-button>
            <el-button v-if="cursor" @click="search(true)">下一页</el-button>
            <span>平台已查 {{ scanned }} 人 · 本页符合 {{ rows.length }} 人</span>
          </div>
          <p v-if="filters.no_invite" class="note">平台筛选后再核对同店同商品近 90 天邀请明细（缓存 3 分钟）。本页排除已邀约 {{ excluded }} 人。</p>
          <p class="note">聊天记录另行核对。修改筛选会清空当前选择。</p>
          <p v-if="legacyCriteria" class="note">旧草稿仅记录了人工条件：预计发布率 {{ plan.posting || '不限' }}，90 天未邀约 {{ plan.no_invite ? '是' : '否' }}。请在上方设置后重新筛选。</p>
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
            <label v-if="plan.channel !== 'im'">历史已邀人数（不含本系统）<el-input-number v-model="plan.historical" :disabled="!!plan.crm_id" :min="0" :max="499" :precision="0" /></label>
            <label>商品 ID（随任务）<el-input :model-value="task.external_product_id" readonly /></label>
          </div>
          <label>建联话术<el-input v-model="plan.message" type="textarea" :rows="4" maxlength="2000" show-word-limit placeholder="填写本次建联话术" /></label>
          <div v-if="plan.channel !== 'im'" class="filters">
            <label>定向佣金率 (%)<el-input-number v-model="commissionRate" :min="0" :max="100" :precision="2" /></label>
            <label>广告佣金率 (%)<el-input-number v-model="adsRate" :min="0" :max="100" :precision="2" /></label>
            <label>邀请到期时间（本机时区）<el-date-picker v-model="expiry" type="datetime" /></label>
            <label>店铺联系邮箱<el-input v-model="plan.email" /></label>
            <label>邀请话术（留空沿用建联话术）<el-input v-model="plan.invite_message" type="textarea" maxlength="500" /></label>
            <el-checkbox v-model="plan.free_sample">提供免费样品，需人工审核</el-checkbox>
          </div>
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
                <label>内容类型<el-select v-model="plan.content"><el-option value="all" label="全部" />
                  <el-option value="video" label="视频" /><el-option value="live" label="直播" /></el-select></label>
                <label>平均佣金率低于（%）<el-input-number v-model="plan.commission" :min="0" :max="100" :precision="2" placeholder="不限" /></label>
                <label>互动率不低于（%）<el-input-number v-model="plan.engagement" :min="0" :max="100" :precision="2" placeholder="不限" /></label>
                <div><el-checkbox v-model="plan.brand">品牌合作</el-checkbox></div>
              </div>
            </el-collapse-item>
          </el-collapse>
          <div class="bar"><b>已选达人 · {{ selected.size }}</b>
            <el-button link :disabled="!selected.size" @click="selected.clear()">清空</el-button></div>
          <div class="people"><el-tag v-for="c in selected.values()" :key="c.uid" closable @close="selected.delete(c.uid)">@{{ c.username }}</el-tag></div>
          <div v-if="selected.size" class="note">首位试发：@{{ firstName }}。批量只发邀请函，每批最多 50 人。首位计入计划，不群发私信。</div>
          <div v-if="approval" class="note" style="overflow-wrap:anywhere">审批编号：{{ approval }}（修改后需重新保存及审批）</div>
          <el-button v-if="canReview" :disabled="busy || !unchanged" @click="review">审批当前名单及试发</el-button>
          <div v-for="r in deliveries" :key="r.channel + r.updated_at" class="bar">
            <b>@{{ r.username }} · {{ r.channel === 'im' ? '私信' : '邀请函' }}</b>
            <span>{{ states[r.status] }} · 第 {{ r.attempts }} 次</span>
            <span>{{ r.reason || r.receipt }}</span><small>{{ r.request_id }}</small>
          </div>
          <p v-if="deliveries.some(r => r.status === 'retry')" class="note">仅预检失败或明确限流可重试，首次等待 2 分钟，再次等待 4 分钟，最多共 3 次。</p>
          <el-button v-if="allowed" type="danger" :disabled="busy || !unchanged" @click="deliver">单人试发 / 重试</el-button>
          <el-button v-if="canBatch" type="danger" :disabled="busy || !unchanged || !!retryTimer" @click="batch">批量发送邀请函 / 继续</el-button>
          <el-button v-if="retryTimer" @click="cancelRetry">取消限流重试</el-button>
          <span v-if="batchText">{{ batchText }}</span>
        </el-tab-pane>
      </el-tabs>
    </div>
    <template #footer>
      <div class="bar">
        <span class="note">保存不发送。请另一位同租户超级管理员在保存后 1 小时内审批，再由保存人重新打开试发。平台受理不代表已读。</span>
        <el-button :disabled="busy" @click="close">关闭</el-button>
        <el-button v-if="tab === 'search'" type="primary" :disabled="!ready || busy" @click="tab = 'plan'">配置话术</el-button>
        <el-button v-else type="primary" :disabled="busy || !ready" @click="save">保存草稿</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { outreachMarketplace, fetchInvitePlans } from '../../api/influencers';

const props = defineProps({ task: { type: Object, required: true } });
const postRates = { '':'全部', OK:'合格', GOOD:'良好', BETTER:'优秀' };
const defaults = () => ({ no_invite:false, post_rate:'', keyword: '', categories: [], followers: 1000, gmv: true, sales: true, views: 100, live: 0, gender: '', skip: 0 });
const initial = () => ({ limit: 500, historical: 0, crm_id: null, channel: 'im', message: '', message2: '', product2: '', days: 30, no_invite: false,
  invite_message: '', email: '', rate: null, ads_rate: null, expires: null, free_sample: false,
  posting: '优秀', commission: null, engagement: null, content: 'all', brand: false, image: '' });
const filters = reactive(defaults());
const excluded = ref(0);
const legacyCriteria = ref(false);
const plan = reactive(initial());
const numbers = { followers: '粉丝数至少', views: '每条视频平均播放至少', live: '每场直播观看至少', skip: '排除前几名' };
const visible = ref(false), busy = ref(false), ready = ref(false), tab = ref('search'), error = ref('');
const categories = ref([]), rows = ref([]), cursor = ref(''), scanned = ref(0);
const selected = reactive(new Map());
const plans = ref([]), chosen = ref(null);
const adsRate = computed({
  get: () => plan.ads_rate == null ? undefined : plan.ads_rate / 100,
  set: value => { plan.ads_rate = value == null ? null : Math.round(value * 100); },
});
const states = { checking: '核验中', sending: '发送中，请勿重复', accepted: '平台已受理', unknown: '待核验', skipped: '已跳过', retry: '可稍后重试', failed: '重试已停止' };
const approval = ref(''), allowed = ref(false), deliveries = ref([]), snapshot = ref('');
const canReview = ref(false), canBatch = ref(false), accepted = ref(0), batchText = ref('');
const available = computed(() => Math.max(0, plan.limit - (plan.historical || 0)));
const firstName = computed(() => selected.values().next().value?.username || '');
function updateStatus(data) {
  approval.value = data.approval;
  allowed.value = !!data.can_deliver;
  canReview.value = !!data.can_review;
  canBatch.value = !!data.can_batch;
  accepted.value = data.accepted_invites || 0;
  deliveries.value = data.deliveries || [];
}
function review() {
  run(async () => {
    const terms = plan.channel === 'im' ? '仅私信' : '定向 ' + commissionRate.value + '%，广告 ' + (adsRate.value ?? '未设置') + '%';
    try {
      await ElMessageBox.confirm(`批准 ${props.task.task_no} 首位 @${firstName.value} 试发，并允许试发通过后对剩余名单发邀请？合计 ${selected.size} 人，${terms}。请核对商品、历史人数和文案。`, '审批外发');
    } catch { return; }
    if (!unchanged.value) return;
    updateStatus(await call('approve', { approval: approval.value }));
    ElMessage.success('已审批，未发送');
  });
}
const retryTimer = ref(null);
function cancelRetry() {
  clearTimeout(retryTimer.value);
  retryTimer.value = null;
  batchText.value = '';
}
onBeforeUnmount(() => {
  visible.value = false;
  cancelRetry();
});
function batch() {
  run(async () => {
    try {
      await ElMessageBox.confirm(`仅向已批准名单分批发送邀请函，首位不重发。最多再邀 ${Math.max(0, Math.min(selected.size - 1, available.value - accepted.value))} 人，不发私信。明确限流时本页在 2、4 分钟后重试，其他异常停止。`, '确认批量外发', { type:'warning' });
    } catch { return; }
    await sendBatches(approval.value);
  });
}
async function sendBatches(token) {
    for (let i = 0; i < 10 && visible.value && unchanged.value && canBatch.value && token === approval.value; i++) {
      batchText.value = `正在核对第 ${i+1} 批，已受理 ${accepted.value} 人`;
      canBatch.value = false;
      const result = await call('batch', { approval:token });
      updateStatus(result);
      batchText.value = '本批：' + (states[result.batch_status] || '无可发送达人') + '，共受理 ' + accepted.value + ' 人';
      if (result.batch_status === 'retry' && [120,240].includes(result.retry_after) && visible.value && unchanged.value) {
        batchText.value += `，${result.retry_after / 60} 分钟后重试，关闭窗口取消`;
        retryTimer.value = setTimeout(() => {
          retryTimer.value = null;
          run(() => sendBatches(token));
        }, (result.retry_after + 1) * 1000);
        return;
      }
      if (result.batch_status !== 'accepted' || result.batch_count < 50) break;
    }
}
const commissionRate = computed({
  get: () => plan.rate == null ? undefined : plan.rate / 100,
  set: value => { plan.rate = value == null ? null : Math.round(value * 100); },
});
const expiry = computed({
  get: () => plan.expires ? new Date(plan.expires * 1000) : null,
  set: date => { plan.expires = date ? Math.floor(date.getTime() / 1000) : null; },
});
const fingerprint = () => JSON.stringify([filters, plan, [...selected.keys()]]);
const unchanged = computed(() => snapshot.value === fingerprint());
watch([visible, unchanged], ([show, same]) => {
  if (!show || !same) cancelRetry();
});
async function deliver() {
  if (!allowed.value || !unchanged.value || !selected.size) return;
  const mode = { im: '私信', invite: '邀请函', both: '私信和邀请函' }[plan.channel];
  try {
    await ElMessageBox.confirm(`确认已核对发布率及历史条件，并通过 ${props.task.store_name} 向 @${[...selected.values()][0].username} 发送${mode}？`, '真实发送', { type: 'warning' });
  } catch { return; }
  if (!unchanged.value) return;
  run(async () => {
    allowed.value = false;
    const data = await call('deliver', { approval: approval.value });
    updateStatus(data);
    allowed.value = data.can_deliver && deliveries.value.some(r => r.status === 'retry');
    if (data.reports.some(r => r.includes('未发送'))) ElMessage.info('已有记录或未到重试时间，请核对回执');
  });
}
let revision = 0, contextToken = '';

function count(value) { return value == null ? '未提供' : Number(value).toLocaleString('zh-CN'); }
function categoryName(id) { return categories.value.find(c => c.id === id)?.label || id; }
function reset() {
  excluded.value = 0;
  legacyCriteria.value = false;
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
  chosen.value = null;
  plans.value = [];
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
    legacyCriteria.value = !!draft.plan && ((!filters.no_invite && plan.no_invite)
      || (!filters.post_rate && !!plan.posting && plan.posting !== '全部'));
    for (const key of ['commission', 'engagement']) if (plan[key] != null) plan[key] = Number(plan[key]);
    for (const row of draft.selected || []) selected.set(row.uid, row);
    snapshot.value = fingerprint();
    updateStatus(draft);
    batchText.value = '';
    ready.value = true;
    categories.value = await call('categories');
  });
}
function loadCategories(show) {
  if (show && !categories.value.length) run(async () => { categories.value = await call('categories'); });
}
function loadPlans() {
  run(async () => {
    chosen.value = null;
    plans.value = [];
    const { store, external_product_id: product } = props.task;
    if (!store || !product) throw new Error('任务缺少店铺或商品 ID');
    const res = await fetchInvitePlans(store, product);
    if (!res.success) throw new Error(res.message);
    plans.value = res.data.items.filter(r => r.channel === 'invite' && r.store === store && r.fields.商品ID === product);
    if (!plans.value.length) throw new Error('没有同店同商品的邀请函计划');
    if (plans.value.length === 1) chosen.value = plans.value[0].id;
    if (res.data.more) ElMessage.info('仅列出最近 200 条');
  });
}
function applyPlan() {
  run(async () => {
    const f = plans.value.find(r => r.id === chosen.value)?.fields;
    if (!f || !f.邀约内容?.trim() || f.邀约内容.length > 500 || !/^[1-9]\d{0,3}$/.test(f.邀约有效期)
        || !/^[1-9]\d{0,2}$/.test(f.建联次数) || +f.建联次数 > 500) throw new Error('请核对邀约内容（最多500字）、有效期与计划人数');
    const rate = v => {
      if (!/^\d{1,3}(\.\d{1,2})?$/.test(v) || +v > 100) throw new Error('请核对 CRM 佣金');
      return Math.round(+v * 100);
    };
    const ids = (f.商品类目 || []).map(name => {
      const label = name === '家电' ? '家用电器' : name;
      const matches = categories.value.filter(c => c.label === label || c.label === name);
      if (matches.length !== 1) throw new Error('请核对店铺类目：' + name);
      return matches[0].id;
    });
    if ((f.GMV || []).some(x => x !== '10K+') || (f.成交件数 || []).some(x => x !== '1000+')
        || f.粉丝性别 || f.互动率 || f.品牌合作) throw new Error('该计划含暂不支持自动套用的条件，请手动配置');
    const postRate = Object.keys(postRates).find(key => postRates[key] === (f.预计发布率 || '全部'));
    if (postRate === undefined) throw new Error('请核对预计发布率：' + f.预计发布率);
    const next = { ...initial(), channel:'invite', crm_id:chosen.value, limit:+f.建联次数, message:f.邀约内容,
      rate:rate(f.佣金百分百), ads_rate:f.广告佣金百分百 ? rate(f.广告佣金百分百) : null,
      days:Number(f.是否过滤X天内的消息 || 0), no_invite:f.过去90天未邀约的达人 === '是',
      posting:f.预计发布率 || '', content:({'视频数据':'video','直播数据':'live'})[f.内容类型] || 'all',
      commission:f['平均佣金率（小于多少）']?.endsWith('%') ? parseFloat(f['平均佣金率（小于多少）']) : null,
      expires:Math.floor(Date.now()/1000) + Number(f.邀约有效期)*86400 };
    try {
      await ElMessageBox.confirm('将替换当前编辑内容并清空已选达人，仅查询候选，不保存、不发送。请另行核对邮箱及免费样品设置。', '套用邀请函');
    } catch { return; }
    const history = await call('invite-history', { crm_id: next.crm_id });
    if (!Number.isInteger(history?.historical)) throw new Error('未核实历史邀请，请重试');
    if (history.historical >= next.limit) throw new Error('历史邀请已达到计划上限');
    next.historical = history.historical;
    reset();
    Object.assign(filters, defaults(), {no_invite:next.no_invite, post_rate:postRate, categories:ids, followers:Number(f.粉丝数 || 0),
      views:Number(f.平均每个视频的播放量 || 0), live:Number(f.平均每场直播的观看人数 || 0),
      gmv:!!f.GMV?.length, sales:!!f.成交件数?.length});
    Object.assign(plan,next);
    approval.value = '';
    canReview.value = canBatch.value = false;
    allowed.value = false;
    tab.value = 'search';
    await queryPage(false);
  });
}
function search(next) {
  run(() => queryPage(next));
}
async function queryPage(next) {
    rows.value = [];
    excluded.value = 0;
    const criteria = JSON.stringify(filters);
    const result = await call('search', { filters, cursor: next ? cursor.value : '' });
    if (criteria !== JSON.stringify(filters)) return;
    excluded.value = result.excluded || 0;
    rows.value = result.items;
    scanned.value = result.scanned;
    cursor.value = result.cursor;
}
function toggle(row) {
  if (selected.has(row.uid)) selected.delete(row.uid);
  else if (selected.size < available.value) selected.set(row.uid, row);
}
function pickAll() {
  for (const row of rows.value) if (!selected.has(row.uid)) toggle(row);
}
function close() { if (!busy.value) visible.value = false; }
function save() {
  if (!plan.message.trim()) return ElMessage.warning('请填写建联话术');
  if (!plan.limit || selected.size > available.value) return ElMessage.warning('请核对计划人数和历史已邀人数');
  run(async () => {
    if (!legacyCriteria.value) {
      plan.no_invite = filters.no_invite;
      plan.posting = postRates[filters.post_rate];
    }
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
