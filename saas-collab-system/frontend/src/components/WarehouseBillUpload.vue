<template>
  <section aria-label="原始仓库账单解析" class="warehouse-bill-workspace">
    <input ref="billInput" class="bill-file-input" type="file" :multiple="uploadIntent === 'parse' && !previousUpload"  accept=".xlsx" aria-label="选择原始账单文件" :disabled="busy || active || pendingEdit" @change="upload" />
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon role="alert" />
    <el-alert v-if="feedback" :title="feedback" type="success" :closable="false" show-icon role="status" />
    <p v-if="uploadPercent !== null" role="status">上传中 {{ uploadPercent }}% · {{ uploadIntent === 'format' ? '上传完成后配置取数逻辑' : '上传完成后在本页填写国家和月份' }}</p>
    <section v-if="uploads.length" aria-label="本次上传">
      <h3>本次上传（{{ uploads.length }} 份）</h3>
      <p v-for="(item,i) in uploads" :key="i">
        <el-button v-if="item.id" link type="primary" :disabled="busy || pendingEdit" @click="selectHistory(item.id)">{{ item.name }}</el-button>
        <span v-else>{{ item.name }}</span>
        {{ item.error || (item.id ? '已上传，点击文件核对' : '等待上传') }}
      </p>
    </section>
    <section v-if="!job && !formatStart" class="file-chooser"  aria-label="等待选择账单">
      <h2>原始仓库账单</h2>
      <p>选择并上传 Excel 后，在账单页面填写国家和月份，再解析预览。</p>
      <p class="muted">每份最多 128MB，金额按原数字 CNY 记录。上传和解析只生成预览，不会自动登记费用。</p>
      <div class="upload-line">
        <el-button type="primary" :loading="busy" @click="chooseFile('parse')">直接解析</el-button>
        <el-button :disabled="busy" @click="formatStart = true">新增取数逻辑 / 修改已保存逻辑</el-button>
      </div>
      <label v-if="history.some(item => item.summary?.actual_v15)" class="history-label">更新历史账单（可选）
        <el-select v-model="previousUpload" clearable placeholder="新账单留空，改名修订时选择原版" aria-label="要更新的原账单" :disabled="busy">
          <el-option v-for="item in history.filter(f => f.summary?.actual_v15 && ['ready','completed'].includes(f.status))" :key="item.id"
            :value="item.id" :label="item.file_name + ' · 版本 ' + item.version" />
        </el-select>
      </label>
      <label class="history-label">继续核对已上传文件
        <el-select v-model="historyId" placeholder="选择最近上传的账单" aria-label="最近上传的原账单" :disabled="busy" @change="selectHistory">
          <el-option v-for="item in history" :key="item.id" :value="item.id" :label="`${item.file_name} · ${states[item.status] || item.status}`" />
        </el-select>
      </label>
      <p class="muted">已上传文件可以继续核对，无需重复上传。解析预览和保存规则均不会自动登记费用。</p>
    </section>
    <section v-else-if="formatStart || (formatVisible && filePolicy)" aria-label="账单取数逻辑配置" class="format-workspace">
      <div class="job-state"><h2>取数逻辑配置</h2><span v-if="job">{{ job.file_name }}</span>
        <el-button type="primary" :disabled="busy || active || pendingEdit" @click="chooseFormatFile">{{ job ? '更换 Excel 文件' : '选择 Excel 文件' }}</el-button>
        <el-button :disabled="busy" @click="closeFormat">返回批量核对</el-button>
      </div>
      <p v-if="!job" class="muted">请选择原始 Excel 文件，读取后可从空白新增取数逻辑、修改已保存逻辑或另存为新逻辑。不会自动登记费用。</p>
      <WarehouseBillFormat :key="job?.id || 'no-file'" ref="formatEditor" :job="job || undefined" :initial-selection="formatSelection" @selection="formatSelection = $event" :options="options" :disabled="busy" @preview="applyFormat" />
    </section>
    <p v-if="job && !job.status" role="status">正在读取账单预览…</p>
    <template v-if="job?.status && !formatVisible">
      <div :class="{ 'c-workbench': filePolicy }">
        <nav v-if="filePolicy" class="review-queue" aria-label="核对队列"><h3>核对队列</h3><el-button v-for="(label, value) in { all: '全部', valid: '可登记', error: '待核对', existing: '已存在' }" :key="value" :type="rowStatus === (value === 'all' ? '' : value) ? 'primary' : 'default'" :disabled="busy || pendingEdit" @click="rowStatus = value === 'all' ? '' : value; query()">{{ label }}{{ value === 'all' ? '' : `（${job.counts?.[value] || 0}）` }}</el-button></nav>
      <div class="preview-main">
      <div class="workbench-toolbar"><strong>{{ job.file_name }}</strong><el-button :disabled="busy || active || pendingEdit" @click="changeFile">更换文件</el-button></div>
      <p v-if="job.summary?.previous_file">原版 {{ job.summary.previous_file.name }} · 版本 {{ job.summary.previous_file.version }}。请先核对差异，采用后旧版只读。</p>
      <WarehouseBillVersions v-if="job.revisions?.length" :key="job.id + ':' + job.version" :job="job" :api="api"
        :url="BASE + job.id + '/'" :archive-label="archiveLabel" :busy="busy || active || pendingEdit" @decide="decideRevision" />
      <div v-if="job.summary?.awaiting_parse" aria-label="账单解析信息">
      <el-form v-if="previewContextVisible" class="bill-context-form" label-position="top">
        <el-form-item :label="settings.country && settings.country === job.overrides?.country ? '国家（上次填写）' : '国家'" required><el-select v-model="settings.country" aria-label="账单国家"><el-option v-for="c in options.countries" :key="c.code" :value="c.code" :label="c.name" /></el-select></el-form-item>
        <el-form-item :label="settings.bill_month && settings.bill_month === job.overrides?.bill_month ? '账单月份（上次填写）' : '账单月份'" required><el-date-picker v-model="settings.bill_month" type="month" value-format="YYYY-MM" aria-label="账单月份" /></el-form-item>
      </el-form>
        <el-button type="primary" :loading="busy" @click="beginPreview">{{ previewContextVisible ? '确认并解析' : '解析预览' }}</el-button>
        <el-button :disabled="busy" @click="formatVisible = true">新增取数逻辑 / 修改已保存逻辑</el-button>
        <p class="muted">文件已上传，点击解析预览时填写国家和账单月份。不会自动登记费用。</p>
      </div>
      <section v-if="previewContextVisible && !job.summary?.awaiting_parse && !active" aria-label="重新解析前确认账单归属">
        <el-form class="bill-context-form" label-position="top">
          <el-form-item :label="settings.country && settings.country === job.overrides?.country ? '国家（上次填写）' : '国家'" required><el-select v-model="settings.country" aria-label="重新解析国家"><el-option v-for="c in options.countries" :key="c.code" :value="c.code" :label="c.name" /></el-select></el-form-item>
          <el-form-item :label="settings.bill_month && settings.bill_month === job.overrides?.bill_month ? '账单月份（上次填写）' : '账单月份'" required><el-date-picker v-model="settings.bill_month" type="month" value-format="YYYY-MM" aria-label="重新解析月份" /></el-form-item>
        </el-form>
        <p class="muted">请核对本次国家和月份；上次填写的值不会在未确认时直接用于解析。</p>
        <el-button type="primary" :loading="busy" :disabled="pendingEdit" @click="reparse">确认并解析</el-button>
      </section>
      <p v-if="!cnyOriginal" class="muted">此批次为历史上传，继续沿用原登记规则；重新上传同一文件不会改变历史金额或币种。</p>
      <p v-else-if="!filePolicy" class="muted">本批金额统一为 CNY。确认登记明细时自动生成结算差额费用；更正或作废已登记明细时同步重算。仅上传或编辑预览不会登记费用。</p>
      <el-alert v-if="job.summary?.mixed_warehouses && !job.summary.actual_v15" type="warning" :closable="false" show-icon :title="job.summary?.difference_state === 'confirmation_required' && !job.summary?.difference_allocation ? '混仓账单：明细按各自仓库登记；整单正差额保留待分配，不自动挂到任一仓库。' : '混仓账单：订单按 SaaS 已确认仓库归属，其他费用须逐项核对仓库；整单总额只核对一次。'" />
      <section v-if="filePolicy && requiresDifference && ['ready', 'completed'].includes(job.status)" aria-label="正差额独立复核">
        <p v-if="job.summary.difference_allocation">处理费差额已分配登记。<span v-for="item in job.summary.difference_allocation.allocations" :key="item.warehouse_id">{{ archiveLabel('warehouses', item.warehouse_id) }}：{{ item.amount }} CNY；</span></p>
        <p v-else-if="job.summary.file_confirmation?.supplement_id">已有历史补差记录，请核对原费用。</p>
        <p v-else-if="job.summary.validation?.items?.some(item => item.code === 'possible_return_overlap')">疑似重复汇总退件费，差额保留待核，不能补收。</p>
        <template v-else-if="job.summary.actual_v15">
          <p>正差额 {{ job.summary.processing_difference }} CNY 单独待核。补录只新增待登记明细，并按完整账单重算。</p>
          <p v-for="item in job.summary.difference_reviews" :key="item.at">{{ reviewLabels[item.decision] }} · {{ item.reason }} · 余额 {{ item.after }} CNY</p>
          <template v-if="auth.hasPermission('finance.warehouse_fees.edit')">
            <el-select v-model="reviewForm.decision" aria-label="差额处理方式">
              <el-option v-for="(label, key) in reviewLabels" :key="key" :value="key" :label="label" />
            </el-select>
            <template v-if="reviewForm.decision === 'add'">
              <el-select v-model="reviewForm.kind" aria-label="补录分类">
                <el-option label="订单处理费" value="order" /><el-option label="其他费用" value="other" />
              </el-select>
              <el-select v-model="reviewForm.warehouse_id" aria-label="补录收费仓库">
                <el-option v-for="id in job.summary.warehouse_ids" :key="id" :value="id" :label="archiveLabel('warehouses', id)" />
              </el-select>
              <el-input v-if="reviewForm.kind === 'order'" v-model="reviewForm.external_order_id" placeholder="原订单号" />
              <el-input v-model="reviewForm.reference" placeholder="原始凭证号" />
              <el-input v-model="reviewForm.fee_item" placeholder="费用项目" />
              <el-input v-model="reviewForm.amount" placeholder="核实金额（CNY）" />
            </template>
            <el-input v-model="reviewForm.reason" placeholder="复核依据（必填）" maxlength="500" />
            <el-button :disabled="busy || active || pendingEdit || !reviewForm.reason.trim()" @click="reviewDifference">保存复核</el-button>
          </template>
        </template>
        <template v-else>
          <p>请先登记全部明细，再按实际归属分配整单差额 {{ job.summary.processing_difference }} CNY。分配合计必须与差额一致。</p>
          <template v-if="auth.hasPermission('finance.warehouse_fees.register')">
            <label v-for="id in job.summary.warehouse_ids" :key="id">{{ archiveLabel('warehouses', id) }}<el-input v-model="allocationAmounts[id]" :aria-label="`仓库${id}差额金额`" placeholder="填写分配金额，不分配可留空" :disabled="busy || active || pendingEdit" /></label>
            <el-input v-model="allocationReason" aria-label="差额分配依据" placeholder="分配依据（必填）" maxlength="500" :disabled="busy || active || pendingEdit" />
            <el-checkbox v-model="allocationConfirmed" :disabled="busy || active || pendingEdit">已核对全部工作表、明细和差额归属</el-checkbox>
            <el-button :disabled="!allocationConfirmed || !allocationReason.trim() || busy || active || pendingEdit" @click="confirmAllocation">确认分配并登记差额</el-button>
          </template>
        </template>
      </section>
      <div v-if="!job.summary?.awaiting_parse" class="job-state" role="status"><span>{{ job.summary?.country || job.overrides?.country || '国家未填写' }} · {{ job.summary?.bill_month || job.overrides?.bill_month || '月份未填写' }} · {{ states[job.status] || job.status }}</span><el-button link type="primary" :loading="busy" :disabled="pendingEdit" @click="refresh">刷新状态</el-button>
      <el-button v-if="!active && (!hasImported || job.summary?.actual_v15) && ['ready', 'failed', 'completed'].includes(job.status)" link type="primary" :disabled="busy || pendingEdit" aria-label="重新匹配本地订单" @click="reparse">重新解析并匹配本地订单</el-button>
      <el-button v-if="filePolicy && !hasImported" link type="primary" :disabled="busy || active || pendingEdit" @click="formatVisible = true">新增取数逻辑 / 修改已保存逻辑</el-button></div>
      <section v-if="active" class="parse-progress" aria-label="账单解析进度">
        <p>{{ progressText }}</p>
        <el-progress :percentage="parsePercentage" :indeterminate="!parseDeterminate" :show-text="parseDeterminate" :duration="2" :stroke-width="12" />
        <p v-if="!parseDeterminate" class="muted">{{ job.status === 'queued' ? '正在等待后台任务接收。' : '当前阶段无法确定总行数；进度条表示任务正在进行，不代表完成百分比。' }}</p>
        <p v-else class="muted">这是匹配订单及生成预览阶段的进度；完成后仍需核对，不会自动登记费用。</p>
      </section>
      <el-alert v-if="job.error" :title="job.error" type="warning" :closable="false" show-icon />
      <el-alert v-if="job.summary?.settlement_summary_only" title="已读取业务结算清单，订单明细尚未重新解析；未分配金额已保留为待核对差额，不代表明细已全部核对。" type="info" :closable="false" show-icon />
      <p v-if="job.status === 'queued'" class="muted">等待后台解析，不占用页面。可关闭窗口，稍后从“最近上传”继续查看。</p>
      <template v-if="job.summary?.country && !filePolicy">
        <template v-if="job.summary.settlement && !filePolicy">
          <p><strong>业务结算清单：{{ job.summary.settlement.total }} {{ job.summary.settlement.currency || '币种待确认' }}</strong>。其他工作表仅作为明细依据，不重复叠加费用。</p>
          <p v-if="job.summary.settlement_result" role="status">已登记 {{ job.summary.settlement_result.registered_total }} {{ job.summary.settlement_result.currency }}；未落实到订单的金额保留在仓库其他处理费。</p>
          <p v-for="item in job.summary.settlement_result?.adjustments || []" :key="item.id" class="muted">{{ item.item }}：{{ item.amount }} {{ job.summary.settlement.currency }} · {{ item.warehouse_id ? archiveLabel('warehouses', item.warehouse_id) : '仓库待分配' }}</p>
          <el-button v-if="canSettle() && !active" :loading="busy" :disabled="pendingEdit || !job.summary.settlement.valid" @click="confirmSettlement">按结算清单登记／重算差额</el-button>
        </template>
        <p>{{ job.summary.country }} · {{ job.summary.bill_month }} · {{ job.summary.format }} · 订单费用 {{ job.summary.counts?.order || 0 }} 条，其他费用 {{ job.summary.counts?.other || 0 }} 条</p>
        <p class="muted">原账单金额合计（含待核对）：<span v-for="total in job.summary.totals" :key="total.currency">{{ total.amount }} {{ total.currency }}　</span></p>
        <p v-if="job.summary.corrected_totals" class="muted">修正后金额合计（含待核对）：<span v-for="total in job.summary.corrected_totals" :key="total.currency">{{ total.amount }} {{ total.currency }}　</span>保留原账单总额；确认登记后，差额自动计入仓库其他处理费。</p>
        <p class="muted">订单对账：明细 {{ job.summary.order_detail_sum }} / 账单 {{ job.summary.order_bill_total ?? '缺失' }}；差额 {{ job.summary.order_difference ?? '无法核对' }} {{ job.summary.currency }}</p>
        <p v-if="job.summary.corrected_totals" class="muted">修正后订单差额：{{ job.summary.corrected_order_difference ?? '无法核对' }} {{ job.summary.currency }}</p>
        <el-alert v-if="job.summary.correction_warning" :title="job.summary.correction_warning" type="warning" :closable="false" show-icon />
        <el-alert v-for="warning in job.summary.warnings || []" :key="warning" :title="warning" type="warning" :closable="false" />
      </template>
      <section v-if="filePolicy" aria-label="原文件结算核对" class="file-contract">
        <p>采用规则：{{ job.summary?.applied_rule?.name || '待解析' }} · {{ job.summary?.bill_month || '月份待确认' }} · 金额按原数字 CNY 登记</p>
        <div class="file-formula" aria-label="处理费差额核对"><template v-for="(label, key, index) in { file_total: '结算总额', effective_order_total: '订单明细合计', effective_other_total: '其他费用（不含差额）', processing_difference: '处理费差额' }" :key="key"><span v-if="index">{{ index === 3 ? '=' : '−' }}</span><div><small>{{ key === 'effective_order_total' && incompleteAmounts ? '订单明细合计（未完整）' : label }}</small><strong :title="`原精度：${job.summary?.[key] ?? '缺失'}`">{{ key === 'processing_difference' && (incompleteAmounts || job.summary?.[key] == null) ? '待核对' : money(job.summary?.[key]) }}</strong></div></template></div>
        <p class="muted">原表处理费小计 {{ money(job.summary?.file_order_total) }} CNY，仅作核对参考。正差额须独立复核，登记明细不会生成补差费用。仅预览不登记。不按所选行或已登记金额计算，负差额保留待核对。</p>
        <el-alert v-for="item in (job.summary?.validation?.items || []).filter(i => i.level !== 'row')" :key="item.code" :title="item.message" :type="item.level === 'batch' ? 'error' : 'warning'" :closable="false" show-icon />
        <el-alert v-if="job.summary?.corrected_totals" title="预览金额已更正，处理费差额已按全部明细重算；原文件总额保留。" type="warning" :closable="false" />
        <el-collapse><el-collapse-item title="工作表覆盖与全部异常" name="coverage"><el-table :data="job.summary?.coverage || []"><el-table-column prop="sheet" label="工作表" min-width="150" /><el-table-column prop="kind" label="用途" width="110" /><el-table-column prop="count" label="提取" width="80" /><el-table-column prop="skipped" label="跳过" width="80" /><el-table-column prop="outside" label="范围外" width="90" /><el-table-column prop="reason" label="依据／说明" min-width="200" /></el-table><p>共 {{ job.summary?.validation?.count || 0 }} 项原文件异常；完整清单保留全部来源行。</p><el-button v-if="canExport" :disabled="busy" @click="downloadErrors">下载完整核对清单</el-button></el-collapse-item></el-collapse>
        <details class="file-notes"><summary>登记规则与金额说明</summary><p class="muted">处理费差额＝结算总额−全部订单明细合计−其他费用合计（不含差额本身）；预览金额调整后重算，不按勾选或已登记金额计算。金额按原数字 CNY 登记，显示两位，悬停可查看原精度。订单、预约单、包裹或完整运单唯一匹配后，店铺取自本地订单。</p></details>
      </section>
      <el-collapse v-if="!active && !hasImported && hasMappings">
        <el-collapse-item title="本账单店铺与仓库映射" name="mapping">
          <p class="muted">映射仅影响此账单，不修改档案。</p>
          <div v-for="group in (filePolicy ? ['warehouses'] : ['warehouses', 'stores'])" :key="group">
            <label v-for="item in job.summary?.unresolved?.[group] || []" :key="item.name" class="mapping-row">
              <span>{{ group === 'warehouses' ? '仓库' : '店铺' }}：{{ item.name || '原单未标明（本账单统一）' }} · {{ item.count }} 行</span>
              <el-select v-model="settings[group][item.name]" clearable filterable :disabled="pendingEdit || busy" :aria-label="`映射${group === 'warehouses' ? '仓库' : '店铺'}${item.name}`">
                <el-option v-for="target in mappingOptions(group)" :key="target.id" :value="target.id" :label="`${target.code} · ${target.name}`" />
              </el-select>
            </label>
          </div>
          <el-button :loading="busy" :disabled="pendingEdit" aria-label="应用本账单店铺与仓库映射" @click="reparse">应用映射（不导入）</el-button>
        </el-collapse-item>
      </el-collapse>
      <template v-if="['ready', 'completed', 'failed'].includes(job.status) && job.summary?.country">
        <div class="preview-controls">
          <template v-if="!filePolicy">
          <span>待导入 {{ job.counts?.valid || 0 }} · 待核对 {{ job.counts?.error || 0 }} · 已新增 {{ job.counts?.created || 0 }} · 已存在 {{ job.counts?.existing || 0 }}</span>
          <el-button v-if="job.counts?.error" :disabled="pendingEdit || busy" aria-label="查看待核对区" @click="rowStatus = 'error'; query()">待核对区（{{ job.counts.error }}）</el-button>
          <el-select v-model="rowStatus" clearable :disabled="pendingEdit || busy" placeholder="全部解析结果" aria-label="解析结果筛选" @change="query"><el-option v-for="(label, value) in rowStates" :key="value" :label="label" :value="value" /></el-select>
          </template>
          <el-select v-model="rowKind" clearable :disabled="pendingEdit || busy" placeholder="两类费用" aria-label="原账单费用类型" @change="query"><el-option label="仓库处理费" value="order" /><el-option label="其他处理费" value="other" /></el-select>
          <span v-if="filePolicy" class="muted">选择明细，在右侧核对来源或修正金额</span>
        </div>
        <p v-if="hasImported && job.summary?.actual_v15" class="muted">已办理行保留原记录。未办理的缺仓行可补充收费仓库。</p>
        <p v-else-if="hasImported" class="muted">此账单已有导入结果，预览只读；需要修改时请到处理费草稿中处理。</p>
        <p v-else-if="!filePolicy" class="muted">仅修正本账单的待导入值，不修改原文件。展开行可查看原始值和修改记录。</p>

        <el-table v-if="filePolicy" ref="previewTable" :data="job.results || []" row-key="number" max-height="480" highlight-current-row :current-row-key="focusedRow?.number" aria-label="原账单业务明细" @selection-change="selectedRows = $event" @row-click="focusRow">
          <el-table-column type="selection" width="44" :selectable="row => !busy && !pendingEdit && (canProcessRow(row) || assignable(row))" />
          <el-table-column label="仓库" min-width="110"><template #default="{ row }">{{ archiveLabel('warehouses', row.data.warehouse_id) }}</template></el-table-column>
          <el-table-column label="国家" width="80"><template #default="{ row }">{{ row.data.country || job.summary.country }}</template></el-table-column>
          <el-table-column :label="rowKind === 'order' ? '店铺' : rowKind === 'other' ? '费用名称' : '店铺／费用名称'" min-width="150"><template #default="{ row }">{{ row.data.kind === 'other' ? row.data.fee_item : archiveLabel('stores', row.data.store_id) }}</template></el-table-column>
          <el-table-column v-if="rowKind !== 'other'" label="订单号" min-width="180"><template #default="{ row }">{{ row.data.external_order_id || '—' }}</template></el-table-column>
          <el-table-column v-if="job.summary?.actual_v15" label="归属及标记" min-width="175">
            <template #default="{ row }">{{ methods[row.source.attribution] || '待归属' }}
              <small v-if="crossRows.has(row.number) && !row.source.flags?.includes('cross_warehouse')">跨仓</small>
              <small v-for="flag in row.source.flags" :key="flag">{{ flagText[flag] || flag }}</small>
            </template>
          </el-table-column>
          <el-table-column label="金额（CNY）" min-width="115" align="right"><template #default="{ row }"><span :title="String(row.data.amount ?? '')">{{ money(row.data.amount) }}</span></template></el-table-column>
          <el-table-column label="来源月份" width="105"><template #default="{ row }">{{ row.data.bill_month || job.summary.bill_month }}</template></el-table-column>
          <el-table-column label="状态" min-width="130"><template #default="{ row }">{{ rowStates[row.status] }}<small v-if="row.source.correction">已修正</small><small v-if="row.source.possible_duplicate">疑似重复</small></template></el-table-column>
          <el-table-column label="操作" fixed="right" width="75"><template #default="{ row }"><el-button link type="primary" :disabled="pendingEdit || busy" :aria-label="`核对第${row.number}条`" @click.stop="focusRow(row)">核对</el-button></template></el-table-column>
        </el-table>
        <el-table v-if="!filePolicy" ref="previewTable" :data="job.results || []" row-key="number" max-height="390" aria-label="原账单解析预览" @selection-change="selectedRows = $event" @row-click="focusedRow = $event">
          <el-table-column v-if="editable || filePolicy" type="selection" width="44" :selectable="row => !busy && !editRow && (filePolicy || ['valid', 'error'].includes(row.status))" />
          <el-table-column type="expand"><template #default="{ row }">
            <div class="row-details">
              <p>原始解析值（不随人工修正改变）：{{ archiveLabel('stores', original(row).store_id) }} / {{ archiveLabel('warehouses', original(row).warehouse_id) }}</p>
              <p>平台订单号：{{ original(row).external_order_id || '—' }}；金额：{{ money(original(row).amount ?? row.source.raw_amount) }} {{ original(row).currency }}；费用项目：{{ original(row).fee_item || '—' }}</p>
              <p v-if="row.source.original_order_id">原账单编号：{{ row.source.original_order_id }}；运单号：{{ row.source.tracking_numbers?.join('、') || '未提供' }}</p>
              <p v-if="row.source.settlement_evidence">原币明细：{{ row.source.settlement_evidence.original_amount }} {{ row.source.settlement_evidence.original_currency }}；结算依据：{{ row.source.settlement_evidence.settlement_amount }} {{ row.source.settlement_evidence.settlement_currency }}，不重复登记两种币种。</p>
              <p v-for="candidate in row.source.matching?.candidates || []" :key="candidate.order_id">{{ row.match_status === 'bf_candidate' ? '待确认候选' : '本地订单' }}：{{ candidate.external_order_id }} · {{ archiveLabel('stores', candidate.store_id) }}</p>
              <p>发生日期：{{ row.data.occurred_on || '仅有月份' }}；备注：{{ row.data.note || '—' }}</p>
              <el-button :disabled="busy" @click="loadAudit(row)">查看修改记录</el-button>
              <p v-if="auditRows[row.number]?.length === 0" class="muted">暂无修改记录。</p>
              <div v-for="event in auditRows[row.number] || []" :key="event.id" class="audit-entry">
                <p>{{ event.action === 'restore' ? '恢复原始值' : '编辑' }} · 操作人 #{{ event.actor }} · {{ formatTime(event.at) }} · {{ event.detail.reason || '未填写原因' }}</p>
                <p v-for="field in changedFields(event.detail.before, event.detail.after)" :key="field">{{ fieldLabels[field] || field }}：{{ displayField(field, event.detail.before[field]) }} → {{ displayField(field, event.detail.after[field]) }}</p>
              </div>
            </div>
          </template></el-table-column>
          <el-table-column label="来源" min-width="155"><template #default="{ row }"><el-button link type="primary" @click="focusedRow = row">{{ row.source.sheet }}!{{ row.source.row }}</el-button></template></el-table-column>
          <el-table-column label="类型／费用项目" min-width="170"><template #default="{ row }">{{ row.data.kind === 'order' ? '订单' : '其他' }} · <el-input v-if="editRow?.number === row.number" v-model="editForm.fee_item" aria-label="编辑费用项目" :disabled="busy" maxlength="80" /><template v-else>{{ row.data.fee_item }}</template></template></el-table-column>
          <el-table-column v-if="!filePolicy" label="原店铺／原仓库" min-width="160"><template #default="{ row }">{{ row.source.raw_store || '—' }} / {{ row.source.raw_warehouse || '未标明' }}</template></el-table-column>
          <el-table-column label="系统店铺／系统仓库" min-width="210"><template #default="{ row }">
            <template v-if="editRow?.number === row.number">
              <el-select v-if="row.data.kind === 'order' && !filePolicy" v-model="editForm.store_id" filterable clearable aria-label="编辑系统店铺" :disabled="busy"><el-option v-for="item in mappingOptions('stores')" :key="item.id" :value="item.id" :label="`${item.code} · ${item.name}`" /></el-select>
              <el-select v-model="editForm.warehouse_id" filterable aria-label="编辑系统仓库" :disabled="busy"><el-option v-for="item in mappingOptions('warehouses')" :key="item.id" :value="item.id" :label="`${item.code} · ${item.name}`" /></el-select>
            </template>
            <template v-else>{{ row.data.kind === 'other' ? '国家级费用' : archiveLabel('stores', row.data.store_id) }}<small>{{ archiveLabel('warehouses', row.data.warehouse_id) }}</small></template>
          </template></el-table-column>
          <el-table-column label="平台订单号" min-width="210"><template #default="{ row }"><el-input v-if="editRow?.number === row.number && row.data.kind === 'order'" v-model="editForm.external_order_id" aria-label="编辑平台订单号" :disabled="busy" maxlength="191" /><template v-else>{{ row.data.external_order_id || '—' }}</template></template></el-table-column>
          <el-table-column label="结算金额" min-width="190"><template #default="{ row }"><template v-if="editRow?.number === row.number">
            <el-input v-model="editForm.amount" inputmode="decimal" aria-label="编辑结算金额" :disabled="busy" />
            <el-select v-model="editForm.currency" aria-label="编辑结算币种" :disabled="busy || cnyOriginal"><el-option v-for="currency in options.currencies" :key="currency" :value="currency" :label="currency" /></el-select>
          </template><template v-else>{{ money(row.data.amount) }} {{ row.data.currency }}</template></template></el-table-column>
          <el-table-column label="解析结果／订单关联" min-width="230"><template #default="{ row }">{{ rowStates[row.status] }}<small v-if="row.source.possible_duplicate">疑似重复计费（已保留，未删除）</small><small v-if="row.source.order_unlinked">未关联本地 SaaS 订单，待核对，暂不登记</small><small>{{ matches[row.match_status] || '订单关联待核对' }}<span v-if="row.source.correction"> · 已修正</span></small><small v-if="row.error">{{ row.error }}</small></template></el-table-column>
          <el-table-column v-if="editable" label="操作" fixed="right" width="150"><template #default="{ row }">
            <template v-if="editRow?.number === row.number"><el-button link type="primary" :loading="busy" @click="saveEdit">保存并校验</el-button><el-button link :disabled="busy" @click="cancelEdit">取消</el-button></template>
            <template v-else><el-button link type="primary" :disabled="busy || pendingEdit" @click="startEdit(row)">编辑</el-button><el-button v-if="row.source.correction || row.source.correction_conflict" link :disabled="busy || pendingEdit" @click="restoreRow(row)">恢复原始值</el-button></template>
          </template></el-table-column>
        </el-table>
        <section v-if="editRow && !filePolicy" class="edit-extra" aria-label="本行编辑补充信息">
          <p>正在编辑 {{ editRow.source.sheet }}!{{ editRow.source.row }}；请保存或取消后再翻页、筛选或导入。</p>
          <p v-if="busy" role="status">正在保存并重新检查整份账单，请等待，不要重复提交。</p>
          <label>发生日期<el-date-picker v-model="editForm.occurred_on" type="date" value-format="YYYY-MM-DD" format="YYYY-MM-DD" aria-label="编辑发生日期" :disabled="busy" /></label>
          <label>备注<el-input v-model="editForm.note" aria-label="编辑备注" maxlength="500" :disabled="busy" /></label>
          <label>修改原因{{ reasonRequired ? '（必填）' : '（选填）' }}<el-input v-model="editReason" aria-label="本行修改原因" maxlength="500" :disabled="busy" /></label>
          <p class="muted">{{ cnyOriginal ? '金额最多六位小数，固定使用 CNY；处理费差额随预览金额更正重算。' : '金额最多六位小数；更改币种仅修正登记币种，不自动换算金额。' }}</p>
        </section>
        <section v-if="selectedRows.some(assignable)" class="batch-edit" aria-label="待人工归属">
          <span>待人工归属 · {{ selectedRows.length }} 行 · {{ selectedAmount }} CNY</span>
          <el-select v-model="assignment.method" aria-label="归属方式" @change="assignment.target = null">
            <el-option label="指定店铺" value="store_id" />
            <el-option v-if="selectedRows.length === 1" label="关联正式订单" value="formal" />
            <el-option v-if="selectedRows.every(r => r.source.matching?.status === 'manual_pending')" label="确认手工单，仅国家和仓库" value="country_only" />
          </el-select>
          <el-select v-if="assignment.method === 'store_id'" v-model="assignment.target" filterable aria-label="选择系统店铺">
            <el-option v-for="item in assignmentStores" :key="item.id" :label="item.code" :value="item.id" />
          </el-select>
          <el-input v-if="assignment.method === 'formal'" v-model="assignment.target" placeholder="唯一正式订单号" />
          <el-input v-model="assignment.reason" maxlength="500" placeholder="归属依据（必填）" />
          <el-button :disabled="busy || !selectedRows.every(assignable) || !assignment.reason.trim() || (assignment.method !== 'country_only' && !assignment.target)" @click="assignRows">核对并确认归属</el-button>
        </section>
        <section v-if="editable && selectedRows.length && !editRow && !selectedRows.some(assignable)" class="batch-edit" aria-label="批量修正所选记录">
          <span>已选 {{ selectedRows.length }} 条（仅当前页勾选记录）</span>
          <el-select v-model="batchField" aria-label="批量修改字段" :disabled="busy" @change="batchValue = ''"><el-option v-if="!filePolicy" label="系统店铺" value="store_id" /><el-option label="系统仓库" value="warehouse_id" /><el-option label="费用项目" value="fee_item" /></el-select>
          <el-input v-if="batchField === 'fee_item'" v-model="batchValue" aria-label="批量费用项目" maxlength="80" :disabled="busy" />
          <el-select v-else v-model="batchValue" filterable aria-label="批量目标档案" :disabled="busy"><el-option v-for="item in mappingOptions(batchField === 'store_id' ? 'stores' : 'warehouses')" :key="item.id" :value="item.id" :label="`${item.code} · ${item.name}`" /></el-select>
          <el-input v-model="batchReason" aria-label="批量修改原因" placeholder="修改原因" maxlength="500" :disabled="busy" />
          <el-button type="primary" :loading="busy" @click="saveBatch">应用并校验（不导入）</el-button><el-button :disabled="busy" @click="clearSelection">取消批量修改</el-button>
        </section>
        <div v-if="filePolicy" class="selection-summary"><span>当前页已选 {{ selectedRows.length }} 条 · {{ selectedAmount }} CNY</span><el-button :disabled="busy || pendingEdit" @click="selectPage">选择本页可登记行</el-button><el-button :disabled="busy || pendingEdit || !selectedRows.length" @click="clearSelection">清空选择</el-button></div>
        <el-pagination v-model:current-page="page" :page-size="20" :total="job.count || 0" layout="total, prev, pager, next" :disabled="busy || pendingEdit" @current-change="refresh" />
        <div v-if="!filePolicy" class="preview-controls">
          <el-button v-if="canExport && job.counts?.error" :disabled="busy" @click="downloadErrors">下载待核对清单</el-button>
          <el-checkbox v-if="job.counts?.error && job.counts?.valid" v-model="validOnly" :disabled="busy">仅导入有效记录，待核对行不导入</el-checkbox>
          <el-button v-if="job.counts?.valid" type="primary" :loading="busy" :disabled="pendingEdit || (!filePolicy && Boolean(job.summary.correction_warning)) || !canImport() || (Boolean(job.counts?.error) && !validOnly)" @click="confirmImport">确认导入有效草稿（不登记）</el-button>
        </div>
        <section v-if="filePolicy" class="file-confirmation">
          <el-button v-if="canExport && job.counts?.error" :disabled="busy" @click="downloadErrors">下载待核对清单</el-button>
          <el-checkbox v-model="coverageConfirmed" :disabled="busy || active">已核对仓库、来源月份及全部工作表覆盖</el-checkbox>
          <p v-if="requiresDifference" class="muted">仅登记所选明细，正差额另行复核。</p>
          <el-button :disabled="!canSaveDrafts" :loading="busy" @click="saveSelectedDrafts">保存所选 {{ selectedRows.length }} 行草稿</el-button>
          <el-button type="primary" :disabled="!canConfirmFile" :loading="busy" @click="confirmFile">确认登记所选 {{ selectedRows.length }} 行</el-button>
          <p v-if="blocking">批次存在阻断项，仅可保存有效草稿，不能登记或补差。</p>
        </section>
      </template>
      <p v-if="job.status === 'completed' && !filePolicy" role="status">导入完成。费用仅保存为草稿，请回到列表核对；没有发起付款或修改订单。</p>
      </div>
      <aside v-if="filePolicy" class="row-evidence" aria-label="当前行依据">
        <h3>来源与匹配依据</h3>
        <template v-if="focusedRow">
          <p><strong>{{ focusedRow.source.sheet }} · 第 {{ focusedRow.source.row }} 行</strong></p>
          <dl><dt>原始号码</dt><dd>{{ focusedRow.source.original_order_id || original(focusedRow).external_order_id || '—' }}</dd>
          <dt>原始金额</dt><dd :title="String(focusedRow.source.raw_amount ?? original(focusedRow).amount ?? '')">{{ money(focusedRow.source.raw_amount ?? original(focusedRow).amount) }} CNY</dd>
          <dt>当前金额</dt><dd>{{ money(focusedRow.data.amount) }} CNY</dd>
          <dt>匹配结果</dt><dd>{{ matches[focusedRow.match_status] || '待核对' }}</dd></dl>
          <p v-for="candidate in focusedRow.source.matching?.candidates || []" :key="candidate.order_id">{{ candidate.external_order_id }} · {{ archiveLabel('stores', candidate.store_id) }}</p>
          <el-alert v-if="focusedRow.error" :title="focusedRow.error" type="warning" :closable="false" />
          <p v-if="focusedRow.source.possible_duplicate">疑似重复计费，已保留。</p>
          <form v-if="focusedRow.source.refund_pending && job.status === 'ready' && auth.hasPermission('finance.warehouse_fees.edit') && auth.hasPermission('finance.warehouse_fees.create')" @submit.prevent="bindRefund">
            <h3>关联原费用</h3>
            <label>原费用登记 ID<el-input v-model="refund.parent" inputmode="numeric" /></label>
            <label>仓库退费凭证<el-input v-model="refund.reference" maxlength="191" /></label>
            <label>退费依据<el-input v-model="refund.reason" maxlength="500" /></label>
            <el-button native-type="submit" :disabled="busy || pendingEdit || !refund.reference.trim() || !refund.reason.trim() || !refund.parent">关联并返回待登记</el-button>
          </form>
          <p v-if="focusedRow.source.refund_binding">退费对应原费用 #{{ focusedRow.source.refund_binding.parent_id }} · {{ focusedRow.source.refund_binding.reference }}</p>
          <template v-if="editRow">
            <h3>修正本行</h3>
            <label>仓库<el-select v-model="editForm.warehouse_id" filterable aria-label="编辑系统仓库" :disabled="busy"><el-option v-for="item in mappingOptions('warehouses')" :key="item.id" :value="item.id" :label="`${item.code} · ${item.name}`" /></el-select></label>
            <label v-if="editRow.data.kind === 'order' && !job.summary.actual_v15">订单号<el-input v-model="editForm.external_order_id" aria-label="编辑平台订单号" :disabled="busy" maxlength="191" /></label>
            <label v-else-if="editRow.data.kind === 'other' && !hasImported">费用名称<el-input v-model="editForm.fee_item" aria-label="编辑费用项目" :disabled="busy" maxlength="80" /></label>
            <label v-if="!hasImported">金额（CNY）<el-input v-model="editForm.amount" inputmode="decimal" aria-label="编辑结算金额" :disabled="busy" /></label>
            <label v-if="!hasImported">备注<el-input v-model="editForm.note" aria-label="编辑备注" maxlength="500" :disabled="busy" /></label>
            <label>修改原因{{ reasonRequired ? '（必填）' : '（选填）' }}<el-input v-model="editReason" aria-label="本行修改原因" maxlength="500" :disabled="busy" /></label>
            <p class="muted">金额最多六位小数；修正保留原值，并重算处理费差额。</p>
            <div class="evidence-actions"><el-button type="primary" :loading="busy" @click="saveEdit">保存并校验</el-button><el-button :disabled="busy" @click="cancelEdit">取消</el-button></div>
          </template>
          <div v-else-if="(editable || canFillWarehouse(focusedRow)) && !focusedRow.source.refund_pending && !focusedRow.source.refund_binding" class="evidence-actions"><el-button :disabled="busy || pendingEdit" @click="startEdit(focusedRow)">编辑本行</el-button><el-button v-if="editable && (focusedRow.source.correction || focusedRow.source.correction_conflict)" :disabled="busy || pendingEdit" @click="restoreRow(focusedRow)">恢复原始值</el-button></div>
          <el-button :disabled="busy" @click="loadAudit(focusedRow)">查看更正历史</el-button>
          <p v-if="auditRows[focusedRow.number]?.length === 0" class="muted">暂无更正记录。</p>
          <div v-for="event in auditRows[focusedRow.number] || []" :key="event.id" class="audit-entry"><p>{{ formatTime(event.at) }} · {{ event.detail.reason }}</p><p v-for="field in changedFields(event.detail.before, event.detail.after)" :key="field">{{ fieldLabels[field] || field }}：{{ displayField(field, event.detail.before[field]) }} → {{ displayField(field, event.detail.after[field]) }}</p></div>
        </template>
        <p v-else class="muted">选择一条明细查看原始值和订单匹配依据。</p>
      </aside>
      </div>
    </template>
    <WarehouseBillPlans v-if="auth.hasPermission('finance.warehouse_fees.register') && history.some(f => f.summary?.actual_v15)"
      :files="history" :api="api" :url="BASE" :disabled="busy || active || pendingEdit" @updated="updatePlans" @preview="previewFiles = $event" />
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { ElMessageBox } from 'element-plus';
import { requestApi, downloadApiFile } from '../api/request';
import { useAuthStore } from '../stores/auth';
import WarehouseBillPlans from './WarehouseBillPlans.vue';
import WarehouseBillVersions from './WarehouseBillVersions.vue';
import WarehouseBillFormat from './WarehouseBillFormat.vue';
import { warehouseMoney as money, warehouseMoneyTotal } from '../utils/warehouseMoney';

const props = defineProps({ options: { type: Object, required: true } });
const emit = defineEmits(['imported']);
const BASE = '/api/finance/warehouse-fees/original-bills/';
const auth = useAuthStore();
const states = { superseded:'历史版本（只读）', rejected:'已放弃', review: '候选版待复核', queued: '等待解析', parsing: '正在解析', ready: '解析完成，待核对', import_queued: '等待导入草稿', importing: '正在导入草稿', completed: '草稿导入完成', failed: '未完成，请核对' };
const progressText = computed(() => {
  const progress = job.value?.summary?.progress;
  if (job.value?.status === 'parsing') {
    if (progress?.stage === 'matching') return `正在匹配本地订单并生成预览：${job.value.processed || 0} / ${progress.total} 条`;
    return progress?.sheet ? `正在读取并核对工作表“${progress.sheet}”：已扫描 ${progress.scanned || 0} 行；完成后生成费用明细`
      : '正在读取原文件并核对全部工作表，大文件可能需要数分钟；尚未生成费用明细';
  }
  if (job.value?.status === 'queued') return '等待后台工作队列接收';
  return `已处理 ${job.value?.processed || 0} 行`;
});
const parseDeterminate = computed(() => job.value?.status === 'parsing' && job.value?.summary?.progress?.stage === 'matching' && Number(job.value.summary.progress.total) > 0);
const parsePercentage = computed(() => parseDeterminate.value ? Math.min(100, Math.max(0, Math.floor((Number(job.value.processed) || 0) / Number(job.value.summary.progress.total) * 100))) : 100);
const rowStates = { valid: '可导入', error: '待核对，不导入', created: '已新增草稿', existing: '已存在，跳过' };
const matches = { matched: '已匹配销售订单', unmatched: '未匹配本地订单', ambiguous: '订单匹配有歧义', not_applicable: '国家级费用，无需关联订单' };
Object.assign(matches, { booking_matched: '预约号已通过本地归档匹配订单', booking_order_missing: '预约对应关系已找到，本地销售订单待补齐', reservation_matched: '预约单已通过运单匹配本地订单', missing_order: '本地未找到订单',
  missing_tracking: '预约单缺少完整运单号', tracking_unmatched: '缺少本地物流关联',
  temu_unintegrated: 'Temu待关联', manual_pending: '疑似手工单，待核实', manual_confirmed: '手工单归属已确认',
  bf_candidate: 'BF附加后缀候选，待确认', country_conflict: '订单国家或平台冲突', store_conflict: '所选店铺与订单冲突' });
const fieldLabels = { store_id: '系统店铺', warehouse_id: '系统仓库', external_order_id: '平台订单号', fee_item: '费用项目', amount: '结算金额', currency: '结算币种', occurred_on: '发生日期', note: '备注' };
const sensitiveFields = ['store_id', 'warehouse_id', 'external_order_id', 'amount', 'currency'];
const job = ref(null), busy = ref(false), error = ref(''), history = ref([]), historyId = ref(''), page = ref(1), rowStatus = ref(''), rowKind = ref(''), validOnly = ref(false), uploadPercent = ref(null);
const feedback = ref(''), billInput = ref(null), previewTable = ref(null), editRow = ref(null), editForm = reactive({}), editReason = ref('');
const selectedRows = ref([]), batchField = ref('warehouse_id'), batchValue = ref(''), batchReason = ref(''), auditRows = reactive({});
const incompleteAmounts = computed(() => (job.value?.summary?.validation?.items || []).some(item => item.code === 'incomplete_amounts'));
const filePolicy = computed(() => job.value?.overrides?.registration_mode === 'file_settlement_v2');
const cnyOriginal = computed(() => filePolicy.value || job.value?.overrides?.registration_mode === 'cny_original_v1');
const previewContextVisible = ref(false);
const uploadIntent = ref('parse'), formatStart = ref(false), formatSelection = ref({});
const formatVisible = ref(false), coverageConfirmed = ref(false), focusedRow = ref(null);
const formatEditor = ref(null);
const reviewLabels = {keep:'保留待核', check:'退回查漏', incorrect:'仓库账单错误', add:'凭证补录'};
const blankReview = {decision:'keep', reason:'', kind:'order', warehouse_id:null, reference:'', amount:'', fee_item:'', external_order_id:''};
const reviewForm = reactive({...blankReview});
watch(() => [job.value?.id, job.value?.version], () => Object.assign(reviewForm, blankReview));
async function reviewDifference() {
  const {decision, reason, ...entry} = reviewForm;
  const data = {operation:'review_difference', version:job.value.version, decision, reason:reason.trim()};
  if (decision === 'add') {
    if (entry.kind === 'other') entry.external_order_id = '';
    Object.assign(data, entry);
  }
  const url = BASE + job.value.id + '/';
  await run(async () => {
    await api({method:'post', url, data}); clearSelection(); await readCurrent();
    feedback.value = decision === 'add' ? '已补录待登记明细并重算差额，尚未登记。' : '已保存复核依据，差额单独保留。';
  });
}
const allocationAmounts = reactive({}), allocationReason = ref(''), allocationConfirmed = ref(false);
watch(() => [job.value?.id, job.value?.version], () => { for (const key of Object.keys(allocationAmounts)) delete allocationAmounts[key]; allocationReason.value = ''; allocationConfirmed.value = false; });
const selectedAmount = computed(() => warehouseMoneyTotal(selectedRows.value.map(row => row.data.amount)));
const blocking = computed(() => Boolean(job.value?.summary?.validation?.blocking));
const requiresDifference = computed(() => job.value?.summary?.difference_state === 'confirmation_required');
const canExport = computed(() => auth.hasPermission('finance.warehouse_fees.export'));
const canProcessRow = row => ['valid', 'created'].includes(row.status) || (!job.value?.summary?.actual_v15 && row.status === 'existing');
const selectedValid = computed(() => selectedRows.value.length && selectedRows.value.every(canProcessRow));
const canConfirmFile = computed(() => filePolicy.value && ['ready','completed'].includes(job.value?.status) && !busy.value && !pendingEdit.value && !blocking.value && coverageConfirmed.value && selectedValid.value && auth.hasPermission('finance.warehouse_fees.register'));
const canSaveDrafts = computed(() => filePolicy.value && ['ready','completed'].includes(job.value?.status) && !busy.value && !pendingEdit.value && selectedValid.value && !job.value?.summary?.correction_warning && canImport());
const settings = reactive({ country: '', bill_month: '', currency: '', order_warehouse:false, warehouses: {}, stores: {}, format_config: null, format_rule_id: null, format_rule_version:null, warehouse_id: null });
const active = computed(() => ['queued', 'parsing', 'import_queued', 'importing'].includes(job.value?.status));
const hasImported = computed(() => Boolean(job.value?.counts?.created || job.value?.counts?.existing));
const hasMappings = computed(() => (filePolicy.value ? ['warehouses'] : ['warehouses', 'stores']).some(group => job.value?.summary?.unresolved?.[group]?.length));
const canImport = () => auth.hasPermission('finance.warehouse_fees.import');
const canSettle = () => canImport() && auth.hasPermission('finance.warehouse_fees.register') && auth.hasPermission('finance.warehouse_fees.edit');
const editable = computed(() => job.value?.status === 'ready' && !hasImported.value && canImport() && auth.hasPermission('finance.warehouse_fees.edit'));
const editChanges = computed(() => editRow.value ? Object.fromEntries(Object.keys(fieldLabels)
  .filter(key => (editForm[key] || null) !== (editRow.value.data[key] || null)).map(key => [key, key === 'occurred_on' ? editForm[key] || null : editForm[key]])) : {});
const reasonRequired = computed(() => sensitiveFields.some(key => key in editChanges.value));
const pendingEdit = computed(() => Boolean(editRow.value || (selectedRows.value.length && (batchValue.value !== '' || batchReason.value))));
const dirty = computed(() => Boolean(formatEditor.value?.dirty || Object.keys(editChanges.value).length || editReason.value || (selectedRows.value.length && (batchValue.value !== '' || batchReason.value))));
let timer, disposed = false, requestId = 0;
const formatTime = value => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
const original = row => row.source.original_data || row.data;
const changedFields = (before, after) => Object.keys(fieldLabels).filter(field => before?.[field] !== after?.[field]);
function archiveLabel(group, id) {
  const item = props.options[group]?.find(x => x.id === id);
  return item ? `${item.code} · ${item.name}` : id ? `档案 #${id}` : '未匹配';
}
function displayField(field, value) {
  if (field === 'amount') return money(value);
  if (field === 'store_id' || field === 'warehouse_id') return archiveLabel(field === 'store_id' ? 'stores' : 'warehouses', value);
  return value ?? '—';
}
const methods = { matched:'正式订单', booking_matched:'预约关联', reservation_matched:'运单关联', default:'Temu 默认', manual_store:'人工店铺', manual_country:'手工单', manual_formal:'人工关联', warehouse:'其他费' };
const previewFiles = ref([]);
const crossRows = computed(() => new Set(previewFiles.value.find(f =>
  f.id === job.value?.id && f.version === job.value?.version)?.cross_rows || []));
const flagText = { return_received:'回仓已收货', return_review:'回仓待复核', return_pending:'待回仓', cancelled:'已取消', refund:'退款', return:'退货', cross_warehouse:'跨仓', default:'默认归属', manual:'人工归属', unlinked:'尚未关联' };
const assignment = reactive({ method:'store_id', target:null, reason:'' });
function assignable(row) {
  return row.status === 'error' && row.source?.actual_v15 && row.source.attribution === 'pending' && auth.hasPermission('finance.warehouse_fees.edit');
}
watch(selectedRows, () => Object.assign(assignment, {method:'store_id',target:null,reason:''}));
const assignmentStores = computed(() => props.options.stores.filter(s => s.status === 'active' &&
  selectedRows.value.every(r => r.data.country === s.country && (!r.source.platform || r.source.platform === s.platform))));
async function assignRows() {
  const key = assignment.method;
  const target = key === 'country_only' ? true : assignment.target;
  const data = { operation:'assign', version:job.value.version, rows:selectedRows.value.map(r => r.number), reason:assignment.reason.trim(), [key]:target };
  const label = key === 'country_only' ? '已确认手工单，仅国家和仓库' : key === 'store_id' ? archiveLabel('stores',target) : target;
  const url = BASE + job.value.id + '/';
  try { await ElMessageBox.confirm(`将 ${data.rows.length} 行、${selectedAmount.value} CNY 归属至 ${label}。仅更新归属，不登记。`, '确认人工归属'); } catch { return; }
  await run(async () => {
    await api({method:'post', url, data}); clearSelection(); await readCurrent();
    feedback.value = '已更新归属，请另行核对登记。';
  });
}
function clearSelection() {
  selectedRows.value = []; batchValue.value = ''; batchReason.value = '';
  previewTable.value?.clearSelection?.();
}
function selectPage() {
  if (busy.value || pendingEdit.value) return;
  for (const row of job.value?.results || []) if (canProcessRow(row)) previewTable.value?.toggleRowSelection(row, true);
}
function canFillWarehouse(row) {
  return job.value?.status === 'ready' && job.value.summary?.actual_v15 && row?.status === 'error' && !row.fee_id &&
    !row.data.warehouse_id && canImport() && auth.hasPermission('finance.warehouse_fees.edit');
}
function cancelEdit() { if (!busy.value) { editRow.value = null; editReason.value = ''; } }
function startEdit(row) {
  if ((!editable.value && !canFillWarehouse(row)) || busy.value || pendingEdit.value || !['valid', 'error'].includes(row.status)) return;
  clearSelection(); focusedRow.value = row; editRow.value = JSON.parse(JSON.stringify(row)); editReason.value = ''; error.value = ''; feedback.value = '';
  for (const key of Object.keys(fieldLabels)) editForm[key] = row.data[key] ?? (['store_id', 'warehouse_id', 'occurred_on'].includes(key) ? null : '');
}
async function saveCorrections(rows, reason, operation = 'edit') {
  await run(async () => {
    const saved = await api({ method: 'post', url: BASE + job.value.id + '/', timeout: 120000,
      data: { operation, version: job.value.version, rows, reason } });
    job.value = { ...job.value, ...saved }; editRow.value = null; editReason.value = ''; clearSelection();
    for (const key of Object.keys(auditRows)) delete auditRows[key];
    validOnly.value = false; feedback.value = '修正已保存并重新校验，未导入、未登记。';
    try { await readCurrent(); } catch (e) { throw new Error(`修正已保存，但预览刷新失败：${e.message}。请刷新状态，不要重复提交。`); }
  });
}
async function saveEdit() {
  if ((!editable.value && !canFillWarehouse(editRow.value)) || busy.value || !editRow.value) return;
  if (!Object.keys(editChanges.value).length) { cancelEdit(); return; }
  if (reasonRequired.value && !editReason.value.trim()) { error.value = '修改金额、币种或归属时，请填写修改原因。'; return; }
  await saveCorrections([{ number: editRow.value.number, changes: editChanges.value }], editReason.value.trim());
}
async function saveBatch() {
  if (!editable.value || busy.value || editRow.value || !selectedRows.value.length) return;
  if (!['store_id', 'warehouse_id', 'fee_item'].includes(batchField.value)) return;
  if (!batchValue.value || !batchReason.value.trim()) { error.value = '请选择批量目标并填写修改原因。'; return; }
  if (batchField.value === 'store_id' && selectedRows.value.some(row => row.data.kind !== 'order')) { error.value = '国家级其他费用不能设置店铺，请仅选择订单处理费。'; return; }
  try { await ElMessageBox.confirm(`仅修改明确勾选的${selectedRows.value.length}条记录的${fieldLabels[batchField.value]}，不会导入。`, '批量修正预览'); } catch { return; }
  await saveCorrections(selectedRows.value.map(row => ({ number: row.number, changes: { [batchField.value]: batchValue.value } })), batchReason.value.trim());
}
async function restoreRow(row) {
  if (!editable.value || busy.value || pendingEdit.value) return;
  let reason;
  try { reason = (await ElMessageBox.prompt('填写恢复原因；仅恢复本行原始解析值并重新校验。', '恢复原始值', { inputValidator: value => Boolean(value?.trim()) || '请填写原因' })).value; } catch { return; }
  await saveCorrections([{ number: row.number }], reason.trim(), 'restore');
}
async function loadAudit(row) {
  await run(async () => { auditRows[row.number] = (await api({ url: BASE + job.value.id + '/', params: { audit_row: row.number } })).results; });
}
async function canLeave() {
  if (busy.value) return false;
  if ((formatVisible.value || formatStart.value) && formatEditor.value && !await formatEditor.value.canLeave()) return false;
  if (!formatVisible.value && dirty.value) {
    try { await ElMessageBox.confirm('本账单有未保存的修正，是否放弃修改？已保存修正不受影响。', '未保存的修改'); } catch { return false; }
  }
  cancelEdit(); clearSelection(); return true;
}
async function closeFormat() { if (!busy.value && (!formatEditor.value?.canLeave || await formatEditor.value.canLeave())) { formatVisible.value = false; formatStart.value = false; } }
async function chooseFormatFile() { if (!active.value && await canLeave()) chooseFile('format'); }
function beforeUnload(event) { if (dirty.value) { event.preventDefault(); event.returnValue = ''; } }
defineExpose({ canLeave });
async function api(config) {
  const result = await requestApi({ timeout: 30000, ...config, noMockFallback: true });
  if (!result.success) throw new Error(result.message || '操作失败，请重新核对。');
  return result.data;
}
async function run(task) {
  if (busy.value || !canImport()) return;
  busy.value = true; error.value = '';
  try { await task(); } catch (e) { error.value = e.message || '操作未完成，请刷新核对。'; }
  finally { busy.value = false; uploadPercent.value = null; schedule(); }
}
function schedule() {
  clearTimeout(timer);
  if (!disposed && active.value) timer = setTimeout(refresh, 2500);
}
function setSettings(value = {}) {
  Object.assign(settings, { order_warehouse:Boolean(value.order_warehouse), country: value.country || '', bill_month: value.bill_month || '', currency: value.currency || '', warehouses: { ...value.warehouses }, stores: { ...value.stores }, format_config:value.format_config || null, format_rule_id:value.format_rule_id || null, format_rule_version:value.format_rule_version || null, warehouse_id:value.warehouse_id || null });
}
function supplied() {
  return { ...(filePolicy.value ? { actual_v15:true } : {}), ...Object.fromEntries(['order_warehouse', 'country', 'bill_month', 'currency', 'format_config', 'format_rule_id', 'format_rule_version', 'warehouse_id'].filter(k => settings[k]).map(k => [k, settings[k]])),
    warehouses: Object.fromEntries(Object.entries(settings.warehouses).filter(([, v]) => v)), stores: Object.fromEntries(Object.entries(settings.stores).filter(([, v]) => v)) };
}
function mappingOptions(group) { return (props.options[group] || []).filter(x => !job.value?.summary?.country || x.country === job.value.summary.country); }
async function loadHistory() { history.value = (await api({ url: BASE })).results; }
async function updatePlans() {
  if (pendingEdit.value) return;
  clearSelection(); coverageConfirmed.value = false;
  await run(async () => { await loadHistory(); await readCurrent(); emit('imported'); });
}
async function readCurrent() {
  if (!job.value) return;
  const id = job.value.id, sequence = ++requestId;
  const result = await api({ url: BASE + id + '/', params: { page: page.value, page_size: 20, status: rowStatus.value, kind: rowKind.value } });
  if (disposed || sequence !== requestId || job.value.id !== id) return;
  const finished = result.status === 'completed' && job.value.status !== 'completed';
  job.value = result;
  focusedRow.value = result.results?.find(row => row.number === focusedRow.value?.number) || result.results?.find(row => row.status === 'error') || result.results?.[0] || null;
  history.value = history.value.map(item => item.id === result.id ? { ...item, status: result.status, version:result.version, summary:result.summary } : item);
  if (finished) emit('imported');
}
async function refresh() { if (!pendingEdit.value) { clearSelection(); await run(readCurrent); } }
async function query() { if (pendingEdit.value) return; page.value = 1; await refresh(); }
const previousUpload = ref('');
const refund = reactive({parent:'',reference:'',reason:''});
watch(focusedRow, () => Object.assign(refund, {parent:'',reference:'',reason:''}));
async function bindRefund() {
  const data = {operation:'bind_refund', version:job.value.version, number:focusedRow.value.number,
    parent_id:Number(refund.parent), reference:refund.reference.trim(), reason:refund.reason.trim()};
  await run(async () => {
    await api({method:'post',url:BASE + job.value.id + '/',data});
    clearSelection(); coverageConfirmed.value = false; await readCurrent();
    feedback.value = '退费已关联，未登记。';
  });
}
const uploads = ref([]);
async function upload(event) {
  const files = Array.from(event.target.files || []);
  if (files.length > 1) {
    if (busy.value || active.value || pendingEdit.value || !canImport()) return;
    if (uploadIntent.value !== 'parse' || previousUpload.value) {
      error.value = '更新历史版本或配置格式时请只选择一份文件。'; return;
    }
    uploads.value = files.map(file => ({name:file.name}));
    await run(async () => {
      for (const [i, file] of files.entries()) {
        const item = uploads.value[i];
        if (!file.name.toLowerCase().endsWith('.xlsx') || file.size > 128 * 1024 * 1024) {
          item.error = '仅支持 128MB 以内的 XLSX'; continue;
        }
        try { item.id = (await sendFile(file)).id; }
        catch (e) { item.error = e.message || '上传失败，请单独重试'; }
      }
      await loadHistory();
    });
    event.target.value = '';
    return;
  }
  uploads.value = [];
  const file = files[0];
  if (!file || busy.value || active.value || pendingEdit.value || !canImport()) return;
  if (!file.name.toLowerCase().endsWith('.xlsx') || file.size > 128 * 1024 * 1024) { error.value = '请选择不超过128MB的原始xlsx账单。'; return; }
  await run(async () => {
    previewContextVisible.value = false;
    job.value = await sendFile(file);
    previousUpload.value = ''; coverageConfirmed.value = false; formatVisible.value = false; focusedRow.value = null;
    historyId.value = job.value.id; page.value = 1; rowStatus.value = ''; rowKind.value = ''; validOnly.value = false;
    setSettings(job.value.overrides);
    await readCurrent(); await loadHistory();
    if (!active.value && !hasImported.value && job.value.status === 'ready') {
      job.value = {...job.value, summary:{...job.value.summary, awaiting_parse:true}, overrides:{...job.value.overrides, order_warehouse:true, country:'', bill_month:''}};
      setSettings(job.value.overrides);
    }
    formatStart.value = false;
    formatVisible.value = uploadIntent.value === 'format' && filePolicy.value && !active.value && !hasImported.value;
  });
  event.target.value = '';
}
function sendFile(file) {
  const data = new FormData(); data.append('file', file); data.append('defer_parse', 'true'); data.append('options', JSON.stringify({ registration_mode: 'file_settlement_v2', saved_rules_only: true, order_warehouse:true, actual_v15:true, ...(previousUpload.value && uploadIntent.value !== 'format' ? {previous_upload:previousUpload.value} : {}) }));
  uploadPercent.value = 0;
  return api({ method: 'post', url: BASE, data, timeout: 300000, onUploadProgress: p => { if (p.total) uploadPercent.value = Math.round(p.loaded / p.total * 100); } });
}
function focusRow(row) { if (!busy.value && !pendingEdit.value) focusedRow.value = row; }
function chooseFile(intent = 'parse') { uploadIntent.value = intent; billInput.value?.click(); }
async function changeFile() {
  if (active.value || !await canLeave()) return;
  ++requestId; clearTimeout(timer); formatStart.value = false; formatVisible.value = false; formatSelection.value = {}; job.value = null; focusedRow.value = null; historyId.value = ''; error.value = ''; feedback.value = '';
}
async function selectHistory(id) {
  if (pendingEdit.value) return;

  await run(async () => {
    coverageConfirmed.value = false; formatVisible.value = false; previewContextVisible.value = false; focusedRow.value = null;
    ++requestId; job.value = { id }; page.value = 1; validOnly.value = false; rowStatus.value = ''; rowKind.value = '';
    clearSelection(); for (const key of Object.keys(auditRows)) delete auditRows[key];
    feedback.value = ''; await readCurrent(); setSettings(job.value.overrides);
  });
}
async function decideRevision(data) {
  await run(async () => {
    await api({ method: 'post', url: BASE + job.value.id + '/', data });
    clearSelection(); coverageConfirmed.value = false; page.value = 1;
    await readCurrent(); setSettings(job.value.overrides);
    feedback.value = data.operation === 'adopt_revision' ? '已采用新版，尚未登记。' : '已保留原版。';
  });
}
async function beginPreview() {
  if (!previewContextVisible.value) { previewContextVisible.value = true; return; }
  await reparse();
}
async function reparse() {
  if (!job.value || active.value || (hasImported.value && !job.value.summary?.actual_v15) || pendingEdit.value) return;
  if (filePolicy.value && !previewContextVisible.value) { previewContextVisible.value = true; return; }
  if (settings.order_warehouse && (!settings.country || !settings.bill_month)) { error.value = '请先填写国家和账单月份。'; return; }
  await run(async () => {
    job.value = await api({ method: 'post', url: BASE + job.value.id + '/', data: { operation: 'parse', version: job.value.version, options: supplied() } });
    page.value = 1; validOnly.value = false; rowStatus.value = ''; await readCurrent();
  });
}
async function confirmImport() {
  if (busy.value || !job.value || active.value || pendingEdit.value || (!filePolicy.value && job.value.summary?.correction_warning) || !canImport() || !job.value.counts?.valid || (job.value.counts?.error && !validOnly.value)) return;
  try { await ElMessageBox.confirm(`将${job.value.counts.valid}条有效记录导入为草稿，待核对行不导入。不会确认登记或付款。`, '确认导入费用草稿'); } catch { return; }
  await run(async () => { job.value = await api({ method: 'post', url: BASE + job.value.id + '/', data: { operation: 'import', version: job.value.version, valid_only: validOnly.value } }); await readCurrent(); });
}
async function applyFormat(options) {
  if (busy.value || active.value || hasImported.value || pendingEdit.value) return;
  await run(async () => {
    job.value = await api({ method:'post', url:BASE + job.value.id + '/', data:{ operation:'parse', version:job.value.version, options: filePolicy.value ? { ...options, actual_v15:true } : options } });
    setSettings(job.value.overrides);
    coverageConfirmed.value = false; formatVisible.value = false; page.value = 1; await readCurrent();
  });
}
async function confirmFile() {
  if (!canConfirmFile.value) return;
  const numbers = selectedRows.value.map(r => r.number);
  try { await ElMessageBox.confirm(`仅登记所选 ${numbers.length} 行${requiresDifference.value ? '，正差额另行复核' : ''}。不会登记未选择行，也不会发起付款。`, '确认原文件费用'); } catch { return; }
  await run(async () => {
    job.value = { ...job.value, ...await api({ method:'post', url:BASE + job.value.id + '/', data:{ operation:'register', version:job.value.version, rows:numbers, coverage_confirmed:coverageConfirmed.value } }) };
    clearSelection(); await readCurrent(); emit('imported'); feedback.value = '所选明细已登记，未生成补差。';
  });
}
async function confirmAllocation() {
  if (!allocationConfirmed.value || !allocationReason.value.trim() || !auth.hasPermission('finance.warehouse_fees.register') || busy.value || active.value || pendingEdit.value) return;
  const allocations = (job.value.summary.warehouse_ids || []).filter(id => String(allocationAmounts[id] || '').trim() && Number(allocationAmounts[id]) !== 0).map(id => ({ warehouse_id:id, amount:String(allocationAmounts[id]).trim() }));
  try { await ElMessageBox.confirm(`将登记整单处理费差额 ${job.value.summary.processing_difference} CNY，请确认仓库分配和依据。`, '独立确认处理费差额'); } catch { return; }
  await run(async () => {
    await api({ method:'post', url:BASE + job.value.id + '/', data:{ operation:'allocate_difference', version:job.value.version, allocations, reason:allocationReason.value, coverage_confirmed:true, difference_confirmed:true } });
    allocationConfirmed.value = false; await readCurrent(); emit('imported'); feedback.value = '处理费差额已单独登记。';
  });
}
async function saveSelectedDrafts() {
  if (!canSaveDrafts.value) return;
  const numbers = selectedRows.value.map(row => row.number);
  try { await ElMessageBox.confirm(`仅保存所选 ${numbers.length} 行、${selectedAmount.value} CNY 为草稿，不确认登记，也不生成补差。`, '保存所选草稿'); } catch { return; }
  await run(async () => {
    job.value = { ...job.value, ...await api({ method:'post', url:BASE + job.value.id + '/', data:{ operation:'save_drafts', version:job.value.version, rows:numbers } }) };
    clearSelection(); await readCurrent(); emit('imported'); feedback.value = '所选行已保存为草稿，未登记、未生成补差。';
  });
}
async function confirmSettlement() {
  if (filePolicy.value || busy.value || active.value || pendingEdit.value || !canSettle() || !job.value?.summary?.settlement?.valid) return;
  const invoice = job.value.summary.settlement;
  try { await ElMessageBox.confirm(`按业务结算清单登记 ${invoice.total} ${invoice.currency}。已登记明细不重复计费，未分配金额和正负差额进入仓库其他处理费，无法确定仓库时保留待分配。不发起付款。`, '确认结算登记'); } catch { return; }
  await run(async () => {
    job.value = await api({ method: 'post', url: BASE + job.value.id + '/', data: { operation: 'settle', version: job.value.version } });
    await readCurrent(); emit('imported'); feedback.value = '已按结算清单核对登记，差额已同步重算。';
  });
}
async function downloadErrors() { if (!canExport.value) return; await run(async () => { const result = await downloadApiFile(BASE + job.value.id + '/errors/', '原账单待核对清单.csv'); if (result?.success === false) throw new Error(result.message); }); }
onMounted(() => { window.addEventListener('beforeunload', beforeUnload); run(loadHistory); });
onUnmounted(() => { disposed = true; ++requestId; clearTimeout(timer); window.removeEventListener('beforeunload', beforeUnload); });
</script>

<style scoped>
.warehouse-bill-workspace { container-type:inline-size; }
.parse-progress { margin:12px 0; }
.parse-progress p { margin:8px 0; }
.bill-context-form { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(100%, 220px), 1fr)); max-width:456px; gap:0 16px; }
.bill-context-form :deep(.el-select), .bill-context-form :deep(.el-date-editor.el-input) { width:100%; }
.c-workbench { display:grid; grid-template-columns:140px minmax(0,1fr) 280px; gap:16px; }
.bill-file-input { display:none; }
.file-chooser { max-width:900px; margin:32px auto; padding:32px; border:1px solid #d8e1ec; border-radius:8px; }
.file-chooser h2, .format-workspace h2 { margin:0 0 16px; font-size:20px; }
.file-chooser p { line-height:1.8; }
.history-label { display:flex; flex-direction:column; gap:8px; max-width:520px; margin-top:24px; }
.workbench-toolbar { display:flex; justify-content:space-between; align-items:center; gap:12px; }
.c-workbench { margin-top:20px; align-items:start; }
.c-workbench .preview-main { border:1px solid #d8e1ec; border-radius:8px; padding:16px; }
.review-queue h3, .row-evidence h3 { font-size:16px; margin:0 0 8px; }
.row-evidence label { display:flex; flex-direction:column; gap:6px; margin:12px 0; }
.row-evidence dt { color:#465971; margin-top:12px; }
.row-evidence dd { margin:4px 0 0; }
.evidence-actions { display:flex; flex-wrap:wrap; gap:8px; margin:16px 0; }
.evidence-actions .el-button { margin:0; }
.preview-main, .row-evidence { min-width:0; }
.review-queue { display:flex; flex-direction:column; gap:10px; }
.review-queue .el-button { margin:0; }
.row-evidence { border:1px solid #d8e1ec; border-radius:8px; padding:12px; overflow-wrap:anywhere; max-height:calc(100vh - 160px); overflow:auto; }
.file-contract { padding:0; }
.file-contract > p { margin:8px 0; }
.file-notes { margin:8px 0; color:#465971; }
.file-notes summary { cursor:pointer; }
.file-formula { display:flex; flex-wrap:wrap; align-items:center; gap:16px; margin:16px 0; font-variant-numeric:tabular-nums; }
.file-formula strong { font-size:18px; }
.file-confirmation { display:flex; flex-wrap:wrap; align-items:center; gap:12px; padding:16px 0; }
.selection-summary { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:12px; }
.file-confirmation .el-checkbox { white-space:normal; height:auto; }
@container(max-width:1100px) { .c-workbench { grid-template-columns:120px minmax(0,1fr); } .row-evidence { grid-column:1/-1; max-height:none; } }
@container(max-width:660px) { .c-workbench { grid-template-columns:minmax(0,1fr); } .review-queue { flex-direction:row; overflow:auto; } .review-queue .el-button { flex-shrink:0; } .review-queue h3 { display:none; } .file-chooser { margin:16px 0; padding:16px; } }
@media(max-width:700px) { .file-chooser { margin:16px 0; padding:16px; } .row-evidence { max-height:none; } .review-queue h3 { display:none; } .c-workbench { grid-template-columns:minmax(0,1fr); } .review-queue { flex-direction:row; overflow:auto; } .review-queue .el-button { flex-shrink:0; } }
.muted, small { color: #465971; line-height: 1.65; }
small { display: block; }
.upload-line, .preview-controls, .job-state { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin: 16px 0; }
.upload-line label { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.upload-line input { max-width: 320px; }
.upload-line > .el-select { width: 350px; }
.preview-controls > .el-select { width: 185px; }
.mapping-row { display: grid; grid-template-columns: minmax(180px, 1fr) minmax(220px, 1fr); gap: 12px; align-items: center; margin: 12px 0; }
.row-details { padding: 12px 24px; color: #263b54; overflow-wrap: anywhere; }
.audit-entry { border-top: 1px solid #d8e1ec; margin-top: 12px; padding-top: 8px; }
.edit-extra, .batch-edit { padding: 12px; margin: 12px 0; background: #f5f8fc; border: 1px solid #d8e1ec; border-radius: 6px; }
.edit-extra label { display: inline-flex; flex-direction: column; gap: 6px; margin: 0 12px 12px 0; width: min(290px, 100%); color: #263b54; }
.edit-extra :deep(.el-date-editor) { width: 100%; }
.batch-edit { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.batch-edit > .el-select, .batch-edit > .el-input { width: 200px; }
:deep(.el-table .el-select), :deep(.el-table .el-input) { width: 100%; margin: 3px 0; }
.el-pagination { margin: 16px 0; flex-wrap: wrap; }
@media (max-width: 700px) { .mapping-row { grid-template-columns: 1fr; } .upload-line > .el-select { width: 100%; } }
</style>
