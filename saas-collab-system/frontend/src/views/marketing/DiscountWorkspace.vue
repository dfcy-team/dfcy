<template>
  <section class="discount-page">
    <el-button link @click="leave">← 返回平台活动</el-button>
    <header><div><small>营销管理 / 平台活动</small><h1>{{ platforms[platform] }} {{ isLz ? '促销价管理' : '折扣活动' }}</h1><p>按店铺币种改价；活动时间按店铺时区显示。</p></div><el-button :loading="loading" @click="refresh">刷新</el-button></header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="stores.length && !stores.some(s => s.authorization.read)" title="尚未接入可用的店铺授权。请在店铺档案的 API 接入完成商城授权；本页不会使用模拟活动。" type="info" :closable="false" />
    <p v-if="stores.length && !stores.some(s => s.authorization.read)"><a href="/master-data/stores">前往店铺档案，打开 API 接入</a></p>
    <el-skeleton v-if="loading && !loaded" :rows="5" animated />
    <el-tabs class="discount-tabs" v-model="tab" @tab-change="changeTab">
      <el-tab-pane name="quick" label="快速改价">
        <div class="quick-panel"><div class="toolbar quick-toolbar"><el-button @click="addRow">添加一行</el-button><span class="toolbar-hint">SPU-规格1-规格2 匹配 Seller SKU；规格留空表示批量范围，具体规格优先。</span></div>
        <div class="table-scroll"><table class="quick-table"><thead><tr><th>序号</th><th>改动店铺</th><th v-if="!isLz">改动活动</th><th>SPU</th><th>规格1编码（可空）</th><th>规格2编码（可空）</th><th>原价</th><th>原折扣价</th><th>目标促销价</th><th v-if="isLz">促销时间（店铺当地）</th><th>操作</th></tr></thead>
          <tbody><tr v-for="(row, i) in configs" :key="row.key" :id="`discount-config-${i+1}`"><td>{{ i+1 }}</td><td><select v-model="row.store_id" @change="selectStore(row)"><option value="">请选择店铺</option><option v-for="s in stores" :key="s.id" :value="s.id" :disabled="!s.authorization.read">{{ s.code }} · {{ s.authorization.label }}</option></select><small>{{ store(row.store_id)?.currency }}</small></td>
            <td v-if="!isLz"><el-popover placement="bottom-start" trigger="click" :width="300" :disabled="!row.store_id || row.loading || Boolean(row.syncError)"><template #reference><el-button class="activity-trigger" :disabled="!row.store_id || row.loading || Boolean(row.syncError)">{{ !row.store_id ? '先选店铺' : row.loading ? '读取中…' : `已选 ${row.activity_ids.length} 个活动` }} ▾</el-button></template><div class="activity-options"><label class="field-label" v-if="row.activities.length"><input type="checkbox" :checked="row.activity_ids.length === row.activities.length" @change="row.activity_ids=$event.target.checked?row.activities.map(a=>a.id):[];loadCatalog(row)"/>全选进行中活动</label><label class="field-label" v-for="a in row.activities" :key="a.id"><input v-model="row.activity_ids" :value="a.id" type="checkbox" @change="loadCatalog(row)"/>{{ a.name }}</label><p v-if="!row.activities.length">尚无可选活动，请先核对授权并同步。</p></div></el-popover><small>{{ row.loading ? '检查同步时效 / 排队同步中…' : row.syncError || '仅进行中活动' }}</small><el-button v-if="row.syncError" link type="primary" :disabled="row.loading" @click="selectStore(row)">重试同步</el-button></td>
            <td><input v-model="row.spu" @input="scheduleCatalog(row)" :list="`spu-${row.key}`" placeholder="输入SPU" /><datalist :id="`spu-${row.key}`"><option v-for="v in suggestions(row,'spu')" :key="v" :value="v" /></datalist><small v-if="row.spu" class="sku-match-preview">匹配：{{ skuPattern(row) }}</small></td>
            <td><input v-model="row.spec1" placeholder="可不选" :list="`spec1-${row.key}`" /><datalist :id="`spec1-${row.key}`"><option v-for="v in suggestions(row,'spec1')" :key="v" :value="v" /></datalist></td>
            <td><input v-model="row.spec2" placeholder="可不选" :list="`spec2-${row.key}`" /><datalist :id="`spec2-${row.key}`"><option v-for="v in suggestions(row,'spec2')" :key="v" :value="v" /></datalist></td>
            <td><span>{{ priceRange(i+1,'original_price') }}</span><small>{{ store(row.store_id)?.currency || '店铺原币' }}</small></td><td class="price-cell"><span>{{ priceRange(i+1,'price') }}</span><el-button link type="primary" :disabled="!previewData" @click="openPrices(i+1)">展开价格</el-button></td><td><input v-model="row.price" inputmode="decimal" placeholder="店铺原币金额" /></td>
            <td v-if="isLz"><select v-model="row.time_mode"><option value="keep">保留原时间</option><option value="set">统一设置日期</option></select><template v-if="row.time_mode === 'set'"><input v-model="row.start" type="datetime-local" aria-label="促销开始时间"/><input v-model="row.end" type="datetime-local" aria-label="促销结束时间"/><small>留空字段沿用原值，不清空已有日期</small></template></td><td><el-button link @click="copyOpen = row">向下复制</el-button><el-button link type="danger" :disabled="configs.length === 1" @click="configs.splice(i,1)">移除</el-button></td></tr></tbody></table></div>
        <div class="quick-footer"><span>原价和原折扣价有差异时显示范围；预览展开实际 SKU 及覆盖规则。</span><el-button type="primary" :disabled="busy || !canExecute" @click="quickPreview">预览改价</el-button></div>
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
      <el-tab-pane name="records" label="执行记录"><div class="toolbar"><label class="field-label">操作来源<select v-model="recordSource" @change="act(()=>loadRecords(1))"><option value="">全部</option><option value="quick">快速改价</option><option value="manage">活动管理</option><option value="sync">同步活动</option><option value="verify">结果回查</option></select></label><el-button @click="act(()=>loadRecords(1))">刷新记录</el-button></div><el-table :data="records" :empty-text="error ? '本次读取失败，不能判断是否存在记录' : '暂无执行记录'"><el-table-column prop="created_at" label="执行时间" min-width="190" /><el-table-column label="批次" min-width="160"><template #default="{row}">{{ row.id }}<small v-if="row.parent_id">重试 / 回查，来源 {{ row.parent_id }}</small></template></el-table-column><el-table-column prop="actor" label="操作者" width="120" /><el-table-column prop="store_count" label="店铺数" width="80" /><el-table-column label="SKU / 目标数" width="130"><template #default="{row}">{{ row.sku_count }} / {{ row.target_count }}</template></el-table-column><el-table-column label="来源" width="120"><template #default="{row}">{{ sourceLabel(row.source) }}</template></el-table-column><el-table-column label="结果" width="130"><template #default="{row}">{{ label(row.status) }}<small>{{ countText(row.counts) }}</small></template></el-table-column><el-table-column prop="message" label="说明" /><el-table-column label="操作"><template #default="{row}"><el-button link @click="openRecord(row)">查看详情</el-button><el-button link :disabled="!canExecute || ['queued','running','uncertain'].includes(row.status)" @click="retryBatch(row)">重试失败项</el-button></template></el-table-column></el-table><div class="pager"><el-button :disabled="recordPage === 1" @click="act(()=>loadRecords(recordPage-1))">上一页</el-button><span>第 {{ recordPage }} 页</span><el-button :disabled="!recordsMore" @click="act(()=>loadRecords(recordPage+1))">下一页</el-button></div></el-tab-pane>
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

    <el-dialog align-center class="discount-overlay" v-model="pricesOpen" title="逐活动 / SKU原始价格" width="min(1000px, 96vw)"><p>本次预览读取的准确价格；缺失值保持待核对，不视为零。</p><el-table :data="priceRows" max-height="430"><el-table-column prop="activity_name" label="活动"/><el-table-column prop="seller_sku" label="Seller SKU"/><el-table-column label="规格"><template #default="{row}">{{ row.before?.spec1 }} / {{ row.before?.spec2 }}</template></el-table-column><el-table-column label="原价"><template #default="{row}">{{ row.before?.original_price ?? '待核对' }}</template></el-table-column><el-table-column label="原折扣价"><template #default="{row}">{{ row.before?.price ?? '待核对' }}</template></el-table-column><el-table-column label="币种"><template #default="{row}">{{ store(row.store_id)?.currency }}</template></el-table-column></el-table><div class="pager"><el-button :disabled="pricePage === 1" @click="pricePage--">上一页</el-button><span>第 {{ pricePage }} 页</span><el-button :disabled="pricePage*100 >= priceTargets.length" @click="pricePage++">下一页</el-button></div></el-dialog>
    <el-dialog align-center class="discount-overlay" v-model="copyDialog" title="向下复制配置" width="min(620px, 94vw)"><div class="copy-content"><p>选择本次复制的字段。</p><el-checkbox-group class="copy-fields" v-model="copyFields"><el-checkbox v-for="[value,name] in copyOptions" :key="value" :value="value">{{ name }}</el-checkbox></el-checkbox-group></div><template #footer><el-button @click="copyOpen = null">取消</el-button><el-button type="primary" @click="copyRow">添加相同配置</el-button></template></el-dialog>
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
    <el-drawer class="discount-overlay" v-model="recordOpen" title="执行详情" size="min(1000px,96vw)"><el-alert v-if="error" :title="error" type="error" :closable="false" show-icon/><el-skeleton v-if="busy && !record" :rows="5" animated/><template v-if="record"><p>{{ sourceLabel(record.source) }} · {{ label(record.status) }} · {{ record.message }}</p><p>操作者：{{ record.actor }} · {{ record.created_at }} · 批次 {{ record.id }}</p><el-button v-if="record.parent_id" link @click="openRecord({id:record.parent_id})">查看上次执行 / 首次结果</el-button><details class="attempt-history"><summary>后续重试与回查（当前页 {{ record.history?.length || 0 }} 次）</summary><p v-for="attempt in record.history || []" :key="attempt.id"><el-button link @click="openRecord(attempt)">{{ attempt.created_at }} · {{ attempt.actor }} · {{ label(attempt.status) }}</el-button><small>{{ countText(attempt.counts) }}</small></p><div class="pager"><el-button :disabled="historyPage === 1" @click="openRecord(record,recordDetailPage,historyPage-1)">上一页重试</el-button><span>第 {{ historyPage }} 页</span><el-button :disabled="!record.history_more" @click="openRecord(record,recordDetailPage,historyPage+1)">下一页重试</el-button></div></details><el-button @click="openRecord(record, recordDetailPage)">刷新结果</el-button><el-button :disabled="busy || !canExecute || record.status !== 'uncertain'" @click="verifyBatch(record)">只读回查待核对项</el-button><el-button :disabled="busy || !canExecute || record.status !== 'running'" @click="recoverBatch(record)">核对并接管中断任务</el-button><el-table :data="record.rows"><el-table-column prop="store__code" label="店铺" /><el-table-column label="目标 / 修改"><template #default="{row}">{{ row.target.activity_name }}<small>{{ row.target.seller_sku }}</small><small>{{ operationLabel(row.target.op) }}</small></template></el-table-column><el-table-column label="修改前" min-width="200"><template #default="{row}"><div v-for="change in changes(row.target)" :key="change.field">{{ change.name }}：{{ change.before }}</div></template></el-table-column><el-table-column label="修改后" min-width="200"><template #default="{row}"><div v-for="change in changes(row.target)" :key="change.field">{{ change.name }}：{{ change.after }}</div></template></el-table-column><el-table-column label="结果"><template #default="{row}">{{ label(row.status) }}<small>{{ row.message }}</small></template></el-table-column></el-table><div class="pager"><el-button :disabled="recordDetailPage === 1" @click="openRecord(record,recordDetailPage-1)">上一页</el-button><span>第 {{ recordDetailPage }} 页</span><el-button :disabled="!record.more" @click="openRecord(record,recordDetailPage+1)">下一页</el-button></div></template></el-drawer>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { ElMessageBox } from 'element-plus';
import { useAuthStore } from '../../stores/auth';
import { changedItems, copyConfig, discountRequest, platforms, statusLabels } from '../../api/discounts';
const props = defineProps({ platform: { type: String, required: true } });
const emit = defineEmits(['back']);
const auth = useAuthStore(), tab = ref('quick'), stores = ref([]), loaded = ref(false), loading = ref(false), busy = ref(false), error = ref('');
const configs = ref([]), activities = ref([]), selected = ref([]), filterStore = ref(''), filterStatus = ref('all'), draft = ref({ field: 'name', search: '', mode: 'exact' }), applied = ref({ ...draft.value });
const storesMore = ref(false), activityPage = ref(1), activitiesMore = ref(false), recordPage = ref(1), recordsMore = ref(false), records = ref([]);
const editorOpen = ref(false), editor = ref(null), originalEditor = ref(''), originals = ref({}), edits = ref({}), additions = ref([]), itemRows = ref([]), itemPage = ref(1), itemsMore = ref(false), itemSearch = ref(''), productFilter = ref(''), newItem = ref({product_id:'',sku_id:'',price:'',purchase_limit:0});
const previewOpen = ref(false), previewData = ref(null), previewFilter = ref('all'), copyOpen = ref(null), copyFields = ref(['store_id','activity_ids','spu','spec1','spec2','price']);
const recordOpen = ref(false), record = ref(null), recordDetailPage = ref(1), recordSource = ref(''), historyPage = ref(1);
const pricesOpen=ref(false), priceIndex=ref(1), pricePage=ref(1);
const displayTargets=computed(()=>(previewData.value?.targets||[]).flatMap(t=>[t,...(t.children||[]).map(child=>({...child,status:t.status,message:t.message}))]));
const priceTargets=computed(()=>displayTargets.value.filter(t=>t.rows?.includes(priceIndex.value)&&t.sku_id));
const priceRows=computed(()=>priceTargets.value.slice((pricePage.value-1)*100,pricePage.value*100));
function openPrices(index){priceIndex.value=index;pricePage.value=1;pricesOpen.value=true;}
const isLz = computed(() => props.platform === 'lazada'), canExecute = computed(() => auth.hasPermission('marketing.discounts.execute')), canSync = computed(() => auth.hasPermission('marketing.discounts.sync'));
const copyDialog = computed({get:()=>Boolean(copyOpen.value),set:value=>{if(!value)copyOpen.value=null;}});
const copyOptions = computed(() => [['store_id','店铺'], ...(!isLz.value ? [['activity_ids','活动']] : []), ['spu','SPU'],['spec1','规格1'],['spec2','规格2'],['price','目标价'],...(isLz.value ? [['time','促销时间']] : [])]);
const previewPage = ref(1);
const filteredTargets = computed(()=>displayTargets.value.filter(t=>previewFilter.value==='all'||t.status===previewFilter.value));
const previewRows = computed(() => filteredTargets.value.slice((previewPage.value-1)*100,previewPage.value*100));
watch(previewFilter,()=>{previewPage.value=1;});
const previewSkuCount = computed(() => new Set(displayTargets.value.filter(t => t.sku_id).map(t => `${t.store_id}:${t.product_id}:${t.sku_id}`)).size);
let storePage = 1, generation = 0;
const catalogTimers = new Map();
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
function label(state) { return statusLabels[state] || state; }
function sourceLabel(source) { return {quick:'快速改价',manage:'活动管理',sync:'同步活动',verify:'结果回查'}[source] || source; }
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
    if(!fresh){
      await loadStores(false,`quick-${row.key}`);
      if(row.store_id!==chosen || turn!==generation)return;
      const state=store(chosen)?.sync;
      if(!state || state.stale || ['queued','running'].includes(state.status)){
        if(!canSync.value)throw new Error('活动已超过24小时或尚未同步，请联系有同步权限的人员');
        if(['queued','running'].includes(state?.status)){syncDialogOpen.value=true;await waitSync(state.batch_id,turn);}
        else await startSync([chosen],turn);
        if(row.store_id!==chosen || turn!==generation)return;
        if(store(chosen)?.sync?.stale)throw new Error(store(chosen)?.sync?.message || '同步未成功，请重试');
      }
    }
    const list=[];
    for(let page=1;page<=3;page++) {const data=await get(`activities-${row.key}`,'activities/',{store_id:chosen,quick:1,page,page_size:100});if(row.store_id!==chosen || turn!==generation)return;list.push(...data.rows);if(!data.more)break;if(page===3)throw new Error('该店活动超过300项，请从活动管理缩小范围后配置');}
    row.activities=list;row.activity_ids=previous ? previous.filter(id=>list.some(a=>a.id===id)) : list.map(a=>a.id);await loadCatalog(row);
  }catch(e){if(row.store_id===chosen && turn===generation && e.name!=='AbortError'&&e.code!=='ERR_CANCELED'){row.syncError=e.message;error.value=e.message;}}finally{if(row.store_id===chosen && turn===generation)row.loading=false;}
}
function copyRow(){const row=copyOpen.value;const index=configs.value.indexOf(row);if(index>=0 && configs.value.length<200)configs.value.splice(index+1,0,copyConfig(row,copyFields.value));copyOpen.value=null;}
function skuPattern(row){return row.spu ? `${row.spu.trim()}-${row.spec1?.trim() || '*'}-${row.spec2?.trim() || '*'}` : '';}
function suggestions(row,field){
  const items=[...(row.catalog || []),...(previewData.value?.targets || []).filter(t=>t.store_id===row.store_id).map(t=>t.before).filter(Boolean)];
  const values=items.map(item=>{
    const sku=String(item.seller_sku || '').trim();
    if(field==='spu')return item.spu || sku.split('-')[0];
    const prefix=String(row.spu || '').trim()+'-';if(!sku.toLowerCase().startsWith(prefix.toLowerCase()))return '';
    const tail=sku.slice(prefix.length),at=tail.indexOf('-');
    if(field==='spec1')return at<0 ? tail : tail.slice(0,at);
    if(row.spec1){const first=row.spec1.trim()+'-';return tail.toLowerCase().startsWith(first.toLowerCase()) ? tail.slice(first.length) : '';}
    return at<0 ? '' : tail.slice(at+1);
  });
  return [...new Set(values.filter(Boolean))].slice(0,100);
}
function scheduleCatalog(row){clearTimeout(catalogTimers.get(row.key));catalogTimers.set(row.key,setTimeout(()=>{catalogTimers.delete(row.key);loadCatalog(row);},300));}
async function loadCatalog(row){const selected=row.store_id;if(!selected)return;try{const data=await get(`catalog-${row.key}`,'catalog/',{store_id:selected,activity_ids:row.activity_ids.join(','),search:row.spu,page_size:100});if(row.store_id===selected){row.catalog=data.rows;row.catalogMore=data.more;}}catch(e){if(e.name!=='AbortError'&&e.code!=='ERR_CANCELED')error.value=e.message;}}
function priceRange(index,field){const values=(previewData.value?.targets||[]).filter(t=>t.rows?.includes(index)).map(t=>t.before?.[field]).filter(v=>v!=null).map(Number);if(!values.length)return '待预览';const min=Math.min(...values),max=Math.max(...values);return min===max?String(min):`${min} – ${max}`;}
async function makePreview(payload){await act(async()=>{previewData.value=await discountRequest(props.platform,'preview/',{method:'post',data:payload});previewFilter.value='all';previewPage.value=1;previewOpen.value=true;});}
function quickPreview(){return makePreview({source:'quick',configs:configs.value.map(({store_id,activity_ids,spu,spec1,spec2,price,time_mode,start,end})=>({store_id,activity_ids,spu,spec1,spec2,price,time_mode,start,end}))});}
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
        for(const row of succeeded){refreshed.add(row.store_id);for(const config of configs.value.filter(c=>c.store_id===row.store_id&&!c.loading))await selectStore(config,true,true);}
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
async function startSync(ids,turn){
  const unique=[...new Set(ids)];
  if(!unique.length || unique.some(id=>!store(id)?.authorization.read))throw new Error('只能同步已授权店铺');
  const batches=[];
  for(let offset=0;offset<unique.length;offset+=20){
    const data=await discountRequest(props.platform,'sync/',{method:'post',data:{store_ids:unique.slice(offset,offset+20),request_id:crypto.randomUUID()},signal:syncAbort.signal});
    if(turn!==generation)throw new DOMException('Aborted','AbortError');
    batches.push(data.id);
  }
  if(!syncing.value)syncProgress.value=[];
  for(const id of unique)if(!syncProgress.value.some(item=>item.store_id===id))syncProgress.value.push({store_id:id,status:'queued',message:'等待同步进度',activities:0,items:0});
  syncDialogOpen.value=true;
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
async function managePreview(){const row=editor.value,zone=store(row.store_id)?.timezone||'UTC';const payload={source:'manage',store_id:row.store_id,activity_id:row.activity_id,op:row.op};if(!isLz.value)payload.after={name:row.name,start:parseLocal(row.startText,zone),end:parseLocal(row.endText,zone)};payload.items=[...(row.op==='create'?Object.values(edits.value).filter(item=>item.selected).map(item=>({product_id:item.product_id,sku_id:item.sku_id,price:item.price,purchase_limit:item.purchase_limit,op:'add'})):changedItems(originals.value,edits.value)),...additions.value];await makePreview(payload);}
function endActivity(row){makePreview({source:'manage',store_id:row.store_id,activity_id:row.id,op:'end'});}
function operationLabel(op){return {create:'新建活动',metadata:'修改活动',add:'添加商品',remove:'移除商品',price:'修改价格',end:'结束 / 停用',delete:'删除活动',sync:'同步活动'}[op]||op;}
function countText(counts){return Object.entries(counts||{}).map(([state,count])=>`${label(state)} ${count}`).join(' · ');}
function changeValue(field,value,target){if(value==null)return '—';if(['start','end'].includes(field)){if(value==='')return '不限';if(typeof value==='number')return displayTime(value,store(target.store_id)?.timezone||'UTC');}return value;}
function changes(target){const names={name:'名称',start:'开始',end:'结束',price:'促销价',original_price:'原价',discount:'折扣比例',purchase_limit:'限购',status:'状态'};const fields=new Set([...Object.keys(target.before||{}),...Object.keys(target.after||{})]);return [...fields].filter(k=>names[k]&&(target.op==='remove'||Object.hasOwn(target.after||{},k))&&String(target.before?.[k]??'')!==String(target.after?.[k]??'')).map(k=>({field:k,name:names[k],before:changeValue(k,target.before?.[k],target),after:changeValue(k,target.after?.[k],target)}));}
function locate(index){previewOpen.value=false;tab.value='quick';setTimeout(()=>document.getElementById(`discount-config-${index}`)?.scrollIntoView({block:'center'}),0);}
async function loadRecords(page=1){const data=await get('records','batches/',{page,source:recordSource.value||undefined});records.value=data.rows;recordPage.value=page;recordsMore.value=data.more;}
async function openRecord(row,page=1,history=1){recordOpen.value=true;if(record.value?.id!==row.id)record.value=null;await act(async()=>{const data=await get('record',`batches/${row.id}/`,{page,history_page:history});if(recordOpen.value){record.value=data;recordDetailPage.value=page;historyPage.value=history;}});}
async function retryBatch(row){const turn=generation;await act(async()=>{const data=await discountRequest(props.platform,'retry/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn!==generation)return;await openRecord(data);});}
async function recoverBatch(row){const turn=generation;await act(async()=>{await ElMessageBox.confirm('仅用于至少15分钟无执行心跳的中断任务。接管后不会自动重发改价，已提交项须先回查。','核对中断任务',{type:'warning'});const data=await discountRequest(props.platform,'recover/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn===generation)await openRecord(data);});}
async function verifyBatch(row){const turn=generation;await act(async()=>{const data=await discountRequest(props.platform,'verify/',{method:'post',data:{batch_id:row.id,request_id:crypto.randomUUID()}});if(turn!==generation)return;await openRecord(data);});}
async function leave(){if(editorOpen.value){await closeEditor(()=>{editorOpen.value=false;emit('back');});return;}emit('back');}
watch(()=>props.platform,()=>{syncAbort.abort();syncAbort=new AbortController();syncWaits.clear();syncProgress.value=[];syncDialogOpen.value=false;syncing.value=0;generation++;for(const c of controllers.values())c.abort();controllers.clear();configs.value=[];previewData.value=null;editorOpen.value=false;recordOpen.value=false;stores.value=[];activities.value=[];records.value=[];recordSource.value='';pricesOpen.value=false;loaded.value=false;tab.value='quick';addRow();refresh();},{immediate:true});
onBeforeUnmount(()=>{syncAbort.abort();for(const timer of catalogTimers.values())clearTimeout(timer);catalogTimers.clear();generation++;for(const c of controllers.values())c.abort();controllers.clear();});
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
</style>
