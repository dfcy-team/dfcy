<template>
  <section class="production-settings-page" :aria-busy="loading">
    <header class="page-header">
      <div>
        <p class="eyebrow">系统治理 · API 数据接入</p>
        <h1>生产环境配置</h1>
        <p>系统管理员维护平台生产只读安全门、密钥托管引用和各平台 API 端点；提交后由具备审批权限的人员审批生效。</p>
      </div>
      <div class="header-actions">
        <el-tag :type="runtime.ready ? 'success' : 'warning'" effect="plain">{{ runtime.ready ? '生产只读已就绪' : '生产只读未就绪' }}</el-tag>
        <el-button :loading="loading" @click="load">刷新</el-button>
      </div>
    </header>

    <el-alert
      title="本页面绝不接收或回显 Token、Secret、Cookie、Session 等密钥原文。凭据仅通过受控密钥托管服务引用；API 同步写入关闭，全球刊登使用独立受控生产通道。"
      type="warning"
      :closable="false"
      show-icon
    />


    <section class="overview-grid" aria-label="生产环境配置状态">
      <article ref="writeOverview" class="overview-card">
        <span>有效来源</span>
        <strong>{{ sourceLabel }}</strong>
        <small>{{ runtime.message || '以服务端 effective 配置为准' }}</small>
      </article>
      <article class="overview-card">
        <span>当前生效版本</span>
        <strong>{{ versionLabel(currentVersion) }}</strong>
        <small>{{ actorLabel(currentVersion?.approved_by || currentVersion?.approved_by_id, '尚未审批') }} · {{ dateLabel(currentVersion?.effective_at) }}</small>
      </article>
      <article class="overview-card is-pending">
        <span>待审批版本</span>
        <strong>{{ pendingVersion ? versionLabel(pendingVersion) : '无' }}</strong>
        <small>{{ pendingVersion ? `${actorLabel(pendingVersion.created_by || pendingVersion.created_by_id, '未知创建人')} 创建 · 待审批` : '当前没有待审批变更' }}</small>
      </article>
      <article class="overview-card">
        <span>生产写入</span>
        <strong>{{ listingWriteLabel }}</strong>
        <small>API 同步写入关闭；全球刊登按平台、店铺、动作和批次独立受控</small>
      </article>
    </section>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />

    <section class="runtime-card">
      <header>
        <div><h2>运行时安全门</h2><p>这些状态由服务端校验，页面只提交版本草稿，不直接改写进程环境变量。</p></div>
        <el-tag :type="runtime.ready ? 'success' : 'danger'">{{ runtime.status === 'ready' ? '已通过' : '需处理' }}</el-tag>
      </header>
      <dl class="runtime-grid">
        <div><dt>运行环境</dt><dd>{{ runtime.environment || 'production' }}</dd></div>
        <div><dt>网络模式</dt><dd>{{ modeLabel(form.network.mode) }}</dd></div>
        <div><dt>安全审批</dt><dd><el-tag :type="form.network.security_approved ? 'success' : 'danger'">{{ form.network.security_approved ? '已通过' : '未通过' }}</el-tag></dd></div>
        <div><dt>只读同步</dt><dd><el-tag :type="form.network.readonly_sync_enabled ? 'success' : 'danger'">{{ form.network.readonly_sync_enabled ? '已启用' : '未启用' }}</el-tag></dd></div>
        <div><dt>密钥托管</dt><dd><el-tag :type="form.custody.token_available ? 'success' : 'danger'">{{ form.custody.token_available ? '可用' : '不可用' }}</el-tag></dd></div>
        <div><dt>最近检查</dt><dd>{{ dateLabel(runtime.checked_at) }}</dd></div>
      </dl>
    </section>

    <el-form :model="form" label-position="top" class="settings-form">
      <fieldset ref="networkSection" class="settings-section">
        <legend>网络与安全门</legend>
        <p class="section-note">生产环境只允许 approved-live-test 只读模式；启用安全审批或只读同步会触发二次确认，并创建待审批版本。</p>
        <div class="form-grid">
          <el-form-item label="网络模式">
            <el-select v-model="form.network.mode" placeholder="关闭生产访问" style="width: 100%">
              <el-option label="关闭生产访问" value="" />
              <el-option label="批准的生产只读" value="approved-live-test" />
            </el-select>
          </el-form-item>
          <el-form-item label="安全审批状态">
            <el-switch v-model="form.network.security_approved" active-text="已批准" inactive-text="未批准" />
          </el-form-item>
          <el-form-item label="只读同步开关">
            <el-switch v-model="form.network.readonly_sync_enabled" active-text="启用" inactive-text="关闭" />
          </el-form-item>
          <el-form-item label="连接超时秒数">
            <el-input-number v-model="form.connection.connect_timeout_seconds" :min="0.1" :max="10" :step="0.1" controls-position="right" />
          </el-form-item>
          <el-form-item label="读取超时秒数">
            <el-input-number v-model="form.connection.read_timeout_seconds" :min="0.1" :max="30" :step="0.1" controls-position="right" />
          </el-form-item>
          <el-form-item label="最大重试次数">
            <el-input-number v-model="form.connection.max_retries" :min="0" :max="5" controls-position="right" />
          </el-form-item>
          <el-form-item label="基础退避秒数">
            <el-input-number v-model="form.connection.backoff_base_seconds" :min="0.1" :max="60" :step="0.1" controls-position="right" />
          </el-form-item>
          <el-form-item label="最大单次等待秒数">
            <el-input-number v-model="form.connection.max_retry_wait_seconds" :min="0.1" :max="60" :step="0.1" controls-position="right" />
          </el-form-item>
          <el-form-item label="最大总等待秒数">
            <el-input-number v-model="form.connection.max_total_wait_seconds" :min="0.1" :max="60" :step="0.1" controls-position="right" />
          </el-form-item>
          <el-form-item label="出站域名白名单 *" class="wide">
            <el-input v-model="allowedHostsText" type="textarea" :rows="3" placeholder="每行填写一个 HTTPS 平台域名，例如 api.example.com" />
            <small>对应 allowed_hosts；仅允许域名，不要填写 URL、路径、Token 或 Secret。</small>
          </el-form-item>
          <el-form-item label="OAuth 回调白名单 *" class="wide">
            <el-input v-model="redirectAllowlistText" type="textarea" :rows="3" placeholder="每行填写一个完整 HTTPS 回调地址" />
            <small>对应 oauth_redirect_allowlist；平台回调地址必须与下方配置完全一致。</small>
          </el-form-item>
        </div>
      </fieldset>

      <fieldset ref="custodySection" class="settings-section">
        <legend>密钥托管服务</legend>
        <p class="section-note">只维护托管服务的连接元数据；Token 是否可用由服务端返回 masked_status.custody.token_available，页面不提供 Token 输入框。</p>
        <div class="form-grid">
          <el-form-item label="托管后端 *">
            <el-select v-model="form.custody.backend" style="width: 100%">
              <el-option label="拒绝/关闭生产凭据托管" value="refuse" />
              <el-option label="独立 HTTPS 托管服务" value="http" />
              <el-option label="本地文件（仅开发/测试）" value="file" />
            </el-select>
          </el-form-item>
          <el-form-item label="Token 可用状态">
            <div class="readonly-value"><el-tag :type="form.custody.token_available ? 'success' : 'danger'">{{ form.custody.token_available ? '可用' : '不可用' }}</el-tag><small>只读状态，不能在此录入 Token</small></div>
          </el-form-item>
          <el-form-item :label="'服务 URL' + (form.custody.backend === 'http' ? ' *' : '')"><el-input v-model="form.custody.service_url" type="url" autocomplete="off" placeholder="https://custody.example.com" /></el-form-item>
          <el-form-item :label="'服务 Host' + (form.custody.backend === 'http' ? ' *' : '')"><el-input v-model="form.custody.service_host" autocomplete="off" placeholder="custody.example.com" /></el-form-item>
          <el-form-item :label="'认证文件路径' + (form.custody.backend === 'http' ? ' *' : '')"><el-input v-model="form.custody.auth_file_path" autocomplete="off" placeholder="/etc/saas/custody/auth.json" /></el-form-item>
          <el-form-item label="CA 文件路径"><el-input v-model="form.custody.ca_file_path" autocomplete="off" placeholder="/etc/saas/custody/ca.pem" /></el-form-item>
        </div>
        <small v-if="form.custody.backend === 'http'" class="section-note">HTTPS 托管后端需要服务 URL、Host 和认证文件路径与生产挂载一致；Token 原文只能由托管服务提供。</small>
        <small v-else-if="form.custody.backend === 'file'" class="section-note">本地文件仅用于开发/测试，生产安全门会拒绝该后端。</small>
        <small v-else class="section-note">拒绝托管会保持生产只读能力关闭，适合尚未完成密钥托管的部署。</small>
      </fieldset>

      <fieldset ref="listingWriteSection" class="settings-section listing-write-section">
        <legend>全球刊登生产写入策略</legend>
        <p class="section-note">这是与 API 数据同步隔离的受控通道，仅用于全球刊登创建、更新和暂停；API 同步仍保持只读。配置通过只代表允许进入内部生产队列，不代表外部平台执行器已经接通。</p>
        <div class="form-grid">
          <el-form-item label="生产刊登模式">
            <el-select v-model="form.listing_write.mode" style="width: 100%">
              <el-option label="关闭生产刊登" value="disabled" />
              <el-option label="受控生产刊登" value="controlled" />
            </el-select>
          </el-form-item>
          <el-form-item label="紧急停止">
            <el-switch v-model="form.listing_write.emergency_stop" active-text="已停止" inactive-text="允许运行" />
            <small>启用紧急停止时，所有 production 刊登请求都会安全拒绝。</small>
          </el-form-item>
          <el-form-item label="刊登资料审批 + 每批确认">
            <el-switch v-model="form.listing_write.require_batch_approval" active-text="强制" inactive-text="关闭" disabled />
            <small>受控模式始终要求刊登资料先审批、每批显式确认，不能在页面上关闭。</small>
          </el-form-item>
          <el-form-item label="单批上限">
            <el-input-number v-model="form.listing_write.max_batch_size" :min="1" :max="100" controls-position="right" />
            <small>每次生产刊登请求最多允许的商品数量，范围 1–100。</small>
          </el-form-item>
          <el-form-item label="允许平台" class="wide">
            <el-checkbox-group v-model="form.listing_write.allowed_platforms" class="check-group">
              <el-checkbox label="lazada">Lazada</el-checkbox>
              <el-checkbox label="shopee">Shopee</el-checkbox>
              <el-checkbox label="tiktok">TikTok Shop</el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <el-form-item label="允许动作" class="wide">
            <el-checkbox-group v-model="form.listing_write.allowed_actions" class="check-group">
              <el-checkbox label="create">创建</el-checkbox>
              <el-checkbox label="update">更新</el-checkbox>
              <el-checkbox label="pause">暂停/下架</el-checkbox>
            </el-checkbox-group>
            <small>删除商品、改价、库存、订单、退款和资金动作不在此策略范围内。</small>
          </el-form-item>
          <el-form-item label="允许生产刊登的店铺 ID" class="wide">
            <el-input v-model="allowedStoreIdsText" type="textarea" :rows="2" placeholder="每行或逗号分隔一个店铺 ID，例如 101, 102" />
            <small>必填白名单；ID 从“店铺档案”获取。空列表表示不允许任何店铺进入 production 队列。</small>
          </el-form-item>
        </div>
        <el-alert title="高风险操作：启用受控生产刊登或解除紧急停止会要求危险确认，并且仍须创建版本、刊登资料审批、每批显式确认，以及满足网络、合同、密钥托管等生产安全门。" type="warning" :closable="false" show-icon />
      </fieldset>

      <fieldset class="settings-section">
        <legend>平台生产 API 配置</legend>
        <p class="section-note">平台端点和合同审批是公开配置元数据；店铺授权统一在“店铺档案”的“API 接入”中完成。全球刊登是否可生产执行由上方独立受控策略决定，API 数据同步仍只读。</p>
        <p class="section-note">自动续期服务最近心跳（UTC）：{{ dateLabel(autoRefreshLastSeen) }}。心跳不代表续期成功，请在集成审计查看 automatic_refresh 结果。</p>
        <div class="platform-grid">
          <article v-for="platform in platformKeys" :key="platform" :ref="(element) => setPlatformSectionRef(platform, element)" class="platform-card">
            <header><div><strong>{{ platformLabels[platform] }}</strong><small>{{ platformDescriptions[platform] }}</small></div><el-tag effect="plain" :type="form.platforms[platform].contract_approved ? 'success' : 'warning'">{{ form.platforms[platform].contract_approved ? '合同已批准' : '合同未批准' }}</el-tag></header>
            <el-form-item label="合同审批状态"><el-switch v-model="form.platforms[platform].contract_approved" active-text="已批准" inactive-text="未批准" /></el-form-item>
            <el-form-item v-if="['lazada', 'shopee', 'tiktok', 'jifeng_wms'].includes(platform)" label="自动刷新令牌">
              <el-switch v-model="form.platforms[platform].auto_refresh_enabled" active-text="开启" inactive-text="关闭" />
              <small class="field-help">当前生效：{{ currentConfig?.platforms?.[platform]?.auto_refresh_enabled ? '开启' : '关闭' }}。修改须提交并由另一位管理员审批。</small>
              <small v-if="platform === 'tiktok' && tiktokRenewalBindingCount !== null" class="field-help">
                当前生效配置包含 {{ tiktokRenewalBindingCount }} 条明确绑定。实际续期状态请在店铺授权中查看。
              </small>
              <small class="field-help">后台每分钟检查，到期前 15 分钟续期；仅处理已授权且记录到期时间的凭据。失败后暂停该凭据自动重试，请查看集成审计并手动处理；不会启用或执行同步任务。</small>
            </el-form-item>
            <el-button
              v-if="platform === 'tiktok' && manageAccess.allowed"
              data-testid="edit-tiktok-renewal"
              :disabled="loading || saving"
              @click="openRenewalSelection"
            >选择自动续期店铺</el-button>
            <el-form-item v-if="platform === 'shopee' || platform === 'tiktok'" label="平台商品只读合同审批">
              <el-switch v-model="form.platforms[platform].product_contract_approved" active-text="已批准" inactive-text="未批准" />
              <small class="field-help">独立于订单/退款合同；未完成该平台商品接口证据核验时保持关闭。</small>
            </el-form-item>
            <div v-if="platform === 'jifeng_wms'" class="warehouse-settings">
              <p class="section-note">此处只维护极风授权与库存只读接口的合同审批，须提交版本并由另一位有权限的管理员审批后生效。合同审批不代表仓库已授权或库存已连通。</p>
              <p class="section-note">API Base URL、Domain、Client ID、Client Secret 在连接配置维护；API 域名须加入上方出站白名单。Email、一次性 Token 仅在仓库档案 → API 接入维护，极风无需 OAuth 回调地址。</p>
              <el-button link :disabled="!auth.hasPermission('integrations.config.view')" @click="router.push({ path: '/integrations/configs', query: { platform: 'jifeng_wms' } })">维护极风公共配置</el-button>
              <el-button link :disabled="!auth.hasPermission('integrations.view')" @click="router.push('/integrations/readiness')">前往生产准入审批仓库只读网络</el-button>
              <el-button link :disabled="!auth.hasPermission('masterdata.view')" @click="router.push('/master-data/warehouses')">仓库档案 · API 接入</el-button>
            </div>
            <div v-else-if="['wildberries', 'ozon'].includes(platform)" class="warehouse-settings">
              <el-form-item label="库存只读合同"><el-switch v-model="form.platforms[platform].inventory_contract_approved" active-text="已批准" inactive-text="未批准" /></el-form-item>
              <p class="section-note">使用店铺静态 API 凭据，不使用 OAuth 回调或令牌续期。凭据验证与库存任务仍受只读网络准入约束。</p>
              <el-button link :disabled="!auth.hasPermission('integrations.view')" @click="router.push({ path: '/integrations/authorization-center', query: { platform } })">店铺凭据绑定</el-button>
            </div>
            <div v-else-if="platform === 'hualei_wms'" class="warehouse-settings">
              <p class="section-note">华磊使用客户代码和 API 访问密钥签名，无需 OAuth 回调或令牌续期。客户代码、托管密钥和 KIT05/KIT07/KIT09 仓库绑定在仓库档案的 API 接入中维护。</p>
              <p class="section-note">合同审批随页面底部统一提交，由另一位管理员审批后与本版本其他配置一起生效；审批和回滚记录统一显示在下方。</p>
              <el-button link :disabled="!auth.hasPermission('masterdata.view')" @click="router.push('/master-data/warehouses')">仓库档案 · 华磊 API 接入</el-button>
              <el-button link :disabled="!auth.hasPermission('integrations.view')" @click="router.push('/integrations/readiness')">审批仓库只读网络</el-button>
            </div>
            <div v-else-if="platform === 'best_ecapi'" class="warehouse-settings">
              <p class="section-note">百世使用 GLINK 签名认证，无需 OAuth 回调或令牌续期。客户编码、partnerId、partnerKey 在仓库档案的 API 接入中维护，网关由后台按环境选择。</p>
              <el-button link :disabled="!auth.hasPermission('masterdata.view')" @click="router.push('/master-data/warehouses')">仓库档案 · 百世 API 接入</el-button>
              <el-button link :disabled="!auth.hasPermission('integrations.view')" @click="router.push('/integrations/readiness')">审批仓库只读网络</el-button>
            </div>
            <div v-else class="form-grid compact">
              <el-form-item label="公开 App ID *"><el-input v-model="form.platforms[platform].app_id" autocomplete="off" placeholder="填写平台公开应用 ID" /></el-form-item>
              <el-form-item v-if="platform === 'tiktok'" label="Service ID"><el-input v-model="form.platforms[platform].service_id" autocomplete="off" placeholder="TikTok Shop Service ID" /></el-form-item>
              <el-form-item label="OAuth redirect_uri *"><el-input v-model="form.platforms[platform].redirect_uri" type="url" autocomplete="off" placeholder="https://.../callback" /></el-form-item>
              <template v-if="platform === 'tiktok'">
                <el-form-item label="商城直连回调地址"><el-input v-model="form.platforms[platform].shop_direct_callback_url" type="url" placeholder="https://SaaS域名/integrations/tiktok/shop-callback" /></el-form-item>
                <el-form-item label="广告直连回调地址"><el-input v-model="form.platforms[platform].ads_direct_callback_url" type="url" placeholder="https://SaaS域名/integrations/tiktok-ads/direct-callback" /></el-form-item>
                <p>直连回调经另一位管理员审批后生效，无需修改服务器环境变量。须加入 OAuth 回调白名单，并与对应连接配置和 TikTok 应用登记一致；商城与广告不可混用。已设置字段清空并审批后将关闭该直连入口。</p>
              </template>
              <el-form-item label="market *"><el-input v-model="form.platforms[platform].market" maxlength="40" placeholder="SG" /></el-form-item>
              <el-form-item v-if="platform === 'shopee'" label="region"><el-input v-model="form.platforms[platform].region" maxlength="40" placeholder="SG" /></el-form-item>
            </div>
            <details v-if="!['jifeng_wms', 'best_ecapi', 'hualei_wms', 'wildberries', 'ozon'].includes(platform)" class="advanced-endpoints" :open="openEndpointPlatform === platform">
              <summary>高级 endpoint / path 配置（{{ platformEndpointFields[platform].length }} 项）</summary>
              <div class="form-grid compact endpoint-grid">
                <el-form-item v-for="field in platformEndpointFields[platform]" :key="field.key" :label="field.label">
                  <el-input
                    v-if="field.kind === 'mapping'"
                    type="textarea"
                    :rows="2"
                    :model-value="mappingText(form.platforms[platform][field.key])"
                    :placeholder="field.placeholder"
                    @update:model-value="setMapping(platform, field.key, $event)"
                  />
                  <el-input v-else v-model="form.platforms[platform][field.key]" :type="field.kind === 'url' ? 'url' : 'text'" autocomplete="off" :placeholder="field.placeholder" />
                  <small v-if="field.kind === 'mapping'">每行填写 MARKET=HTTPS 地址；不要填写任何 Token 或 Secret。</small>
                </el-form-item>
              </div>
            </details>
          </article>
        </div>
      </fieldset>

      <div class="submit-bar">
        <el-input v-model="changeReason" maxlength="240" show-word-limit placeholder="填写本次配置变更原因（至少 5 个字符）" />
        <el-button
          type="primary"
          class="danger-action"
          :loading="saving"
          :disabled="!manageAccess.allowed || saving"
          :title="manageAccess.allowed ? '创建待审批生产环境配置版本' : manageAccess.reason"
          @click="submitVersion"
        >提交待审批版本</el-button>
      </div>
      <p v-if="!manageAccess.allowed" class="permission-note">{{ manageAccess.reason }}</p>
    </el-form>

    <el-dialog v-model="renewalOpen" title="选择 TikTok Shop 自动续期店铺" width="min(640px, 94vw)" :close-on-click-modal="!renewalSaving" :before-close="closeRenewalSelection">
      <p>此处管理当前租户的店铺续期绑定。提交后生成待审批版本，由另一位管理员审批生效。</p>
      <el-alert v-if="renewalError" :title="renewalError" type="error" :closable="false" show-icon />
      <div v-loading="renewalLoading" class="renewal-picker">
        <template v-if="renewalSelection">
          <div class="renewal-toolbar">
            <el-input v-model="renewalSearch" placeholder="搜索店铺编码或站点" clearable :disabled="renewalSaving" />
            <el-button v-if="historicalRenewalShops.length" :disabled="renewalSaving" @click="selectHistoricalRenewalShops">
              勾选历史店铺（{{ historicalRenewalShops.length }}）
            </el-button>
          </div>
          <p>已选 {{ renewalIds.length }} 家 / 可选 {{ renewalSelection.shops.length }} 家</p>
          <p v-if="renewalSelection.latest_pending">最新配置版本正在等待审批，请处理后再提交。</p>
          <p v-if="renewalSelection.unavailable_binding_count">另有 {{ renewalSelection.unavailable_binding_count }} 条当前无法匹配的既有绑定，本次保留。</p>
          <el-checkbox-group v-model="renewalIds" class="renewal-shops" :disabled="renewalSaving">
            <el-checkbox v-for="shop in filteredRenewalShops" :key="shop.id" :value="shop.id">
              {{ shop.store_code }} · {{ shop.region }}{{ shop.store_name && shop.store_name !== shop.store_code ? ' · ' + shop.store_name : '' }}{{ shop.historical ? ' · 历史绑定' : '' }}
            </el-checkbox>
          </el-checkbox-group>
          <p v-if="!filteredRenewalShops.length">{{ renewalSearch ? '未找到匹配店铺' : '当前租户暂无可选的已授权店铺' }}</p>
          <el-input v-model="renewalReason" aria-label="续期绑定变更原因" maxlength="240" :disabled="renewalSaving" />
        </template>
      </div>
      <template #footer>
        <el-button :disabled="renewalSaving" @click="renewalOpen = false">关闭</el-button>
        <el-button v-if="renewalError" :loading="renewalLoading" :disabled="renewalSaving" @click="openRenewalSelection">重新读取</el-button>
        <el-button type="primary" data-testid="save-tiktok-renewal" :loading="renewalSaving" :disabled="!renewalChanged || renewalLoading || Boolean(renewalError) || !renewalSelection?.effective_version || renewalSelection?.latest_pending" @click="submitRenewalSelection">保存并提交审批</el-button>
      </template>
    </el-dialog>
    <section class="versions-card">
      <header><div><h2>配置版本与审批记录</h2><p>版本不可直接覆盖；审批生成新的有效版本，回滚也会创建新的待审批版本。</p></div><span>{{ versions.length }} 个版本</span></header>
      <el-table v-loading="loading" :data="versions" row-key="id" empty-text="暂无配置版本">
        <el-table-column label="版本" min-width="90"><template #default="scope">v{{ scope.row.version || scope.row.number || '—' }}</template></el-table-column>
        <el-table-column label="状态" min-width="120"><template #default="scope"><el-tag :type="versionType(scope.row.status)">{{ versionStatusLabel(scope.row.status) }}</el-tag></template></el-table-column>
        <el-table-column label="创建人" min-width="130"><template #default="scope">{{ actorLabel(scope.row.created_by || scope.row.creator || scope.row.created_by_id, '—') }}</template></el-table-column>
        <el-table-column label="审批人" min-width="130"><template #default="scope">{{ actorLabel(scope.row.approved_by || scope.row.approver || scope.row.approved_by_id, '待审批') }}</template></el-table-column>
        <el-table-column label="创建时间" min-width="175"><template #default="scope">{{ dateLabel(scope.row.created_at) }}</template></el-table-column>
        <el-table-column label="变更摘要" min-width="250" show-overflow-tooltip><template #default="scope">{{ scope.row.change_summary || scope.row.reason || '—' }}</template></el-table-column>
        <el-table-column label="操作" fixed="right" min-width="230">
          <template #default="scope">
            <el-button
              v-if="scope.row.status === 'pending_approval'"
              link
              type="primary"
              :loading="actionLoading === `approve:${scope.row.id}`"
              :disabled="!approvalAccess.allowed || isOwnVersion(scope.row) || hasLegacyModuleData(scope.row) || Boolean(actionLoading)"
              :title="approvalDisabledReason(scope.row)"
              @click="approveVersion(scope.row)"
            >审批生效</el-button>
            <el-button
              v-if="canRollback(scope.row)"
              link
              type="danger"
              :loading="actionLoading === `rollback:${scope.row.id}`"
              :disabled="!rollbackAccess.allowed || Boolean(actionLoading)"
              :title="rollbackAccess.allowed ? '以该版本创建新的待审批回滚版本' : rollbackAccess.reason"
              @click="rollbackVersion(scope.row)"
            >回滚到此版本</el-button>
            <span v-if="scope.row.id === currentVersion?.id" class="current-label">当前生效</span>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </section>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { useRoute, useRouter } from 'vue-router';
import {
  approveProductionIntegrationSettingsVersion,
  createProductionIntegrationSettingsVersion,
  fetchProductionIntegrationSettings,
  fetchProductionTikTokRenewalSelection,
  saveProductionTikTokRenewalSelection,
  rollbackProductionIntegrationSettingsVersion
} from '../../api/integrations';
import { useAuthStore } from '../../stores/auth';
import { requestApi } from '../../api/request';

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const loading = ref(false);
const saving = ref(false);
const error = ref('');
const actionLoading = ref('');
const changeReason = ref('完善生产只读 API 安全门与全球刊登受控策略');
const allowedHostsText = ref('');
const redirectAllowlistText = ref('');
const allowedStoreIdsText = ref('');
const currentConfig = ref(null);
const tiktokRenewalBindingCount = ref(null);
const renewalOpen = ref(false);
const renewalLoading = ref(false);
const renewalSaving = ref(false);
const renewalError = ref('');
const renewalSelection = ref(null);
const renewalSearch = ref('');
const renewalIds = ref([]);
const renewalReason = ref('调整 TikTok Shop 店铺自动续期绑定');
const historicalRenewalShops = computed(() => renewalSelection.value?.shops.filter((shop) => shop.historical) || []);
const filteredRenewalShops = computed(() => {
  const query = renewalSearch.value.trim().toLowerCase();
  return renewalSelection.value?.shops.filter((shop) => `${shop.store_code} ${shop.region} ${shop.store_name || ''}`.toLowerCase().includes(query)) || [];
});
const renewalChanged = computed(() => {
  const existing = renewalSelection.value?.shops.filter((shop) => shop.selected).map((shop) => shop.id) || [];
  return existing.length !== renewalIds.value.length || existing.some((id) => !renewalIds.value.includes(id));
});
const autoRefreshLastSeen = ref(null);
const currentVersion = ref(null);
const pendingVersion = ref(null);
const pendingConfig = ref(null);
const versions = ref([]);
const runtime = ref({ environment: 'production', status: 'blocked', ready: false, write_enabled: false });
const source = ref('');
const networkSection = ref(null);
const custodySection = ref(null);
const listingWriteSection = ref(null);
const writeOverview = ref(null);
const platformSectionRefs = ref({});
const openEndpointPlatform = ref('');

const platformKeys = ['lazada', 'shopee', 'tiktok', 'jifeng_wms', 'best_ecapi', 'hualei_wms', 'wildberries', 'ozon'];
const platformLabels = { lazada: 'Lazada', shopee: 'Shopee', tiktok: 'TikTok Shop', jifeng_wms: '极风 WMS · 仓库', best_ecapi: '百世海外仓 · 仓库', hualei_wms: '华磊 WMS · 仓库', wildberries: 'Wildberries · 店铺', ozon: 'Ozon Seller · 店铺' };
const platformDescriptions = { lazada: 'Lazada Open Platform', shopee: 'Shopee Partner API', tiktok: 'TikTok Shop Open API', jifeng_wms: '仓库独立授权与库存只读接入', best_ecapi: 'GLINK 签名认证与仓库只读接入', hualei_wms: '合同审批后绑定仓库并进行库存只读校验', wildberries: '店铺令牌与 FBW 区域库存报告', ozon: 'Ozon Seller 店铺凭据与只读库存' };
const platformEndpointFields = {
  lazada: [
    { key: 'auth_url', label: '授权地址 auth_url', kind: 'url', placeholder: 'https://auth.lazada.com/oauth/authorize' },
    { key: 'api_host', label: 'API Host api_host', kind: 'url', placeholder: 'https://api.lazada.com' },
    { key: 'token_path', label: 'Token Path token_path', kind: 'path', placeholder: '/rest/auth/token/create' },
    { key: 'refresh_path', label: 'Refresh Path refresh_path', kind: 'path', placeholder: '/rest/auth/token/refresh' },
    { key: 'order_list_path', label: 'Order List Path order_list_path', kind: 'path', placeholder: '/rest/orders/get' },
    { key: 'order_items_path', label: 'Order Items Path order_items_path', kind: 'path', placeholder: '/rest/order/items/get' },
    { key: 'finance_transaction_path', label: 'Finance Transaction Path finance_transaction_path', kind: 'path', placeholder: '/rest/finance/transaction/details/get' }
  ],
  shopee: [
    { key: 'auth_url', label: '授权地址 auth_url', kind: 'url', placeholder: 'https://partner.shopeemobile.com/api/v2/shop/auth_partner' },
    { key: 'api_host', label: 'API Host api_host', kind: 'url', placeholder: 'https://partner.shopeemobile.com' },
    { key: 'token_path', label: 'Token Path token_path', kind: 'path', placeholder: '/api/v2/auth/token/get' },
    { key: 'refresh_path', label: 'Refresh Path refresh_path', kind: 'path', placeholder: '/api/v2/auth/access_token/get' },
    { key: 'revoke_path', label: 'Revoke Path revoke_path', kind: 'path', placeholder: '/api/v2/shop/cancel_auth_partner' },
    { key: 'shop_path', label: 'Shop Path shop_path', kind: 'path', placeholder: '/api/v2/shop/get_shop_info' },
    { key: 'order_list_path', label: 'Order List Path order_list_path', kind: 'path', placeholder: '/api/v2/order/get_order_list' },
    { key: 'order_detail_path', label: 'Order Detail Path order_detail_path', kind: 'path', placeholder: '/api/v2/order/get_order_detail' },
    { key: 'return_list_path', label: 'Return List Path return_list_path', kind: 'path', placeholder: '/api/v2/returns/get_return_list' },
    { key: 'return_detail_path', label: 'Return Detail Path return_detail_path', kind: 'path', placeholder: '/api/v2/returns/get_return_detail' },
    { key: 'product_list_path', label: '商品列表接口路径 product_list_path', kind: 'path', placeholder: '/api/v2/product/get_item_list' },
    { key: 'product_base_info_path', label: '商品基本信息接口路径 product_base_info_path', kind: 'path', placeholder: '/api/v2/product/get_item_base_info' },
    { key: 'product_model_list_path', label: '商品变体接口路径 product_model_list_path', kind: 'path', placeholder: '/api/v2/product/get_model_list' },
    { key: 'finance_list_path', label: '财务结算列表接口 finance_list_path', kind: 'path', placeholder: '/api/v2/payment/get_escrow_list' },
    { key: 'finance_detail_path', label: '财务结算详情接口 finance_detail_path', kind: 'path', placeholder: '/api/v2/payment/get_escrow_detail' }
  ],
  tiktok: [
    { key: 'auth_url', label: '默认授权地址 auth_url', kind: 'url', placeholder: 'https://auth.tiktok-shops.com' },
    { key: 'api_host', label: '默认 API Host api_host', kind: 'url', placeholder: 'https://open-api.tiktokglobalshop.com' },
    { key: 'auth_urls', label: '分市场授权地址 auth_urls', kind: 'mapping', placeholder: 'SG=https://...' },
    { key: 'api_hosts', label: '分市场 API Host api_hosts', kind: 'mapping', placeholder: 'SG=https://...' },
    { key: 'token_host', label: 'Token Host token_host', kind: 'url', placeholder: 'https://auth.tiktok-shops.com' },
    { key: 'token_path', label: 'Token Path token_path', kind: 'path', placeholder: '/api/v2/token/get' },
    { key: 'refresh_path', label: 'Refresh Path refresh_path', kind: 'path', placeholder: '/api/v2/token/refresh' },
    { key: 'revoke_path', label: 'Revoke Path revoke_path', kind: 'path', placeholder: '/api/v2/token/revoke' },
    { key: 'authorized_shops_path', label: 'Authorized Shops Path authorized_shops_path', kind: 'path', placeholder: '/authorization/202309/shops' },
    { key: 'metadata_path', label: 'Metadata Path metadata_path', kind: 'path', placeholder: '/seller/202309/permissions' },
    { key: 'order_list_path', label: 'Order List Path order_list_path', kind: 'path', placeholder: '/order/202309/orders/search' },
    { key: 'order_detail_path', label: 'Order Detail Path order_detail_path', kind: 'path', placeholder: '/order/202309/orders' },
    { key: 'return_list_path', label: 'Return List Path return_list_path', kind: 'path', placeholder: '/return_refund/202602/returns/search' },
    { key: 'product_search_path', label: '商品搜索接口路径 product_search_path', kind: 'path', placeholder: '/product/202502/products/search' },
    { key: 'product_detail_path', label: '商品详情接口路径 product_detail_path', kind: 'path', placeholder: '/product/202309/products/{product_id}' },
    { key: 'finance_statement_path', label: '财务账单列表接口 finance_statement_path', kind: 'path', placeholder: '/finance/202309/statements' },
    { key: 'finance_transaction_path', label: '财务流水接口 finance_transaction_path', kind: 'path', placeholder: '/finance/202501/statements/{statement_id}/statement_transactions' }
  ]
};
const platformPayloadKeys = {
  jifeng_wms: ['contract_approved', 'auto_refresh_enabled'],
  hualei_wms: ['contract_approved'],
  best_ecapi: ['contract_approved'],
  wildberries: ['contract_approved', 'inventory_contract_approved'],
  ozon: ['contract_approved', 'inventory_contract_approved'],
  lazada: ['contract_approved', 'auto_refresh_enabled', 'app_id', 'redirect_uri', 'auth_url', 'api_host', 'token_path', 'refresh_path', 'order_list_path', 'order_items_path', 'finance_transaction_path', 'market'],
  shopee: ['contract_approved', 'auto_refresh_enabled', 'product_contract_approved', 'app_id', 'redirect_uri', 'auth_url', 'api_host', 'token_path', 'refresh_path', 'revoke_path', 'shop_path', 'order_list_path', 'order_detail_path', 'return_list_path', 'return_detail_path', 'product_list_path', 'product_base_info_path', 'product_model_list_path', 'finance_list_path', 'finance_detail_path', 'market', 'region'],
  tiktok: ['shop_direct_callback_url', 'ads_direct_callback_url', 'contract_approved', 'auto_refresh_enabled', 'product_contract_approved', 'app_id', 'service_id', 'redirect_uri', 'market', 'auth_url', 'api_host', 'auth_urls', 'api_hosts', 'token_host', 'token_path', 'refresh_path', 'revoke_path', 'authorized_shops_path', 'metadata_path', 'creator_query_bindings', 'order_list_path', 'order_detail_path', 'return_list_path', 'product_search_path', 'product_detail_path', 'finance_statement_path', 'finance_transaction_path']
};

function createEmptyConfig() {
  return {
    network: {
      mode: '',
      security_approved: false,
      readonly_sync_enabled: false,
      allowed_hosts: [],
      oauth_redirect_allowlist: []
    },
    connection: {
      connect_timeout_seconds: 3,
      read_timeout_seconds: 8,
      max_retries: 2,
      backoff_base_seconds: 0.5,
      max_retry_wait_seconds: 8,
      max_total_wait_seconds: 15
    },
    custody: { backend: 'refuse', service_url: '', service_host: '', auth_file_path: '', ca_file_path: '', token_available: false },
    listing_write: {
      mode: 'disabled',
      emergency_stop: true,
      require_batch_approval: true,
      allowed_platforms: [],
      allowed_actions: [],
      allowed_store_ids: [],
      max_batch_size: 20
    },
    platforms: Object.fromEntries(platformKeys.map((platform) => [platform, {
      contract_approved: false, inventory_contract_approved: false, auto_refresh_enabled: false, product_contract_approved: false, app_id: '', service_id: '', redirect_uri: '', market: '', region: '',
      auth_url: '', api_host: '', auth_urls: {}, api_hosts: {}, token_host: '', token_path: '', refresh_path: '',
      revoke_path: '', shop_path: '', authorized_shops_path: '', metadata_path: '', creator_query_bindings: [], order_list_path: '', order_items_path: '', finance_transaction_path: '',
      order_detail_path: '', return_list_path: '', return_detail_path: '', product_list_path: '', product_base_info_path: '',
      product_model_list_path: '', product_search_path: '', product_detail_path: ''
    }]))
  };
}

function clone(value) {
  if (value === undefined || value === null) return value;
  return JSON.parse(JSON.stringify(value));
}

function normalizeConfig(value = {}) {
  const defaults = createEmptyConfig();
  const network = value.network || {};
  const connection = value.connection || value.retry || value.connection_retry || {};
  const rawPlatforms = Array.isArray(value.platforms)
    ? Object.fromEntries(value.platforms.map((item) => [item.platform || item.platform_code, item]))
    : (value.platforms || value.platform_configs || {});
  return {
    network: {
      ...defaults.network,
      ...network,
      allowed_hosts: Array.isArray(network.allowed_hosts) ? [...network.allowed_hosts] : [],
      oauth_redirect_allowlist: Array.isArray(network.oauth_redirect_allowlist) ? [...network.oauth_redirect_allowlist] : []
    },
    connection: { ...defaults.connection, ...connection },
    custody: { ...defaults.custody, ...(value.custody || value.credential_custody || {}) },
    listing_write: {
      ...defaults.listing_write,
      ...(value.listing_write || {}),
      allowed_platforms: Array.isArray(value.listing_write?.allowed_platforms) ? [...value.listing_write.allowed_platforms] : [],
      allowed_actions: Array.isArray(value.listing_write?.allowed_actions) ? [...value.listing_write.allowed_actions] : [],
      allowed_store_ids: Array.isArray(value.listing_write?.allowed_store_ids) ? [...value.listing_write.allowed_store_ids] : []
    },
    platforms: Object.fromEntries(platformKeys.map((platform) => [platform, {
      ...defaults.platforms[platform],
      ...(rawPlatforms[platform] || {})
    }]))
  };
}

function unpackVersions(value) {
  if (Array.isArray(value)) return value;
  if (Array.isArray(value?.results)) return value.results;
  if (Array.isArray(value?.items)) return value.items;
  return [];
}

function mappingText(value) {
  return Object.entries(value || {}).map(([market, endpoint]) => `${market}=${endpoint}`).join('\n');
}

function parseMapping(value) {
  return String(value || '').split(/\n?\n|,/).reduce((result, line) => {
    const [market, ...endpointParts] = line.split('=');
    const key = String(market || '').trim().toUpperCase();
    const endpoint = endpointParts.join('=').trim();
    if (key && endpoint) result[key] = endpoint;
    return result;
  }, {});
}

function setMapping(platform, key, value) {
  form.platforms[platform][key] = parseMapping(value);
}

function runtimeReady(config, maskedStatus = {}) {
  const network = config?.network || {};
  const custody = config?.custody || {};
  const custodyMask = maskedStatus?.custody || {};
  const platforms = config?.platforms || {};
  return Boolean(
    network.mode === 'approved-live-test'
      && network.security_approved
      && network.readonly_sync_enabled
      && network.allowed_hosts?.length
      && network.oauth_redirect_allowlist?.length
      && custody.backend && custody.backend !== 'refuse'
      && custody.service_url && custody.service_host
      && custodyMask.token_available
      && platformKeys.filter(platform => !['best_ecapi', 'hualei_wms', 'wildberries', 'ozon'].includes(platform)).every((platform) => {
        const item = platforms[platform] || {};
        if (['jifeng_wms', 'best_ecapi', 'hualei_wms'].includes(platform)) return item.contract_approved;
        return item.contract_approved && item.app_id && item.redirect_uri && (item.api_host || Object.keys(item.api_hosts || {}).length) && item.market;
      })
  );
}

function hydrate(data = {}) {
  autoRefreshLastSeen.value = data.auto_refresh_last_seen_at || null;
  const effective = data.effective_config || data.config || data.runtime?.config || data.effective?.value || data.effective || data.current?.config || {};
  const tiktok = effective.platforms?.tiktok;
  tiktokRenewalBindingCount.value = tiktok ? (tiktok.auto_refresh_bindings?.length ?? 0) : null;
  const normalized = normalizeConfig(effective);
  currentConfig.value = clone(normalized);
  Object.assign(form, normalized);
  allowedHostsText.value = normalized.network.allowed_hosts.join('\n');
  redirectAllowlistText.value = normalized.network.oauth_redirect_allowlist.join('\n');
  allowedStoreIdsText.value = normalized.listing_write.allowed_store_ids.join('\n');
  const maskedStatus = data.masked_status || data.runtime?.masked_status || {};
  form.custody.token_available = Boolean(maskedStatus?.custody?.token_available);
  const runtimePayload = data.runtime && typeof data.runtime === 'object' ? data.runtime : {};
  const ready = runtimePayload.ready ?? (runtimePayload.valid === false ? false : runtimeReady(normalized, maskedStatus));
  runtime.value = {
    environment: 'production',
    status: ready ? 'ready' : (runtimePayload.valid === false ? 'invalid' : 'blocked'),
    ready,
    write_enabled: false,
    checked_at: data.checked_at || runtimePayload.checked_at || null,
    message: data.validation_error || runtimePayload.validation_error || (ready ? '生产只读安全门已通过；全球刊登生产策略独立受控。' : 'API 同步写入关闭；全球刊登生产策略仍需配置与审批。'),
    ...runtimePayload,
    status: runtimePayload.status || (ready ? 'ready' : (runtimePayload.valid === false ? 'invalid' : 'blocked')),
    ready: runtimePayload.ready ?? ready,
    write_enabled: false
  };
  source.value = data.source || data.effective_source || runtimePayload.source || 'unknown';
  versions.value = unpackVersions(data.versions || data.version_history);
  const currentMeta = [data.current_version, data.effective].find((item) => item && typeof item === 'object' && !Array.isArray(item) && ('version' in item || 'number' in item));
  const effectiveVersionNumber = data.effective_version === null || data.effective_version === undefined || data.effective_version === '' ? null : Number(data.effective_version);
  currentVersion.value = currentMeta || (Number.isFinite(effectiveVersionNumber) ? { id: data.version_id, version: effectiveVersionNumber, status: 'effective' } : versions.value.find((item) => ['effective', 'active', 'approved'].includes(item.status))) || null;
  const pendingMeta = data.pending_version && typeof data.pending_version === 'object' ? data.pending_version : data.pending?.value && typeof data.pending.value === 'object' ? data.pending.value : null;
  pendingVersion.value = pendingMeta || versions.value.find((item) => ['pending_approval', 'pending', 'draft'].includes(item.status)) || null;
  pendingConfig.value = data.pending_config || data.pending?.value || data.pending?.config || pendingVersion.value?.value || null;
}

const form = reactive(createEmptyConfig());
const sourceLabel = computed(() => ({
  system_database: '系统数据库', database: '系统数据库', environment: '部署环境', env: '部署环境', default: '默认值', unknown: '未标明', invalid_environment: '部署环境无效', invalid_database: '系统数据库无效'
}[source.value] || source.value || '未标明'));
const viewerAccess = computed(() => systemActionAccess('config.view'));
const manageAccess = computed(() => systemActionAccess('config.manage'));
const approvalAccess = computed(() => systemActionAccess('config.approve'));
const rollbackAccess = computed(() => systemActionAccess('config.rollback'));

function systemActionAccess(permission) {
  const missing = [permission, 'config.system.manage'].filter((code) => !auth.hasPermission(code));
  return { allowed: missing.length === 0, disabled: missing.length > 0, reason: missing.length ? `缺少操作权限：${missing.join('、')}` : '' };
}

function splitLines(value) {
  return [...new Set(String(value || '').split(/\n?\n|,/).map((item) => item.trim()).filter(Boolean))];
}

function parseStoreIdInput(value) {
  const tokens = String(value || '').split(/\n?\n|,/).map((item) => item.trim()).filter(Boolean);
  const invalid = tokens.filter((item) => !/^[1-9]\d*$/.test(item) || !Number.isSafeInteger(Number(item)));
  return {
    invalid,
    values: [...new Set(tokens.filter((item) => !invalid.includes(item)).map((item) => Number(item)))]
  };
}

function buildPayload() {
  const { token_available: _tokenAvailable, ...custody } = form.custody;
  const platforms = Object.fromEntries(platformKeys.map((platform) => [
    platform,
    Object.fromEntries(platformPayloadKeys[platform].map((key) => [key, clone(form.platforms[platform][key])]))
  ]));
  return {
    network: {
      ...clone(form.network),
      allowed_hosts: splitLines(allowedHostsText.value),
      oauth_redirect_allowlist: splitLines(redirectAllowlistText.value)
    },
    connection: clone(form.connection),
    custody: clone(custody),
    listing_write: {
      ...clone(form.listing_write),
      require_batch_approval: true,
      allowed_store_ids: parseStoreIdInput(allowedStoreIdsText.value).values
    },
    platforms
  };
}

function isDangerousChange() {
  const previous = currentConfig.value || createEmptyConfig();
  return Boolean(
    (form.network.mode === 'approved-live-test' && previous.network.mode !== 'approved-live-test')
      || (form.network.security_approved && !previous.network.security_approved)
      || (form.network.readonly_sync_enabled && !previous.network.readonly_sync_enabled)
      || platformKeys.some((platform) => form.platforms[platform].contract_approved && !previous.platforms[platform].contract_approved)
      || ['lazada', 'shopee', 'tiktok', 'jifeng_wms'].some((platform) => form.platforms[platform].auto_refresh_enabled && !previous.platforms[platform].auto_refresh_enabled)
      || ['shopee', 'tiktok'].some((platform) => form.platforms[platform].product_contract_approved && !previous.platforms[platform].product_contract_approved)
      || (form.listing_write.mode === 'controlled' && previous.listing_write.mode !== 'controlled')
      || (form.listing_write.emergency_stop === false && previous.listing_write.emergency_stop !== false)
  );
}

const listingWriteLabel = computed(() => (
  currentConfig.value?.listing_write?.mode === 'controlled'
    && currentConfig.value?.listing_write?.emergency_stop === false
    ? '受控已生效'
    : '当前关闭'
));

async function load() {
  loading.value = true;
  error.value = '';
  if (!viewerAccess.value.allowed) {
    error.value = viewerAccess.value.reason;
    loading.value = false;
    return;
  }
  try {
    const response = await fetchProductionIntegrationSettings();
    if (!response?.success) throw new Error(response?.message || '读取生产环境配置失败。');
    hydrate(response.data || {});
  } catch (loadError) {
    error.value = loadError?.message || '读取生产环境配置失败。';
  } finally {
    loading.value = false;
  }
}

async function openRenewalSelection() {
  if (!manageAccess.value.allowed || renewalLoading.value || renewalSaving.value) return;
  renewalOpen.value = true;
  renewalLoading.value = true;
  renewalError.value = '';
  renewalSelection.value = null;
  renewalSearch.value = '';
  renewalIds.value = [];
  try {
    const response = await fetchProductionTikTokRenewalSelection();
    if (!response?.success || !Array.isArray(response.data?.shops)) throw new Error('读取店铺续期配置失败。');
    renewalSelection.value = response.data;
    renewalIds.value = response.data.shops.filter((shop) => shop.selected).map((shop) => shop.id);
  } catch (error) {
    renewalError.value = error?.message || '读取店铺续期配置失败。';
  } finally {
    renewalLoading.value = false;
  }
}

function closeRenewalSelection(done) {
  if (!renewalSaving.value) done();
}

function selectHistoricalRenewalShops() {
  renewalIds.value = [...new Set([...renewalIds.value, ...historicalRenewalShops.value.map((shop) => shop.id)])];
}

async function submitRenewalSelection() {
  const selection = renewalSelection.value;
  if (!manageAccess.value.allowed || !selection || !renewalChanged.value || renewalSaving.value || renewalError.value) return;
  const reason = renewalReason.value.trim();
  if (reason.length < 5) return ElMessage.warning('请填写至少 5 个字符的续期绑定变更原因。');
  renewalSaving.value = true;
  try {
    const response = await saveProductionTikTokRenewalSelection({
      effective_version: selection.effective_version,
      latest_version: selection.latest_version,
      authorization_ids: [...renewalIds.value],
      change_reason: reason
    });
    if (!response?.success || !response.data?.version?.version) throw new Error('提交结果未确认，请刷新配置版本记录。');
    ElMessage.success(`v${response.data.version.version} 已提交，等待审批。`);
    renewalOpen.value = false;
    await load();
  } catch (error) {
    renewalError.value = error?.message || '提交结果未确认，请刷新配置版本记录。';
    await load();
  } finally {
    renewalSaving.value = false;
  }
}

async function submitVersion() {
  if (!manageAccess.value.allowed || saving.value) {
    if (!manageAccess.value.allowed) ElMessage.warning(manageAccess.value.reason);
    return;
  }
  if (changeReason.value.trim().length < 5) return ElMessage.warning('请填写至少 5 个字符的配置变更原因。');
  const storeIdInput = parseStoreIdInput(allowedStoreIdsText.value);
  if (storeIdInput.invalid.length) return ElMessage.warning(`店铺 ID 必须为正整数：${storeIdInput.invalid.slice(0, 3).join('、')}`);
  if (storeIdInput.values.length > 500) return ElMessage.warning('允许生产刊登的店铺最多配置 500 个。');
  const payload = { value: buildPayload(), change_reason: changeReason.value.trim() };
  if (!payload.value.custody.backend) return ElMessage.warning('请选择密钥托管后端；若尚未配置可选择拒绝/关闭。');
  saving.value = true;
  try {
    if (isDangerousChange()) {
      await ElMessageBox.confirm(
        '本次变更将启用全球刊登独立受控生产通道或解除紧急停止。提交后不会立即生效，仍需版本审批、刊登资料审批、每批显式确认以及网络、合同和密钥托管安全门；API 数据同步写入仍保持关闭。是否继续？',
        '确认提交高风险配置',
        { type: 'warning', confirmButtonText: '确认提交', cancelButtonText: '取消' }
      );
    }
    const response = await createProductionIntegrationSettingsVersion(payload);
    if (!response?.success) return ElMessage.error(response?.message || '生产环境配置版本创建失败。');
    ElMessage.success('待审批配置版本已创建。');
    await load();
  } catch (submitError) {
    if (submitError === 'cancel' || submitError === 'close') return;
    if (submitError?.code === 'ECONNABORTED' || /timeout/i.test(submitError?.message || '')) {
      await load();
      ElMessage.warning('提交请求超时，已刷新版本状态。请先核对待审批版本，避免重复提交。');
      return;
    }
    ElMessage.error(submitError?.message || '生产环境配置版本创建失败。');
  } finally {
    saving.value = false;
  }
}

async function approveVersion(version) {
  if (hasLegacyModuleData(version)) {
    ElMessage.warning('该历史版本混入模块发布配置，请分别提交生产配置和模块版本。');
    return;
  }
  if (isOwnVersion(version)) {
    ElMessage.warning('创建人不能审批自己的版本。');
    return;
  }
  if (!approvalAccess.value.allowed || actionLoading.value || !version?.id) {
    if (!approvalAccess.value.allowed) ElMessage.warning(approvalAccess.value.reason);
    return;
  }
  try {
    await ElMessageBox.confirm(`确认审批生产环境配置 v${version.version}？审批后 API 数据同步仍只读；全球刊登是否进入生产队列由独立策略、刊登资料审批和每批显式确认控制。`, '审批生产环境配置', { type: 'warning', confirmButtonText: '确认审批', cancelButtonText: '取消' });
  } catch (reason) {
    if (reason === 'cancel' || reason === 'close') return;
    throw reason;
  }
  actionLoading.value = `approve:${version.id}`;
  try {
    const response = await approveProductionIntegrationSettingsVersion(version.id);
    if (!response?.success) return ElMessage.error(response?.message || '配置版本审批失败。');
    ElMessage.success('生产环境配置版本已审批。');
    await load();
  } finally {
    actionLoading.value = '';
  }
}

async function rollbackVersion(version) {
  if (!rollbackAccess.value.allowed || actionLoading.value || !version?.id) {
    if (!rollbackAccess.value.allowed) ElMessage.warning(rollbackAccess.value.reason);
    return;
  }
  try {
    await ElMessageBox.confirm(`确认以 v${version.version} 创建新的回滚待审批版本？原始版本和审计记录不会被覆盖。`, '回滚生产环境配置', { type: 'warning', confirmButtonText: '确认回滚', cancelButtonText: '取消' });
  } catch (reason) {
    if (reason === 'cancel' || reason === 'close') return;
    throw reason;
  }
  actionLoading.value = `rollback:${version.id}`;
  try {
    const response = await rollbackProductionIntegrationSettingsVersion(version.id);
    if (!response?.success) return ElMessage.error(response?.message || '配置版本回滚失败。');
    ElMessage.success('回滚待审批版本已创建。');
    await load();
  } finally {
    actionLoading.value = '';
  }
}

function versionLabel(version) { return version?.version || version?.number ? `v${version.version || version.number}` : '—'; }
function actorLabel(actor, fallback = '—') {
  if (actor === null || actor === undefined || actor === '') return fallback;
  if (typeof actor === 'string' || typeof actor === 'number') return String(actor);
  return actor.username || actor.name || actor.email || actor.id || actor.user_id || fallback;
}
function isOwnVersion(version) {
  const currentUser = auth.currentUser || {};
  const currentIds = [currentUser.id, currentUser.user_id, currentUser.username].filter((value) => value !== undefined && value !== null && value !== '');
  const creator = version?.created_by || version?.creator;
  const creatorIds = [version?.created_by_id, creator?.id, creator?.user_id, creator?.username].filter((value) => value !== undefined && value !== null && value !== '');
  return currentIds.length > 0 && creatorIds.some((value) => currentIds.some((current) => String(current) === String(value)));
}
function approvalDisabledReason(version) {
  if (hasLegacyModuleData(version)) return '该历史版本混入模块发布配置，不能审批；请拆分后重新提交';
  if (isOwnVersion(version)) return '创建人不能审批自己的版本';
  return approvalAccess.value.allowed ? '审批该生产环境配置版本' : approvalAccess.value.reason;
}
function hasLegacyModuleData(version) {
  return Boolean(version?.value && typeof version.value === 'object' && 'modules' in version.value);
}
function dateLabel(value) { return value ? String(value).replace('T', ' ').slice(0, 19) : '—'; }
function modeLabel(value) { return ({ '': '关闭生产访问', 'approved-live-test': '批准的生产只读' }[value] || value || '—'); }
function versionStatusLabel(value) { return ({ effective: '当前生效', active: '当前生效', pending_approval: '待审批', pending: '待审批', approved: '已批准', superseded: '已替代', rolled_back: '已回滚' }[value] || value || '未知'); }
function versionType(value) { return ['effective', 'active', 'approved'].includes(value) ? 'success' : ['pending_approval', 'pending'].includes(value) ? 'warning' : 'info'; }
function canRollback(version) { return Boolean(version?.id && !['pending_approval', 'pending', 'draft'].includes(version.status) && String(version.id) !== String(currentVersion.value?.id)); }

function setPlatformSectionRef(platform, element) {
  if (element) platformSectionRefs.value[platform] = element;
  else delete platformSectionRefs.value[platform];
}

async function focusFromRoute() {
  const requestedPlatform = String(route.query.platform || '').toLowerCase();
  const requestedFocus = String(route.query.focus || '').toLowerCase();
  if (requestedPlatform && platformKeys.includes(requestedPlatform)) {
    openEndpointPlatform.value = requestedPlatform;
    await nextTick();
    platformSectionRefs.value[requestedPlatform]?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }
  const target = requestedFocus === 'custody'
    ? custodySection.value
    : requestedFocus === 'write'
      ? (listingWriteSection.value || writeOverview.value)
      : requestedFocus
        ? networkSection.value
        : null;
  target?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

onMounted(async () => {
  await load();
  await nextTick();
  await focusFromRoute();
});
watch(() => `${route.query.focus || ''}:${route.query.platform || ''}`, () => { focusFromRoute(); });
</script>

<style scoped>
.production-settings-page { display: grid; gap: 16px; color: #14213a; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; }
.page-header h1 { margin: 0; color: #172033; font-size: 26px; }
.page-header > div:first-child > p:last-child { max-width: 760px; margin: 7px 0 0; color: #607087; line-height: 1.6; }
.eyebrow { margin: 0 0 6px; color: #64748b; font-size: 12px; font-weight: 700; }
.header-actions { display: flex; align-items: center; gap: 10px; }
.overview-grid { display: grid; grid-template-columns: repeat(4, minmax(150px, 1fr)); gap: 12px; }
.overview-card, .runtime-card, .settings-section, .versions-card { overflow: hidden; border: 1px solid #d9e2ec; border-radius: 8px; background: #fff; }
.overview-card { min-height: 92px; padding: 15px 16px; }
.overview-card.is-pending { border-color: #f1c88a; background: #fffaf1; }
.overview-card span, .overview-card small { display: block; color: #64748b; font-size: 12px; }
.overview-card strong { display: block; margin: 7px 0 4px; color: #172033; font-size: 19px; }
.overview-card small { line-height: 1.45; }
.runtime-card > header, .versions-card > header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 15px 16px; }
.runtime-card h2, .versions-card h2 { margin: 0; color: #273449; font-size: 17px; }
.runtime-card header p, .versions-card header p { margin: 6px 0 0; color: #718096; font-size: 12px; }
.runtime-card header > .el-tag, .versions-card > header > span { flex: 0 0 auto; color: #607087; font-size: 12px; }
.runtime-grid { display: grid; grid-template-columns: repeat(6, 1fr); margin: 0; border-top: 1px solid #e5ebf2; }
.runtime-grid div { min-width: 0; padding: 12px 14px; border-right: 1px solid #e5ebf2; }
.runtime-grid div:last-child { border-right: 0; }
.runtime-grid dt { color: #718096; font-size: 12px; }
.runtime-grid dd { margin: 5px 0 0; overflow-wrap: anywhere; font-size: 13px; font-weight: 650; }
.settings-form { display: grid; gap: 16px; }
.settings-section { min-width: 0; margin: 0; padding: 17px 16px 5px; }
.settings-section legend { padding: 0 8px; color: #26364d; font-size: 16px; font-weight: 700; }
.section-note { margin: -2px 0 15px; color: #718096; font-size: 12px; line-height: 1.6; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.form-grid.compact { gap: 0 12px; }
.form-grid .wide { grid-column: 1 / -1; }
.settings-section :deep(.el-input-number) { width: 100%; }
.settings-section :deep(.el-form-item) { margin-bottom: 16px; }
.settings-section :deep(.el-form-item__label) { padding-bottom: 5px; line-height: 18px; }
.settings-section small { display: block; margin-top: 5px; color: #7b8798; font-size: 11px; line-height: 1.5; }
.listing-write-section { border-color: #e6b566; }
.check-group { display: flex; flex-wrap: wrap; gap: 8px 18px; min-height: 32px; align-items: center; }
.readonly-value { display: flex; align-items: center; gap: 9px; min-height: 32px; }
.readonly-value small { margin: 0; }
.platform-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.platform-card { min-width: 0; padding: 14px; border: 1px solid #dce5ef; border-radius: 7px; background: #f9fbfd; }
.platform-card > header { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; margin-bottom: 13px; }
.platform-card > header strong, .platform-card > header small { display: block; }
.platform-card > header small { margin-top: 4px; color: #718096; font-size: 11px; }
.submit-bar { display: flex; align-items: center; gap: 12px; }
.submit-bar .el-input { flex: 1; }
.renewal-toolbar { display: flex; flex-wrap: wrap; gap: 8px; }
.renewal-toolbar .el-input { flex: 1 1 180px; }
.renewal-shops { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); max-height: 300px; overflow: auto; margin-bottom: 12px; }
.danger-action { color: #fff !important; border-color: #d94841 !important; background: #d94841 !important; }
.permission-note { margin: -7px 0 0; color: #b45309; font-size: 12px; }
.current-label { color: #07835c; font-size: 12px; }
.versions-card :deep(.el-table th.el-table__cell) { color: #40516a; background: #f4f7fa; }
.versions-card :deep(.el-table .cell) { line-height: 1.4; }
@media (max-width: 1100px) { .overview-grid { grid-template-columns: repeat(2, minmax(150px, 1fr)); }.runtime-grid { grid-template-columns: repeat(3, 1fr); }.runtime-grid div:nth-child(3) { border-right: 0; } .platform-grid { grid-template-columns: 1fr; } }
@media (max-width: 700px) { .page-header { flex-direction: column; }.overview-grid { grid-template-columns: 1fr; }.runtime-grid { grid-template-columns: 1fr 1fr; }.runtime-grid div:nth-child(3) { border-right: 1px solid #e5ebf2; }.runtime-grid div:nth-child(2n) { border-right: 0; }.form-grid { grid-template-columns: 1fr; }.form-grid .wide { grid-column: auto; }.submit-bar { align-items: stretch; flex-direction: column; }.submit-bar .el-button { width: 100%; } }
</style>
