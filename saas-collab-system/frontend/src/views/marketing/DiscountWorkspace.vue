<template>
  <section class="discount-page" :class="{'records-page':tab==='records'}">
    <div v-if="tab==='records'" class="records-title">
      <el-button link @click="leave"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M16 10H4m6-6-6 6 6 6"/></svg>平台活动</el-button>
      <h1>{{ platforms[platform] }} {{ isLz ? '促销价管理' : '折扣活动' }}</h1>
      <el-button class="record-refresh" :loading="loading" @click="refresh"><svg v-if="!loading" viewBox="0 0 20 20" aria-hidden="true"><path d="M16.5 9A6.6 6.6 0 1 0 15 14M16.5 4v5h-5"/></svg>刷新</el-button>
    </div>
    <template v-else>
    <el-button link @click="leave">← 返回平台活动</el-button>
    <header><div><small>营销管理 / 平台活动</small><h1>{{ platforms[platform] }} {{ isLz ? '促销价管理' : '折扣活动' }}</h1><p>按店铺币种改价；活动时间按店铺时区显示。</p></div><el-button :loading="loading" @click="refresh">刷新</el-button></header>
    </template>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="stores.length && !stores.some(s => s.authorization.read)" title="尚未接入可用的店铺授权。请在店铺档案的 API 接入完成商城授权；本页不会使用模拟活动。" type="info" :closable="false" />
    <p v-if="stores.length && !stores.some(s => s.authorization.read)"><a href="/master-data/stores">前往店铺档案，打开 API 接入</a></p>
    <el-skeleton v-if="loading && !loaded" :rows="5" animated />
    <el-tabs class="discount-tabs" v-model="tab" @tab-change="changeTab">
      <el-tab-pane name="quick" label="快速改价">
        <div class="quick-panel">
        <DiscountDrafts v-if="canExecute" ref="sheetDrafts" :key="platform" :platform="platform" :rows="configs" :stores="stores" :disabled="busy||loading||submitting" @loading="restoring=$event" @restore="restoreRows"/>
        <DiscountQuickSheet ref="quickSheet" :key="platform+sheetVersion" v-model="configs" :stores="stores" :is-lz="isLz" :disabled="busy||restoring" :can-execute="canExecute" :load-activities="sheetActivities" @preview="quickPreview" />
        <el-button v-if="storesMore" @click="act(()=>loadStores(true))">加载更多店铺</el-button></div>
      </el-tab-pane>
      <el-tab-pane name="manage" label="活动管理">
        <div class="filter-card"><div class="toolbar"><label class="field-label">搜索字段<select v-model="draft.field"><option value="name">{{ isLz ? 'SPU' : '活动名称' }}</option><option value="external_id">{{ isLz ? '商品ID' : '活动ID' }}</option><option v-if="isLz" value="seller_sku">Seller SKU</option></select></label><input v-model="draft.search" placeholder="搜索" @keyup.enter="search" /><select v-model="draft.mode"><option value="exact">精确搜索</option><option value="fuzzy">模糊搜索</option></select><el-button type="primary" @click="search">查询</el-button></div>
          <div class="store-filters"><strong>店铺</strong><el-button :type="!filterStore ? 'primary' : ''" size="small" @click="setStore('')">全部</el-button><el-button v-for="s in stores" :key="s.id" :type="filterStore === s.id ? 'primary' : ''" size="small" :disabled="!s.authorization.read" @click="setStore(s.id)">{{ s.code }}（{{ s.activity_count }}）</el-button><el-button v-if="storesMore" link @click="act(()=>loadStores(true))">展开更多</el-button></div>
        </div>
        <div class="toolbar"><el-button v-for="state in ['all','ongoing','upcoming','expired']" :key="state" :type="filterStatus === state ? 'primary' : ''" @click="setStatus(state)">{{ state === 'all' ? '全部' : label(state) }}</el-button><span class="grow" /><el-dropdown @command="syncCommand"><el-button :disabled="busy || syncing || !canSync">同步活动 ▾</el-button><template #dropdown><el-dropdown-menu><el-dropdown-item command="selected" :disabled="!selected.length">同步已选活动所属店铺</el-dropdown-item><el-dropdown-item command="store" :disabled="filterStore ? !store(filterStore)?.authorization.read : !stores.some(s => s.authorization.read)">{{ filterStore ? '同步当前店铺' : '同步所有已授权店铺' }}</el-dropdown-item><el-dropdown-item command="results">查看同步结果</el-dropdown-item></el-dropdown-menu></template></el-dropdown><el-button v-if="!isLz" type="primary" :disabled="!canExecute" @click="createActivity">创建活动</el-button></div>
        <el-table :data="activities" :row-key="row => row.row_key || row.id" @selection-change="selected = $event" :empty-text="error ? '本次读取失败，不能判断是否存在活动' : '尚无已同步活动。授权后选择店铺同步。'">
          <el-table-column type="selection" width="45" /><el-table-column :label="isLz ? 'SPU / 店铺' : '活动名称 / 店铺'" min-width="220"><template #default="{row}"><el-button link type="primary" @click="openActivity(row)">{{ isLz ? row.spu || row.name : row.name }}</el-button><small>{{ row.store__code }}</small></template></el-table-column>
          <el-table-column v-if="isLz" label="Seller SKU / 规格" min-width="180"><template #default="{row}">{{ row.seller_sku }}<small>{{ row.spu }} · {{ row.spec1 }} / {{ row.spec2 }}</small></template></el-table-column><el-table-column v-if="isLz" prop="original_price" label="原价" width="110"/><el-table-column v-if="isLz" prop="price" label="促销价" width="110"/><el-table-column v-if="!isLz" prop="external_id" label="活动ID" min-width="170" /><el-table-column v-if="!isLz" label="商品规格数" width="110"><template #default="{row}"><span v-if="row.item_count == null" class="missing-items" title="本次未完整获取历史商品明细，数量未知（不代表0）。可同步后重试。">历史明细未获取</span><el-button v-else link type="primary" @click="openActivity(row)">{{ row.item_count }}</el-button></template></el-table-column>
          <el-table-column label="时间" min-width="210"><template #default="{row}"><template v-if="!isLz">{{ displayTime(row.start,row.store__timezone) }} →<br/>{{ displayTime(row.end,row.store__timezone) }}</template><span v-else>{{ row.sale_start || '无限期' }} → {{ row.sale_end || '无限期' }}</span><small>{{ row.store__timezone }}</small></template></el-table-column>
          <el-table-column label="状态" width="130"><template #default="{row}">{{ label(row.status) }}<small v-if="row.kind === 'DIRECT_DISCOUNT'">百分比折扣</small></template></el-table-column>
          <el-table-column label="操作" width="200"><template #default="{row}"><el-button link @click="openActivity(row)">详情 / 编辑</el-button><el-button link :disabled="!canSync" @click="syncStores([row.store_id])">同步</el-button><el-button v-if="!isLz && ['ongoing','upcoming'].includes(row.status)" link type="danger" :disabled="!canExecute" @click="endActivity(row)">结束 / 停用</el-button></template></el-table-column>
        </el-table><div class="pager"><el-button :disabled="activityPage === 1 || busy" @click="act(()=>loadActivities(activityPage-1))">上一页</el-button><span>第 {{ activityPage }} 页</span><el-button :disabled="!activitiesMore || busy" @click="act(()=>loadActivities(activityPage+1))">下一页</el-button></div>
      </el-tab-pane>
      <el-tab-pane name="records" label="执行记录">
        <section class="record-panel" aria-label="执行记录列表">
        <form class="record-search" @submit.prevent="act(()=>loadRecords(1))">
          <label>操作来源<select v-model="recordSource" @change="act(()=>loadRecords(1))"><option value="">全部</option><option value="quick">快速改价</option><option value="restore">价格恢复</option><option value="manage">活动管理</option><option value="sync">同步活动</option><option value="verify">结果回查</option><option value="preview_read">读取预览</option></select></label>
          <label v-for="(title,key) in {store:'店铺',spu:'SPU',sku:'Seller SKU',actor:'执行人'}" :key="key">{{ title }}
            <input :aria-label="title" :placeholder="'输入'+title" v-model.trim="recordQuery[key]">
          </label>
          <div class="record-dates">执行日期（北京）
            <div><input type="date" aria-label="开始日期" v-model="recordQuery.from"><span>至</span><input type="date" aria-label="结束日期" v-model="recordQuery.to"></div>
          </div>
          <el-button native-type="submit" type="primary" :loading="recordsLoading">
            <svg v-if="!recordsLoading" viewBox="0 0 20 20" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.8"/><path d="m13 13 4 4"/></svg>查询
          </el-button>
        </form>
        <div class="record-stats" aria-label="按执行结果筛选">
          <button v-for="stat in batchStats" :key="stat.key" type="button" :data-record-filter="stat.key"
            :aria-pressed="recordQuery.status===stat.key" @click="selectStatus(stat.key)">
            {{ stat.name }} <strong>{{ stat.count ?? '—' }}</strong>
          </button>
        </div>
        <el-table class="batch-list" :data="records" :aria-busy="recordsLoading"
          :empty-text="recordsLoading ? '正在查询执行记录…' : error ? '读取失败，请刷新重试' : '未找到记录，请调整日期或筛选条件'">
          <el-table-column label="执行时间（北京）" min-width="164"><template #default="{row}">{{ beijing(row.created_at) }}</template></el-table-column>
          <el-table-column label="店铺" min-width="121"><template #default="{row}"><b class="store-name">{{ storeSummary(row) }}</b></template></el-table-column>
          <el-table-column label="操作类型" min-width="138"><template #default="{row}">{{ sourceLabel(row.source) }}
            <button class="batch-copy" :aria-label="'复制批次 '+row.id" :title="'复制批次 '+row.id" @click="copyId(row.id)">{{ String(row.id).slice(0,8) }}
              <svg viewBox="0 0 20 20" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M4 13H3V3h10v1"/></svg>
            </button></template></el-table-column>
          <el-table-column label="执行人" min-width="95"><template #default="{row}">{{ row.actor || '—' }}<small v-if="row.notification" class="notify">{{ noticeText(row.notification) }}</small></template></el-table-column>
          <el-table-column label="配置行" width="76" align="right"><template #default="{row}">{{ row.config_count || '—' }}</template></el-table-column>
          <el-table-column prop="sku_count" label="SKU 数" width="82" align="right"/>
          <el-table-column label="执行结果" min-width="214"><template #default="{row}">
            <span class="batch-state" :data-state="row.status">{{ label(row.status) }}</span>
            <small>{{ row.source==='quick_check' && active(row) ? '按店铺核对中' : countText(row.result_counts || row.counts) }}</small>
            <small v-if="row.message" class="short-reason" :title="batchReason(row)">{{ batchReason(row) }}</small>
          </template></el-table-column>
          <el-table-column label="耗时" min-width="82"><template #default="{row}">{{ elapsed(row) }}</template></el-table-column>
          <el-table-column label="操作" :width="canExecute?164:102" fixed="right"><template #default="{row}"><el-button link type="primary" @click="openRecord(row)">查看详情</el-button><el-button v-if="canExecute && !['preview_read','quick_check','restore'].includes(row.source) && !active(row) && row.status!=='uncertain' && (row.counts?.failed||row.counts?.dispatch_failed)" link @click="retryBatch(row)">重试失败项</el-button></template></el-table-column>
        </el-table>
        <div class="pager record-pager"><span v-if="statusCounts">共 {{ batchStats.find(s=>s.key===recordQuery.status)?.count }} 条记录</span><el-button :disabled="recordPage===1" @click="act(()=>loadRecords(recordPage-1))">上一页</el-button>第 {{ recordPage }} 页<el-button :disabled="!recordsMore" @click="act(()=>loadRecords(recordPage+1))">下一页</el-button></div>
        </section>
      </el-tab-pane>
    </el-tabs>

    <el-drawer class="discount-overlay" v-model="editorOpen" :title="editor?.op === 'create' ? '创建折扣活动' : isLz ? '商品促销配置' : '活动商品与编辑'" size="min(1100px, 96vw)" :before-close="closeEditor" destroy-on-close>
      <template v-if="editor"><el-alert v-if="error" :title="error" type="error" :closable="false" show-icon/><div class="toolbar"><label class="field-label">店铺<select v-if="editor.op === 'create'" v-model="editor.store_id" @change="selectCreateStore"><option value="">请选择店铺</option><option v-for="s in stores" :key="s.id" :value="s.id" :disabled="!s.authorization.read">{{ s.code }} · {{ s.authorization.label }}</option></select><strong v-else>{{ store(editor.store_id)?.code }}</strong></label><span>{{ store(editor.store_id)?.timezone }}</span></div>
        <div v-if="!isLz" class="metadata"><label class="field-label">活动名称<input v-model="editor.name" /></label><label class="field-label">开始时间（店铺当地）<input v-model="editor.startText" type="datetime-local" :disabled="editor.status === 'ongoing'" /></label><label class="field-label">结束时间（店铺当地）<input v-model="editor.endText" type="datetime-local" /></label></div>
        <p v-if="isLz" class="hint">日期为空表示原配置无限期。已有日期默认保留；不能清空已有日期。</p>
        <form v-if="editor.activity_id || editor.op === 'create'" class="toolbar" @submit.prevent="act(()=>loadItems(1))"><input v-model="itemSearch" placeholder="搜索SPU / Seller SKU" /><input v-model="productFilter" placeholder="商品ID筛选（可空）" /><el-button native-type="submit">查询商品</el-button></form>
        <el-table :data="itemRows" empty-text="暂无商品规格"><el-table-column label="Seller SKU" min-width="180"><template #default="{row}"><span v-if="String(row.seller_sku || '').trim()">{{ row.seller_sku }}</span><span v-else class="missing-items" :title="`平台未填写此规格的 Seller SKU；商品ID ${row.product_id}，规格ID ${row.sku_id}。未自动推测编码。`">平台未填写 Seller SKU</span></template></el-table-column><el-table-column label="平台SPU / 展示规格" min-width="150"><template #default="{row}">{{ row.spu }}<small>{{ row.spec1 }} / {{ row.spec2 }}</small></template></el-table-column><el-table-column prop="original_price" label="原价" width="95" /><el-table-column :label="editor.kind === 'DIRECT_DISCOUNT' ? '折扣比例' : '促销价'" width="120"><template #default="{row}"><input v-model="editItem(row)[editor.kind === 'DIRECT_DISCOUNT' ? 'discount' : 'price']" inputmode="decimal" /></template></el-table-column><el-table-column v-if="!isLz" label="限购" width="105"><template #default="{row}"><input v-model.number="editItem(row).purchase_limit" type="number" /></template></el-table-column><el-table-column v-if="isLz" label="开始 / 结束" min-width="220"><template #default="{row}"><input v-model="editItem(row).start" :placeholder="row.start || '无限期（保留）'" /><input v-model="editItem(row).end" :placeholder="row.end || '无限期（保留）'" /></template></el-table-column><el-table-column v-if="!isLz" label="参与" width="100"><template #default="{row}"><input type="checkbox" :checked="editor.op === 'create' ? Boolean(editItem(row).selected) : editItem(row).op !== 'remove'" @change="toggleItem(row,$event.target.checked)" /></template></el-table-column></el-table>
        <div v-if="editor.activity_id || editor.op === 'create'" class="pager"><el-button :disabled="itemPage === 1" @click="act(()=>loadItems(itemPage-1))">上一页</el-button><span>第 {{ itemPage }} 页</span><el-button :disabled="!itemsMore" @click="act(()=>loadItems(itemPage+1))">下一页</el-button></div>
        <details v-if="!isLz"><summary>添加商品 / 规格</summary><p>可从已同步商品中选择；未同步商品可输入平台商品及规格ID。执行前核对原价，不建立内部商品映射。</p><div class="toolbar"><input v-model="newItem.product_id" placeholder="平台商品ID" /><input v-model="newItem.sku_id" placeholder="规格ID；无规格SP填0" /><input v-model="newItem.price" :placeholder="editor.kind === 'DIRECT_DISCOUNT' ? '折扣比例' : '促销价'" /><input v-model.number="newItem.purchase_limit" aria-label="新增商品限购数量" type="number" min="0" placeholder="限购数量，0为不限" /><el-button @click="addItem">加入本次编辑</el-button></div><p v-for="item in additions" :key="`${item.product_id}:${item.sku_id}`">新增 {{ item.product_id }} / {{ item.sku_id }} → {{ item.price ?? item.discount }} · 限购 {{ item.purchase_limit ?? '沿用' }} <el-button link type="danger" @click="additions.splice(additions.indexOf(item),1)">移除</el-button></p></details>
      </template>
      <template #footer><el-button @click="closeEditor(() => editorOpen = false)">取消</el-button><el-button type="primary" :disabled="busy || !canExecute" @click="managePreview">预览修改</el-button></template>
    </el-drawer>

    <el-dialog align-center class="discount-overlay" v-model="quickOpen" title="预览改价" width="min(1050px,96vw)" :close-on-click-modal="false">
      <template v-if="quickDraft">
        <p>共 {{ quickDraft.configs.length }} 行，仅检查了填写内容。确认执行后，后台会核对活动、商品和当前价格，自动改价并回读。请在执行记录中查看价格明细。</p>
        <p>空规格匹配该范围内的全部规格，具体规格优先。仅修改已参与活动的商品，未匹配项不新增。</p>
        <el-alert v-if="error" :title="error" type="error" :closable="false" />
        <el-table :data="quickDraft.configs" max-height="420">
          <el-table-column label="行号" width="68"><template #default="scope">{{ quickDraft.row_numbers[scope.$index] }}</template></el-table-column>
          <el-table-column label="店铺"><template #default="{row}">{{ store(row.store_id)?.code }}</template></el-table-column>
          <el-table-column v-if="!isLz" label="改动活动" min-width="160"><template #default="scope">{{ quickDraft.activities[scope.$index] }}</template></el-table-column>
          <el-table-column prop="spu" label="SPU" />
          <el-table-column label="规格1"><template #default="{row}">{{ row.spec1 || '全部' }}</template></el-table-column>
          <el-table-column label="规格2"><template #default="{row}">{{ row.spec2 || '全部' }}</template></el-table-column>
          <el-table-column label="目标促销价" min-width="120"><template #default="{row}">{{ row.price }} {{ store(row.store_id)?.currency }}</template></el-table-column>
          <el-table-column v-if="isLz" label="促销时间" min-width="180"><template #default="{row}">{{ row.time_mode==='set' ? (row.start || '沿用开始时间')+' 至 '+(row.end || '沿用结束时间') : '保留原时间' }}</template></el-table-column>
        </el-table>
      </template>
      <template #footer><el-button :disabled="submitting" @click="quickOpen=false">取消</el-button><el-button type="primary" :loading="submitting" :disabled="busy || !canExecute" @click="confirmQuick">确认执行</el-button></template>
    </el-dialog>
    <el-dialog align-center class="discount-overlay" v-model="previewOpen" title="确认改动" width="min(1200px, 96vw)" :close-on-click-modal="false"><el-alert v-if="error" :title="error" type="error" :closable="false" show-icon/><template v-if="previewData"><p>唯一SKU {{ previewSkuCount }} 个；活动×SKU及活动信息目标 {{ displayTargets.length }} 项。仅提交可执行项。</p><div class="toolbar"><select v-model="previewFilter"><option value="all">全部状态</option><option v-for="s in ['ready','conflict','blocked','skipped','noop']" :key="s" :value="s">{{ label(s) }}</option></select><strong>{{ displayTargets.filter(t => t.status === 'ready').length }} 项可执行</strong></div><el-table :data="previewRows" max-height="430"><el-table-column label="店铺 / 活动" min-width="190"><template #default="{row}">{{ store(row.store_id)?.code }}<small>{{ row.activity_name }}</small></template></el-table-column><el-table-column prop="seller_sku" label="SKU" /><el-table-column label="操作" width="100"><template #default="{row}">{{ operationLabel(row.op) }}</template></el-table-column><el-table-column label="修改前" min-width="220"><template #default="{row}"><div v-for="change in changes(row)" :key="change.field">{{ change.name }}：{{ change.before }}</div></template></el-table-column><el-table-column label="修改后" min-width="220"><template #default="{row}"><div v-for="change in changes(row)" :key="change.field">{{ change.name }}：{{ change.after }}</div></template></el-table-column><el-table-column label="状态 / 原因"><template #default="{row}">{{ label(row.status) }}<small>{{ row.message }}</small></template></el-table-column><el-table-column label="配置行" width="100"><template #default="{row}"><el-button v-for="i in row.rows || []" :key="i" link @click="locate(i)">第{{ i }}行</el-button></template></el-table-column></el-table><div class="pager"><el-button :disabled="previewPage === 1" @click="previewPage--">上一页</el-button><span>第 {{ previewPage }} 页 / 共 {{ Math.max(1,Math.ceil(filteredTargets.length/100)) }} 页</span><el-button :disabled="previewPage*100 >= filteredTargets.length" @click="previewPage++">下一页</el-button></div></template><template #footer><el-button @click="previewOpen = false">返回修改</el-button><el-button type="primary" :loading="busy" :disabled="!previewData?.targets.some(t => t.status === 'ready')" @click="confirmPreview">确认执行</el-button></template></el-dialog>
    <el-dialog v-model="syncDialogOpen" :title="`${platforms[platform]} 同步详情`" width="min(1000px,96vw)" class="discount-overlay discount-sync-dialog" append-to-body :close-on-click-modal="false">
      <div class="sync-summary" aria-live="polite"><strong>店铺同步 · 已结束 {{ syncFinishedCount }}/{{ syncProgress.length }}</strong><span>成功 {{ syncCounts.succeeded || 0 }} · 失败 {{ syncFailedCount }} · 执行中 {{ syncCounts.running || 0 }} · 排队 {{ syncCounts.queued || 0 }}</span></div>
      <progress class="sync-meter" :value="syncFinishedCount" :max="syncProgress.length || 1" aria-label="店铺同步完成进度" />
      <p class="sync-hint">逐店排队执行，同步后自动刷新；收起窗口后可继续操作。</p>
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
      <div class="sync-store-list"><article v-for="item in syncProgress" :key="item.store_id" class="sync-store-card"><div class="sync-store-heading"><strong>{{ store(item.store_id)?.code || item.store_code || item.store_id }}</strong><span :class="['sync-state', `sync-state-${item.status}`]">{{ label(item.status) }}</span><el-button v-if="canSync && !['queued','running','succeeded'].includes(item.status)" link type="primary" :disabled="Boolean(syncing)" @click="syncStores([item.store_id])">重试此店铺</el-button></div><p>{{ item.message }}</p><small v-if="item.activities || item.items">已读取 {{ item.activities }} {{ isLz ? '个商品' : '个活动' }} · {{ item.items }} 条商品规格</small></article><p v-if="!syncProgress.length">正在读取同步进度…</p></div>
      <template #footer><el-button @click="syncDialogOpen=false">收起</el-button><el-button v-if="syncFinished" @click="closeSyncHint">关闭任务提示</el-button></template>
    </el-dialog>
    <aside v-if="syncProgress.length && !syncDialogOpen" class="sync-task-bar" aria-live="polite"><span>{{ platforms[platform] }} 同步 · {{ syncFinishedCount }}/{{ syncProgress.length }} 店已结束<template v-if="syncFailedCount"> · {{ syncFailedCount }} 店失败</template></span><el-button link type="primary" @click="syncDialogOpen=true">展开</el-button><el-button v-if="syncFinished" link @click="closeSyncHint">关闭</el-button></aside>
    <aside v-if="runningRecord" class="record-progress" aria-live="polite">
      <strong>{{ sourceLabel(runningRecord.source) }} · {{ stageText(runningRecord) }}</strong>
      <el-button link @click="collapsed=!collapsed">{{ collapsed?'展开':'收起' }}</el-button>
      <div v-if="!collapsed">{{ runningRecord.source==='quick_check' ? stageText(runningRecord) : countText(runningRecord.result_counts || runningRecord.counts) }} <el-button link type="primary" @click="openRecord(runningRecord)">查看进度</el-button></div>
    </aside>
    <el-drawer class="discount-overlay record-drawer" v-model="recordOpen" title="执行详情" size="min(1280px,96vw)">
      <template #header>
        <div class="record-heading">
          <b>执行详情</b>
          <template v-if="record">
            <span>{{ sourceLabel(record.source) }}</span>
            <span class="batch-state" :data-state="record.status">{{ label(record.status) }}</span>
          </template>
        </div>
      </template>
      <el-alert v-if="error" :title="error" type="error" :closable="false"/>
      <el-skeleton v-if="busy && !record" :rows="5" animated/>
      <template v-if="record">
        <div class="record-meta">
          <span v-if="record.actor">执行人 <b>{{ record.actor }}</b></span>
          <span>{{ beijing(record.created_at) }}（北京）</span>
          <span>耗时 {{ elapsed(record) }}</span>
          <span v-if="record.notification">{{ noticeText(record.notification) }}</span>
          <button class="batch-copy" :title="record.id" @click="copyId(record.id)">批次 {{ String(record.id).slice(0,8) }} · 复制</button>
        </div>
        <p v-if="record.source==='quick_check' && active(record)" aria-live="polite">{{ stageText(record) }}</p>
        <p v-else-if="record.message">{{ batchReason(record) }}</p>
        <div v-if="record.result_counts && !(record.source==='quick_check' && active(record))" class="record-totals" aria-label="整批结果">
          <b>整批结果</b>
          <span v-if="record.configs?.length">配置 <b>{{ record.configs.length }}</b> 行</span>
          <span v-for="(count,key) in record.result_counts" :key="key" :data-state="key" class="total-item">{{ label(key) }} <b>{{ count }}</b></span>
        </div>
        <section v-if="reasonGroups.length" class="record-reasons" aria-label="本页异常原因">
          <div class="reason-heading">
            <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7.6"/><path d="M10 6v5m0 2.7v.1"/></svg>
            <b>本页异常原因</b><span v-if="showLines">按当前 SKU 明细页统计</span>
          </div>
          <div v-for="g in reasonGroups.slice(0,3)" :key="g.key" class="reason-line">
            <b>{{ g.count }} 项 · {{ g.stage }}</b>
            <span>{{ g.reason }}</span>
            <span class="reason-advice">{{ g.advice }}</span>
          </div>
          <small v-if="reasonGroups.length>3">另有 {{ reasonGroups.length-3 }} 类原因，见下方执行明细。</small>
        </section>
        <el-button v-if="record.parent_id" link @click="openRecord({id:record.parent_id})">查看来源批次</el-button>
        <details v-if="record.history?.length"><summary>后续恢复、重试与回查</summary>
          <p v-for="a in record.history" :key="a.id"><el-button link @click="openRecord(a)">{{ beijing(a.created_at) }} · {{ a.actor }} · {{ sourceLabel(a.source) }} · {{ label(a.status) }} · {{ countText(a.result_counts || a.counts) }}</el-button></p>
          <el-button :disabled="historyPage===1" @click="openRecord(record,recordDetailPage,historyPage-1)">上一页</el-button><el-button :disabled="!record.history_more" @click="openRecord(record,recordDetailPage,historyPage+1)">下一页</el-button>
        </details>
        <div class="toolbar record-actions">
          <div v-if="isPriceRecord && record.configs?.length" class="record-views" role="group" aria-label="明细视图">
            <button :aria-pressed="showLines" @click="focusedLine=null;showLines=true">原始配置</button>
            <button :aria-pressed="!showLines" @click="showLines=false">SKU 明细</button>
          </div>
          <b v-else>{{ isPriceRecord ? 'SKU 明细' : '执行明细' }}</b>
          <span class="grow"></span>
          <el-button @click="openRecord(record,recordDetailPage)">刷新结果</el-button>
          <el-button v-if="canExecute && record.status==='uncertain'" :disabled="busy" @click="verifyBatch(record)">只读回查待核对项</el-button>
          <el-button v-if="canExecute && record.status==='running'" :disabled="busy" @click="recoverBatch(record)">核对并接管中断任务</el-button>
          <template v-if="isPriceRecord">
            <el-button :disabled="busy || active(record)" @click="exportRecord(false)">导出 Excel</el-button>
            <el-button :disabled="busy || active(record)" @click="exportRecord(true)">导出失败明细</el-button>
            <template v-if="record.source==='quick' && !active(record) && canExecute">
              <el-button :disabled="busy||!chosen.length" @click="prepareRestore(false)">恢复选中（{{ chosen.length }}）</el-button>
              <el-button :disabled="busy" @click="prepareRestore(true)">恢复整批成功项</el-button>
            </template>
          </template>
        </div>
        <p v-if="record.source==='quick' && !record.configs">此记录未保存原始配置，仅显示已记录的执行明细。</p>
        <el-table v-if="showLines && record.configs?.length" :data="focusedLine ? record.configs.filter(r=>r.line===focusedLine) : record.configs" max-height="500" @row-click="showLine" class="config-trace">
          <el-table-column prop="line" label="原行" width="62" fixed="left"/>
          <el-table-column label="店铺 / 活动" min-width="155"><template #default="{row}">{{ row.store }}<small>{{ row.activities.join('、') }}</small></template></el-table-column>
          <el-table-column prop="spu" label="SPU" min-width="104"/>
          <el-table-column label="规格1"><template #default="{row}">{{ row.spec1 || '全部' }}</template></el-table-column><el-table-column label="规格2"><template #default="{row}">{{ row.spec2 || '全部' }}</template></el-table-column>
          <el-table-column label="目标促销价" min-width="108" align="right"><template #default="{row}">{{ amount(row.price) }}<small v-if="isLz">{{ row.time_mode==='set' ? (row.start||'沿用')+' → '+(row.end||'沿用') : '保留时间' }}</small></template></el-table-column>
          <el-table-column label="匹配 SKU" width="114"><template #default="{row}">
            {{ row.matched }}<small v-if="row.covered">已被覆盖 {{ row.covered }} 项</small>
          </template></el-table-column>
          <el-table-column label="处理结果" min-width="182"><template #default="{row}">{{ row.source==='quick_check' && active(row) ? '按店铺核对中' : countText(row.result_counts || row.counts) || '—' }}
            <small v-if="row.counts.skipped && row.hint">相近 SKU {{ row.hint }}，仅供核对</small>
          </template></el-table-column>
          <el-table-column label="操作" fixed="right" width="108"><template #default="{row}">
            <el-button link type="primary" :disabled="active(record)" @click.stop="showLine(row)">查看明细</el-button>
          </template></el-table-column>
        </el-table>
        <template v-else>
          <div v-if="isPriceRecord" class="toolbar record-filter">
            <el-button v-if="lineFilter" link @click="lineFilter='';openRecord(record)">原始配置 · 第 {{ lineFilter }} 行 ×</el-button>
            <select v-model="resultFilter" aria-label="明细筛选" @change="openRecord(record)"><option value="">全部明细</option><option value="changed">改价成功</option><option value="errors">失败</option><option value="uncertain">待核对</option><option value="not_submitted">未提交</option><option value="unmatched">未匹配</option><option value="noop">无需修改</option>
              <optgroup label="失败类型">
                <option value="reason:all">全部异常（含未匹配）</option>
                <option value="reason:missing">查无商品</option>
                <option value="reason:spec">规格不符或有歧义</option>
                <option value="reason:activity">未参加所选活动</option>
                <option value="reason:incomplete">来源不完整</option>
                <option value="reason:limit">接口限流</option>
                <option value="reason:interrupted">前序中断</option>
                <option value="reason:conflict">配置冲突</option>
                <option value="reason:rejected">平台拒绝</option>
                <option value="reason:difference">回读价差异</option>
                <option value="reason:other">其他或未知</option>
              </optgroup>
            </select>
          </div>
          <el-table :data="resultRows" class="execution-items" max-height="560">
            <el-table-column v-if="record.source==='quick' && canExecute" width="44"><template #default="{row}"><input type="checkbox" v-if="row.reversible" aria-label="选择恢复项" v-model="chosen" :value="row.id"></template></el-table-column>
            <el-table-column :label="hasPrices?'Seller SKU / 原行':'店铺 / 操作'" min-width="170" fixed="left">
              <template #default="{row}">
                <b>{{ hasPrices ? row.target.seller_sku || row.target.spu || '—' : row.store__code }}</b>
                <small v-if="hasPrices">实际规格 {{ actualSpecs(row.target) }}</small>
                <small v-if="row.target.warning" class="el-text--warning">{{ row.target.warning }}</small>
                <small v-if="hasPrices">{{ row.store__code }} · {{ row.target.currency || store(row.store_id)?.currency || '—' }}<span v-if="!record.configs?.length && row.target.rows?.length"> · 第 {{ row.target.rows.join('、') }} 行</span><el-button v-for="n in record.configs?.length ? row.target.rows : []" :key="n" link type="primary" :disabled="active(record)" @click="focusedLine=n;showLines=true">第 {{ n }} 行</el-button></small>
                <small v-if="!hasPrices && row.target.rows?.length">第 {{ row.target.rows.join('、') }} 行</small>
                <small v-if="row.target.activity_name || !hasPrices">{{ row.target.activity_name }} {{ operationLabel(row.target.op) }}</small>
                <details v-if="hasPrices && (row.target.external_id || row.target.product_id || row.target.sku_id)">
                  <summary class="copy-id">平台标识</summary>
                  <small>活动 {{ row.target.external_id || '—' }}</small><small>商品 {{ row.target.product_id || '—' }}</small><small>SKU {{ row.target.sku_id || '—' }}</small>
                </details>
              </template>
            </el-table-column>
            <el-table-column label="结果与原因" min-width="210">
              <template #default="{row}">
                <template v-if="row.failure">
                  <span class="batch-state" :data-state="row.status">{{ row.failure.stage }}</span>
                  <div style="overflow-wrap:anywhere">{{ row.failure.reason }}</div>
                  <details style="margin:4px 0;overflow-wrap:anywhere">
                    <summary style="cursor:pointer;color:#2457ad">{{ row.failure.details ? '处理建议与错误码' : '处理建议' }}</summary>
                    <div>{{ row.failure.advice }}</div>
                    <div>重试建议：{{ row.failure.retry }}</div>
                    <small v-if="row.failure.details">{{ row.failure.details }}</small>
                  </details>
                </template>
                <template v-else-if="row.result==='submitting'"><span class="batch-state" data-state="running">{{ label(row.result) }}</span></template>
                <template v-else><span class="batch-state" :data-state="row.status">{{ record.source==='quick_check' && row.id===record.checking?.id && record.status==='running' ? '核对中' : label(row.status) }}</span><small>{{ row.message }}</small></template>
              </template>
            </el-table-column>
            <template v-if="hasPrices">
              <el-table-column v-for="col in priceColumns" :key="col.name" :label="col.name" min-width="84" align="right">
                <template #default="{row}">{{ row.target.op==='price' ? amount(col.value(row.target)) : '—' }}</template>
              </el-table-column>
              <el-table-column label="实际变动" min-width="84" align="right">
                <template #default="{row}"><b :class="{'price-up':delta(row)>0,'price-down':delta(row)<0}">{{ deltaText(row) || '—' }}</b></template>
              </el-table-column>
            </template>
            <el-table-column v-if="!isPriceRecord || (isLz && resultRows.some(row=>recordChanges(row.target).length))" :label="hasPrices && isLz ? '促销时间变更' : '字段变更'" min-width="180"><template #default="{row}"><div v-for="change in recordChanges(row.target)" :key="change.field">{{ change.name }} {{ change.before }} → {{ change.after }}</div></template></el-table-column>
          </el-table>
          <div class="pager"><el-button :disabled="recordDetailPage===1" @click="openRecord(record,recordDetailPage-1)">上一页</el-button>第 {{ recordDetailPage }} 页<el-button :disabled="!record.more" @click="openRecord(record,recordDetailPage+1)">下一页</el-button></div>
        </template>
      </template>
    </el-drawer>
    <el-dialog :model-value="!!restorePlan" title="核对恢复价格" width="min(840px,96vw)" @close="restorePlan=null">
      <template v-if="restorePlan">
        <p>共 {{ restorePlan.rows.length }} 项，仅恢复价格。当前价与原批次回读价不一致时跳过，已恢复的无需修改。</p>
        <el-table :data="restorePlan.rows.slice((planPage-1)*50,planPage*50)">
          <el-table-column prop="store" label="店铺"/><el-table-column prop="activity" label="活动 ID"/><el-table-column prop="sku" label="Seller SKU"/>
          <el-table-column prop="skuId" label="SKU ID"/><el-table-column prop="from" label="原批次回读价"/><el-table-column prop="to" label="恢复至"/>
        </el-table>
        <el-button :disabled="planPage===1" @click="planPage--">上一页</el-button> {{ planPage }} <el-button :disabled="planPage*50>=restorePlan.rows.length" @click="planPage++">下一页</el-button>
        <el-button type="primary" :disabled="busy" @click="confirmRestore">确认恢复价格</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { ElMessageBox } from 'element-plus';
import DiscountQuickSheet from './DiscountQuickSheet.vue';
import DiscountDrafts from './DiscountDrafts.vue';
import { failureReason, failureGroups } from './discountFailure';
import { hasSheetInput, sheetIssues } from './discountSheet';
import { useAuthStore } from '../../stores/auth';
import { changedItems, copyConfig, discountRequest, platforms, statusLabels } from '../../api/discounts';
const props = defineProps({ platform: { type: String, required: true } });
const emit = defineEmits(['back']);
const auth = useAuthStore(), tab = ref('quick'), stores = ref([]), loaded = ref(false), loading = ref(false), busy = ref(false), error = ref('');
const quickSheet = ref(null),sheetDrafts=ref(null),sheetVersion=ref(0),restoring=ref(false);
function restoreRows(rows){
  configs.value=rows;sheetVersion.value++;error.value='';
}
const configs = ref([]), activities = ref([]), selected = ref([]), filterStore = ref(''), filterStatus = ref('all'), draft = ref({ field: 'name', search: '', mode: 'exact' }), applied = ref({ ...draft.value });
const storesMore = ref(false), activityPage = ref(1), activitiesMore = ref(false), recordPage = ref(1), recordsMore = ref(false), records = ref([]);
const editorOpen = ref(false), editor = ref(null), originalEditor = ref(''), originals = ref({}), edits = ref({}), additions = ref([]), itemRows = ref([]), itemPage = ref(1), itemsMore = ref(false), itemSearch = ref(''), productFilter = ref(''), newItem = ref({product_id:'',sku_id:'',price:'',purchase_limit:0});
const previewOpen = ref(false), previewData = ref(null), previewFilter = ref('all');
const recordOpen = ref(false), record = ref(null), recordDetailPage = ref(1), recordSource = ref('quick'), historyPage = ref(1);
const displayTargets=computed(()=>(previewData.value?.targets||[]).flatMap(t=>[t,...(t.children||[]).map(child=>({...child,status:t.status,message:t.message}))]));
const isLz = computed(() => props.platform === 'lazada'), canExecute = computed(() => auth.hasPermission('marketing.discounts.execute')), canSync = computed(() => auth.hasPermission('marketing.discounts.sync'));
const previewPage = ref(1);
const filteredTargets = computed(()=>displayTargets.value.filter(t=>previewFilter.value==='all'||t.status===previewFilter.value));
const previewRows = computed(() => filteredTargets.value.slice((previewPage.value-1)*100,previewPage.value*100));
watch(previewFilter,()=>{previewPage.value=1;});
const previewSkuCount = computed(() => new Set(displayTargets.value.filter(t => t.sku_id).map(t => `${t.store_id}:${t.product_id}:${t.sku_id}`)).size);
let storePage = 1, generation = 0;

const controllers = new Map();
const syncProgress = ref([]), syncing = ref(0), syncDialogOpen = ref(false);
const syncCounts = computed(() => syncProgress.value.reduce((counts,item) => {counts[item.status]=(counts[item.status] || 0)+1;return counts;},{}));
const syncFinishedCount = computed(() => syncProgress.value.filter(item => !['queued','running'].includes(item.status)).length);
const syncFailedCount = computed(() => syncFinishedCount.value-(syncCounts.value.succeeded || 0));
const syncFinished = computed(() => syncProgress.value.length>0 && !syncing.value && syncFinishedCount.value===syncProgress.value.length);
function closeSyncHint(){if(syncFinished.value){syncProgress.value=[];syncDialogOpen.value=false;}}
function restoreSyncProgress(){
  const turn=generation, ids=[...new Set(stores.value.filter(s=>['queued','running'].includes(s.sync?.status)).map(s=>s.sync.batch_id).filter(Boolean))];
  for(const s of stores.value.filter(s=>ids.includes(s.sync?.batch_id))){if(!syncProgress.value.some(item=>item.store_id===s.id))syncProgress.value.push({store_id:s.id,store_code:s.code,status:s.sync.status,message:s.sync.message,activities:s.sync.activities || 0,items:s.sync.items || 0});}
  for(const id of ids)if(!syncWaits.has(id))waitSync(id,turn).catch(e=>{if(turn===generation && e.name!=='AbortError' && e.code!=='ERR_CANCELED')error.value=e.message;});
}
const syncWaits = new Map();
let syncAbort = new AbortController();
const resultRows = computed(() => (record.value?.rows || []).map(row => ({
  ...row, failure: row.result==='submitting' ? null : failureReason(props.platform, row)
})));
const reasonGroups = computed(() => failureGroups(resultRows.value));
function label(state) {
  if(state==='submitting') return '提交及回读中';
  return state==='not_submitted' ? '未提交' : statusLabels[state] || state;
}
function sourceLabel(source) { return {restore:'价格恢复',quick_check:'快速改价 · 后台核对',quick:'快速改价',manage:'活动管理',sync:'同步活动',preview_read:'读取预览',verify:'结果回查',preview_read:'读取预览'}[source] || source; }
function store(id) { return stores.value.find(s => s.id === id); }
async function get(key, path, params = {}) {
  controllers.get(key)?.abort(); const controller = new AbortController(); controllers.set(key, controller);
  try { const data = await discountRequest(props.platform, path, {params,signal:controller.signal}); if (controller.signal.aborted) throw new DOMException('Aborted','AbortError'); return data; }
  finally { if (controllers.get(key) === controller) controllers.delete(key); }
}
async function act(fn) { const turn=generation;error.value = ''; busy.value = true; try { return await fn(); } catch(e) { if (turn===generation && e.name !== 'AbortError' && e.code !== 'ERR_CANCELED') error.value = e.message || '请求未完成'; } finally { if(turn===generation)busy.value = false; } }
function addRow() { if (configs.value.length >= 200) {error.value='每次最多200行';return;} configs.value.push(copyConfig({}, [])); }
async function loadStores(more = false, key = 'stores') {
  const turn=generation, lastPage=more?storePage+1:storePage, rows=more?[...stores.value]:[];
  for(let page=more?lastPage:1;page<=lastPage;page++){
    const data=await get(`${key}-${page}`,'workspace/',{page,page_size:100});
    if(turn!==generation)throw new DOMException('Aborted','AbortError');
    rows.push(...data.rows);storePage=page;storesMore.value=data.more;
    if(!data.more)break;
  }
  stores.value=rows;
}
async function refresh() { loading.value=true; await act(async()=>{await loadStores(); if(tab.value==='manage') await loadActivities(1); if(tab.value==='records') await loadRecords(1); loaded.value=true;});loading.value=false;if(loaded.value)restoreSyncProgress(); }
async function selectStore(row, fresh = false, keepSelection = false) {
  const previous = keepSelection ? [...row.activity_ids] : null;row.syncError='';
  row.activity_ids=[];row.activities=[];row.catalog=[];row.loading=true;const chosen=row.store_id, turn=generation;
  try {
    if(!chosen || !store(chosen)?.authorization.read) return;
    if(!fresh && ['shopee','tiktok'].includes(props.platform)){
      await loadStores(false,`quick-${row.key}`);
      if(row.store_id!==chosen || turn!==generation)return;
      const state=store(chosen)?.sync;
      if(!canSync.value)throw new Error('请联系有同步权限的人员读取进行中活动目录');
      if(['queued','running'].includes(state?.status) && state.scope==='quick')await waitSync(state.batch_id,turn);
      else await startSync([chosen],turn,'quick',false);
      if(row.store_id!==chosen || turn!==generation)return;
    }else if(!fresh){
      await loadStores(false,`quick-${row.key}`);
      if(row.store_id!==chosen || turn!==generation)return;
      const state=store(chosen)?.sync;
      if(!state || state.stale || ['queued','running'].includes(state.status)){
        if(!canSync.value)throw new Error('活动已超过24小时或尚未同步，请联系有同步权限的人员');
        if(['queued','running'].includes(state?.status)){await waitSync(state.batch_id,turn);}
        else await startSync([chosen],turn,'full',false);
        if(row.store_id!==chosen || turn!==generation)return;
        if(store(chosen)?.sync?.stale)throw new Error(store(chosen)?.sync?.message || '同步未成功，请重试');
      }
    }
    const list=[];
    for(let page=1;page<=3;page++) {const data=await get(`activities-${row.key}`,'activities/',{store_id:chosen,quick:1,page,page_size:100});if(row.store_id!==chosen || turn!==generation)return;list.push(...data.rows);if(!data.more)break;if(page===3)throw new Error('该店活动超过300项，请从活动管理缩小范围后配置');}
    row.activities=list;row.activity_ids=previous ? previous.filter(id=>list.some(a=>a.id===id)) : list.map(a=>a.id);
  }catch(e){if(row.store_id===chosen && turn===generation && e.name!=='AbortError'&&e.code!=='ERR_CANCELED'){row.syncError=e.message;error.value=e.message;}}finally{if(row.store_id===chosen && turn===generation)row.loading=false;}
}
async function sheetActivities(id){
  if(!store(id)?.authorization.read)throw new Error('店铺尚未授权，不能读取活动');
  const row=copyConfig({},[]);row.store_id=id;
  await selectStore(row);
  if(row.syncError)throw new Error(row.syncError);
  return row.activities;
}
function quickSignature(){return JSON.stringify(configs.value.map(row=>[row.key,row.store_id,row.activity_ids,row.spu,row.spec1,row.spec2,row.price,row.time_mode,row.start,row.end]));}
const quickOpen=ref(false), quickDraft=shallowRef(null);
const submitting=ref(false);
watch(quickSignature,()=>{quickOpen.value=false;quickDraft.value=null;},{flush:'sync'});
async function previewActivity(payload){
  if(busy.value || payload.source!=='manage')return;
  const turn=generation,controller=new AbortController();
  controllers.set('activity-preview',controller);
  previewData.value=null;
  try{
    await act(async()=>{
      const data=await discountRequest(props.platform,'preview/',{method:'post',data:payload,signal:controller.signal});
      if(turn!==generation || controller.signal.aborted)return;
      if(!data.id || !Array.isArray(data.targets))throw new Error('未取得活动预览，请重新预览');
      if(data.expires_at && Date.parse(data.expires_at)<=Date.now())throw new Error('预览已过期，请重新预览');
      previewData.value=data;previewFilter.value='all';previewPage.value=1;previewOpen.value=true;
    });
  }finally{if(controllers.get('activity-preview')===controller)controllers.delete('activity-preview');}
}
function quickPreview(){
  if(busy.value || !canExecute.value || submitting.value)return;
  const rows=configs.value;
  if(rows.length>200 || !rows.some(hasSheetInput) || sheetIssues(rows,stores.value,isLz.value).some(issues=>issues.length)){
    error.value='请检查表格中的问题行';return;
  }
  error.value='';
  if(!quickDraft.value){
    const payload=[],numbers=[],activities=[];
    rows.forEach((row,index)=>{
      if(!hasSheetInput(row))return;
      const {store_id,spu,spec1,spec2,price,time_mode,start,end}=row;
      const activity_ids=isLz.value?[]:[...row.activity_ids];
      payload.push({store_id,activity_ids,spu,spec1,spec2,price,time_mode,start,end});
      numbers.push(index+1);
      activities.push(activity_ids.map(id=>row.activities?.find(a=>a.id===id)?.name || id).join('、'));
    });
    quickDraft.value={signature:quickSignature(),request_id:crypto.randomUUID(),configs:payload,row_numbers:numbers,activities};
  }
  quickOpen.value=true;
}
async function confirmQuick(){
  const draft=quickDraft.value, turn=generation;
  if(!quickOpen.value || !draft || submitting.value || busy.value || !canExecute.value || draft.signature!==quickSignature())return;
  submitting.value=true;
  try{
    await act(async()=>{
      const {configs,row_numbers,request_id}=draft;
      const saved=await sheetDrafts.value.flush();
      if(turn!==generation||draft.signature!==quickSignature())return;
      const batch=await discountRequest(props.platform,'submit/',{method:'post',data:{source:'quick',configs,row_numbers,request_id,draft:saved}});
      if(turn!==generation)return;
      sheetDrafts.value.submitted(batch.id,saved);
      quickOpen.value=false;
      tab.value='records';
      await openRecord(batch);
    });
  }finally{submitting.value=false;}
}
async function confirmPreview(){const turn=generation;await act(async()=>{const data=await discountRequest(props.platform,'submit/',{method:'post',data:{preview_id:previewData.value.id,request_id:crypto.randomUUID()}});if(turn!==generation)return;previewOpen.value=false;editorOpen.value=false;await openRecord(data);});}
async function loadActivities(page=1){const data=await get('activity-list','activities/',{...applied.value,store_id:filterStore.value||undefined,status:filterStatus.value,page});activities.value=data.rows;activitiesMore.value=data.more;activityPage.value=page;selected.value=[];}
function search(){applied.value={...draft.value};act(()=>loadActivities(1));}
function setStore(id){filterStore.value=id;act(()=>loadActivities(1));}
function setStatus(status){filterStatus.value=status;act(()=>loadActivities(1));}
function changeTab(value){if(value==='manage')act(()=>loadActivities(1));if(value==='records')act(()=>loadRecords(1));}
function syncDelay(signal){return new Promise((resolve,reject)=>{const stop=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'));};const timer=setTimeout(()=>{signal.removeEventListener('abort',stop);resolve();},2000);signal.addEventListener('abort',stop,{once:true});if(signal.aborted)stop();});}
async function waitSync(batchId,turn){
  if(syncWaits.has(batchId))return syncWaits.get(batchId);
  const signal=syncAbort.signal, platform=props.platform;
  const promise=(async()=>{
    const refreshed=new Set();
    for(;;){
      if(turn!==generation || signal.aborted)throw new DOMException('Aborted','AbortError');
      const data=await discountRequest(platform,`batches/${batchId}/`,{params:{page_size:100},signal});
      if(turn!==generation || signal.aborted)throw new DOMException('Aborted','AbortError');
      if(data.more)throw new Error('同步进度超过单批上限，请查看执行记录');
      for(const row of data.rows){
        const status=row.status==='queued' && row.target.started_at && data.status==='running' ? 'running' : row.status;
        const item={store_id:row.store_id,store_code:row.store__code,status,message:row.message || (status==='queued'?'等待前序店铺完成':''),activities:row.target.activities || 0,items:row.target.items || 0};
        const at=syncProgress.value.findIndex(v=>v.store_id===row.store_id);
        if(at<0)syncProgress.value.push(item);else syncProgress.value[at]=item;
      }
      const succeeded=data.rows.filter(r=>r.status==='succeeded'&&!refreshed.has(r.store_id));
      if(succeeded.length){
        await loadStores(false,`sync-${batchId}`);if(turn!==generation)throw new DOMException('Aborted','AbortError');
        await loadActivities(1);
        for(const row of succeeded){refreshed.add(row.store_id);quickSheet.value?.refreshDirectory(row.store_id);}
      }
      if(!['queued','running'].includes(data.status)){
        await loadStores(false,`sync-${batchId}`);
        const failed=data.rows.filter(r=>r.status!=='succeeded');
        if(failed.length)throw new Error(failed.map(r=>`${store(r.store_id)?.code || r.store_id}：${r.message || label(r.status)}`).join('；'));
        return data;
      }
      await syncDelay(signal);
    }
  })();
  syncWaits.set(batchId,promise);syncing.value++;
  try{return await promise;}finally{syncWaits.delete(batchId);if(turn===generation)syncing.value--;}
}
async function startSync(ids,turn,scope='full',showDetails=true){
  const unique=[...new Set(ids)];
  if(!unique.length || unique.some(id=>!store(id)?.authorization.read))throw new Error('只能同步已授权店铺');
  const batches=[];
  for(let offset=0;offset<unique.length;offset+=20){
    const data=await discountRequest(props.platform,'sync/',{method:'post',data:{store_ids:unique.slice(offset,offset+20),scope,request_id:crypto.randomUUID()},signal:syncAbort.signal});
    if(turn!==generation)throw new DOMException('Aborted','AbortError');
    batches.push(data.id);
  }
  if(!syncing.value)syncProgress.value=[];
  for(const id of unique)if(!syncProgress.value.some(item=>item.store_id===id))syncProgress.value.push({store_id:id,status:'queued',message:'等待同步进度',activities:0,items:0});
  if(showDetails)syncDialogOpen.value=true;
  const failures=[];
  for(const id of batches){try{await waitSync(id,turn);}catch(e){if(e.name==='AbortError')throw e;failures.push(e.message);}}
  if(failures.length)throw new Error(failures.join('；'));
}
async function syncStores(ids){const turn=generation;await act(()=>startSync(ids,turn));}
async function syncCommand(cmd){
  if(cmd==='results'){if(syncProgress.value.length)syncDialogOpen.value=true;else{tab.value='records';act(()=>loadRecords(1));}return;}
  if(cmd==='store'&&!filterStore.value){await act(async()=>{while(storesMore.value)await loadStores(true);await startSync(stores.value.filter(s=>s.authorization.read).map(s=>s.id),generation);});}
  else await syncStores(cmd==='store'?[filterStore.value]:selected.value.map(a=>a.store_id));
}
function displayTime(value,zone){if(!value)return '—';try{return new Intl.DateTimeFormat('sv-SE',{timeZone:zone,dateStyle:'short',timeStyle:'short',hour12:false}).format(new Date(value*1000));}catch{return '时间无效';}}
function timeText(value,zone){return value?displayTime(value,zone).replace(' ','T'):'';}
function parseLocal(value,zone){if(!value)return null;const parts=value.split(/[-T:]/).map(Number);const utc=Date.UTC(parts[0],parts[1]-1,parts[2],parts[3],parts[4]);let stamp=utc;for(let i=0;i<2;i++){const p=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date(stamp)).split(/[- :]/).map(Number);stamp+=utc-Date.UTC(p[0],p[1]-1,p[2],p[3],p[4],p[5]);}return Math.floor(stamp/1000);}
function editorSnapshot(){return JSON.stringify({editor:editor.value,items:editor.value?.op==='create'?Object.values(edits.value).filter(item=>item.selected):changedItems(originals.value,edits.value),additions:additions.value});}
function createActivity(){editor.value={op:'create',store_id:'',name:'',startText:'',endText:'',kind:'FIXED_PRICE'};resetItems();originalEditor.value=editorSnapshot();editorOpen.value=true;}
function resetItems(){itemPage.value=1;itemsMore.value=false;originals.value={};edits.value={};additions.value=[];itemRows.value=[];itemSearch.value='';productFilter.value='';}
async function openActivity(row){editor.value={...row,activity_id:row.id,op:'edit',startText:timeText(row.start,row.store__timezone),endText:timeText(row.end,row.store__timezone)};resetItems();editorOpen.value=true;originalEditor.value=editorSnapshot();await act(()=>loadItems(1));}
async function selectCreateStore(){resetItems();if(editor.value.store_id)await act(()=>loadItems(1));}
function toggleItem(row,selected){if(editor.value.op==='create')editItem(row).selected=selected;else editItem(row).op=selected?'price':'remove';}
async function loadItems(page=1){if(editor.value?.op==='create'){if(!editor.value.store_id)return;const selectedStore=editor.value.store_id;const data=await get('items','catalog/',{purpose:'create',store_id:selectedStore,page,search:itemSearch.value,product_id:productFilter.value||undefined});if(!editorOpen.value||editor.value?.op!=='create'||editor.value.store_id!==selectedStore)return;itemRows.value=[...new Map(data.rows.map(item=>[`${item.product_id}:${item.sku_id}`,item])).values()];itemPage.value=page;itemsMore.value=data.more;for(const item of itemRows.value){const key=`${item.product_id}:${item.sku_id}`;if(!edits.value[key])edits.value[key]={...item,selected:false,purchase_limit:item.purchase_limit??0};}return;}if(!editor.value?.activity_id)return;const id=editor.value.activity_id;const data=await get('items',`activities/${id}/items/`,{page,search:itemSearch.value,product_id:productFilter.value||undefined});if(!editorOpen.value||editor.value.activity_id!==id)return;itemRows.value=data.rows;itemPage.value=page;itemsMore.value=data.more;for(const item of data.rows){const key=`${item.product_id}:${item.sku_id}`;originals.value[key]={...item};if(!edits.value[key])edits.value[key]={...item,op:'price'};} }
function editItem(row){return edits.value[`${row.product_id}:${row.sku_id}`]||row;}
function addItem(){if(!/^\d+$/.test(newItem.value.product_id)||!/^\d+$/.test(newItem.value.sku_id)){error.value='请输入有效的平台商品及规格ID';return;}additions.value.push(editor.value.kind==='DIRECT_DISCOUNT'?{product_id:newItem.value.product_id,sku_id:newItem.value.sku_id,discount:newItem.value.price,op:'add'}:{...newItem.value,op:'add'});newItem.value={product_id:'',sku_id:'',price:'',purchase_limit:0};}
async function closeEditor(done){if(editorSnapshot()!==originalEditor.value){try{await ElMessageBox.confirm('存在未提交修改，是否放弃？','保留编辑内容',{confirmButtonText:'放弃修改',cancelButtonText:'继续编辑',type:'warning'});}catch{return;}}controllers.get('items')?.abort();done();}
async function managePreview(){const row=editor.value,zone=store(row.store_id)?.timezone||'UTC';const payload={source:'manage',store_id:row.store_id,activity_id:row.activity_id,op:row.op};if(!isLz.value)payload.after={name:row.name,start:parseLocal(row.startText,zone),end:parseLocal(row.endText,zone)};payload.items=[...(row.op==='create'?Object.values(edits.value).filter(item=>item.selected).map(item=>({product_id:item.product_id,sku_id:item.sku_id,price:item.price,purchase_limit:item.purchase_limit,op:'add'})):changedItems(originals.value,edits.value)),...additions.value];await previewActivity(payload);}
function endActivity(row){previewActivity({source:'manage',store_id:row.store_id,activity_id:row.id,op:'end'});}
function operationLabel(op){return {quick_check:'核对活动与商品价格',create:'新建活动',metadata:'修改活动',add:'添加商品',remove:'移除商品',price:'修改价格',end:'结束 / 停用',delete:'删除活动',sync:'同步活动'}[op]||op;}
function countText(counts){return Object.entries(counts||{}).map(([state,count])=>`${label(state)} ${count}`).join(' · ');}
function changeValue(field,value,target){if(value==null)return '—';if(['price','original_price'].includes(field))return amount(value);if(['start','end'].includes(field)){if(value==='')return '不限';if(typeof value==='number')return displayTime(value,store(target.store_id)?.timezone||'UTC');}return value;}
function changes(target){const names={name:'名称',start:'开始',end:'结束',price:'促销价',original_price:'原价',discount:'折扣比例',purchase_limit:'限购',status:'状态'};const fields=new Set([...Object.keys(target.before||{}),...Object.keys(target.after||{})]);return [...fields].filter(k=>names[k]&&(target.op==='remove'||Object.hasOwn(target.after||{},k))&&String(target.before?.[k]??'')!==String(target.after?.[k]??'')).map(k=>({field:k,name:names[k],before:changeValue(k,target.before?.[k],target),after:changeValue(k,target.after?.[k],target)}));}
function recordChanges(target){
  const fields=changes(target);
  return hasPrices.value && isLz && target.op==='price' ? fields.filter(item=>['start','end'].includes(item.field)) : fields;
}
function locate(index){previewOpen.value=false;tab.value='quick';setTimeout(()=>quickSheet.value?.focusRow(index-1),0);}
const recordQuery=ref({status:''}), focusedLine=ref(null), showLines=ref(false), chosen=ref([]), resultFilter=ref(''), lineFilter=ref('');
const runningRecord=ref(null), collapsed=ref(false), restorePlan=ref(null), planPage=ref(1);
const isPriceRecord=computed(()=>['quick','quick_check','restore'].includes(record.value?.source));
const hasPrices=computed(()=>isPriceRecord.value || record.value?.source==='verify');
const active=row=>['queued','running'].includes(row?.status);
const beijing=s=>s?new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'—';
const elapsed=r=>r.finished_at?Math.max(0,Math.round((Date.parse(r.finished_at)-Date.parse(r.created_at))/1000))+' 秒':active(r)?'进行中':'—';
const noticeText=s=>({sent:'飞书已发送',unbound:'飞书未绑定或不可用',failed:'飞书发送失败',pending:'飞书等待发送',processing:'飞书发送中'})[s]||'';
const stageText=r=>r.source==='quick_check'?(r.checking?.message ? r.checking.store__code+' · '+r.checking.message : '核对商品与价格'):r.result_counts?.submitting?'提交及回读中':r.status==='queued'?'等待执行':'执行中';
const priceColumns=[
  {name:'原价',value:t=>t.before?.original_price},
  {name:'原折扣价',value:t=>t.before?.price},
  {name:'目标促销价',value:t=>t.after?.price ?? t.requested_price},
  {name:'回读价',value:t=>t.readback_price},
];
function amount(value){
  if(value==null || String(value).trim()==='')return '—';
  return String(value).replace(/(\.\d*?[1-9])0+$|\.0+$/,'$1');
}
function delta({target}){
  const current=amount(target.readback_price), before=amount(target.before?.price);
  if(target.op!=='price' || !Number.isFinite(Number(current)) || !Number.isFinite(Number(before)))return null;
  return Number((Number(current)-Number(before)).toFixed(6));
}
function deltaText(row){
  const value=delta(row);
  return value==null?'':(value>0?'+':'')+value;
}
const statusCounts=ref(null), recordsLoading=ref(false);
const batchStats=computed(()=>[
  ['', '全部记录'], ['in_progress','执行中','queued','running'], ['succeeded','全部成功'],
  ['partial','部分成功'], ['errors','执行失败','failed','dispatch_failed'], ['uncertain','待核对']
].map(([key,name,...states])=>{
  const values=statusCounts.value;
  const keys=key ? (states.length?states:[key]) : Object.keys(values||{});
  return {key,name,count:values ? keys.reduce((sum,k)=>sum+(values[k]||0),0) : null};
}));
function selectStatus(status){
  recordQuery.value.status=status;
  act(()=>loadRecords(1));
}
function storeSummary(row){
  if(!row.store_code)return row.store_count ? row.store_count+' 家':'—';
  return row.store_count>1 ? row.store_code+' 等 '+row.store_count+' 家' : row.store_code;
}
function batchReason(row){
  if(!row.message)return '';
  return failureReason(props.platform,row)?.reason || row.message;
}
async function copyId(id){try{await navigator.clipboard.writeText(id);}catch{error.value='请手动复制批次 '+id;}}
async function loadRecords(page=1){
  recordsLoading.value=true;
  try{
    const data=await get('records','batches/',{...recordQuery.value,stats:1,page,page_size:20,source:recordSource.value||undefined});
    statusCounts.value=data.status_counts;records.value=data.rows;recordPage.value=page;recordsMore.value=data.more;
  }finally{
    if(!controllers.has('records'))recordsLoading.value=false;
  }
}
let progressTimer;
function track(row){
  clearTimeout(progressTimer);
  runningRecord.value=row;
  const turn=generation;
  progressTimer=setTimeout(async()=>{
    try{
      const data=await get('execution','batches/'+row.id+'/',{progress:1});
      if(turn!==generation||runningRecord.value?.id!==row.id)return;
      if(active(data)){
        if(recordOpen.value && record.value?.id===row.id && record.value.source==='quick_check'){
          if(data.source==='quick_check'){
            record.value={...record.value,...data,rows:record.value.rows.map(item=>
              item.id===data.checking?.id ? {...item,message:data.checking.message} : item)};
          }else{
            await openRecord(data,1,1,true);
          }
        }
        track(data);return;
      }
      runningRecord.value=null;
      sheetDrafts.value?.finished(data);
      if(recordOpen.value && record.value?.id===row.id)await openRecord(data,1,1,true);
      if(turn===generation && tab.value==='records')await loadRecords(1);
      if(turn===generation && !runningRecord.value)await resumeExecution();
    }catch(e){
      if(turn===generation && runningRecord.value?.id===row.id && e.name!=='AbortError'){
        runningRecord.value=null;error.value='进度读取失败，请到执行记录刷新。';
      }
    }
  },5000);
}
async function resumeExecution(){
  const params=new URLSearchParams(window.location.search);
  const id=params.get('batch');
  if(params.get('platform')===props.platform && params.get('tab')==='records' && /^[a-f0-9-]{36}$/i.test(id||'') && !linked){
    linked=true;tab.value='records';await openRecord({id});
    if(record.value?.id===id){
      recordSource.value=record.value.source==='quick_check'?'quick':record.value.source;
      await act(()=>loadRecords(1));
    }
    return;
  }
  const data=await get('active-records','batches/',{active:1});
  const current=data.rows?.find(active);
  if(current && !runningRecord.value)track(current);
}
async function openRecord(row,page=1,history=1,reset=false){
  const fresh=reset || record.value?.id!==row.id;
  if(fresh){
    record.value=null; focusedLine.value=null; chosen.value=[]; resultFilter.value=''; lineFilter.value=''; showLines.value=false;
  }
  recordOpen.value=true;
  await act(async()=>{
    const data=await get('record','batches/'+row.id+'/',{page,history_page:history,summary:1,line:lineFilter.value,result:resultFilter.value});
    if(!recordOpen.value)return;
    record.value=data;recordDetailPage.value=page;historyPage.value=history;
    if(fresh)showLines.value=!!data.configs?.length && data.source==='quick';
    if(active(data) && isPriceRecord.value)track(data);
    else if(isPriceRecord.value)sheetDrafts.value?.finished(data);
  });
}
function showLine(row){
  if(active(record.value))return;
  lineFilter.value=row.line;resultFilter.value='';showLines.value=false;openRecord(record.value);
}
async function eachDetail(id,filter,visit){
  for(let page=1;page<=40;page++){
    const data=await get('record-download','batches/'+id+'/',{...filter,page,page_size:50});
    if(record.value?.id!==id||!recordOpen.value)throw new DOMException('Aborted','AbortError');
    data.rows.forEach(visit);
    if(!data.more)return;
  }
  throw new Error('超过 2000 项，已停止处理。');
}
function prepareRestore(all){
  const id=record.value.id, ids=new Set(chosen.value);
  act(async()=>{
    const rows=[];
    await eachDetail(id,{result:'changed'},r=>{
      if(!all&&!ids.has(r.id))return;
      if(!r.reversible)throw new Error('存在无法确认原价或身份的明细，请改为选择可恢复项。');
      const t=r.target;
      rows.push({id:r.id,store:r.store__code,activity:t.external_id,sku:t.seller_sku,skuId:t.sku_id,from:t.readback_price+' '+t.currency,to:t.before.price+' '+t.currency});
    });
    if(!rows.length||(!all&&ids.size!==rows.length))throw new Error('没有可恢复的完整明细，请刷新后核对。');
    restorePlan.value={id,rows,request_id:crypto.randomUUID()};planPage.value=1;
  });
}
async function confirmRestore(){
  if(busy.value)return;
  const plan=restorePlan.value,turn=generation;
  try{await ElMessageBox.confirm('将实际恢复 '+plan.rows.length+' 项促销价，确认提交？','再次确认恢复',{type:'warning',confirmButtonText:'提交恢复'});}catch{return;}
  if(turn!==generation || restorePlan.value!==plan || busy.value)return;
  await act(async()=>{
    const data=await discountRequest(props.platform,'submit/',{method:'post',data:{source:'restore',batch_id:plan.id,attempt_ids:plan.rows.map(r=>r.id),request_id:plan.request_id}});
    if(turn!==generation)return;
    restorePlan.value=null;recordSource.value='restore';tab.value='records';await openRecord(data);await loadRecords(1);
  });
}
function actualSpecs(t){
  return [t.before?.spec1,t.before?.spec2].filter(v=>v!=null && v!=='').join(' / ') || '未记录';
}
function exportRecord(failuresOnly){
  const id=record.value.id;
  act(async()=>{
    const parts=['<?xml version="1.0" encoding="UTF-8"?><Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"><Worksheet ss:Name="执行记录"><Table>'];
    const write=values=>parts.push('<Row>'+values.map(v=>'<Cell><Data ss:Type="String">'+String(v??'').replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g,'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')+'</Data></Cell>').join('')+'</Row>');
    write(['批次','店铺','活动ID','商品ID','SKU ID','Seller SKU','实际规格','规格提示','应用行','币种','原价','原折扣价','目标促销价','回读价','价差','结果','说明']);
    const filter=showLines.value?{}:{line:lineFilter.value,result:resultFilter.value};
    if(failuresOnly && !filter.result?.startsWith('reason:'))filter.result='reason:all';
    if(showLines.value && focusedLine.value)filter.line=focusedLine.value;
    await eachDetail(id,filter,r=>{
      const t=r.target;
      const failure=r.result==='submitting'?null:failureReason(props.platform,r);
      const explanation=failure?[failure.stage,failure.reason,failure.advice,failure.details,failure.retry].filter(Boolean).join(' · '):r.message;
      write([id,r.store__code,t.external_id,t.product_id,t.sku_id,t.seller_sku,actualSpecs(t),t.warning,t.rows?.join(','),t.currency,t.before?.original_price,t.before?.price,t.after?.price??t.requested_price,t.readback_price,deltaText(r),label(r.result || r.status),explanation]);
    });
    parts.push('</Table></Worksheet></Workbook>');
    const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(parts,{type:'application/vnd.ms-excel'}));
    a.download=(failuresOnly?'折扣失败明细-':'折扣执行-')+id+'.xml';a.click();setTimeout(URL.revokeObjectURL.bind(URL,a.href),1000);
  });
}
let linked=false;
function resetTracking(){
  linked=false;clearTimeout(progressTimer);runningRecord.value=null;record.value=null;restorePlan.value=null;recordQuery.value={status:''};statusCounts.value=null;
}
async function retryBatch(row){const turn=generation;await act(async()=>{const data=await discountRequest(props.platform,'retry/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn!==generation)return;await openRecord(data);});}
async function recoverBatch(row){const turn=generation;await act(async()=>{await ElMessageBox.confirm('仅用于至少15分钟无执行心跳的中断任务。接管后不会自动重发改价，已提交项须先回查。','核对中断任务',{type:'warning'});const data=await discountRequest(props.platform,'recover/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn===generation)await openRecord(data);});}
async function verifyBatch(row){const turn=generation;await act(async()=>{const data=await discountRequest(props.platform,'verify/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn!==generation)return;await openRecord(data);});}
async function leave(){if(editorOpen.value){await closeEditor(()=>{editorOpen.value=false;emit('back');});return;}emit('back');}
watch(()=>props.platform,()=>{restoring.value=false;resetTracking();syncAbort.abort();syncAbort=new AbortController();syncWaits.clear();syncProgress.value=[];syncDialogOpen.value=false;syncing.value=0;previewOpen.value=false;generation++;for(const c of controllers.values())c.abort();controllers.clear();configs.value=[];previewData.value=null;editorOpen.value=false;recordOpen.value=false;stores.value=[];activities.value=[];records.value=[];recordSource.value='quick';loaded.value=false;tab.value='quick';addRow();refresh();resumeExecution().catch(()=>{});},{immediate:true});
onBeforeUnmount(()=>{resetTracking();syncAbort.abort();generation++;for(const c of controllers.values())c.abort();controllers.clear();});
</script>

<style scoped>
.discount-page {padding:20px 24px;color:var(--el-text-color-primary)}
header,.toolbar,.pager {display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header {justify-content:space-between;margin:12px 0 20px}h1 {font-size:22px;line-height:1.4;margin:6px 0 8px}header p {margin:0;font-size:13px}
p,small,.hint,.toolbar-hint {color:var(--el-text-color-regular)}small {display:block;font-size:12px;line-height:1.5;margin-top:5px}
.discount-page > .el-button {font-size:13px}.discount-page > p {font-size:13px;margin:8px 0 18px}a {color:var(--el-color-primary);text-underline-offset:3px}
.toolbar {margin:16px 0}.toolbar-hint {font-size:13px;flex:1;min-width:180px}.grow {flex:1}.quick-panel {margin-top:18px;border:1px solid var(--el-border-color-lighter);border-radius:10px;background:var(--el-bg-color);overflow:hidden}.quick-toolbar {margin:0;padding:16px}.quick-footer {display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px;font-size:12px;color:var(--el-text-color-regular)}.quick-panel .table-scroll {border-radius:0;border-left:0;border-right:0}.activity-options {max-height:280px;overflow:auto}.activity-options label {display:flex;flex-direction:row;align-items:center;gap:8px;margin:10px 0;font-size:13px}.activity-options p {font-size:13px}.activity-trigger {min-width:140px;max-width:200px}
.filter-card {background:var(--el-bg-color);padding:16px 18px;border:1px solid var(--el-border-color-lighter);border-radius:10px}.filter-card .toolbar {margin:0 0 16px;align-items:flex-end}.filter-card .toolbar > input {width:260px}.filter-card .toolbar > select {min-width:120px}.filter-card .toolbar > .field-label {margin:0}.filter-card .toolbar input,.filter-card .toolbar select,.filter-card .toolbar :deep(.el-button) {height:36px;min-height:36px}
.sync-summary {display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.sync-summary > span,.sync-hint {color:var(--el-text-color-regular);font-size:13px}.sync-meter {display:block;width:100%;height:8px;margin:14px 0;accent-color:var(--el-color-primary)}.sync-store-list {max-height:min(52vh,520px);overflow:auto;overscroll-behavior:contain}.sync-store-card {padding:12px 0;border-bottom:1px solid var(--el-border-color-lighter)}.sync-store-card:last-child {border-bottom:0}.sync-store-heading {display:flex;align-items:center;gap:12px;flex-wrap:wrap}.sync-store-card p {margin:6px 0;overflow-wrap:anywhere}.sync-store-card small {color:var(--el-text-color-regular)}.sync-state {font-size:12px}.sync-state-succeeded {color:var(--el-color-success-dark-2)}.sync-state-failed,.sync-state-dispatch_failed {color:var(--el-color-danger-dark-2)}.sync-state-running {color:var(--el-color-primary)}.sync-task-bar {display:flex;align-items:center;gap:12px;flex-wrap:wrap;position:fixed;bottom:20px;right:24px;max-width:calc(100vw - 48px);z-index:100;padding:12px 16px;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color);box-shadow:var(--el-box-shadow-light)}
@media(max-width:600px) {.sync-task-bar {right:12px;bottom:12px;max-width:calc(100vw - 24px)}.sync-summary {align-items:flex-start;flex-direction:column}.sync-store-list {max-height:48vh}}

.store-filters {display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding-top:14px;border-top:1px solid var(--el-border-color-lighter)}.store-filters strong {font-size:13px;margin-right:8px}.store-filters :deep(.el-button + .el-button) {margin-left:0}.store-filters :deep(.el-button) {border-radius:7px}
input:not([type=checkbox]),select {box-sizing:border-box;max-width:100%;min-height:34px;padding:7px 10px;border:1px solid var(--el-border-color);border-radius:7px;background:var(--el-bg-color);color:var(--el-text-color-primary);font:inherit;font-size:13px;min-width:70px;transition:border-color 150ms ease-out,box-shadow 150ms ease-out}
input::placeholder {color:var(--el-text-color-regular)}input:not([type=checkbox]):focus-visible,select:focus-visible {outline:none;border-color:var(--el-color-primary);box-shadow:0 0 0 2px var(--el-color-primary-light-8)}input:disabled,select:disabled {background:var(--el-fill-color-light);cursor:not-allowed}input[type=checkbox] {width:18px;height:18px;accent-color:var(--el-color-primary)}
.field-label {display:flex;flex-direction:column;gap:7px;font-size:13px;min-width:0}select[multiple] {height:76px;min-width:165px}
.table-scroll {overflow:auto;max-height:65vh;border:1px solid var(--el-border-color-lighter);border-radius:10px;background:var(--el-bg-color)}.quick-table {border-collapse:separate;border-spacing:0;width:100%;min-width:1150px;background:var(--el-bg-color)}
th,td {text-align:left;padding:14px 12px;border-bottom:1px solid var(--el-border-color-lighter);vertical-align:top;font-size:13px}.quick-table th {position:sticky;top:0;background:var(--el-fill-color-light);z-index:2;font-size:12px;font-weight:600;white-space:nowrap}.quick-table tr:last-child td {border-bottom:0}.quick-table td:first-child {position:sticky;left:0;background:var(--el-bg-color);z-index:1;color:var(--el-text-color-regular)}.quick-table tbody tr:hover td {background:var(--el-color-primary-light-9)}.quick-table input {width:125px}.quick-table td:nth-child(2) select {min-width:170px}.quick-table td:last-child {white-space:nowrap}.price-cell .el-button {display:flex;margin:4px 0 0}
.metadata {display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr) minmax(0,1fr);gap:14px;margin:20px 0}.pager {justify-content:flex-end;margin-top:0;padding:14px 0;font-size:13px;color:var(--el-text-color-regular)}.el-table input:not([type=checkbox]) {width:100%}details {padding:14px 16px;border:1px solid var(--el-border-color-lighter);border-radius:8px;margin-top:20px}summary {cursor:pointer;font-weight:600}.el-alert {margin:12px 0;border-radius:8px}
.discount-tabs :deep(.el-tabs__header) {margin:18px 0 0}.discount-tabs :deep(.el-tabs__nav-wrap::after),.discount-tabs :deep(.el-tabs__active-bar) {display:none}.discount-tabs :deep(.el-tabs__nav) {gap:4px;padding:4px;background:var(--el-fill-color);border-radius:10px}.discount-tabs :deep(.el-tabs__item) {height:34px;padding:0 20px!important;font-size:13px;border-radius:7px;color:var(--el-text-color-regular);transition:background-color 150ms ease-out,color 150ms ease-out}.discount-tabs :deep(.el-tabs__item.is-active) {background:var(--el-bg-color);color:var(--el-color-primary);font-weight:600}.discount-tabs :deep(.el-tabs__item:focus-visible) {outline:2px solid var(--el-color-primary);outline-offset:-2px}
.discount-page :deep(.el-table),:deep(.discount-overlay .el-table) {--el-table-header-bg-color:var(--el-fill-color-light);--el-table-row-hover-bg-color:var(--el-color-primary-light-9);border:1px solid var(--el-border-color-lighter);border-radius:10px;font-size:13px}.discount-page :deep(.el-table th.el-table__cell),:deep(.discount-overlay .el-table th.el-table__cell) {font-size:12px;color:var(--el-text-color-regular)}.discount-page :deep(.el-table .el-table__cell),:deep(.discount-overlay .el-table .el-table__cell) {padding:12px 0}.discount-page :deep(.el-table__empty-block),:deep(.discount-overlay .el-table__empty-block) {min-height:130px}
.discount-page :deep(.el-button),:deep(.discount-overlay .el-button) {border-radius:7px;transition:background-color 150ms ease-out,border-color 150ms ease-out,transform 150ms ease-out}.discount-page :deep(.el-button:not(.is-disabled):active),:deep(.discount-overlay .el-button:not(.is-disabled):active) {transform:scale(.98)}:deep(.discount-overlay .el-drawer__header) {margin-bottom:0;padding-bottom:18px;border-bottom:1px solid var(--el-border-color-lighter)}:deep(.discount-overlay .el-drawer__footer),:deep(.discount-overlay .el-dialog__footer) {border-top:1px solid var(--el-border-color-lighter);padding-top:16px}:deep(.discount-overlay .el-dialog__header) {padding-bottom:16px;border-bottom:1px solid var(--el-border-color-lighter)}:deep(.discount-overlay .el-dialog__body) {padding-top:12px}:deep(.discount-overlay .el-checkbox-group) {display:flex;flex-wrap:wrap;gap:4px 16px}:deep(.discount-overlay .el-checkbox) {margin-right:0}
.copy-content {padding:12px 0 16px}.copy-content > p {margin:0 0 14px;font-size:13px}.copy-fields {display:flex;flex-flow:row wrap;gap:12px 20px}.copy-fields :deep(.el-checkbox) {display:inline-flex;flex-direction:row;align-items:center;gap:0;width:auto;height:28px;margin:0}.copy-fields :deep(.el-checkbox__label) {font-size:13px;line-height:20px;padding-left:8px}
:deep(.discount-overlay.el-dialog) {max-height:calc(100dvh - 40px);display:flex;flex-direction:column;flex:none;align-self:center;margin:auto!important}.discount-page :deep(.discount-overlay .el-dialog__body) {overflow:auto;min-height:0}.discount-page :deep(.discount-overlay .el-dialog__header),.discount-page :deep(.discount-overlay .el-dialog__footer) {flex-shrink:0}.metadata input {width:100%}
@media(max-width:700px) {.discount-page {padding:12px}.metadata {grid-template-columns:1fr}.toolbar > input,.filter-card .toolbar > input {width:100%}.discount-tabs :deep(.el-tabs__item) {padding:0 14px!important}.toolbar-hint {flex-basis:100%;order:3}.filter-card {padding:12px}header {gap:14px}}
@media(prefers-reduced-motion:reduce) {input,select,.discount-page :deep(.el-button),:deep(.discount-overlay .el-button),.discount-tabs :deep(.el-tabs__item) {transition:none}.discount-page :deep(.el-button:not(.is-disabled):active),:deep(.discount-overlay .el-button:not(.is-disabled):active) {transform:none}}
.missing-items {color:var(--el-text-color-secondary);cursor:help}

.records-page,.record-drawer{
  --ink:#192c46;--muted:#607188;--line:#e3e9f1;--accent:#225ad8;
  color:var(--ink);font:13px/1.55 "Segoe UI","Microsoft YaHei",sans-serif;
  font-variant-numeric:tabular-nums;
}
.records-page{background:#f5f7fa;min-height:100%;box-sizing:border-box}
.records-title,.record-heading,.record-meta,.record-stats,.record-totals,.reason-heading,.record-views,.batch-copy{display:flex;align-items:center}
.records-title{margin:2px 0 18px;gap:16px}
.records-title h1{margin:0;border-left:1px solid #cdd7e4;padding-left:16px;font-size:20px;line-height:24px}
.records-title svg,.record-search svg,.record-reasons svg,.batch-copy svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;flex:none;margin-right:5px}
.record-refresh{margin-left:auto}
.records-page .discount-tabs :deep(.el-tabs__header){margin:0}
.records-page .discount-tabs :deep(.el-tabs__nav){background:#e8edf4;border-radius:8px;padding:3px}
.records-page .discount-tabs :deep(.el-tabs__item){color:#52647c;height:32px;padding:0 18px!important}
.records-page .discount-tabs :deep(.el-tabs__item.is-active){color:var(--accent);box-shadow:0 1px 3px #20355214}
.record-panel{background:white;margin-top:16px;border:1px solid var(--line);border-radius:12px;overflow:hidden;container-type:inline-size}
.record-search{display:grid;grid-template-columns:1.1fr 1fr 1fr 1.2fr 1fr 282px auto;gap:14px;align-items:end;padding:20px 22px 16px}
.record-search label,.record-dates{display:grid;gap:6px;color:#42546c;font-size:12px;font-weight:500;min-width:0}
.record-search input,.record-search select,.record-dates>div,.record-filter select{
  border:1px solid #d8e0eb;border-radius:6px;background:white;color:var(--ink);padding:0 10px;
  font:400 13px "Segoe UI","Microsoft YaHei",sans-serif;height:35px;min-width:0;box-sizing:border-box;
}
.record-search input::placeholder{color:#8b99ad}
.record-search .el-button{height:35px;background:var(--accent);border-color:var(--accent)}
.record-dates>div{display:flex;align-items:center;gap:6px;padding:0 7px;color:var(--muted)}
.record-dates input{border:0;padding:0 2px;height:28px;flex:1;background:transparent}
.record-dates input::-webkit-calendar-picker-indicator{opacity:.6}
.record-panel :is(input,select,button):focus-visible,.record-views button:focus-visible{outline:2px solid #4a83ee;outline-offset:1px}
.record-stats{padding:0 22px;gap:26px;overflow-x:auto;scrollbar-width:thin}
.record-stats button,.batch-copy,.record-views button{font:inherit;border:0;background:none;cursor:pointer;color:var(--muted)}
.record-stats button{height:47px;padding:0 2px;white-space:nowrap;border-bottom:2px solid transparent}
.record-stats strong{margin-left:4px;font-size:12px;font-weight:600;padding:1px 7px;border-radius:5px;background:#f0f3f8;color:#546780}
.record-stats button:hover,.record-stats button[aria-pressed=true],.batch-copy:hover{color:var(--accent)}
.record-stats button[aria-pressed=true]{border-color:var(--accent);font-weight:600}
.record-stats button[aria-pressed=true] strong,.record-filter .el-button{background:#eaf1ff;color:var(--accent)}
.records-page :deep(.batch-list.el-table){border:0;border-radius:0;border-top:1px solid var(--line)}
.record-panel :deep(.el-table .el-table__cell),:deep(.record-drawer .el-table .el-table__cell){padding:10px 0}
.record-panel :deep(.el-table .cell),:deep(.record-drawer .el-table .cell){font:13px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;color:#263b53;font-variant-numeric:tabular-nums}
.record-panel :deep(.el-table th .cell),:deep(.record-drawer .el-table th .cell){font-size:12px;font-weight:600;color:#52647c}
.record-panel :deep(.el-table .cell:first-child){padding-inline:14px}
.record-panel :deep(.el-table td:first-child .cell),.record-panel :deep(.el-table th:first-child .cell){padding-left:22px}
.record-panel small,.record-drawer small{font-size:12px;color:var(--muted);line-height:1.5;margin-top:3px}
.store-name{font-weight:600;color:var(--ink)}
.record-panel .notify{font-size:11px}
.batch-copy{gap:5px;padding:0;font-size:12px;margin-top:3px;line-height:18px}
.batch-copy svg{width:13px;height:13px}
.short-reason{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.batch-state,.total-item{--tone:#45617b;--tint:#eff3f7;display:inline-flex;gap:6px;align-items:center}
.batch-state{font-size:12px;font-weight:600;padding:2px 8px;border-radius:5px;color:var(--tone);background:var(--tint);line-height:18px}
.batch-state::before,.total-item::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--tone)}
[data-state=succeeded]{--tone:#087755;--tint:#e6f7ef}
[data-state=running],[data-state=queued]{--tone:#205ccd;--tint:#e9f1ff}
[data-state=partial],[data-state=uncertain]{--tone:#985604;--tint:#fff3db}
[data-state=failed],[data-state=dispatch_failed],[data-state=blocked],[data-state=conflict],[data-state=changed]{--tone:#b52c2c;--tint:#ffefee}
.record-pager{padding-inline:22px}.record-pager>span{margin-right:auto;color:var(--muted);font-size:12px}
:deep(.record-drawer .el-drawer__header){padding:17px 22px;margin:0}
.record-heading{gap:12px;font-size:14px;color:var(--muted)}.record-heading>b{font-size:18px;color:var(--ink)}
.record-heading>b+span{border-left:1px solid var(--line);padding-left:12px}
:deep(.record-drawer .el-drawer__body){padding:16px 22px 22px}
.record-meta{gap:6px 18px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.record-meta b,.record-totals b{color:var(--ink);font-weight:600}
.record-meta button{margin:0 0 0 auto;color:var(--accent)}
.record-totals{gap:10px 24px;flex-wrap:wrap;padding:13px 16px;margin:16px 0 10px;border-radius:8px;background:#f4f7fb;color:#52647c}
.record-totals span b{font-size:16px}
.record-reasons{padding:12px 16px;background:#fffaef;border:1px solid #f4e5c2;border-radius:8px;color:#724615;overflow-wrap:anywhere}
.reason-heading svg{color:#b8720c;margin-right:7px}
.reason-heading span{margin-left:10px;font-size:12px;color:#826839}
.reason-line{display:flex;flex-wrap:wrap;gap:2px 16px;margin:5px 0 0 23px}
.reason-advice{color:#765d3b}
.record-actions{margin:20px 0 12px;gap:8px}
.record-actions .el-button+.el-button{margin:0}
.record-views{padding:3px;gap:3px;background:#eef2f7;border-radius:8px}
.record-views button{padding:5px 14px;border-radius:6px}
.record-views button[aria-pressed=true]{background:white;box-shadow:0 1px 3px #24446a18;color:var(--accent);font-weight:600}
.record-filter{margin:0 0 12px}.record-filter select{height:31px}
.record-filter .el-button{padding:6px 10px}
:deep(.record-drawer .execution-items .el-table__cell){vertical-align:top}
.execution-items :deep(.el-table__cell .cell){padding-inline:9px}
.execution-items details{border:0;padding:0;margin:3px 0 0;line-height:1.55;font-size:12px}
.execution-items summary{display:inline-flex;align-items:center;color:var(--accent)}
.execution-items summary::before{content:"";display:inline-block;width:5px;height:5px;border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(-45deg);margin-right:7px}
.execution-items details[open] summary::before{transform:rotate(45deg)}
.execution-items .batch-state{margin-bottom:3px}
.price-up{color:#b52c2c}.price-down{color:#087755}
@container(max-width:1100px){
  .record-search{grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}
  .record-dates{grid-column:span 3}
  .record-stats{gap:18px}
}
@container(max-width:700px){
  .record-search{grid-template-columns:repeat(2,minmax(0,1fr));padding:14px;gap:10px}
  .record-dates{grid-column:span 2}.record-search>.el-button{grid-area:3/2}
  .record-stats{padding:0 14px;gap:12px}
}
@media(max-width:700px){
  .records-title{gap:8px}.records-title h1{font-size:16px;padding-left:8px}
  .records-title .record-refresh{padding:0 8px}
  :deep(.record-drawer .el-drawer__body){padding:12px}
  .record-actions .grow{display:none}
  .record-meta button{margin-left:0}
  .record-totals{gap:8px 14px}
}
.copy-id{border:0;background:none;padding:0;color:#2458b8;cursor:pointer}.record-progress{position:fixed;right:24px;bottom:76px;background:white;box-shadow:0 5px 20px #1e365923;border:1px solid #dde5ec;border-radius:10px;padding:12px 18px;z-index:101;max-width:85vw}.config-trace{cursor:pointer}
</style>
