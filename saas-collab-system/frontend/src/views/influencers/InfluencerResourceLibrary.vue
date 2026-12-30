<template>
  <section class="resource-library">
    <div class="metrics">
      <div><span>达人档案</span><strong>{{ displayValue(total) }}</strong><small>当前租户</small></div>
      <div><span>启用档案</span><strong>{{ displayValue(activeCount) }}</strong><small>当前页 · 含身份待补全</small></div>
      <div><span>合作中</span><strong>{{ displayValue(cooperatingCount) }}</strong><small>当前页</small></div>
      <div><span>黑名单</span><strong>{{ displayValue(blacklistedCount) }}</strong><small>当前页</small></div>
    </div>

    <el-card class="workspace-card" shadow="never">
      <div class="toolbar">
        <el-input v-model="filters.search" clearable placeholder="搜索昵称 ID、账号昵称、数字 ID 或达人备注" @keyup.enter="applyFilters" />
        <el-input v-model="filters.profile_notes" clearable placeholder="达人备注（模糊搜索）" aria-label="达人备注搜索" @keyup.enter="applyFilters" />
        <el-select v-model="contactChannel" clearable placeholder="联系方式渠道"><el-option v-for="(label, channel) in INFLUENCER_CONTACT_CHANNEL_LABELS" :key="channel" :label="label" :value="channel" /></el-select>
        <el-input v-model="contactValue" clearable placeholder="精确搜索联系方式" @keyup.enter="applyContactSearch" />
        <el-button @click="applyContactSearch">搜索联系方式</el-button>
        <el-select v-model="filters.platform" clearable placeholder="全部平台"><el-option v-for="(label, value) in INFLUENCER_PLATFORM_LABELS" :key="value" :label="label" :value="value" /></el-select>
        <el-select v-model="filters.status" clearable placeholder="全部状态"><el-option label="启用（含身份待补全）" value="active" /><el-option label="停用" value="inactive" /></el-select>
        <el-select v-model="filters.cooperation_status" clearable placeholder="合作分层"><el-option v-for="(label, value) in INFLUENCER_COOPERATION_STATUS_LABELS" :key="value" :label="label" :value="value" /></el-select>
        <el-select v-model="filters.level" clearable placeholder="等级"><el-option v-for="level in ['S', 'A', 'B', 'C', 'D', 'E']" :key="level" :label="`${level} 级`" :value="level" /></el-select>
        <el-input v-model="filters.market" clearable placeholder="市场" />
        <el-input v-model="filters.tier" clearable placeholder="层级" />
        <el-select v-model="filters.is_blacklisted" clearable placeholder="黑名单"><el-option label="未拉黑" value="false" /><el-option label="已拉黑" value="true" /></el-select>
        <el-select v-model="filters.ordering" placeholder="排序"><el-option label="最近更新" value="-updated_at" /><el-option label="平均播放从高到低" value="-profile__average_video_views" /><el-option label="平均播放从低到高" value="profile__average_video_views" /><el-option label="历史 GMV 从高到低" value="-profile__historical_gmv" /><el-option label="历史 GMV 从低到高" value="profile__historical_gmv" /><el-option label="粉丝数从高到低" value="-follower_count" /><el-option label="名称正序" value="name" /></el-select>
        <el-button type="primary" @click="applyFilters">查询</el-button>
        <el-checkbox v-model="deletedOnly" @change="applyFilters">只看已删除档案</el-checkbox>
        <el-button @click="resetFilters">重置</el-button>
        <el-button :loading="loading" @click="load">刷新</el-button>
        <el-button type="primary" :disabled="!canManage" @click="openCreate">新建达人</el-button>
      </div>

      <el-alert v-if="listError" type="error" :title="listError" show-icon :closable="false" class="list-error" />
      <el-alert v-if="incompleteIdentityCount" type="warning" :title="`当前页有 ${incompleteIdentityCount} 条档案缺少昵称 ID 和平台数字 ID。待核验的达人昵称 ID 来自历史名称，不代表平台身份已确认。`" show-icon :closable="false" class="list-error" />
      <el-table v-loading="loading" :data="rows" :empty-text="listError ? '达人档案加载失败，请重试' : '暂无达人档案'" @row-click="openDetail">
        <el-table-column label="昵称 ID / 账号昵称" min-width="246" fixed="left">
          <template #default="{ row }">
            <div style="display:flex;align-items:flex-start;gap:10px">
              <span v-if="String(row.platform || '').toLowerCase() === 'tiktok'" :style="creatorAvatarFrameStyle" aria-label="达人头像">
                <span aria-hidden="true">{{ creatorAvatarInitial(row) }}</span>
                <img v-if="creatorAvatarUrl(row)" :key="creatorAvatarUrl(row)" :src="creatorAvatarUrl(row)" :style="creatorAvatarImageStyle" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="hideCreatorAvatar">
              </span>
              <div style="min-width:0;flex:1">
                <b>{{ hasPlatformIdentity(row) ? influencerDisplayName(row) : historicalNickname(row) }}</b><small>账号昵称：{{ accountNickname(row) }}</small><small v-if="!hasPlatformIdentity(row)">档案编码：{{ displayValue(row.code) }}</small><small v-if="sameNicknameFields(row)" class="muted">与昵称 ID 相同，待核实</small><small>{{ profileValue(row, 'external_influencer_id') }}</small><div class="platform-tags"><el-tag v-for="platform in registeredPlatforms(row)" :key="platform" size="small" effect="plain">{{ platformLabel(platform) }}</el-tag></div>
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="历史表现" width="118">
          <template #default="{ row }">
            <span v-if="historyBadge(row)" class="history-badge" :class="{ ordered: historyBadge(row) === '历史出单' }">{{ historyBadge(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="账号数据更新（北京）" width="164">
          <template #default="{ row }">
            <template v-if="row.account_fetched_at">
              <time :datetime="row.account_fetched_at">{{ accountTime(row.account_fetched_at) }}</time>
            </template>
            <small v-else>暂无同步时间</small>
          </template>
        </el-table-column>
        <el-table-column label="等级 / 粉丝" min-width="120"><template #default="{ row }"><b>{{ profileValue(row, 'level') }}</b><small>{{ formatCount(row.follower_count) }} 粉丝 · {{ profileValue(row, 'tier') }}</small></template></el-table-column>
        <el-table-column label="平均播放" min-width="105"><template #default="{ row }">{{ formatCount(row.profile?.average_video_views) }}</template></el-table-column>
        <el-table-column label="市场 / 赛道" min-width="145"><template #default="{ row }"><b>{{ profileValue(row, 'market') }}</b><small>{{ displayValue(row.category) }}</small></template></el-table-column>
        <el-table-column label="首次合作" min-width="115"><template #default="{ row }">{{ formatDate(row.profile?.first_cooperation_at) }}</template></el-table-column>
        <el-table-column label="合作表现" min-width="125"><template #default="{ row }"><b>{{ formatCount(row.profile?.cooperation_count) }} 次合作</b><small>{{ formatCount(row.profile?.fulfilled_cooperation_count) }} 次履约</small></template></el-table-column>
        <el-table-column label="历史 GMV" min-width="145">
          <template #default="{ row }">
            <b>{{ archiveMoney(row) }}</b>
            <small>{{ formatCount(row.archive_gmv?.orders ?? row.profile?.historical_orders) }} 个订单{{ row.archive_gmv ? ' · 联盟净额' : '' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="履约率" min-width="95"><template #default="{ row }">{{ formatRate(row.profile?.fulfillment_rate) }}</template></el-table-column>
        <el-table-column label="合作状态" width="110"><template #default="{ row }"><el-tag size="small" :type="cooperationTag(row.cooperation_status)">{{ cooperationLabel(row.cooperation_status) }}</el-tag></template></el-table-column>
        <el-table-column label="档案状态" min-width="155"><template #default="{ row }"><el-tag size="small" :type="row.is_blacklisted ? 'danger' : (row.status === 'active' ? (hasPlatformIdentity(row) ? 'success' : 'warning') : 'info')">{{ archiveStateLabel(row) }}</el-tag></template></el-table-column>
        <el-table-column label="操作" width="158" fixed="right">
          <template #default="{ row }">
            <div class="archive-actions" @click.stop>
              <el-button size="small" type="primary" plain @click="openDetail(row)">查看档案</el-button>
              <el-dropdown v-if="canManage" trigger="click" :disabled="saving" @command="runArchiveAction(row, $event)">
                <button type="button" class="archive-more" :disabled="saving" aria-label="更多档案操作">⋮</button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-if="row.is_deleted" command="restore">恢复档案</el-dropdown-item>
                    <template v-else>
                      <el-dropdown-item command="edit">编辑档案</el-dropdown-item>
                      <el-dropdown-item command="related" :disabled="row.is_blacklisted">新建关联档案</el-dropdown-item>
                      <el-dropdown-item command="status">{{ row.status === 'active' ? '停用' : '启用' }}</el-dropdown-item>
                      <el-dropdown-item command="blacklist" divided>{{ row.is_blacklisted ? '解除拉黑' : '加入黑名单' }}</el-dropdown-item>
                      <el-dropdown-item command="delete"><span class="archive-delete">删除档案</span></el-dropdown-item>
                    </template>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="total > 0" v-model:current-page="page" v-model:page-size="pageSize" :page-sizes="[20, 50, 100]" :total="total" layout="total, sizes, prev, pager, next" @current-change="load" @size-change="changePageSize" />
    </el-card>

    <el-dialog v-model="editVisible" :title="editing ? '编辑达人档案' : (relatedSource ? '新建关联档案' : '新建达人档案')" width="min(860px, 94vw)" :close-on-click-modal="false" :show-close="!saving" :close-on-press-escape="!saving" @closed="resetForm">
      <div v-if="editing" class="archive-navigation">
        <span class="muted">关联档案</span>
        <el-button v-for="archive in editing.related_archives" :key="archive.id" :type="archive.id === editing.id ? 'primary' : ''" plain :disabled="saving || archive.id === editing.id" @click="openEdit(archive)">{{ platformLabel(archive.platform) }} · {{ influencerDisplayName(archive) }}</el-button>
        <el-button class="archive-create-button" type="primary" :disabled="saving || editing.is_blacklisted" @click="openRelatedCreate(editing)">新建关联档案</el-button>
        <small class="muted">平台账号资料各自保存，联系渠道由关联档案共享；同平台可关联多个账号，仅新建时关联。</small>
      </div>
      <el-alert v-if="relatedSource" type="info" :title="`将关联到 ${platformLabel(relatedSource.platform)} · ${influencerDisplayName(relatedSource)}，新档案的身份和业务数据独立保存。`" show-icon :closable="false" class="list-error" />
      <el-alert v-if="createOutcomeUncertain" type="warning" title="上次创建结果尚未确认。请先按平台、昵称 ID 或账号昵称核对档案列表，再决定是否重新新建；不要重复提交。" show-icon :closable="false" class="list-error" />
      <el-form v-loading="editLoading" label-position="top"><div class="form-grid">
        <el-form-item label="平台" required><el-select v-model="form.platform" :disabled="Boolean(editing)" placeholder="请选择平台（必填）"><el-option v-for="(label, value) in selectablePlatforms" :key="value" :label="label" :value="value" /></el-select><small class="muted">一账号一份独立档案，同平台可建多个账号；已有档案的平台不可替换。</small></el-form-item>
        <el-form-item label="系统档案编码"><el-input :model-value="form.code" disabled placeholder="保存时由系统自动生成" /><small class="muted">无需填写，保存时自动生成唯一编码；已有编码和业务关联保持不变。</small></el-form-item>
        <el-form-item label="昵称 ID"><el-input v-model="form.nickname_id" :disabled="Boolean(editing)" maxlength="255" placeholder="平台用户名，不含或包含 @ 均可" /><small class="muted">用于昵称 ID 填写和列表主展示，不是平台数字 ID。</small></el-form-item>
        <el-form-item label="账号昵称"><el-input v-model="form.account_nickname" maxlength="160" placeholder="平台真实展示名，可包含装饰文字" /><small class="muted">独立保存真实展示名，不自动复制昵称 ID。</small></el-form-item>
        <el-form-item label="平台数字 ID"><el-input v-model="form.profile.external_influencer_id" :disabled="Boolean(editing?.profile?.external_influencer_id)" maxlength="160" placeholder="原档案没有 ID 时可补录" /></el-form-item>
        <el-form-item label="主页信息"><el-input v-model="form.profile.profile_url" maxlength="500" placeholder="填写任意内容，可留空" /><small class="muted">仅按文字保存，不校验网址格式，不访问填写的内容。</small></el-form-item>
        <el-form-item label="粉丝数"><el-input-number v-model="form.follower_count" :min="0" controls-position="right" /></el-form-item>
        <el-form-item label="达人备注"><el-input v-model="form.profile.profile_notes" type="textarea" :autosize="{ minRows: 1, maxRows: 3 }" placeholder="选填，可在列表中按备注内容搜索" /></el-form-item>
      </div>
      <el-alert v-if="editing && sameNicknameFields(form)" type="warning" title="当前账号昵称与昵称 ID 相同，待核实。部分历史导入只提供用户名，请按平台真实展示名补录；若平台上本来相同，也可保留。" show-icon :closable="false" class="list-error" />
      <el-divider content-position="left">基础档案</el-divider><div class="form-grid">
        <el-form-item label="内容赛道"><el-input v-model="form.category" /></el-form-item>
        <el-form-item label="合作分层"><el-select v-model="form.cooperation_status"><el-option v-for="(label, value) in INFLUENCER_COOPERATION_STATUS_LABELS" :key="value" :label="label" :value="value" /></el-select></el-form-item>
      </div><el-divider content-position="left">扩展档案</el-divider><div class="form-grid">
        <el-form-item label="等级"><el-input v-model="form.profile.level" /></el-form-item>
        <el-form-item label="层级"><el-input v-model="form.profile.tier" /></el-form-item>
        <el-form-item label="市场"><el-input v-model="form.profile.market" /></el-form-item>
        <el-form-item label="内容类型"><el-input v-model="form.profile.content_types" placeholder="多个值用逗号分隔" /></el-form-item>
        <el-form-item label="平均视频播放"><el-input-number v-model="form.profile.average_video_views" :min="0" controls-position="right" disabled /></el-form-item>
        <el-form-item label="平均直播观看"><el-input-number v-model="form.profile.average_live_views" :min="0" controls-position="right" disabled /></el-form-item>
        <el-form-item label="档案启用"><el-switch v-model="form.profile.is_active" /></el-form-item>
        <el-form-item label="重复说明"><el-input v-model="form.profile.duplicate_reason" /></el-form-item>
        <el-form-item label="商品合作次数"><el-input-number v-model="form.profile.product_cooperation_count" :min="0" disabled /></el-form-item>
        <el-form-item label="首次合作时间"><el-input :model-value="displayValue(form.profile.first_cooperation_at)" disabled /></el-form-item>
        <el-form-item label="合作次数"><el-input-number v-model="form.profile.cooperation_count" :min="0" disabled /></el-form-item>
        <el-form-item label="完成合作次数"><el-input-number v-model="form.profile.completed_cooperation_count" :min="0" disabled /></el-form-item>
        <el-form-item label="完成履约次数"><el-input-number v-model="form.profile.fulfilled_cooperation_count" :min="0" disabled /></el-form-item>
        <el-form-item label="履约率"><el-input :model-value="displayValue(form.profile.fulfillment_rate)" disabled /></el-form-item>
        <el-form-item label="内容完成率"><el-input :model-value="displayValue(form.profile.content_completion_rate)" disabled /></el-form-item>
        <el-form-item label="历史 GMV"><el-input :model-value="displayValue(form.profile.historical_gmv)" disabled /></el-form-item>
        <el-form-item label="历史订单数"><el-input-number v-model="form.profile.historical_orders" :min="0" disabled /></el-form-item>
        <el-form-item class="full-field" label="历史表现 JSON"><el-input :model-value="formatJson(form.profile.historical_performance)" type="textarea" :rows="3" disabled /></el-form-item>
      </div><el-divider content-position="left">联系渠道（不作为平台账号）</el-divider>
        <p v-if="editing?.contact_sharing?.shared" class="muted">联系渠道由同组关联档案共享；修改、删除会同步影响关联档案，不改变平台账号及业务关联。</p>
        <p v-else-if="relatedSource" class="muted">创建后自动共享原有关联档案的联系渠道；此处填写的渠道会加入共享清单，不会清空原有渠道。</p>
        <el-alert v-for="message in editing?.contact_sharing?.conflicts || []" :key="message" :title="message" type="warning" :closable="false" />
        <div v-for="(contact, index) in form.contacts" :key="contact.key" class="contact-row"><el-select v-model="contact.channel" filterable allow-create default-first-option placeholder="选择或输入联系渠道"><el-option v-for="(label, value) in selectableContactChannels" :key="value" :label="label" :value="value" /><el-option v-if="contact.channel && !Object.hasOwn(selectableContactChannels, contact.channel)" :label="`${INFLUENCER_CONTACT_CHANNEL_LABELS[contact.channel] || contact.channel}（已保存）`" :value="contact.channel" disabled /></el-select><el-input v-model="contact.value" placeholder="账号、手机号或邮箱"/><el-input v-model="contact.label" placeholder="备注"/><el-checkbox v-model="contact.is_primary" @change="selectPrimaryContact(contact)">主渠道</el-checkbox><el-button link type="danger" @click="removeContact(index)">删除</el-button></div>
        <el-button link type="primary" @click="addContact">+ 新增联系方式</el-button>
      </el-form>
      <template #footer><el-button v-if="editing && canManage" type="danger" plain :disabled="saving || editLoading" @click="changeArchiveDeletion(editing)">删除当前平台档案</el-button><el-button :disabled="saving" @click="editVisible = false">取消</el-button><el-button type="primary" :loading="saving" :disabled="editLoading || createOutcomeUncertain" @click="save">{{ relatedSource ? '创建并关联档案' : '保存档案' }}</el-button></template>
    </el-dialog>

    <el-drawer v-model="detailVisible" :title="detail ? influencerDisplayName(detail) : '达人详情'" size="560px">
      <div v-if="detailLoading" class="drawer-state">正在加载达人详情...</div>
      <el-alert v-else-if="detailError" type="error" :title="detailError" show-icon :closable="false" />
      <template v-else-if="detail">
        <div class="archive-summary">
          <div><strong>{{ accountNickname(detail) }}</strong> · {{ platformLabel(detail.platform) }}</div>
          <span v-if="historyBadge(detail)" class="history-badge" :class="{ ordered: historyBadge(detail) === '历史出单' }">{{ historyBadge(detail) }}</span>
          <small>账号数据更新（北京）：{{ accountTime(detail.account_fetched_at) }}</small>
        </div>
        <el-alert v-if="!hasPlatformIdentity(detail)" title="身份待补全：尚无昵称 ID 或平台数字 ID。历史名称不等于平台账号，启用状态也不代表身份已经核实。" type="warning" show-icon :closable="false" />
        <p v-if="!hasPlatformIdentity(detail) && historicalName(detail)">{{ historicalNickname(detail) }}</p>
        <div v-if="!detail.is_deleted" class="drawer-actions"><el-button v-if="canManage" type="primary" plain @click="openEdit(detail)">编辑档案</el-button><el-button v-if="canManage" :type="detail.is_blacklisted ? 'success' : 'danger'" plain @click="toggleBlacklist(detail)">{{ detail.is_blacklisted ? '解除黑名单' : '加入黑名单' }}</el-button></div>
        <h3>关联档案</h3>
        <p v-if="detailSections.related.loading" class="muted">正在加载关联档案...</p>
        <el-alert v-if="relatedError" type="warning" :title="relatedError" :closable="false" />
        <div class="archive-navigation"><el-button v-for="archive in detailRelated" :key="archive.id" plain :disabled="archive.id === detail.id" @click="openDetail(archive)">{{ platformLabel(archive.platform) }} · {{ influencerDisplayName(archive) }}</el-button><el-button v-if="canManage" class="archive-create-button" type="primary" :disabled="detail.is_blacklisted || saving" @click="openRelatedCreate(detail)">新建关联档案</el-button></div>
        <p class="muted">关联档案共享联系渠道；平台账号、送样、建联、绩效和黑名单规则各自独立。现有达人不会自动关联。</p>
        <h3>身份概览</h3>
        <div class="platform-tags"><el-tag v-for="platform in registeredPlatforms(detail)" :key="platform" effect="plain">{{ platformLabel(platform) }}</el-tag></div>
        <el-descriptions :column="2" border><el-descriptions-item label="昵称 ID">{{ influencerDisplayName(detail) }}</el-descriptions-item><el-descriptions-item label="数字外部 ID">{{ profileValue(detail, 'external_influencer_id') }}</el-descriptions-item><el-descriptions-item label="账号昵称">{{ accountNickname(detail) }}</el-descriptions-item><el-descriptions-item label="系统档案编码">{{ displayValue(detail.code) }}</el-descriptions-item><el-descriptions-item label="平台">{{ displayValue(detail.platform) }}</el-descriptions-item><el-descriptions-item label="市场">{{ profileValue(detail, 'market') }}</el-descriptions-item><el-descriptions-item label="等级 / 层级">{{ profileValue(detail, 'level') }} / {{ profileValue(detail, 'tier') }}</el-descriptions-item><el-descriptions-item label="档案状态">{{ archiveStateLabel(detail) }}</el-descriptions-item></el-descriptions>
        <template v-if="String(detail.platform).toLowerCase() === 'tiktok'">
          <h3>TikTok Shop 达人查询</h3>
          <p class="muted">仅按现有可信达人 ID 查询。官方结果单独留档，不覆盖原账号及送样记录。</p>
          <div v-if="canManage" class="creator-lookup-actions">
            <el-select v-model="creatorStoreId" placeholder="选择试点店铺" :disabled="creatorLoading"><el-option v-for="store in creatorStores" :key="store.id" :label="`${store.code} (${store.region})`" :value="store.id" /></el-select>
            <el-button type="primary" plain :loading="creatorLoading" :disabled="!creatorStoreId || !detail.profile?.external_influencer_id" @click="queryCreator">查询并留档</el-button>
            <el-button :loading="creatorLoading" :disabled="!creatorStoreId || !detail.profile?.external_influencer_id || detail.is_blacklisted" @click="queryCreator(true)">更新平台用户名</el-button>
          </div>
          <el-alert v-if="creatorError" type="warning" :title="creatorError" :closable="false" show-icon />
          <p v-if="detailSections.creator.loading" class="muted">正在加载达人查询记录...</p>
          <p v-if="!detail.profile?.external_influencer_id" class="muted">此档案缺少平台数字 ID，后台将按昵称 ID 核验补齐；手动查询仍需已核验数字 ID。</p>
          <p v-if="!detailSections.creator.loading && !creatorSnapshots.length && !creatorError" class="muted">尚未取得 API 快照，头像、类目、播放量、直播观众数和 GMV 等待采集。</p>
          <p v-else-if="!detailSections.creator.loading && !creatorError && !creatorStores.length" class="muted">当前没有可用的受控试点店铺或查询权限。</p>
          <el-descriptions v-for="snapshot in creatorSnapshots" :key="snapshot.store_id" :column="2" border class="creator-snapshot">
            <el-descriptions-item label="店铺 ID">{{ snapshot.store_id }}</el-descriptions-item><el-descriptions-item label="核验结果">{{ creatorStatusLabel(snapshot.identity_status) }}</el-descriptions-item>
            <el-descriptions-item label="官方用户名">{{ displayValue(snapshot.username) }}</el-descriptions-item><el-descriptions-item label="官方昵称">{{ displayValue(snapshot.nickname) }}</el-descriptions-item>
            <el-descriptions-item label="粉丝数">{{ creatorMetricCount(snapshot.follower_count) }}</el-descriptions-item><el-descriptions-item label="地区">{{ displayValue(snapshot.selection_region) }}</el-descriptions-item>
            <el-descriptions-item label="平台数字 ID" :span="2">{{ displayValue(snapshot.external_influencer_id) }}</el-descriptions-item>
            <el-descriptions-item label="API 头像">
              <span v-if="safeCreatorAvatar(snapshot.avatar_url)" :style="creatorAvatarFrameStyle"><span aria-hidden="true">?</span><img :key="snapshot.avatar_url" :src="safeCreatorAvatar(snapshot.avatar_url)" :style="creatorAvatarImageStyle" alt="达人头像" decoding="async" loading="lazy" referrerpolicy="no-referrer" @error="hideCreatorAvatar"></span>
              <span v-else>未返回</span><small v-if="creatorMetricTime(snapshot, 'avatar_url')" class="muted" style="display:block">{{ creatorMetricTime(snapshot, 'avatar_url') }}</small>
            </el-descriptions-item>
            <el-descriptions-item label="API 类目 ID">{{ creatorCategoryIds(snapshot.category_ids) }}<small v-if="creatorMetricTime(snapshot, 'category_ids')" class="muted" style="display:block">{{ creatorMetricTime(snapshot, 'category_ids') }}</small></el-descriptions-item>
            <el-descriptions-item label="平均电商视频播放量">{{ creatorMetricCount(snapshot.avg_ec_video_view_count) }}<small v-if="creatorMetricTime(snapshot, 'avg_ec_video_view_count')" class="muted" style="display:block">{{ creatorMetricTime(snapshot, 'avg_ec_video_view_count') }}</small></el-descriptions-item>
            <el-descriptions-item label="平均电商直播独立观众数">{{ creatorMetricCount(snapshot.avg_ec_live_uv) }}<small v-if="creatorMetricTime(snapshot, 'avg_ec_live_uv')" class="muted" style="display:block">{{ creatorMetricTime(snapshot, 'avg_ec_live_uv') }}</small></el-descriptions-item>
            <el-descriptions-item label="API GMV（金额 / 币种）" :span="2">{{ creatorGmv(snapshot.gmv) }}<small v-if="creatorMetricTime(snapshot, 'gmv')" class="muted" style="display:block">{{ creatorMetricTime(snapshot, 'gmv') }}</small></el-descriptions-item>
            <el-descriptions-item label="查询时间" :span="2">{{ formatTime(snapshot.fetched_at) }}</el-descriptions-item>
          </el-descriptions>
        </template>
        <h3>内容能力</h3>
        <el-descriptions :column="2" border><el-descriptions-item label="内容赛道">{{ displayValue(detail.category) }}</el-descriptions-item><el-descriptions-item label="内容类型">{{ listValue(detail.profile?.content_types) }}</el-descriptions-item><el-descriptions-item label="粉丝数">{{ formatCount(detail.follower_count) }}</el-descriptions-item><el-descriptions-item label="平均视频播放">{{ formatCount(detail.profile?.average_video_views) }}</el-descriptions-item><el-descriptions-item label="平均直播观看">{{ formatCount(detail.profile?.average_live_views) }}</el-descriptions-item><el-descriptions-item label="主页信息">{{ displayValue(detail.profile?.profile_url) }}</el-descriptions-item></el-descriptions>
        <h3>合作表现</h3>
        <el-descriptions :column="2" border><el-descriptions-item label="合作状态">{{ cooperationLabel(detail.cooperation_status) }}</el-descriptions-item><el-descriptions-item label="首次合作">{{ formatDate(detail.profile?.first_cooperation_at) }}</el-descriptions-item><el-descriptions-item label="合作次数">{{ formatCount(detail.profile?.cooperation_count) }}</el-descriptions-item><el-descriptions-item label="商品合作次数">{{ formatCount(detail.profile?.product_cooperation_count) }}</el-descriptions-item><el-descriptions-item label="完成合作次数">{{ formatCount(detail.profile?.completed_cooperation_count) }}</el-descriptions-item><el-descriptions-item label="完成履约次数">{{ formatCount(detail.profile?.fulfilled_cooperation_count) }}</el-descriptions-item><el-descriptions-item label="履约率">{{ formatRate(detail.profile?.fulfillment_rate) }}</el-descriptions-item><el-descriptions-item label="内容完成率">{{ formatRate(detail.profile?.content_completion_rate) }}</el-descriptions-item><el-descriptions-item label="历史 GMV">{{ archiveMoney(detail) }}</el-descriptions-item><el-descriptions-item label="历史订单数">{{ formatCount(detail.archive_gmv?.orders ?? detail.profile?.historical_orders) }}</el-descriptions-item><el-descriptions-item label="档案备注" :span="2">{{ displayValue(detail.profile?.profile_notes) }}</el-descriptions-item><el-descriptions-item v-if="detail.archive_gmv" label="联盟净额">待结算与已结算订单，扣除已确认退款，按订单日汇率折算。最近变动：{{ formatDate(detail.archive_gmv.updated_at) }}</el-descriptions-item></el-descriptions>
        <h3>推荐与合作资源</h3>
        <el-descriptions :column="2" border><el-descriptions-item label="推荐商品">{{ historyValue('recommended_product') }}</el-descriptions-item><el-descriptions-item label="合作店铺">{{ historyValue('partnered_shops') }}</el-descriptions-item><el-descriptions-item label="主要类目" :span="2">{{ listValue(detail.profile?.historical_performance?.top_categories) }}</el-descriptions-item></el-descriptions>
        <h3>API 视频关联（已核对）</h3>
        <p class="muted">按同店铺已登记视频 ID 核对达人；不是按昵称自动认领。这里只展示正式入库覆盖，不代表全部视频或已完成送样。</p>
        <div v-if="Object.keys(detail.profile?.historical_performance?.api_video_observations || {}).length">
          <p v-for="(item, code) in detail.profile.historical_performance.api_video_observations" :key="code">{{ code }}：{{ item.video_count }} 个视频，{{ item.daily_rows }} 条日指标；{{ item.first_date }} 至 {{ item.last_date }}</p>
        </div>
        <p v-else class="muted">尚无通过身份核对的 API 视频关联记录。</p>
        <h3>历史经营指标</h3>
        <el-descriptions :column="2" border><el-descriptions-item label="月 GMV">{{ formatMoney(historyNumber('monthly_gmv')) }}</el-descriptions-item><el-descriptions-item label="客单价">{{ formatMoney(historyNumber('average_order_value')) }}</el-descriptions-item><el-descriptions-item label="月销量">{{ formatCount(historyNumber('monthly_sales')) }}</el-descriptions-item><el-descriptions-item label="历史 ROI">{{ formatDecimal(historyNumber('historical_roi')) }}</el-descriptions-item><el-descriptions-item label="视频总 GMV">{{ formatMoney(historyNumber('video_total_gmv')) }}</el-descriptions-item><el-descriptions-item label="视频总订单">{{ formatCount(historyNumber('video_total_orders')) }}</el-descriptions-item><el-descriptions-item label="视频总播放">{{ formatCount(historyNumber('video_total_views')) }}</el-descriptions-item><el-descriptions-item label="视频数">{{ formatCount(historyNumber('video_count')) }}</el-descriptions-item><el-descriptions-item label="最新视频日期">{{ formatDate(detail.profile?.historical_performance?.video_latest_date) }}</el-descriptions-item><el-descriptions-item label="出单视频数">{{ formatCount(historyNumber('order_video_count')) }}</el-descriptions-item></el-descriptions>
        <CreatorMarketSales v-if="detailVisible && !detail.is_deleted && auth.hasPermission('influencers.outreach.view') && auth.hasPermission('influencers.fulfillment.view')"
                            :key="detail.id" :creator-id="detail.id" :editable="canManage" />
        <h3>联系渠道</h3><p v-if="detailSections.contacts.loading" class="muted">正在加载联系渠道...</p><el-alert v-else-if="detailSections.contacts.error" type="warning" :title="detailSections.contacts.error" :closable="false" /><div v-else-if="detail.contacts?.length" class="contact-list"><div v-for="contact in detail.contacts" :key="contact.id || contact.key"><b>{{ INFLUENCER_CONTACT_CHANNEL_LABELS[contact.channel] || contact.channel }}</b><span>{{ displayValue(contact.masked_value || contact.value) }}</span><small>{{ contact.label || (contact.is_primary ? '主渠道' : '') }}</small></div></div><p v-else class="muted">暂无联系渠道</p>
        <h3>黑名单历史</h3><p v-if="detailSections.history.loading" class="muted">正在加载黑名单历史...</p><el-alert v-else-if="detailSections.history.error" type="warning" :title="detailSections.history.error" :closable="false" /><el-timeline v-else-if="detail.blacklist_history?.length"><el-timeline-item v-for="event in detail.blacklist_history" :key="event.id || `${event.action}-${event.occurred_at}`" :timestamp="formatTime(event.occurred_at || event.created_at)">{{ event.action === 'blacklist' ? '加入黑名单' : '解除黑名单' }}：{{ event.reason || '未填写原因' }}</el-timeline-item></el-timeline><p v-else class="muted">暂无黑名单历史</p>
      </template>
    </el-drawer>
  </section>
</template>

<script>
export function historyBadge(row) {
  const p = row.profile || {};
  const history = p.historical_performance || {};
  if (row.has_settled_order || p.historical_orders > 0 || history.video_total_orders > 0 || history.order_video_count > 0) return '历史出单';
  if (row.has_valid_sample || p.first_cooperation_at || p.cooperation_count > 0 || p.fulfilled_cooperation_count > 0 || p.completed_cooperation_count > 0 || history.auto_cooperation?.cooperation_count > 0) return '历史合作';
  return '';
}

const beijing = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

export function accountTime(stamp) {
  return stamp && Number.isFinite(Date.parse(stamp)) ? beijing.format(new Date(stamp)) : '暂无同步时间';
}
</script>

<script setup>
import CreatorMarketSales from './CreatorMarketSales.vue';
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { hasPlatformIdentity, archiveStateLabel } from './recordEvidence';
import { safeCreatorAvatar, creatorAvatarUrl, creatorAvatarInitial, creatorAvatarFrameStyle, creatorAvatarImageStyle,
  hideCreatorAvatar, creatorMetricCount, creatorCategoryIds, creatorGmv, creatorMetricTime } from './creatorApiPresentation';
import { ElMessage, ElMessageBox } from 'element-plus';
import { collectionRows, collectionTotal } from '../../utils/businessResponse';
import { useAuthStore } from '../../stores/auth';
import {
  INFLUENCER_CONTACT_CHANNEL_LABELS,
  INFLUENCER_COOPERATION_STATUS_LABELS,
  INFLUENCER_PLATFORM_LABELS,
  fetchInfluencer,
  fetchInfluencerForm,
  fetchRelatedInfluencerArchives,
  createRelatedInfluencerArchive,
  fetchInfluencerBlacklistHistory,
  fetchInfluencerContacts,
  fetchInfluencers,
  searchInfluencersByContact,
  formatInfluencerError,
  saveInfluencerForm,
  deleteInfluencerArchive,
  restoreInfluencerArchive,
  fetchTikTokCreatorSnapshots,
  queryTikTokCreator,
  renameTikTokCreator,
  updateInfluencerBlacklist,
  updateInfluencerStatus
} from '../../api/influencers';

const auth = useAuthStore();
const rows = ref([]); const total = ref(null); const page = ref(1); const pageSize = ref(20); const loading = ref(false); const saving = ref(false); const listError = ref('');
const deletedOnly = ref(false);
const contactChannel = ref(''); const contactValue = ref('');
const appliedContact = ref(null);
watch(contactChannel, () => { contactValue.value = ''; appliedContact.value = null; });
const editVisible = ref(false); const detailVisible = ref(false); const detailLoading = ref(false); const detailError = ref(''); const detail = ref(null); const editing = ref(null);
const relatedSource = ref(null); const editLoading = ref(false); const createOutcomeUncertain = ref(false); const detailRelated = ref([]); const relatedError = ref('');
const detailSections = ref({ contacts: {}, history: {}, related: {}, creator: {} });
let editRequestId = 0;
let listRequestId = 0;
let detailRequestId = 0; let formSnapshot = '';
const creatorSnapshots = ref([]); const creatorStores = ref([]); const creatorStoreId = ref(null); const creatorError = ref(''); const creatorLoading = ref(false);
const blankProfile = () => ({ display_name: '', external_influencer_id: '', level: '', tier: '', average_video_views: 0, average_live_views: 0, is_active: true, market: '', platforms: '', content_types: '', profile_url: '', duplicate_reason: '', product_cooperation_count: 0, first_cooperation_at: null, cooperation_count: 0, completed_cooperation_count: 0, fulfilled_cooperation_count: 0, fulfillment_rate: null, content_completion_rate: null, historical_gmv: '0.0000', historical_orders: 0, historical_performance: {}, profile_notes: '' });
const filters = reactive({ search: '', profile_notes: '', status: '', platform: '', cooperation_status: '', level: '', market: '', tier: '', is_blacklisted: '', ordering: '-updated_at' });
const blankContact = () => ({ key: `contact-${Date.now()}-${Math.random()}`, channel: 'email', value: '', label: '', is_primary: false });
const profileForm = (profile = {}) => ({ ...blankProfile(), ...profile, platforms: Array.isArray(profile.platforms) ? profile.platforms.join(', ') : (profile.platforms || ''), content_types: Array.isArray(profile.content_types) ? profile.content_types.join(', ') : (profile.content_types || '') });
const blankForm = () => ({ code: '', nickname_id: '', account_nickname: '', platform: '', category: '', follower_count: 0, cooperation_status: 'prospect', profile: profileForm(), contacts: [blankContact()] });
const form = reactive(blankForm());
const normalizePlatform = (value) => String(value || '').trim().toLowerCase();
const platformLabel = (value) => INFLUENCER_PLATFORM_LABELS[normalizePlatform(value)] || displayValue(value);
const registeredPlatforms = (row) => [...new Set([row?.platform, ...(row?.registered_platforms || [])].map(normalizePlatform).filter(Boolean))];
const selectablePlatforms = INFLUENCER_PLATFORM_LABELS;
const selectableContactChannels = Object.fromEntries(Object.entries(INFLUENCER_CONTACT_CHANNEL_LABELS).filter(([channel]) => !['telegram', 'tiktok', 'instagram', 'messenger'].includes(channel)));
const canManage = computed(() => auth.hasPermission('influencers.manage'));
const incompleteIdentityCount = computed(() => rows.value.filter((row) => !hasPlatformIdentity(row)).length);
const activeCount = computed(() => rows.value.filter((row) => row.status === 'active').length); const cooperatingCount = computed(() => rows.value.filter((row) => row.cooperation_status === 'cooperating').length); const blacklistedCount = computed(() => rows.value.filter((row) => row.is_blacklisted).length);
const displayValue = (value) => value === undefined || value === null || value === '' ? '—' : String(value);
const influencerDisplayName = (row) => typeof row?.nickname_id === 'string' && row.nickname_id.trim() ? row.nickname_id : '未确认';
const historicalName = (row) => typeof row?.name === 'string' ? row.name.trim() : '';
const historicalNickname = (row) => historicalName(row) ? '达人昵称 ID（待核验）：' + historicalName(row) : '达人昵称 ID：未填写';
const accountNickname = (row) => row?.account_nickname?.trim() ? row.account_nickname : '未填写';
const sameNicknameFields = (row) => {
  const normalized = (value) => String(value || '').trim().replace(/^@/, '').toLowerCase();
  return Boolean(normalized(row?.nickname_id)) && normalized(row?.nickname_id) === normalized(row?.account_nickname);
};
const profileValue = (row, field) => displayValue(row?.profile?.[field]);
const listValue = (value) => displayValue(Array.isArray(value) ? value.join('、') : value);
const formatCount = (value) => Number.isFinite(Number(value)) ? Number(value).toLocaleString('zh-CN') : '—';
const formatMoney = (value) => Number.isFinite(Number(value)) ? `$${Number(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '—';
const archiveMoney = (row) => row.archive_gmv
  ? '¥' + Number(row.archive_gmv.amount_cny).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  : (Number(row.profile?.historical_gmv) ? formatMoney(row.profile.historical_gmv) + ' · 原档案' : '—');
const formatRate = (value) => Number.isFinite(Number(value)) ? `${(Number(value) * 100).toFixed(1)}%` : '—';
const formatDecimal = (value) => Number.isFinite(Number(value)) ? Number(value).toFixed(4) : '—';
const formatDate = (value) => value ? new Date(value).toLocaleDateString('zh-CN') : '—';
const historyValue = (field) => displayValue(detail.value?.profile?.historical_performance?.[field]);
const historyNumber = (field) => detail.value?.profile?.historical_performance?.[field];
const formatJson = (value) => { try { return JSON.stringify(value || {}, null, 2); } catch { return '—'; } };
const cooperationLabel = (status) => INFLUENCER_COOPERATION_STATUS_LABELS[status] || '未分层'; const cooperationTag = (status) => ({ contacted: 'warning', cooperating: 'success', paused: 'info' }[status] || '');
const formatTime = (value) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
const creatorStatusLabel = (status) => ({ matched: '账号和地区一致', handle_mismatch: '账号不一致，待人工确认', region_mismatch: '地区不一致，待人工确认', incomplete: '身份不完整，待人工确认' }[status] || status);

async function load() {
  const requestId = ++listRequestId;
  loading.value = true; listError.value = '';
  const params = { page: page.value, page_size: pageSize.value, include_nickname_id: 'true', gmv_snapshot: 'true', ordering: filters.ordering, ...(filters.search.trim() ? { search: filters.search.trim() } : {}), ...(filters.profile_notes.trim() ? { profile_notes: filters.profile_notes.trim() } : {}), ...(filters.status ? { status: filters.status } : {}), ...(filters.platform ? { platform: filters.platform } : {}), ...(filters.cooperation_status ? { cooperation_status: filters.cooperation_status } : {}), ...(filters.level ? { level: filters.level } : {}), ...(filters.market.trim() ? { market: filters.market.trim() } : {}), ...(filters.tier.trim() ? { tier: filters.tier.trim() } : {}), ...(filters.is_blacklisted ? { is_blacklisted: filters.is_blacklisted } : {}) };
  if (deletedOnly.value) params.deleted_only = 'true';
  const response = appliedContact.value
    ? await searchInfluencersByContact(params, appliedContact.value)
    : await fetchInfluencers(params);
  if (requestId !== listRequestId) return; loading.value = false;
  if (!response?.success) {
    rows.value = [];
    total.value = null;
    listError.value = /timeout/i.test(response?.message || '')
      ? '达人档案查询超时，请重试或缩小筛选范围'
      : response?.message || '达人档案加载失败，请稍后重试';
    return;
  }
  rows.value = collectionRows(response.data); total.value = collectionTotal(response.data);
}
async function applyContactSearch() {
  page.value = 1;
  appliedContact.value = contactChannel.value
    ? { channel: contactChannel.value, value: contactValue.value.trim() }
    : null;
  await load();
}
function applyFilters() { page.value = 1; load(); }
function resetFilters() { deletedOnly.value = false; appliedContact.value = null; contactChannel.value = ''; contactValue.value = ''; Object.assign(filters, { search: '', profile_notes: '', status: '', platform: '', cooperation_status: '', level: '', market: '', tier: '', is_blacklisted: '', ordering: '-updated_at' }); applyFilters(); }
function changePageSize() { page.value = 1; load(); }
function resetForm() { editRequestId += 1; editLoading.value = false; createOutcomeUncertain.value = false; editing.value = null; relatedSource.value = null; Object.assign(form, blankForm()); formSnapshot = JSON.stringify(form); }
async function confirmDraftSwitch() {
  if (!editVisible.value || JSON.stringify(form) === formSnapshot) return true;
  try { await ElMessageBox.confirm('切换档案会放弃当前未保存的修改，确认继续吗？', '未保存的档案', { type: 'warning' }); return true; } catch { return false; }
}
function addContact() { form.contacts.push(blankContact()); }
function removeContact(index) { if (form.contacts.length === 1) return; form.contacts.splice(index, 1); }
function selectPrimaryContact(selected) {
  if (selected.is_primary) form.contacts.forEach((contact) => { if (contact !== selected) contact.is_primary = false; });
}
async function openCreate() { if (!canManage.value || saving.value || !(await confirmDraftSwitch())) return; resetForm(); editVisible.value = true; }
function completeRelatedArchives(results, id) {
  return Array.isArray(results) && results.some((archive) => String(archive?.id) === String(id)) && results.every((archive) => archive && Number.isSafeInteger(archive.id) && archive.id > 0 && ['code', 'platform', 'nickname_id', 'account_nickname', 'updated_at'].every((field) => typeof archive[field] === 'string'));
}
function completeEditRecord(record, id) {
  const owns = (value, field) => value != null && Object.prototype.hasOwnProperty.call(value, field);
  const strings = (value, fields) => fields.every((field) => owns(value, field) && typeof value[field] === 'string');
  if (!record || String(record.id) !== String(id) || !strings(record, ['code', 'name', 'platform', 'nickname_id', 'account_nickname', 'category', 'cooperation_status', 'updated_at']) || !Number.isFinite(record.follower_count)) return false;
  if (!owns(record, 'profile') || !Array.isArray(record.contacts) || !Array.isArray(record.platform_accounts) || record.platform_accounts.some((account) => !account || typeof account !== 'object')) return false;
  // Defaults are safe for a known absent profile, never for unloaded fields.
  if (record.profile !== null && (!strings(record.profile, ['display_name', 'external_influencer_id', 'level', 'tier', 'market', 'profile_url', 'duplicate_reason', 'profile_notes']) || !Array.isArray(record.profile.content_types) || typeof record.profile.is_active !== 'boolean')) return false;
  if (!record.contacts.every((contact) => strings(contact, ['channel', 'value', 'label']) && typeof contact.is_primary === 'boolean')) return false;
  return completeRelatedArchives(record.related_archives, id);
}
async function loadEditRecord(row) {
  const requestId = ++editRequestId;
  editLoading.value = true;
  let profileResponse;
  try { profileResponse = await fetchInfluencerForm(row.id); }
  catch { profileResponse = { success: false, message: '达人档案加载失败' }; }
  if (requestId !== editRequestId) return;
  editLoading.value = false;
  if (!profileResponse?.success) { ElMessage.error(profileResponse?.message || '达人档案加载失败'); return null; }
  const record = profileResponse.data;
  if (!completeEditRecord(record, row.id) || !record.updated_at) { ElMessage.error('完整编辑数据加载失败，已取消编辑以保护现有数据'); return null; }
  return record;
}
async function openEdit(row) {
  if (row.is_deleted) return ElMessage.warning('该档案已删除，请先恢复档案');
  if (!canManage.value || saving.value || !(await confirmDraftSwitch())) return;
  const record = await loadEditRecord(row);
  if (!record) return;
  const contacts = record.contacts;
  createOutcomeUncertain.value = false;
  relatedSource.value = null;
  editing.value = record;
  Object.assign(form, { ...blankForm(), code: record.code, nickname_id: record.nickname_id, account_nickname: record.account_nickname, platform: normalizePlatform(record.platform), category: record.category, follower_count: record.follower_count, cooperation_status: record.cooperation_status, profile: profileForm(record.profile || {}), contacts: (contacts.length ? contacts : [blankContact()]).map((contact) => ({ ...contact, key: contact.id || `${contact.channel}-${contact.value}` })) });
  formSnapshot = JSON.stringify(form);
  editVisible.value = true;
}

async function changeArchiveDeletion(row, restore = false) {
  if (!canManage.value || saving.value || !row?.id || !row.updated_at) return;
  const target = { id: row.id, version: row.updated_at };
  const label = `${platformLabel(row.platform)} · ${row.nickname_id || row.account_nickname || row.name || row.code}`;
  try {
    await ElMessageBox.confirm(restore
      ? `恢复“${label}”？将还原删除前的启停状态，黑名单及历史记录不变。`
      : `仅删除当前“${label}”这一份平台档案，不删除关联的其他平台档案、共享联系方式及历史送样、任务、订单。可在“只看已删除档案”中恢复。`,
    restore ? '恢复单个档案' : '删除单个档案', { type: 'warning', confirmButtonText: restore ? '确认恢复' : '确认删除', cancelButtonText: '取消' });
  } catch { return; }
  if (saving.value) return;
  saving.value = true;
  let response;
  try { response = await (restore ? restoreInfluencerArchive : deleteInfluencerArchive)(target.id, target.version); }
  catch { response = { success: false, message: '操作结果未确认，请先刷新档案列表核对，不要重复提交' }; }
  saving.value = false;
  if (!response?.success) return ElMessage.error(formatInfluencerError(response, '操作失败，请刷新后重试'));
  editVisible.value = false; detailVisible.value = false;
  ElMessage.success(restore ? '档案已恢复' : '当前平台档案已删除，其他平台档案不受影响');
  page.value = 1;
  await load();
}
async function openRelatedCreate(row) {
  if (row.is_deleted) return ElMessage.warning('该档案已删除，请先恢复档案');
  if (!canManage.value || saving.value || row.is_blacklisted || !(await confirmDraftSwitch())) return;
  const source = await loadEditRecord(row);
  if (!source) return;
  if (source.is_blacklisted) return ElMessage.warning('该档案已加入黑名单，不能据此新建关联档案');
  Object.assign(form, blankForm());
  createOutcomeUncertain.value = false;
  editing.value = null; relatedSource.value = source;
  formSnapshot = JSON.stringify(form);
  editVisible.value = true;
}
function profilePayload() { const profile = form.profile; return { external_influencer_id: profile.external_influencer_id.trim(), level: profile.level.trim(), tier: profile.tier.trim(), is_active: Boolean(profile.is_active), market: profile.market.trim(), content_types: profile.content_types.split(',').map((item) => item.trim()).filter(Boolean), profile_url: profile.profile_url.trim(), duplicate_reason: profile.duplicate_reason.trim(), profile_notes: profile.profile_notes.trim() }; }
function payload() {
  const data = { platform: form.platform.trim(), category: form.category.trim(), follower_count: Number(form.follower_count || 0), cooperation_status: form.cooperation_status, profile: profilePayload() };
  if (!editing.value || form.account_nickname !== editing.value.account_nickname) data.account_nickname = form.account_nickname.trim();
  const nicknameId = form.nickname_id.trim();
  if (!editing.value && nicknameId) data.nickname_id = nicknameId;
  const contacts = contactsPayload();
  if (!editing.value || contactSignature(contacts) !== contactSignature(editing.value.contacts)) data.contacts = contacts;
  // Omit the legacy child-account section so editing cannot deactivate historical rows.
  return data;
}
function contactsPayload() { return form.contacts.filter((contact) => contact.value.trim()).map(({ key, id, ...contact }) => ({ ...contact, channel: contact.channel.trim(), value: contact.value.trim(), label: contact.label.trim() })); }
function contactSignature(contacts) {
  return JSON.stringify(contacts.filter((contact) => contact.value.trim()).map((contact) => [
    contact.channel.trim(), contact.value.trim(), contact.label.trim(), Boolean(contact.is_primary), contact.is_active !== false
  ]).sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))));
}
async function save() {
  if (!canManage.value || editLoading.value || createOutcomeUncertain.value) return;
  if (!form.platform.trim() || (!editing.value && !form.nickname_id.trim() && !form.account_nickname.trim())) return ElMessage.warning('请填写平台及昵称 ID 或账号昵称');
  if (saving.value) return;
  if (form.contacts.some((contact) => contact.value.trim() && !contact.channel.trim())) return ElMessage.warning('请为每条联系方式选择或输入平台');
  if (relatedSource.value && !Object.hasOwn(selectablePlatforms, normalizePlatform(form.platform))) return ElMessage.warning('关联档案请选择支持的平台');
  const wasEditing = Boolean(editing.value); saving.value = true;
  let response;
  try { response = relatedSource.value ? await createRelatedInfluencerArchive(relatedSource.value.id, payload(), relatedSource.value.updated_at) : await saveInfluencerForm(editing.value?.id, payload(), editing.value?.updated_at); }
  catch { response = { success: false, message: '保存结果未确认，请先按平台和昵称核对档案列表，不要重复创建' }; }
  finally { saving.value = false; }
  if (!response?.success) {
    const rejected = [400, 401, 403, 404, 405, 409, 422, 429].includes(Number(response?.http_status));
    createOutcomeUncertain.value = !wasEditing && !rejected;
    return ElMessage.error(`${formatInfluencerError(response, '保存结果未确认')}${createOutcomeUncertain.value ? '。请先按平台和昵称核对档案列表，不要重复创建。' : ''}`);
  }
  editVisible.value = false; ElMessage.success(wasEditing ? '达人档案已更新' : '达人档案已创建'); await load();
  if (detailVisible.value && detail.value) await openDetail(detail.value);
}
function runArchiveAction(row, command) {
  if (!canManage.value || saving.value) return;
  if (row.is_deleted) return command === 'restore' && changeArchiveDeletion(row, true);
  if (command === 'edit') return openEdit(row);
  if (command === 'related' && !row.is_blacklisted) return openRelatedCreate(row);
  if (command === 'blacklist') return toggleBlacklist(row);
  if (command === 'status') return changeStatus(row, row.status === 'active' ? 'inactive' : 'active');
  if (command === 'delete') return changeArchiveDeletion(row);
}

async function openDetail(row) {
  const requestId = ++detailRequestId;
  detailVisible.value = true; detailLoading.value = true; detailError.value = ''; detail.value = { ...row, contacts: row.contacts || [], blacklist_history: row.blacklist_history || [] };
  creatorSnapshots.value = []; creatorStores.value = []; creatorStoreId.value = null; creatorError.value = '';
  detailRelated.value = []; relatedError.value = '';
  const current = () => requestId === detailRequestId && detailVisible.value;
  detailSections.value = Object.fromEntries(['contacts', 'history', 'related', 'creator'].map(key => [key, { loading: true, error: '' }]));
  // Each request owns its section; a slow auxiliary API must not hide the profile.
  async function section(key, fetcher, apply, message) {
    try {
      const response = await fetcher();
      if (!current()) return;
      if (!response?.success) throw new Error();
      apply(response.data || {});
    } catch {
      if (!current()) return;
      detailSections.value[key].error = message;
      if (key === 'related') relatedError.value = message;
      if (key === 'creator') creatorError.value = message;
    } finally {
      if (current()) detailSections.value[key].loading = false;
    }
  }
  const profileJob = (async () => {
    try {
      const response = await fetchInfluencer(row.id, { include_relations: 'false', include_nickname_id: 'true', gmv_snapshot: 'true' });
      if (!current()) return;
      if (!response?.success) { detailError.value = response?.message || '达人详情加载失败'; return; }
      detail.value = { ...detail.value, ...response.data, contacts: detail.value.contacts, blacklist_history: detail.value.blacklist_history };
    } catch {
      if (current()) detailError.value = '达人详情加载失败，请重试';
    } finally {
      if (current()) detailLoading.value = false;
    }
  })();
  await Promise.all([
    profileJob,
    section('contacts', () => fetchInfluencerContacts(row.id), data => { detail.value.contacts = collectionRows(data); }, '联系渠道加载失败，请重试'),
    section('history', () => fetchInfluencerBlacklistHistory(row.id), data => { detail.value.blacklist_history = collectionRows(data); }, '黑名单历史加载失败，请重试'),
    section('related', () => fetchRelatedInfluencerArchives(row.id), data => {
      if (!completeRelatedArchives(data.results, row.id)) throw new Error();
      detailRelated.value = data.results;
    }, '关联档案加载失败，请重试'),
    section('creator', () => String(row.platform).toLowerCase() === 'tiktok' ? fetchTikTokCreatorSnapshots(row.id) : Promise.resolve({ success: true, data: {} }), data => {
      creatorSnapshots.value = data.snapshots || []; creatorStores.value = data.stores || [];
    }, '达人查询记录加载失败，请重试')
  ]);
}
async function queryCreator(rename = false) {
  if (!canManage.value || !detail.value?.id || !creatorStoreId.value || creatorLoading.value) return;
  const influencerId = detail.value.id;
  const requestId = detailRequestId;
  creatorLoading.value = true; creatorError.value = '';
  let response;
  try { response = await queryTikTokCreator(influencerId, creatorStoreId.value); }
  catch { response = { success: false, message: '查询结果未确认，请先刷新留档记录后再重试' }; }
  finally { creatorLoading.value = false; }
  if (requestId !== detailRequestId || detail.value?.id !== influencerId) return;
  if (!response?.success) { creatorError.value = response?.message || 'TikTok Shop 达人查询失败'; return; }
  if (response.data?.status === 'candidate') { creatorError.value = response.data.message || '需要人工确认达人身份'; return; }
  const snapshot = response.data?.snapshot;
  if (snapshot) creatorSnapshots.value = [snapshot, ...creatorSnapshots.value.filter((item) => item.store_id !== snapshot.store_id)];
  if (rename === true) {
    const preview = response.data?.rename_preview;
    if (!preview) {
      creatorError.value = snapshot?.identity_status === 'matched'
        ? '平台用户名未变化，如只需更新账号昵称，请编辑档案。'
        : '未取得可核对的改名证据，请检查平台数字 ID、地区和账号资料。';
      return;
    }
    creatorLoading.value = true;
    try {
      try {
        await ElMessageBox.confirm(
          `平台数字 ID ${snapshot.external_influencer_id} 已核对：@${preview.old_username} → @${preview.username}；新昵称：${preview.nickname}；新主页：${preview.profile_url}。原档案和业务关联不变，旧用户名保留为历史别名。`,
          '确认更新平台用户名', { type: 'warning' }
        );
      } catch { return; }
      if (requestId !== detailRequestId || !detailVisible.value) return;
      const result = await renameTikTokCreator(influencerId, preview.token);
      if (!result?.success) {
        if (requestId === detailRequestId) creatorError.value = formatInfluencerError(result);
        return;
      }
      ElMessage.success('平台用户名已更新');
      await load();
      if (requestId === detailRequestId && detailVisible.value) await openDetail(detail.value);
    } catch {
      if (requestId === detailRequestId) creatorError.value = '更新结果未确认，请刷新档案核对后再试。';
    } finally { creatorLoading.value = false; }
    return;
  }
  ElMessage.success(snapshot?.identity_status === 'matched' ? '查询结果已留档' : '查询结果已留档，身份差异需人工确认');
}
async function toggleBlacklist(row) {
  if (!canManage.value) return;
  const reason = '';
  if (row.is_blacklisted) { try { await ElMessageBox.confirm('确认解除该达人的黑名单限制吗？', '解除黑名单', { type: 'warning' }); } catch { return; } }
  const response = await updateInfluencerBlacklist(row.id, { is_blacklisted: !row.is_blacklisted, reason }, row.updated_at);
  if (!response?.success) return ElMessage.error(response?.message || '黑名单状态更新失败');
  ElMessage.success(row.is_blacklisted ? '已解除黑名单' : '已加入黑名单'); await load();
  if (detail.value?.id === row.id) await openDetail({ ...row, is_blacklisted: !row.is_blacklisted });
}
async function changeStatus(row, status) {
  if (!canManage.value) return;
  if (status === 'inactive') { try { await ElMessageBox.confirm('停用后将暂不可用于业务操作，可稍后重新启用。确认停用该达人档案吗？', '确认停用', { type: 'warning' }); } catch { return; } }
  const response = await updateInfluencerStatus(row, status); if (!response?.success) return ElMessage.error(response?.message || '档案状态更新失败'); ElMessage.success('档案状态已更新'); load();
}
onMounted(load);
</script>

<style scoped>
.archive-actions, .archive-summary { display: flex; align-items: center; gap: 8px; }
.archive-summary { flex-wrap: wrap; padding: 14px; background: #f3f8fa; border-radius: 8px; margin-bottom: 14px; }
.archive-summary small { width: 100%; color: #516477; }
.history-badge { display: inline-block; padding: 2px 9px; border-radius: 6px; color: #455870; background: #edf2f7; font-size: 12px; font-weight: 600; }
.history-badge.ordered { color: #096749; background: #def6e9; }
.archive-more { font: bold 19px/26px sans-serif; width: 28px; border: 0; border-radius: 5px; background: transparent; color: #526477; cursor: pointer; }
.archive-more:hover, .archive-more:focus-visible { color: #1252ab; background: #edf4ff; }
.archive-delete { color: #bb3131; }
time { font-variant-numeric: tabular-nums; font-size: 12px; }
.resource-library { display: grid; gap: 14px; min-width: 0; }
.creator-lookup-actions { display: flex; gap: 8px; margin: 10px 0; }.creator-lookup-actions .el-select { flex: 1; }.creator-snapshot { margin-top: 10px; }
.list-error { margin-bottom: 12px; }
.platform-tags { display: flex; flex-wrap: wrap; gap: 4px; margin: 6px 0; }
.archive-navigation { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }
.archive-navigation .el-button { margin-left: 0; max-width: 100%; white-space: normal; height: auto; min-height: 32px; overflow-wrap: anywhere; }
.archive-navigation small { flex-basis: 100%; line-height: 1.7; }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); overflow: hidden; border: 1px solid #dce4e9; border-radius: 9px; background: #fff; }
.metrics > div { display: grid; gap: 5px; min-height: 86px; padding: 15px 16px; border-right: 1px solid #e2e8ec; }.metrics > div:last-child { border-right: 0; box-shadow: inset 3px 0 #14936f; }.metrics span, .metrics small { color: #6b7b86; font-size: 12px; }.metrics strong { color: #15232e; font-size: 24px; line-height: 1; }
.workspace-card { border-color: #dce4e9; }.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px; }.toolbar .el-input { flex: 1 1 260px; min-width: 220px; }.toolbar .el-select { width: 140px; }.toolbar .el-button { flex: 0 0 auto; }.el-table b, .el-table small { display: block; }.el-table small { margin-top: 3px; color: #7a8993; }.el-pagination { justify-content: flex-end; margin-top: 14px; }.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }.form-grid .el-input-number, .form-grid .el-select { width: 100%; }.full-field { grid-column: 1 / -1; }.contact-row { display: grid; grid-template-columns: 130px 1fr 130px auto auto; align-items: center; gap: 8px; margin-bottom: 8px; }.contact-list { display: grid; gap: 8px; }.contact-list div { display: grid; grid-template-columns: 110px 1fr auto; gap: 8px; align-items: center; padding: 9px 10px; border: 1px solid #e6ecef; border-radius: 6px; }.contact-list small, .muted { color: #7a8993; }.drawer-actions { display: flex; gap: 8px; margin-bottom: 14px; }.drawer-state { min-height: 180px; display: grid; place-items: center; color: #768690; }.resource-library h3 { margin: 20px 0 10px; color: #20313d; font-size: 14px; }
@media (max-width: 900px) { .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }.toolbar .el-input, .toolbar .el-select { flex: 1 1 180px; width: auto; min-width: 160px; } }
@media (max-width: 620px) { .metrics, .form-grid { grid-template-columns: 1fr; }.metrics > div { border-right: 0; border-bottom: 1px solid #e2e8ec; }.contact-row { grid-template-columns: 1fr 1fr; }.full-field { grid-column: auto; } }
</style>
