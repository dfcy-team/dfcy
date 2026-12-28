<template>
  <section class="lazada-flash">
    <LazadaExecution v-if="storeId && canExecute" dialog-only :key="'original-'+storeId" ref="original" :store-id="storeId" :code="current?.code" @queued="showHistory" />
    <el-dialog v-model="confirmConfig" title="店铺运行配置" width="min(480px,95vw)" :close-on-click-modal="false">
      <p>{{configTarget?.code}} · {{configText[configAction]}}</p>
      <el-alert v-if="configError" type="error" :title="configError" :closable="false" />
      <template #footer>
        <el-button :disabled="busy" @click="confirmConfig=false">取消</el-button>
        <el-button :loading="busy" :type="configAction==='delete'?'danger':'primary'" @click="saveConfig">确认{{configLabel[configAction]}}</el-button>
      </template>
    </el-dialog>
    <LazadaTransition ref="transitionDialog" @changed="refreshActivities" />
    <div class="crumb"><el-button link type="primary" @click="$emit('back')">← 返回平台活动</el-button>　 /　 Lazada　 /　 店内闪购</div>
    <div class="overview-head">
      <div><h1>Lazada 店内闪购</h1><small>活动按店铺当地时间展示，计划、同步和执行记录为北京时间。</small></div>
      <div><el-tag v-if="stores.length" type="success">站斧执行端 · 已绑定 {{ boundCount }} 家</el-tag>
        <LazadaBindings v-if="canConfigure && legacy.length" @updated="refreshBindings" />
        <el-button v-if="stores.some(s=>s.preview_route==='v1') && auth.hasPermission('rpa.devices.view')"
          @click="$router.push('/rpa/devices')">执行端管理</el-button>
        <el-button :loading="busy || syncing" @click="storeId ? refresh() : loadStores()">↻　刷新</el-button></div>
    </div>
    <nav aria-label="闪购管理">
      <button v-for="name in tabs" :key="name" :class="{active: tab === name}" @click="name===tabs[2] ? openRecords() : switchTab(name)">{{ name }}</button>
    </nav>
    <el-dialog v-model="plansOpen" title="定时计划" width="min(1150px,95vw)" destroy-on-close>
    <LazadaPlans ref="planPanel" :stores="stores" :configure="canConfigure" :execute="canExecute" @created="openBatch" />
    </el-dialog>
    <div v-if="tab===tabs[2] && (managed || batchId)" class="controls">
      <el-radio-group v-model="recordsMode"><el-radio-button value="batch">批次记录</el-radio-button><el-radio-button value="activity">活动与单场记录</el-radio-button></el-radio-group>
    </div>
    <LazadaBatches v-if="(managed || batchId) && (recordsMode==='batch' || batchId)" v-show="tab===tabs[2] && recordsMode==='batch'" ref="batchPanel"
      :key="batchId || 'list-'+recordStore" :initial-store="recordStore" :initial="batchId" :stores="stores" :execute="canExecute" @track="trackBatch" />
    <aside v-if="tracked && (tab!==tabs[2] || recordsMode!=='batch' || tracked.minimized)" class="lz-track">
      <span>批次 FL-{{tracked.id}} · {{tracked.pending ? '待处理 '+tracked.pending+' 场' : '处理结束'}} · 已返回 {{tracked.returned}} / {{tracked.stores}} 场</span>
      <el-button link type="primary" @click="openBatch(tracked.id)">查看详情</el-button>
      <el-button v-if="!tracked.pending" link @click="tracked=null">关闭</el-button>
    </aside>
    <LazadaAutomation ref="automation" />
    <div v-if="tab === tabs[0]" class="overview">
      <div class="overview-head">
        <div><h3>店铺运行总览</h3><small>{{ stores.length }} 家店铺 · 点击场次查看商品明细</small></div>
        <div class="tools">
          <el-button v-if="managed" @click="plansOpen=true">定时计划</el-button>
          <el-button link type="primary" @click="resultsOpen = true">查看同步结果</el-button>
          <el-dropdown trigger="click" @command="syncSelected($event === 'all' ? stores : chosen)">
            <el-button :loading="syncing">同步当前及未来活动 ▾</el-button>
            <template #dropdown><el-dropdown-menu>
              <el-dropdown-item command="all">同步全部店铺</el-dropdown-item>
              <el-dropdown-item command="picked" :disabled="!chosen.length">同步已选店铺</el-dropdown-item>
            </el-dropdown-menu></template>
          </el-dropdown>
          <template v-if="canConfigure">
            <el-button v-if="legacy.length" @click="settings.show('飞书通知设置')">飞书通知设置</el-button>
            <el-button v-if="legacy.length" @click="settings.show('定时计划')">{{managed?'原店铺定时计划':'定时计划'}}</el-button>
            <el-button type="primary" @click="settings.show('新增店铺配置')">＋ 新增店铺配置</el-button>
          </template>
        </div>
      </div>
      <div class="controls">
        已选 {{ chosen.length }} 家店铺
        <el-button v-if="canExecute" type="primary" :disabled="!canRun(chosen)" @click="runBatch(chosen)">运行已选 {{ chosen.length }}</el-button>
        <el-button link type="primary" @click="openRecords(chosen.length===1 ? chosen[0].id : null)">查看运行结果</el-button>
        <small>运行将按已保存配置正式创建闪购。遇暂停场次将停止并提示核对。只读预览请进入编辑。</small>
      </div>
      <LazadaStoreSettings ref="settings" :stores="stores" :modes="modes" @choose="configure" />
      <LazadaBatchPreview ref="batch" @paused="showActivity" @created="openBatch" @history="openRecords" />
      <el-dialog v-model="resultsOpen" title="同步结果" width="min(660px,94vw)" destroy-on-close>
        <el-table :data="stores">
          <el-table-column prop="code" label="店铺" />
          <el-table-column label="状态"><template #default="{row}">{{ summary[row.id]?.state || '未同步' }}</template></el-table-column>
          <el-table-column label="当前及未来活动"><template #default="{row}">{{ summary[row.id]?.scheduled?.length ?? '—' }}</template></el-table-column>
          <el-table-column label="最近同步（北京）"><template #default="{row}">{{ summary[row.id]?.time || '—' }}</template></el-table-column>
        </el-table>
      </el-dialog>
      <el-table :data="stores.filter(s=>s.run_state!=='deleted')" row-key="id" @selection-change="chosen = $event">
        <el-table-column type="selection" width="44" :selectable="s=>s.run_state!=='disabled' && s.preview_route!=='drain'" />
        <el-table-column label="店铺 / 站斧" min-width="105" fixed>
          <template #default="{row}">
            <b>{{ row.code }}</b><small v-if="row.run_state==='disabled'"> · 已停用</small><br>
            <el-tag v-if="row.preview_route==='drain'" type="warning">切换中</el-tag>
            <el-tag v-else :type="row.bound ? 'success' : 'info'">{{ row.bound ? '已绑定' : '未绑定' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="活动库存" width="88"><template #default="{row}">{{ row.rule ? row.rule.stock + ' 件' : '—' }}</template></el-table-column>
        <el-table-column label="折扣" width="66"><template #default="{row}">{{ row.rule ? (100 - row.rule.discount_percent) + '%' : '—' }}</template></el-table-column>
        <el-table-column label="每次开启时段数" width="91"><template #default="{row}">{{ row.rule?.run_count ?? '—' }}</template></el-table-column>
        <el-table-column label="同步状态" width="107"><template #default="{row}">
          <el-tag size="small" :type="summary[row.id]?.scheduled ? 'success' : 'info'">{{ summary[row.id]?.state || '未运行' }}</el-tag>
          <small>{{ row.scheduled ? '定时已启用' : '计划关闭' }}</small>
          <el-button link type="primary" @click="openRecords(row.id)">查看结果</el-button>
        </template></el-table-column>
        <el-table-column label="飞书通知" width="100"><template #default="{row}">{{ modes[row.notification] || '通知关闭' }}</template></el-table-column>
        <el-table-column label="最近同步（北京）" width="92"><template #default="{row}">{{ summary[row.id]?.time || '—' }}</template></el-table-column>
        <el-table-column v-for="n in 6" :key="n" :label="n === 1 ? '进行中活动' : '接下来 ' + (n-1)" min-width="114">
          <template #default="{row}">
            <button v-if="cell(row.id,n)" class="slot" :class="cell(row.id,n).status"
              @click="showActivity(row.id,cell(row.id,n).id)">
              {{ cell(row.id,n).start.slice(5,10) }} · {{ labels[cell(row.id,n).status] }}<br>{{ cell(row.id,n).start.slice(11,16) }}– {{ cell(row.id,n).end.slice(11,16) }}
            </button>
            <span v-else>{{ summary[row.id]?.scheduled ? '—' : '未同步' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" fixed="right" width="124">
          <template #default="{row}">
            <div class="ops">
            <el-button v-if="canConfigure || canExecute" link type="primary" @click="edit(row.id)">{{canConfigure ? '编辑' : '预览'}}</el-button>
            <el-button v-if="canExecute" link type="primary" @click="runBatch([row])"
              :title="row.live_ready ? '按配置正式创建' : '请核对正式开关、店铺配置和执行端绑定'" :disabled="!canRun([row])">运行</el-button>
            <el-button v-if="canConfigure" link :disabled="busy || (row.run_state==='disabled' && !canExecute)"
              @click="configChange(row,row.run_state==='disabled'?'enable':'disable')">{{row.run_state==='disabled'?'启用':'停用'}}</el-button>
            <el-button v-if="canConfigure" link type="danger" :disabled="busy || row.run_state!=='disabled'" @click="configChange(row,'delete')">删除配置</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <small class="legend">绿色为进行中，蓝色为待开始，橙色为暂停。未同步不代表有空档。</small>
    </div>
    <el-alert v-if="notice" :title="notice" type="warning" :closable="false" />
    <el-dialog v-model="rulesOpen" :title="current?.code+' · 店铺规则与场次'" width="min(930px,95vw)" destroy-on-close>
      <LazadaFlashRules expanded v-if="storeId"
        :can-preview="canExecute && !!current?.bound && current.run_state==='enabled' && current.preview_route!=='drain'"
        @preview="previewStore" :key="storeId" :store-id="storeId" @saved="refreshBindings();syncStore(storeId)" />
    </el-dialog>
    <LazadaSkuPreview v-if="storeId" :key="'preview-' + storeId" ref="skuPreview" :code="current?.code" :store-id="storeId" :managed="current?.preview_route==='v1'" :bound="current?.preview_route==='v1' || !!current?.bound" @created="openBatch" @queued="showHistory" @transition="row=>changeActivities([row],row.status==='SUSPEND')" />
    <div v-if="tab === tabs[2] && recordsMode==='activity' && storeId" class="overview">
      <div class="overview-head"><h3>执行记录</h3><el-button @click="openRecords(storeId)">刷新记录</el-button></div>
      <div class="controls">
        <el-select v-model="storeId" filterable aria-label="执行店铺" @change="selectStore">
          <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.code" />
        </el-select><small>当前店铺 · 执行时间为北京时间</small>
      </div>
      <LazadaExecution :key="storeId + '-' + historyKey" :store-id="storeId" :code="stores.find(s=>s.id===storeId)?.code" history-only />
    </div>
    <div v-show="tab === tabs[2] && recordsMode==='activity'" class="overview checks">
      <LazadaFlashChecks v-if="storeId" :key="'checks-' + storeId" ref="checks" :store-id="storeId" />
    </div>
    <el-alert v-if="error && (tab === tabs[1] || !stores.length)" :title="error" type="error" :closable="false" />
    <el-empty v-else-if="!busy && !stores.length" description="暂无可查看的 Lazada 店铺" />
    <div v-if="tab === tabs[1] && stores.length" class="overview">
      <div class="overview-head">
        <h3>活动管理</h3>
        <div class="tools">
          <el-button link type="primary" @click="logOpen=true">查看同步结果</el-button>
          <el-button :disabled="busy || !picked.length" @click="syncPicked()">同步已选活动</el-button>
          <el-button :disabled="busy" @click="rangeOpen=true">按日期同步历史活动</el-button>
          <el-button v-if="canExecute" type="primary" @click="filter='FINISH'; search=''; day=null; load(1); sourceMode=true">复制已有活动</el-button>
        </div>
      </div>
      <div class="controls">
        <button class="chip" :class="{selected:across}" @click="across=true; search=''; load(1)">全部店铺</button>
        <button v-for="s in stores" :key="s.id" class="chip" :class="{selected:!across && storeId===s.id}" @click="selectStore(s.id)">{{ s.code }}</button>
        <small>店铺时间 · {{ across ? '各店铺当地时间' : current?.timezone }}</small>
      </div>
      <div class="controls">
        <el-input v-model.trim="search" clearable placeholder="搜索活动编号" @keyup.enter="load(1)" @clear="load(1)" style="width:180px" />
        <el-date-picker v-model="day" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始日期" end-placeholder="结束日期" range-separator="至" @change="load(1)" />
        <el-button v-for="n in [3,7,30]" :disabled="across" :key="n" link type="primary" @click="future(n)">未来{{ n }}天</el-button>
        <el-button @click="load(1)">查询</el-button>
        <el-button link type="primary" @click="selectStore(storeId)">重置筛选</el-button>
      </div>
      <div class="controls">
        <button v-for="(label,key) in {'':'全部',...labels}" :key="key" class="chip" :class="{selected:filter===key}"
          @click="filter=key;sourceMode=false;load(1)">{{ label }} {{ filter===key && !busy ? total : '' }}</button>
        <el-select v-if="!across" v-model="storeId" aria-label="选择店铺" filterable @change="selectStore">
          <el-option v-for="s in stores" :key="s.id" :value="s.id" :label="s.code" />
        </el-select>
      </div>
      <div class="controls">
        已选 {{ picked.length }} 场
        <el-button v-if="canExecute" type="success" plain :disabled="busy || !picked.length || picked.some(r=>r.status!=='SUSPEND')" @click="changeActivities(picked,true)">批量启用</el-button>
        <el-button v-if="canExecute" type="warning" plain :disabled="busy || !picked.length || picked.some(r=>r.status!=='NOT_START')" @click="changeActivities(picked,false)">批量暂停</el-button>
        <small>批量操作仅限同一状态的未来活动。暂停保留原编号。</small>
      </div>
      <el-alert v-if="sourceMode" type="info" title="请选择已结束的来源活动，点击复制后选择空闲时段。" @close="sourceMode=false" />
      <el-dialog v-model="rangeOpen" title="按日期同步历史活动" width="min(520px,94vw)">
        <p>{{ across ? '全部店铺' : current?.code }} · 按店铺当地开始日期筛选，包含首尾两天。</p>
        <el-date-picker v-model="syncRange" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始日期" end-placeholder="结束日期" />
        <template #footer><el-button @click="rangeOpen=false">取消</el-button>
          <el-button type="primary" :disabled="!syncRange" @click="day=syncRange;search=filter='';rangeOpen=false;load(1)">开始同步</el-button></template>
      </el-dialog>
      <el-dialog v-model="logOpen" title="活动同步结果 · 本次访问" width="min(660px,94vw)">
        <el-table :data="logs"><el-table-column prop="code" label="店铺" /><el-table-column prop="scope" label="同步范围" min-width="210" />
          <el-table-column prop="count" label="场次" /><el-table-column prop="time" label="北京时间" /></el-table>
      </el-dialog>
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
      <el-table ref="activityTable" :row-key="r=>(r.storeId||storeId)+'-'+r.id" @selection-change="picked=$event" :data="rows" :empty-text="busy ? '正在读取闪购…' : '暂无闪购活动'">
        <el-table-column type="selection" reserve-selection width="44" />
        <el-table-column label="活动时间（当地）" min-width="210"><template #default="{row}">
          {{ row.start?.slice(5,16) }} – {{ row.end?.slice(0,10)===row.start?.slice(0,10) ? row.end?.slice(11,16) : row.end?.slice(5,16) }}
        </template></el-table-column>
        <el-table-column label="店铺 / 活动编号" min-width="193"><template #default="{row}">{{ row.code || current?.code }} · {{ row.id }}</template></el-table-column>
        <el-table-column prop="sku_count" label="SKU 数量" width="100">
          <template #default="{row}">{{ row.sku_count ?? '未返回' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="120" align="center">
          <template #default="{ row }">
            <el-tag :type="types[row.status] || 'info'">{{ labels[row.status] || row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近同步（北京）" width="155"><template #default="{row}">{{ synced[row.id] || readTime }}</template></el-table-column>
        <el-table-column label="操作" fixed="right" width="350">
          <template #default="{ row }">
            <el-button v-if="canExecute && row.status==='SUSPEND'" plain type="success" size="small" :disabled="busy" @click="changeActivities([row],true)">启用</el-button>
            <el-button v-if="canExecute && ['NOT_START','ONGOING'].includes(row.status)" plain type="warning" size="small" :disabled="busy" @click="changeActivities([row],false)">暂停</el-button>
            <el-button v-if="canExecute && row.status === 'FINISH'" link type="primary" :disabled="summary[storeId]?.busy"
              @click="openRow(row,'copy')">复制</el-button>
            <el-button v-if="canExecute" link type="primary" @click="openRow(row,'details')">商品详情</el-button>
            <el-button link type="primary" :disabled="busy" @click="syncPicked([row])">同步</el-button>
            <el-button v-if="canExecute" link type="primary" :disabled="checks?.pending(row.id)" @click="openRow(row,'check')">
              {{ checks?.pending(row.id) ? '核对中' : '站斧核对' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > 25" layout="total, sizes, prev, pager, next" :page-sizes="[25,50,100]" @size-change="n=>{pageSize=n;load(1)}" :total="total" :current-page="page"
        :page-size="pageSize" :disabled="busy" @current-change="load($event,true)" />
    </div>
  </section>
</template>

<script setup>
import LazadaTransition from './LazadaTransition.vue';
import {useActivityList} from './lazadaActivityList';
import { useRoute } from 'vue-router';
import { useAuthStore } from '../../stores/auth';
import LazadaPlans from './LazadaPlans.vue';
import LazadaBatches from './LazadaBatches.vue';
import LazadaSkuPreview from './LazadaSkuPreview.vue';
import LazadaFlashChecks from './LazadaFlashChecks.vue';
import LazadaFlashRules from './LazadaFlashRules.vue';
import { computed, nextTick, onMounted, ref } from 'vue';
import LazadaBindings from './LazadaBindings.vue';
import LazadaStoreSettings from './LazadaStoreSettings.vue';
import {batchRequest} from './lazadaBatchRequest';
import LazadaBatchPreview from './LazadaBatchPreview.vue';
import LazadaAutomation from './LazadaAutomation.vue';
import LazadaExecution from './LazadaExecution.vue';
import { flashRequest } from '../../api/lazadaFlash';

defineEmits(['back']);
const auth = useAuthStore();
const batch = ref(null), settings=ref(null);
function configure(row,title) {
  if (title==='新增店铺配置') edit(row.id);
  else automation.value.show(row,title);
}
const submitLive=batchRequest(), running=ref(false);
function canRun(rows) {
  return !syncing.value && !running.value && rows.length && rows.every(row=>row.live_ready);
}
async function runBatch(rows) {
  if (!canRun(rows)) return;
  running.value=true;
  notice.value='';
  try {
    openBatch(await submitLive({mode:'live',store_ids:rows.map(row=>row.id)}));
  } catch(e) {
    notice.value=e.response?.data?.message || '执行结果未确认，请先查看执行记录。';
  } finally { running.value=false; }
}
function previewStore() {
  rulesOpen.value=false;
  batch.value.show([current.value]);
}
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
const plansOpen=ref(false), recordsMode=ref('activity');
const managed=computed(()=>stores.value.some(s=>s.preview_route==='v1'));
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
let previewTurn = 0;
const across=ref(false);
const boundCount=computed(()=>stores.value.filter(s=>s.run_state!=='deleted' && s.bound).length);
const legacy=computed(()=>stores.value.filter(s=>!s.preview_route || s.preview_route==='legacy'));
const current=computed(()=>stores.value.find(s=>s.id===storeId.value));
const {pageSize,activityTable,logs,synced,readTime,sourceMode,logOpen,rangeOpen,syncRange,future,syncPicked,load}=
  useActivityList({stores,storeId,current,rows,total,busy,error,page,filter,search,notice,day,picked,dated,labels,across});
const transitionDialog=ref(null), original=ref(null);
const confirmConfig=ref(false),configTarget=ref(null),configAction=ref(''),configError=ref('');
const configLabel={enable:'启用',disable:'停用',delete:'删除配置'};
const configText={enable:'启用后可运行，已有启用的关联计划可再次处理此店。不会直接启用平台活动。',
  disable:'停止新的运行并关闭单店定时计划。平台活动和执行记录保留。',
  delete:'删除店铺规则与单店通知配置，保留授权、站斧绑定、平台活动和执行历史。'};
function configChange(row,action){
  configTarget.value={id:row.id,code:row.code,version:row.rule.version};
  configAction.value=action;
  configError.value='';
  confirmConfig.value=true;
}
async function saveConfig(){
  if(busy.value) return;
  busy.value=true;
  const {id,version}=configTarget.value;
  try{
    await flashRequest('lazada/'+id+'/rules/','patch',{version,action:configAction.value});
    confirmConfig.value=false;
    chosen.value=[];
    await refreshBindings();
  }catch(e){configError.value=e.response?.data?.message || e.message || '结果未确认，请刷新店铺配置。';}
  finally{busy.value=false;}
}
function changeActivities(selection,on) {
  if (!canExecute.value || busy.value) return;
  transitionDialog.value.show(selection.map(r=>({...r,storeId:r.storeId||storeId.value,code:r.code||current.value?.code})),on);
}
async function refreshActivities() {
  summary.value={};
  picked.value=[];
  await load(1);
}
async function openRow(row,action) {
  if (row.storeId && row.storeId!==storeId.value) {
    previewTurn++;
    storeId.value=row.storeId;
    await nextTick();
  }
  if (action==='copy') return nearest(storeId.value,row.id);
  if (action==='check') return checkActivity(row.id);
  skuPreview.value.show(row.id,null,null,{...row,storeId:row.storeId||storeId.value});
}

const batchId = ref(null), recordStore = ref(null);
let recordTurn = 0;
async function openRecords(id=null) {
  const turn=++recordTurn;
  if (!await refreshBindings() || turn!==recordTurn) return;
  const store=stores.value.find(s=>s.id===id);
  if (id && !store) return;
  switchTab(tabs[2]);
  if (store) storeId.value=id;
  recordStore.value=id;
  batchId.value=null;
  if (store ? store.preview_route==='v1' : managed.value) recordsMode.value='batch';
  else showHistory();
}
const tracked=ref(null);
function trackBatch(info) { tracked.value=info; }
function openBatch(id) {
  recordStore.value=null;
  plansOpen.value=false;
  recordsMode.value='batch';
  switchTab(tabs[2]);
  if(batchPanel.value && batchId.value===id) batchPanel.value.show(id);
  else batchId.value=id;
}
function switchTab(name) {
  recordTurn++;
  if(name!==tabs[2]) batchPanel.value?.minimize();
  if(name===tabs[2] && managed.value && !legacy.value.length) recordsMode.value='batch';
  if (tab.value===name) return;
  previewTurn++;
  chosen.value=[];
  picked.value=[];
  tab.value=name;
}
function selectStore(id) {
  across.value=false;
  day.value = null;
  sourceMode.value=false;
  copyOpen.value = false;
  previewTurn++;
  storeId.value = id;
  filter.value = search.value = notice.value = '';
  load(1);
}
const planPanel=ref(null), batchPanel=ref(null);
async function refresh() {
  if (plansOpen.value) return planPanel.value?.load();
  if (tab.value===tabs[2]) {
    if (recordsMode.value==='batch') return batchPanel.value?.load();
    return openRecords(storeId.value);
  }
  if (!await refreshBindings() || !stores.value.length) return;
  if (tab.value === tabs[0]) return syncSelected(stores.value);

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
      time:new Date().toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})};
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
  try { for (const s of [...selection]) await syncStore(s.id); resultsOpen.value=true; }
  finally { syncing.value = false; }
}
function cell(id,n) { return summary.value[id]?.cells?.[n-1]; }
function edit(id) { selectStore(id); rulesOpen.value = true; }
async function showActivity(id,key) {
  across.value=false;
  day.value = null;
  storeId.value = id;
  previewTurn++;
  filter.value = '';
  search.value = key;
  switchTab(tabs[1]);
  await load(1);
  await nextTick();
  const row=rows.value.find(r=>r.id===key);
  if (row && canExecute.value && id === storeId.value && tab.value===tabs[1]) openRow(row,'details');
}
async function nearest(id, source = null) {
  const fromTab = tab.value;
  if (id !== storeId.value) selectStore(id);
  notice.value = '';
  const turn = ++previewTurn;
  const data = await syncStore(id);
  if (!data || id !== storeId.value || turn !== previewTurn || tab.value !== fromTab) return;
  const slot = data.slots.find(s => s.recommended);
  if (!source && slot?.action==='review') {
    if (current.value?.preview_route==='v1') return showActivity(id,slot.activity_ids[0]);
    original.value.show(slot);
    return;
  }
  if (source && data.slots.some(s => s.action === 'ready')) {
    copySource.value = source;
    options.value = data.slots;
    target.value = slot?.action==='ready' ? slot.start : '';
    copyVersion.value = data.version;
    copyOpen.value = true;
    return;
  }
  if (slot?.action!=='ready' || !(source || data.source)) { notice.value = '缺少可复制的已结束活动或空闲时段。'; return; }
  skuPreview.value.show(source || data.source, slot, data.version);
}
function showHistory() { switchTab(tabs[2]); recordsMode.value='activity'; historyKey.value++; }
const historyKey = ref(0);
function checkActivity(id) { showHistory(); checks.value.enqueue(id); }

let bindingTurn=0;
async function refreshBindings() {
  const turn=++bindingTurn;
  try {
    const updated = (await flashRequest('lazada/')).stores;
    if(turn!==bindingTurn) return false;
    if (updated.length !== stores.value.length || updated.some((s,i)=>s.id!==stores.value[i].id)) {
      chosen.value = [];
      stores.value = updated;
      if (!updated.some(s=>s.id===storeId.value)) {
        storeId.value = updated[0]?.id ?? null;
        rows.value = [];
        picked.value = [];
        total.value = 0;
        page.value = 1;
      }
    } else {
      for (const [i,row] of stores.value.entries()) Object.assign(row, updated[i]);
    }
    return true;
  } catch(e) { error.value = e.message; return false; }
}
async function loadStores() {
  busy.value = true;
  error.value = '';
  try {
    const turn=++bindingTurn;
    const initial=await flashRequest('lazada/');
    if(turn!==bindingTurn) { busy.value=false; return; }
    stores.value=initial.stores;
    if (stores.value.length) {
      storeId.value = stores.value[0].id;
      await load(1);
    }
  } catch (e) {
    error.value = e.message || '读取店铺失败';
  } finally {
    if (!stores.value.length) busy.value = false;
  }
}

const route=useRoute();
onMounted(()=>{
  const id=Number(route?.query?.batch);
  if(Number.isSafeInteger(id) && id>0) openBatch(id);
  loadStores();
});
</script>

<style scoped src="./LazadaFlashWorkspace.css"></style>

<style scoped>
.lz-track{position:fixed;bottom:18px;right:24px;z-index:1000;display:flex;align-items:center;gap:14px;background:white;border:1px solid #cbd8e8;padding:12px 18px;box-shadow:0 5px 22px #1935501c;border-radius:8px}
</style>
