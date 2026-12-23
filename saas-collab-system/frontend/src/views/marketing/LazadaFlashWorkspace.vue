<template>
  <section class="lazada-flash">
    <el-button link @click="$emit('back')">← 返回平台活动</el-button>
    <div class="overview-head">
      <h1>Lazada 店内闪购</h1>
      <el-button :loading="busy" @click="storeId ? refresh() : loadStores()">刷新</el-button>
    </div>
    <p>活动按店铺当地时间展示，计划和同步时间为北京时间。站斧预览不提交。</p>
    <nav aria-label="闪购管理">
      <el-button v-for="name in tabs" :key="name" link :type="tab === name ? 'primary' : 'default'"
        :class="{active: tab === name}" @click="tab = name">{{ name }}</el-button>
    </nav>
    <div v-if="tab !== tabs[0]" class="controls">
      <el-select v-model="storeId" filterable placeholder="选择店铺" aria-label="选择店铺" @change="selectStore">
        <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="[s.code, s.name].filter(Boolean).join(' · ')" />
      </el-select>
      <span v-if="storeId">店铺时间 · {{ stores.find(s => s.id === storeId)?.timezone }}</span>
    </div>
    <LazadaAutomation ref="automation" />
    <div v-if="tab === tabs[0]" class="overview">
      <div class="overview-head">
        <div><h3>店铺运行总览</h3><small>{{ stores.length }} 家店铺 · 点击场次查看商品明细</small></div>
        <div>
          <el-button link type="primary" @click="resultsOpen = true">查看同步结果</el-button>
          <el-button :loading="syncing" :disabled="!stores.length" @click="syncSelected(stores)">同步全部店铺</el-button>
        </div>
      </div>
      <div class="controls">
        <span>已选 {{ chosen.length }} 家店铺</span>
        <el-button type="primary" :loading="syncing" :disabled="!chosen.length" @click="syncSelected(chosen)">同步已选店铺</el-button>
        <el-button link type="primary" :disabled="chosen.length !== 1" @click="selectStore(chosen[0].id); showHistory()">查看所选店铺运行结果</el-button>
        <small>未同步不代表有空档。绿色为进行中，蓝色为待开始，橙色为暂停。</small>
      </div>
      <el-dialog v-model="resultsOpen" title="同步结果" width="min(660px,94vw)" destroy-on-close>
        <el-table :data="stores">
          <el-table-column prop="code" label="店铺" />
          <el-table-column label="状态"><template #default="{row}">{{ summary[row.id]?.state || '未同步' }}</template></el-table-column>
          <el-table-column label="当前及未来活动"><template #default="{row}">{{ summary[row.id]?.scheduled?.length ?? '—' }}</template></el-table-column>
          <el-table-column label="最近同步（北京）"><template #default="{row}">{{ summary[row.id]?.time || '—' }}</template></el-table-column>
        </el-table>
      </el-dialog>
      <el-table :data="stores" row-key="id" border @selection-change="chosen = $event">
        <el-table-column type="selection" width="44" />
        <el-table-column label="店铺 / 站斧" min-width="118" fixed>
          <template #default="{row}">
            <b>{{ row.code }}</b><br>
            <el-tag :type="row.bound ? 'success' : 'info'">{{ row.bound ? '已绑定' : '未绑定' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="活动库存" width="86"><template #default="{row}">{{ row.rule ? row.rule.stock + ' 件' : '—' }}</template></el-table-column>
        <el-table-column label="折扣" width="66"><template #default="{row}">{{ row.rule ? (100 - row.rule.discount_percent) + '%' : '—' }}</template></el-table-column>
        <el-table-column label="每天开启时段数" width="84"><template #default="{row}">{{ row.rule?.hours?.length ?? '—' }}</template></el-table-column>
        <el-table-column label="定时 / 飞书" width="118">
          <template #default="{row}">
            {{ row.scheduled ? '计划已启用' : '计划关闭' }}
            <small>{{ modes[row.notification] || '通知关闭' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="同步状态" min-width="128">
          <template #default="{row}">{{ summary[row.id]?.state || '未同步' }}<small>{{ summary[row.id]?.time }}</small></template>
        </el-table-column>
        <el-table-column v-for="n in 6" :key="n" :label="n === 1 ? '正在进行' : '接下来 ' + (n-1)" min-width="137">
          <template #default="{row}">
            <button v-if="cell(row.id,n)" class="slot" :class="cell(row.id,n).status"
              @click="showActivity(row.id,cell(row.id,n).id)">
              {{ cell(row.id,n).start.slice(5,16) }}<br>{{ labels[cell(row.id,n).status] }} · 至 {{ cell(row.id,n).end.slice(11,16) }}
            </button>
            <span v-else>{{ summary[row.id]?.scheduled ? '—' : '未同步' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" fixed="right" width="150">
          <template #default="{row}">
            <el-button v-if="canConfigure" link @click="automation.show(row)">定时计划 / 飞书通知</el-button>
            <el-button link @click="syncStore(row.id)" :loading="summary[row.id]?.busy">同步</el-button>
            <el-button link type="primary" @click="edit(row.id)">规则</el-button>
            <el-button v-if="canExecute" link type="primary" @click="nearest(row.id)" :disabled="summary[row.id]?.busy">预览</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
    <el-alert v-if="notice" :title="notice" type="warning" :closable="false" />
    <el-dialog v-model="rulesOpen" title="店铺规则与场次" width="min(930px,95vw)" destroy-on-close>
      <LazadaFlashRules v-if="storeId" :key="storeId" :store-id="storeId" @saved="syncStore(storeId)" />
    </el-dialog>
    <LazadaSkuPreview v-if="storeId" :key="'preview-' + storeId" ref="skuPreview" :store-id="storeId" :bound="!!stores.find(s => s.id === storeId)?.bound" @queued="showHistory" />
    <div v-if="tab === tabs[2] && storeId">
      <LazadaExecution :key="storeId + '-' + historyKey" :store-id="storeId" history-only />
    </div>
    <div v-show="tab === tabs[2]">
      <LazadaFlashChecks v-if="storeId" :key="'checks-' + storeId" ref="checks" :store-id="storeId" />
    </div>
    <el-alert v-if="error && (tab === tabs[1] || !stores.length)" :title="error" type="error" :closable="false" />
    <el-empty v-else-if="!busy && !stores.length" description="暂无可查看的 Lazada 店铺" />
    <template v-if="tab === tabs[1] && stores.length">
      <div class="controls">
        <el-select v-model="filter" aria-label="筛选活动状态" clearable placeholder="全部状态" @change="load(1)">
          <el-option v-for="(label,key) in labels" :key="key" :label="label" :value="key" />
        </el-select>
        <el-date-picker v-model="day" type="date" value-format="YYYY-MM-DD" placeholder="店铺开始日期" @change="load(1)" />
        <el-input v-model.trim="search" clearable placeholder="完整活动编号" @keyup.enter="load(1)" @clear="load(1)" style="width:210px" />
        <el-button @click="load(1)">查询</el-button>
        <el-button link @click="day = null; filter = search = ''; load(1)">重置筛选</el-button>
        <el-button :disabled="busy || !picked.length" @click="syncPicked">同步已选活动（{{ picked.length }}）</el-button>
        <el-button :disabled="busy || !day" @click="load(1)">按日期同步</el-button>
      </div>
      <el-dialog v-model="copyOpen" title="选择复制时段（店铺时间）" width="min(640px,94vw)">
        <p>来源活动 {{ copySource }} · 仅可选择空闲时段</p>
        <el-radio-group v-model="target">
          <el-radio v-for="s in options" :key="s.start" :value="s.start" :disabled="s.action !== 'ready'">
            {{ s.start }} 至 {{ s.end }} {{ s.action !== 'ready' ? '不可选' : s.recommended ? '推荐' : '' }}
          </el-radio>
        </el-radio-group>
        <template #footer>
          <el-button @click="copyOpen=false">取消</el-button>
          <el-button type="primary" :disabled="!target" @click="previewCopy">预览商品</el-button>
        </template>
      </el-dialog>
      <el-table @selection-change="picked=$event" :data="rows" :empty-text="busy ? '正在读取闪购…' : '暂无闪购活动'">
        <el-table-column type="selection" width="44" />
        <el-table-column prop="id" label="活动 ID" min-width="170" />
        <el-table-column prop="start" label="开始时间" min-width="175" />
        <el-table-column prop="end" label="结束时间" min-width="175" />
        <el-table-column prop="sku_count" label="SKU 数量" width="110" align="right" />
        <el-table-column label="状态" width="120" align="center">
          <template #default="{ row }">
            <el-tag :type="types[row.status] || 'info'">{{ labels[row.status] || row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="auth.hasPermission('marketing.flash_sales.execute')" label="只读核对" width="260">
          <template #default="{ row }">
            <el-button v-if="row.status === 'FINISH'" link type="primary" :disabled="summary[storeId]?.busy"
              @click="nearest(storeId, row.id)">复制预览</el-button>
            <el-button link type="primary" @click="skuPreview.show(row.id)">SKU 预览</el-button>
            <el-button link type="primary" :disabled="checks?.pending(row.id)" @click="checkActivity(row.id)">
              {{ checks?.pending(row.id) ? '核对中' : '站斧核对' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > 10" layout="total, prev, pager, next" :total="total" :current-page="page"
        :page-size="10" :disabled="busy" @current-change="load($event,true)" />
    </template>
  </section>
</template>

<script setup>
import { useAuthStore } from '../../stores/auth';
import LazadaSkuPreview from './LazadaSkuPreview.vue';
import LazadaFlashChecks from './LazadaFlashChecks.vue';
import LazadaFlashRules from './LazadaFlashRules.vue';
import { computed, nextTick, onMounted, ref } from 'vue';
import LazadaAutomation from './LazadaAutomation.vue';
import LazadaExecution from './LazadaExecution.vue';
import { flashRequest } from '../../api/lazadaFlash';

defineEmits(['back']);
const auth = useAuthStore();
const automation = ref(null);
const modes = {owner:'店铺负责人', custom:'自定义接收人', fallback:'兜底人员'};
const canConfigure = computed(() => auth.hasPermission('marketing.flash_sales.configure'));
const skuPreview = ref(null);
const checks = ref(null);
const labels = { NOT_START: '未开始', ONGOING: '进行中', SUSPEND: '已暂停', FINISH: '已结束' };
const types = { NOT_START: 'primary', ONGOING: 'success', SUSPEND: 'warning' };
const stores = ref([]), storeId = ref(null), rows = ref([]), total = ref(0);
const busy = ref(false), error = ref(''), page = ref(1);
const tabs = ['店铺运行', '活动管理', '执行记录'];
const tab = ref(tabs[0]), filter = ref(''), search = ref('');
const canExecute = computed(() => auth.hasPermission('marketing.flash_sales.execute'));
const summary = ref({}), chosen = ref([]), syncing = ref(false), rulesOpen = ref(false), notice = ref('');
const day = ref(null), picked = ref([]), dated = ref([]);
const copyOpen = ref(false), copySource = ref(''), options = ref([]), target = ref(''), copyVersion = ref(null);
function previewCopy() {
  const slot = options.value.find(s => s.start === target.value && s.action === 'ready');
  if (!slot) return;
  copyOpen.value = false;
  skuPreview.value.show(copySource.value, slot, copyVersion.value);
}
let generation = 0, previewTurn = 0;

function selectStore(id) {
  day.value = null;
  copyOpen.value = false;
  previewTurn++;
  storeId.value = id;
  filter.value = search.value = notice.value = '';
  load(1);
}
function refresh() {
  if (tab.value === tabs[0]) return syncSelected(stores.value);
  if (tab.value === tabs[2]) return showHistory();
  return load(page.value);
}
async function syncStore(id) {
  if (summary.value[id]?.busy) return;
  summary.value[id] = {state:'读取中', busy:true};
  try {
    const data = await flashRequest('lazada/' + id + '/slots/', 'get', undefined, {overview:'1'});
    const store = stores.value.find(s => s.id === id);
    if (store) store.rule = data.rule;
    const current = data.scheduled.find(a => a.status === 'ONGOING');
    const upcoming = data.scheduled.filter(a => a.status !== 'ONGOING').slice(0,5);
    summary.value[id] = {...data, cells:[current,...upcoming], state:'已同步',
      time:new Date().toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'}) + ' 北京'};
    return data;
  } catch (e) {
    summary.value[id] = {state:'同步失败'};
    notice.value = e.message || '读取活动失败，请重新同步。';
  }
}
const resultsOpen = ref(false);
async function syncSelected(selection) {
  if (syncing.value) return;
  notice.value = '';
  syncing.value = true;
  try { for (const s of [...selection]) await syncStore(s.id); }
  finally { syncing.value = false; }
}
function cell(id,n) { return summary.value[id]?.cells?.[n-1]; }
function edit(id) { selectStore(id); rulesOpen.value = true; }
async function showActivity(id,key) {
  day.value = null;
  storeId.value = id;
  previewTurn++;
  filter.value = '';
  search.value = key;
  tab.value = tabs[1];
  load(1);
  await nextTick();
  if (canExecute.value && id === storeId.value) skuPreview.value.show(key);
}
async function nearest(id, source = null) {
  const fromTab = tab.value;
  if (id !== storeId.value) selectStore(id);
  notice.value = '';
  const turn = ++previewTurn;
  const data = await syncStore(id);
  if (!data || turn !== previewTurn || tab.value !== fromTab) return;
  const slot = data.slots.find(s => s.recommended && s.action === 'ready');
  if (source && data.slots.some(s => s.action === 'ready')) {
    copySource.value = source;
    options.value = data.slots;
    target.value = slot?.start || '';
    copyVersion.value = data.version;
    copyOpen.value = true;
    return;
  }
  if (!slot || !(source || data.source)) { notice.value = '缺少可复制的已结束活动或空闲时段。'; return; }
  skuPreview.value.show(source || data.source, slot, data.version);
}
function showHistory() { tab.value = tabs[2]; historyKey.value++; }
const historyKey = ref(0);
function checkActivity(id) { showHistory(); checks.value.enqueue(id); }

async function loadStores() {
  busy.value = true;
  error.value = '';
  try {
    stores.value = (await flashRequest('lazada/')).stores;
    if (stores.value.length) {
      storeId.value = stores.value[0].id;
      await load(1);
    }
  } catch (e) {
    error.value = e.message || '读取店铺失败';
  } finally {
    if (!generation) busy.value = false;
  }
}

async function syncPicked() {
  const turn = ++generation;
  busy.value = true;
  notice.value = '';
  const selected = [...picked.value];
  try {
    for (const row of selected) {
      const data = await flashRequest('lazada/', 'get', undefined, {store_id:storeId.value,page:1,activity_id:row.id});
      if (turn !== generation) return;
      if (data.rows[0]?.id !== row.id) throw new Error('活动已变化，请重新查询');
      Object.assign(row, data.rows[0]);
    }
    notice.value = '已同步 ' + selected.length + ' 场活动';
    if (filter.value || day.value) await load(1);
  } catch (e) {
    if (turn === generation) notice.value = e.message || '部分活动同步失败';
  } finally { if (turn === generation) busy.value = false; }
}
async function load(next, cached = false) {
  picked.value = [];
  if (day.value && cached) {
    page.value = next;
    rows.value = dated.value.slice((next-1)*10,next*10);
    return;
  }
  const turn = ++generation;
  busy.value = true;
  rows.value = [];
  total.value = 0;
  error.value = '';
  page.value = next;
  try {
    const params = { store_id: storeId.value, page: day.value ? 1 : next };
    if (filter.value) params.status = filter.value;
    if (search.value) params.activity_id = search.value;
    const data = await flashRequest('lazada/', 'get', undefined, params);
    if (turn !== generation) return;
    if (day.value) {
      const all = [...data.rows];
      if (data.total > 500) throw new Error('活动超过 500 场，请按状态或完整编号缩小范围后再同步');
      while (all.length < data.total) {
        params.page++;
        const more = await flashRequest('lazada/', 'get', undefined, {...params});
        if (turn !== generation) return;
        if (!more.rows.length || more.total !== data.total) throw new Error('活动列表已变化，请重新同步');
        all.push(...more.rows);
      }
      if (new Set(all.map(r=>r.id)).size !== data.total) throw new Error('活动列表不完整，请重新同步');
      dated.value = all.filter(r => r.start.slice(0,10) === day.value);
      total.value = dated.value.length;
      page.value = Math.min(next, Math.ceil(total.value/10) || 1);
      rows.value = dated.value.slice((page.value-1)*10,page.value*10);
      return;
    }
    rows.value = data.rows;
    total.value = data.total;
  } catch (e) {
    if (turn === generation) error.value = e.message || '读取闪购失败';
  } finally {
    if (turn === generation) busy.value = false;
  }
}
onMounted(loadStores);
</script>

<style scoped>
.lazada-flash { padding: 20px 24px; }
.overview { background:var(--el-bg-color); border:1px solid var(--el-border-color-light); border-radius:12px; padding:16px; }
.overview-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.overview .overview-head { margin-bottom:16px; }
.overview small { margin-top:4px; }
.overview :deep(.el-table th.el-table__cell) { background:var(--el-fill-color-light); }
.overview :deep(.el-table td.el-table__cell) { padding:14px 0; }
h1 { margin: 16px 0; font-size: 22px; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 18px; }
.controls span { color: var(--el-text-color-regular); font-size: 13px; }
.el-select { width: min(100%, 320px); }
.el-pagination { margin-top: 16px; justify-content: flex-end; }
nav { display:flex; gap:20px; border-bottom:1px solid var(--el-border-color); padding:10px 0; margin-bottom:16px; }
nav .active { border-bottom:2px solid var(--el-color-primary); border-radius:0; font-weight:600; }
h3 { margin:0; }
small { display:block; color:var(--el-text-color-secondary); }
.slot { border:0; border-radius:5px; padding:7px; background:#edf4ff; color:#205db3; cursor:pointer; line-height:1.6; }
.ONGOING { color:#087a52; background:#e5f8ef; }
.SUSPEND { color:#9b5400; background:#fff2dd; }
</style>
