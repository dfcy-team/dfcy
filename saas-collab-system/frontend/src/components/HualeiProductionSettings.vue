<template>
  <section class="hualei-settings" :aria-busy="loading">
    <header class="card-head">
      <div>
        <h2>华磊 WMS · 仓库</h2>
        <p class="eyebrow">签名认证与库存只读接入</p>
      </div>
      <span class="status" :class="snapshot.contract_approved ? 'on' : 'off'">
        {{ snapshot.contract_approved ? '合同已批准' : '合同未批准' }}
      </span>
    </header>

    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-if="message" class="notice success" role="status">{{ message }}</p>

    <div class="card-body">
      <div class="change-box">
        <p v-if="!snapshot.current_version && snapshot.contract_approved" class="help">当前沿用既有只读审批；首次提交并获批后，将按版本记录管理后续变更。</p>
        <p class="field-label">合同审批状态</p>
        <label class="check-row">
          <input v-model="desiredApproved" type="checkbox" role="switch" aria-label="批准华磊库存只读接口合同" :disabled="!snapshot.permissions.can_create || busy">
          <span>{{ desiredApproved ? "已批准" : "未批准" }}</span>
        </label>
        <label class="field-label" for="hualei-reason">变更原因</label>
        <textarea id="hualei-reason" v-model.trim="reason" rows="2" maxlength="240"
          placeholder="填写变更原因（5–240 字）" :disabled="!snapshot.permissions.can_create || busy" />
        <div class="action-row">
          <span class="muted">{{ reason.length }}/240</span>
          <button type="button" class="primary" :disabled="!canSubmit" @click="submitVersion">
            {{ submitting ? '提交中…' : '提交待审批版本' }}
          </button>
        </div>
        <p class="help">提交后须由另一位有权限的管理员审批才会生效。此审批不代表仓库已连接，也不会启用同步任务。</p>
      </div>

      <p class="help">华磊使用客户代码和 API 访问密钥签名，无需 OAuth 回调或令牌续期。客户代码、托管密钥和 KIT05/KIT07/KIT09 仓库绑定在仓库档案的 API 接入中维护。</p>
      <p class="help">本卡片单独提交合同版本，由另一位管理员审批；下方全局配置提交不包含华磊。</p>
      <div class="links">
        <a href="/master-data/warehouses">仓库档案 · 维护各仓接入与连接校验</a>
        <a href="/integrations/readiness">生产准入 · 审批仓库只读网络</a>
        <a href="/integrations/sync-jobs">库存同步任务</a>
      </div>

      <div class="history-head">
        <h3>审批记录</h3>
        <button type="button" class="quiet" :disabled="busy" @click="load">刷新</button>
      </div>
      <p v-if="!snapshot.versions.length" class="muted">暂无合同审批版本。</p>
      <article v-for="version in snapshot.versions" :key="version.id" class="version-row">
        <div class="version-copy">
          <strong>版本 {{ version.version }}</strong>
          <span class="version-state">{{ versionLabel(version) }}</span>
          <span class="version-state">{{ version.value === true ? '批准只读接入' : version.value === false ? '撤销只读接入' : '内容无效' }}</span>
          <small>{{ version.change_reason || '未填写原因' }}</small>
        </div>
        <div class="version-actions">
          <button type="button" v-if="version.can_approve && typeof version.value === 'boolean'" class="primary small" :disabled="busy" @click="approve(version)">
            {{ busyVersion === version.id ? '处理中…' : `审批${version.value === true ? '批准' : '撤销'}只读接入` }}
          </button>
          <button type="button" v-if="version.can_rollback" class="quiet small" :disabled="busy" @click="rollback(version)">创建回滚待审批版本</button>
        </div>
      </article>
    </div>
  </section>
</template>

<script>
const EMPTY = () => ({ contract_approved: false, latest_version: 0, current_version: null,
  pending_version: null, versions: [], permissions: { can_create: false, can_approve: false, can_rollback: false } });

export default {
  name: 'HualeiProductionSettings',
  props: { requestApi: { type: Function, required: true } },
  data() { return { snapshot: EMPTY(), desiredApproved: false, reason: '', loading: false,
    submitting: false, busyVersion: null, error: '', message: '', alive: true, requestGeneration: 0 }; },
  computed: {
    busy() { return this.loading || this.submitting || this.busyVersion !== null; },
    canSubmit() { return this.snapshot.permissions.can_create && this.reason.length >= 5 && this.reason.length <= 240
      && (this.desiredApproved !== this.snapshot.contract_approved || this.snapshot.current_version === null)
      && !this.busy; }
  },
  mounted() { this.load(); },
  beforeUnmount() { this.alive = false; this.requestGeneration += 1; },
  methods: {
    async call(method, url, data) {
      return this.requestApi({ method, url, ...(data === undefined ? {} : { data }), noMockFallback: true });
    },
    applySnapshot(response) {
      if (!response?.success || !response.data || typeof response.data !== 'object') throw new Error(response?.message || '读取华磊合同配置失败。');
      const value = response.data;
      this.snapshot = { ...EMPTY(), ...value, permissions: { ...EMPTY().permissions, ...(value.permissions || {}) },
        versions: Array.isArray(value.versions) ? value.versions : [] };
      this.desiredApproved = Boolean(value.contract_approved);
    },
    async load() {
      if (this.submitting || this.busyVersion !== null) return;
      const generation = ++this.requestGeneration;
      this.loading = true; this.error = ''; this.message = '';
      try {
        const response = await this.call('get', '/api/internal/integrations/production-settings/hualei/');
        if (!this.alive || generation !== this.requestGeneration) return;
        this.applySnapshot(response);
      } catch (error) {
        if (this.alive && generation === this.requestGeneration) this.error = error?.message || '读取华磊合同配置失败。';
      } finally { if (this.alive && generation === this.requestGeneration) this.loading = false; }
    },
    async refreshAfter(response, successMessage) {
      this.applySnapshot(response); this.message = successMessage; this.reason = '';
    },
    async submitVersion() {
      if (!this.canSubmit) return;
      const desired = this.desiredApproved;
      const verb = desired ? '批准' : '撤销';
      if (!window.confirm(`确认提交“${verb}华磊库存只读接入”合同版本？提交后需要另一位管理员审批。`)) return;
      const generation = ++this.requestGeneration;
      this.loading = false; this.submitting = true; this.error = ''; this.message = '';
      try {
        const response = await this.call('post', '/api/internal/integrations/production-settings/hualei/', {
          contract_approved: desired,
          expected_effective_version: this.snapshot.current_version?.version || 0,
          expected_latest_version: this.snapshot.latest_version,
          change_reason: this.reason
        });
        if (!this.alive || generation !== this.requestGeneration) return;
        await this.refreshAfter(response, '变更已提交，等待另一位管理员审批。');
      } catch (error) { if (this.alive) this.error = error?.message || '提交华磊合同变更失败。'; }
      finally { if (this.alive) this.submitting = false; }
    },
    async approve(version) {
      if (this.busy || !version?.can_approve || typeof version.value !== 'boolean' || !this.snapshot.permissions.can_approve) return;
      const verb = version.value === true ? '批准' : '撤销';
      if (!window.confirm(`确认审批版本 ${version.version}：${verb}华磊库存只读接入？`)) return;
      const generation = ++this.requestGeneration;
      this.loading = false; this.busyVersion = version.id; this.error = ''; this.message = '';
      try {
        const response = await this.call('post', `/api/internal/integrations/production-settings/hualei/versions/${version.id}/approve/`, {
          expected_effective_version: this.snapshot.current_version?.version || 0,
          expected_latest_version: this.snapshot.latest_version,
          change_reason: `审批华磊WMS合同配置版本${version.version}`
        });
        if (!this.alive || generation !== this.requestGeneration) return;
        await this.refreshAfter(response, '华磊合同配置版本已审批生效。');
      } catch (error) { if (this.alive) this.error = error?.message || '审批华磊合同配置失败。'; }
      finally { if (this.alive) this.busyVersion = null; }
    },
    async rollback(version) {
      if (this.busy || !version?.can_rollback || !this.snapshot.permissions.can_rollback) return;
      const changeReason = window.prompt('填写创建回滚待审批版本的原因（至少 5 个字）', `回滚华磊WMS合同配置至版本${version.version}`);
      if (!changeReason || changeReason.trim().length < 5 || changeReason.trim().length > 240) return;
      const generation = ++this.requestGeneration;
      this.loading = false; this.busyVersion = version.id; this.error = ''; this.message = '';
      try {
        const response = await this.call('post', `/api/internal/integrations/production-settings/hualei/versions/${version.id}/rollback/`, {
          expected_effective_version: this.snapshot.current_version?.version || 0,
          expected_latest_version: this.snapshot.latest_version,
          change_reason: changeReason.trim()
        });
        if (!this.alive || generation !== this.requestGeneration) return;
        await this.refreshAfter(response, '回滚版本已创建，等待审批。');
      } catch (error) { if (this.alive) this.error = error?.message || '创建华磊回滚版本失败。'; }
      finally { if (this.alive) this.busyVersion = null; }
    },
    versionLabel(version) {
      if (version.status === 'effective') return '当前生效';
      if (version.status === 'superseded') return '曾经生效';
      if (version.status === 'pending_approval') return '待审批';
      return version.status || '未知状态';
    }
  }
};
</script>

<style scoped>
.hualei-settings{background:#fff;border:1px solid #e5eaf1;border-radius:14px;box-shadow:0 4px 18px #1d35570b;color:#243449;overflow:hidden}.card-head{align-items:flex-start;border-bottom:1px solid #edf0f4;display:flex;gap:16px;justify-content:space-between;padding:22px 24px}.eyebrow{color:#4777b8;font-size:12px;font-weight:700;letter-spacing:.04em;margin:0 0 6px}.card-head h2{font-size:19px;margin:0}.muted,.help{color:#6d7b8e;font-size:13px;line-height:1.55}.muted{margin:6px 0 0}.status{border-radius:999px;font-size:12px;font-weight:700;padding:6px 10px;white-space:nowrap}.status.on{background:#eaf7ef;color:#21834a}.status.off{background:#fff5e8;color:#a56308}.card-body{padding:20px 24px}.change-box{background:#f7f9fc;border:1px solid #edf0f4;border-radius:10px;padding:16px}.check-row{align-items:center;display:flex;gap:9px;font-weight:600}.check-row input{accent-color:#3478d4;height:16px;width:16px}.field-label{display:block;font-size:13px;font-weight:600;margin:16px 0 7px}.change-box textarea{border:1px solid #d5dce6;border-radius:7px;box-sizing:border-box;font:inherit;min-height:62px;padding:9px;resize:vertical;width:100%}.action-row{align-items:center;display:flex;justify-content:space-between;margin-top:9px}.action-row .muted{font-size:12px}.primary,.quiet{border:0;border-radius:7px;cursor:pointer;font:inherit;font-size:13px;padding:9px 14px}.primary{background:#3478d4;color:white}.quiet{background:#eef2f7;color:#38516e}.primary:disabled,.quiet:disabled{cursor:not-allowed;opacity:.5}.small{font-size:12px;padding:7px 10px}.help{margin:10px 0 0}.links{display:flex;flex-wrap:wrap;gap:12px 22px;padding:18px 2px}.links a{color:#2873c8;font-size:13px;text-decoration:none}.links a:hover{text-decoration:underline}.history-head{align-items:center;border-top:1px solid #edf0f4;display:flex;justify-content:space-between;padding-top:14px}.history-head h3{font-size:15px;margin:0}.version-row{align-items:center;border-bottom:1px solid #edf0f4;display:flex;gap:16px;justify-content:space-between;padding:12px 0}.version-copy{display:grid;gap:4px}.version-state{color:#64758b;font-size:12px}.version-copy small{color:#7b8795;font-size:12px}.version-actions{display:flex;flex-wrap:wrap;gap:7px}.notice{border-radius:8px;margin:14px 24px 0;padding:10px 12px}.notice.error{background:#fff0f0;color:#a32626}.notice.success{background:#edf8f0;color:#217342}@media(max-width:640px){.card-head,.version-row{align-items:flex-start;flex-direction:column}.card-body{padding:16px}.notice{margin-left:16px;margin-right:16px}}
.hualei-settings{min-width:0;border-radius:7px;box-shadow:none;background:#f9fbfd}.card-head{padding:14px;gap:8px;flex-wrap:wrap}.card-head h2{font-size:14px}.card-body{padding:14px}.status{white-space:normal;border:1px solid #c2e7b0;border-radius:4px;padding:3px 7px;font-size:12px;font-weight:400}.muted,.help{font-size:12px}.eyebrow{font-weight:400;letter-spacing:0}.change-box{padding:10px}.version-row{flex-wrap:wrap}
.check-row input{appearance:none;width:30px;height:16px;min-width:30px;border:0;border-radius:12px;background:#c0c4cc;position:relative;cursor:pointer}.check-row input:checked{background:#2668f5}.check-row input::before{content:"";position:absolute;top:2px;left:2px;width:12px;height:12px;background:white;border-radius:50%}.check-row input:checked::before{left:16px}.check-row input:focus-visible{outline:2px solid #3478d4;outline-offset:2px}.check-row input:disabled{opacity:.5;cursor:not-allowed}.card-head{border-bottom:0}.card-head .eyebrow{margin:6px 0 0;color:#718096}.card-body{padding-top:0}
</style>
