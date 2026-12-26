<template>
  <section class="reviews">
    <header>
      <h2>评论管理</h2>
      <el-select v-model="platform" aria-label="平台" @change="switchStore(shops[0]?.id)">
        <el-option v-for="p in platforms" :key="p" :label="labels[p]" :value="p" />
      </el-select>
      <el-select :model-value="store" filterable aria-label="店铺" @change="switchStore">
        <el-option v-for="s in shops" :key="s.id" :label="s.name" :value="s.id" />
      </el-select>
      <el-button :disabled="!store || busy" @click="load()">刷新</el-button>
      <el-button v-if="manage" type="primary" :disabled="busy || syncing" @click="submit('sync')">同步评论</el-button>
    </header>
    <el-empty v-if="!store" description="暂无授权店铺" />
    <el-alert v-else-if="platform === 'tiktok'" type="warning" :closable="false" title="TikTok Shop 卖家评论接口尚未核实，暂不可同步或回复。" />
    <template v-else>
      <p>最近同步 {{ date(result.last_sync) }}　{{ queued ? '等待同步' : result.status }}　{{ platform === 'lazada' ? '按已有订单商品同步最近七天的评论' : '' }}</p>
      <el-tabs v-model="tab" @tab-change="changeTab">
        <el-tab-pane label="评论列表" name="list" />
        <el-tab-pane v-if="manage" label="回复模板" name="templates" />
        <el-tab-pane v-if="manage" label="自动回复规则" name="rules" />
        <el-tab-pane label="回复记录" name="history" />
      </el-tabs>
      <template v-if="tab === 'list' || tab === 'history'">
        <form @submit.prevent="search">
          <el-input v-model.trim="filters.product" placeholder="商品 ID" clearable />
          <el-input v-model.trim="filters.sku" placeholder="SKU" clearable />
          <el-select v-model="filters.stars" placeholder="全部星级" clearable>
            <el-option v-for="n in 5" :key="n" :value="n" :label="n + ' 星'" />
          </el-select>
          <el-select v-if="tab === 'list'" v-model="filters.state" placeholder="回复状态" clearable>
            <el-option label="待回复" value="open" /><el-option label="已回复" value="sent" /><el-option label="待核实或不可回复" value="blocked" />
          </el-select>
          <el-date-picker v-model="dates" type="daterange" value-format="YYYY-MM-DD" start-placeholder="评论开始日期" end-placeholder="结束日期" />
          <el-button native-type="submit" type="primary">查询</el-button>
        </form>
        <el-table v-loading="loading" :data="result.rows || []" row-key="id" empty-text="没有符合条件的评论">
          <el-table-column label="商品 ID / SKU" min-width="155"><template #default="{ row }">{{ row.product }}<br />{{ row.sku || '—' }}</template></el-table-column>
          <el-table-column label="评分" width="80"><template #default="{ row }"><strong>{{ row.stars }} 星</strong></template></el-table-column>
          <el-table-column label="买家评论" min-width="245"><template #default="{ row }">
            <div>{{ row.text || '仅评分' }}</div>
            <el-image v-for="src in pictures(row)" :key="src" :src="src" :preview-src-list="pictures(row)" preview-teleported fit="cover" />
            <small>{{ date(row.posted) }}</small>
          </template></el-table-column>
          <el-table-column label="回复内容" min-width="200"><template #default="{ row }">
            {{ row.attempt?.content || row.response || '—' }}
            <small v-if="row.attempt">{{ row.attempt.automatic ? '自动 · ' : '' }}{{ row.attempt.operator }} · {{ date(row.attempt.time) }}</small>
          </template></el-table-column>
          <el-table-column label="回复状态" width="145"><template #default="{ row }">
            {{ row.attempt ? statuses[row.attempt.status] : row.replied === null ? '不可回复' : row.replied ? '已回复' : '待回复' }}
          </template></el-table-column>
          <el-table-column v-if="manage && tab === 'list'" label="操作" width="92"><template #default="{ row }">
            <el-button v-if="row.replied === false && !row.attempt" link type="primary" @click="openReply(row)">回复</el-button>
          </template></el-table-column>
        </el-table>
        <el-pagination v-model:current-page="filters.page" :page-size="30" :total="result.count || 0" layout="total, prev, pager, next" @current-change="load()" />
      </template>
      <template v-else-if="manage && settings">
        <div v-if="tab === 'templates'">
          <article v-for="(t, i) in settings.templates" :key="i">
            <el-input v-model="t.name" placeholder="模板名称" maxlength="60" />
            <el-input v-model="t.language" placeholder="语言，如英语" maxlength="30" />
            <el-button link type="danger" @click="settings.templates.splice(i, 1)">移除</el-button>
            <el-input v-model="t.content" type="textarea" placeholder="输入完整回复内容" maxlength="500" show-word-limit />
          </article>
          <el-button @click="settings.templates.push({ name: '', language: '', content: '' })">新增模板</el-button>
        </div>
        <div v-else>
          <el-checkbox v-model="settings.scheduled">每小时同步</el-checkbox>
          <el-checkbox v-model="settings.auto_enabled">启用五星自动回复</el-checkbox>
          <el-alert type="info" :closable="false" title="仅新同步且发表于启用后的五星评论自动发送。四星需确认，一至三星及命中投诉、退款、质量等排除词的评论转人工。优先级数字越小越优先。" />
          <article v-for="(rule, i) in settings.rules" :key="i">
            <el-checkbox v-model="rule.enabled">启用规则</el-checkbox>
            <el-checkbox-group v-model="rule.stars"><el-checkbox :value="4">四星</el-checkbox><el-checkbox :value="5">五星</el-checkbox></el-checkbox-group>
            优先级 <el-input-number v-model="rule.priority" :min="1" :max="999" />
            <el-select v-model="rule.template" placeholder="选择模板">
              <el-option v-for="t in settings.templates" :key="t.name" :value="t.name" :label="t.name + ' · ' + t.language" />
            </el-select>
            <el-button type="danger" link @click="settings.rules.splice(i, 1)">移除</el-button>
            <el-select v-for="key in ['include','exclude']" :key="key" v-model="rule[key]" multiple filterable allow-create default-first-option
              :placeholder="key === 'include' ? '包含任一关键词，回车添加，留空不限' : '排除关键词，回车添加，命中转人工'" class="terms" />
          </article>
          <el-button @click="addRule">新增规则</el-button>
        </div>
        <el-button type="primary" :loading="busy" @click="submit('settings', settings)">保存此店铺的模板和规则</el-button>
      </template>
    </template>
    <el-dialog v-model="dialog" title="回复买家" width="min(540px, 94vw)">
      <p>{{ selected?.stars }} 星 · {{ selected?.text || '仅评分' }}</p>
      <el-select v-model="template" placeholder="使用回复模板" @change="name => content = settings.templates.find(t => t.name === name).content">
        <el-option v-for="t in settings?.templates" :key="t.name" :value="t.name" :label="t.name + ' · ' + t.language" />
      </el-select>
      <el-input v-model="content" type="textarea" :rows="5" maxlength="500" show-word-limit />
      <template #footer><el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="!content.trim()" @click="submit('reply', { id: selected.id, content })">确认发送给买家</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { requestApi } from '../../api/request'

const base = '/api/internal/sales-management/reviews/'
const labels = { shopee: 'Shopee', lazada: 'Lazada', tiktok: 'TikTok Shop' }
const statuses = { sent: '已发送', pending: '发送待确认', rejected: '平台拒绝', unknown: '结果未知，请核对' }
const stores = ref([]), platform = ref(''), store = ref(), tab = ref('list')
const platforms = computed(() => [...new Set(stores.value.map(s => s.platform))])
const shops = computed(() => stores.value.filter(s => s.platform === platform.value))
const loading = ref(false), busy = ref(false), result = ref({}), settings = ref()
const manage = computed(() => result.value.manage && platform.value !== 'tiktok')
const filters = ref({ page: 1 }), dates = ref([])
const dialog = ref(false), selected = ref(), template = ref(''), content = ref('')
const date = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '—'
const pictures = row => row.images.filter(src => typeof src === 'string' && src.startsWith('https://'))
const queued = ref(false)
const syncing = computed(() => queued.value || result.value.status === '同步中')
let sequence = 0, timer, deadline = 0

function stopPolling() {
  clearTimeout(timer)
  queued.value = false
  deadline = 0
  sequence++
}
onBeforeUnmount(stopPolling)

onMounted(async () => {
  const response = await requestApi({ method: 'get', url: base })
  if (!response.success) return ElMessage.error(response.message)
  stores.value = response.data.stores
  platform.value = platforms.value[0]
  switchStore(shops.value[0]?.id)
})

function switchStore(id) {
  stopPolling()
  store.value = id
  tab.value = 'list'
  result.value = {}
  settings.value = null
  filters.value = { page: 1 }
  dates.value = []
  load(true)
}
function changeTab() {
  if (['history', 'list'].includes(tab.value)) search()
}
function search() {
  filters.value.page = 1
  load()
}
async function load(reset = false, silent = false) {
  clearTimeout(timer)
  const requestId = ++sequence
  if (!store.value || platform.value === 'tiktok') { loading.value = false; return }
  loading.value = !silent
  const params = { ...filters.value, start: dates.value?.[0], end: dates.value?.[1] }
  if (tab.value === 'history') params.state = 'history'
  const response = await requestApi({ method: 'get', url: base + store.value + '/', params })
  if (requestId !== sequence) return
  loading.value = false
  if (!response.success) {
    stopPolling()
    return ElMessage.error(response.message)
  }
  const next = response.data
  if (next.status !== result.value.status || next.last_sync !== result.value.last_sync) queued.value = false
  result.value = next
  if (syncing.value) {
    if (!deadline) deadline = Date.now() + 120000
    if (Date.now() < deadline) timer = setTimeout(() => load(false, true), 1000)
    else {
      stopPolling()
      ElMessage.warning('同步结果尚未确认，请稍后刷新')
    }
  } else deadline = 0
  if (reset || !settings.value) settings.value = structuredClone(response.data.settings)
}
function addRule() {
  settings.value.rules.push({ enabled: true, priority: 10, stars: [4, 5], include: [], exclude: [], template: '' })
}
function openReply(row) {
  selected.value = row
  template.value = ''
  content.value = row.suggested
  dialog.value = true
}
async function submit(action, data = {}) {
  if (busy.value || (action === 'sync' && syncing.value)) return
  const id = store.value
  if (action === 'settings' && data.auto_enabled) {
    const ok = await ElMessageBox.confirm('保存后，符合规则的新五星评论会直接向买家发送模板内容。确认启用？', '自动回复').catch(() => false)
    if (!ok) return
  }
  if (action === 'sync' && platform.value === 'lazada') data = { reuse_recent: true }
  busy.value = true
  const response = await requestApi({ method: 'post', url: base + id + '/' + action + '/', data })
  busy.value = false
  if (!response.success) return ElMessage.error(response.message)
  if (action === 'reply') {
    dialog.value = false
    ElMessage[response.data.status === 'sent' ? 'success' : 'warning'](statuses[response.data.status])
  } else if (action === 'sync') {
    if (response.data?.reused_at) {
      ElMessage.info('5 分钟内已同步，沿用 ' + date(response.data.reused_at) + ' 的结果')
    } else {
      if (id === store.value) queued.value = true
      ElMessage.success('同步任务已提交')
    }
  } else ElMessage.success('已保存')
  if (id === store.value) load(action === 'settings')
}
</script>

<style scoped>
.reviews { padding: 20px; background: var(--el-bg-color); border-radius: 8px; }
header, form, article { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 18px; }
h2 { font-size: 20px; margin: 0 auto 0 0; }
p, small { color: var(--el-text-color-secondary); font-size: 13px; }
small { display: block; margin-top: 6px; }
.el-select, .el-input { width: 190px; }
form .el-select, form .el-input { width: 145px; }
.el-image { height: 52px; width: 52px; margin: 6px 6px 0 0; cursor: pointer; }
article { padding: 16px; border: 1px solid var(--el-border-color); border-radius: 6px; }
.terms { width: min(100%, 360px); }
.el-pagination, .el-alert, .el-textarea, .reviews > .el-button { margin: 16px 0; }
</style>
