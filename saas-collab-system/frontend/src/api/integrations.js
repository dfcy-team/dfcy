import { masterDataMocks } from '../mock/masterData';
import { requestApi, requestWithMockFallback } from './request';

export const fetchLazadaOperations = () => requestApi({ method: 'get', url: '/api/internal/integrations/lazada-api/operations/', noMockFallback: true });
export const fetchLazadaReadHistory = (id) => requestApi({ method: 'get', url: `/api/internal/integrations/lazada-authorizations/${id}/operations/`, noMockFallback: true });
export const executeLazadaRead = (id, data) => requestApi({ method: 'post', url: `/api/internal/integrations/lazada-authorizations/${id}/operations/`, data, timeout: 60000, noMockFallback: true });

export const completeTikTokDirectAuthorization = (data) => requestApi({
  method: 'post', url: '/api/internal/integrations/store-authorizations/oauth/tiktok-direct-callback/',
  data, timeout: 60000, noMockFallback: true, _authRetried: true,
});
const tikTokBindingUrl = (id) => {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) throw new Error('Invalid binding ID');
  return `/api/internal/integrations/store-authorizations/oauth/tiktok-shop-bindings/${id}/`;
};
export const fetchTikTokShopBinding = (id) => requestApi({ method: 'get', url: tikTokBindingUrl(id), noMockFallback: true });
export const confirmTikTokShopBinding = (id, platformStoreId) => requestApi({
  method: 'post', url: `${tikTokBindingUrl(id)}confirm/`, data: { platform_store_id: platformStoreId },
  timeout: 60000, noMockFallback: true, _authRetried: true,
});
export const cancelTikTokShopBinding = (id) => requestApi({
  method: 'post', url: `${tikTokBindingUrl(id)}cancel/`, data: {}, noMockFallback: true, _authRetried: true,
});

// Credential/auth operations never fall back to simulated success.
export const authorizeJifengWarehouse = (id) => requestApi({ method: 'post', url: `/api/internal/integrations/warehouse-authorizations/${id}/authorize/`, data: { confirmed: true } });
export const discoverJifengWarehouses = (id, data = {}) => requestApi({ method: 'post', url: `/api/internal/integrations/warehouse-authorizations/${id}/warehouses/`, data });
export const refreshJifengWarehouse = (id) => requestApi({ method: 'post', url: `/api/internal/integrations/warehouse-authorizations/${id}/refresh/`, data: {} });
export const checkJifengWarehouse = (id) => requestApi({ method: 'post', url: `/api/internal/integrations/warehouse-authorizations/${id}/readonly-check/`, data: {}, timeout: 60000 });
export const completeManualStoreCallback = (data) => requestApi({
  method: 'post', url: '/api/internal/integrations/store-authorizations/oauth/manual-callback/', data,
});
export const completeTikTokBrowserAuthorization = (data) => requestApi({
  method: 'post', url: '/api/internal/integrations/store-authorizations/oauth/tiktok-browser-callback/',
  data, timeout: 60000, noMockFallback: true,
});
import {
  mockStoreMappings, mockStoreMappingDetail, mockStoreMappingOptions, mockCreateStoreMapping, mockUpdateStoreMapping,
  mockProductMappings, mockProductMappingDetail, mockProductMappingOptions, mockCreateProductMapping, mockUpdateProductMapping
} from '../mock/mappings';
import {
  mockApiSyncLogs,
  mockApiSyncTasks,
  mockIntegrationConfigDetail,
  mockIntegrationConfigs,
  mockSyncJobs,
  mockCreateSyncJob,
  mockSyncRunDetail,
  mockSyncRuns,
  mockIntegrationWorkspace,
  mockSyncAlertIncidents,
  mockSyncAlertIncidentAction,
  mockSyncAlertIncidentRetryPreview,
  mockSyncAlertIncidentRetry,
  mockStoreAuthorizations,
  mockStoreAuthorizationDetail,
  mockSubjectApiAccess,
  mockRefreshStoreAuthorization,
  mockRevokeStoreAuthorization,
  mockStartStoreAuthorizationOAuth,
  mockCompleteSyntheticStoreAuthorization,
  mockConnectionCapabilities,
  mockStoreCapabilityMatrix,
  mockWarehouseAuthorizations,
  mockBindWarehouseAuthorization,
  mockRevokeWarehouseAuthorization,
  mockCheckIntegrationReadonlyConnection
} from '../mock/integrations';
import {
  mockProductionIntegrationSettings,
  mockCreateProductionIntegrationSettingsVersion,
  mockApproveProductionIntegrationSettingsVersion,
  mockRollbackProductionIntegrationSettingsVersion
} from '../mock/productionSettings';
import {
  mockModuleRelease,
  mockCreateModuleReleaseVersion,
  mockApproveModuleReleaseVersion,
  mockRollbackModuleReleaseVersion
} from '../mock/moduleRelease';


const mockIntegrationAuditRows = [
  {
    id: 501,
    tenant_id: 'mock-tenant-001',
    integration_config_id: 1,
    platform: 'shopee',
    environment: 'sandbox',
    action: 'oauth_start',
    actor_id: 1,
    result: 'success',
    masked_detail: { platform: 'shopee', region: 'SG', store_id: 1 },
    created_at: '2026-09-01T09:00:00Z'
  }
];

const mockCollectionResponse = (rows) => ({
  success: true,
  code: 'OK',
  message: 'mock',
  data: { count: rows.length, results: rows.map((row) => ({ ...row })) }
});


export const fetchIntegrationConfigs = () =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/configs/' },
    mockIntegrationConfigs,
    'integrations.configs'
  );

export const fetchPlatformIntegrationReadiness = () =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/readiness/' },
    () => ({
      success: false,
      code: 'READINESS_UNAVAILABLE',
      message: '未能读取真实平台接入准备度，请检查后端服务。',
      data: null
    }),
    'integrations.readiness'
  );

// System-level production gates are deliberately separate from tenant
// integration configs.  The API returns only effective/read-only metadata;
// secrets remain in the custody service and are never sent to this client.
export const fetchProductionIntegrationSettings = () =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/production-settings/' },
    mockProductionIntegrationSettings,
    'integrations.production_settings'
  );

const productionRenewalSelectionUrl = '/api/internal/integrations/production-settings/versions/?tiktok_renewal=1';
export const fetchProductionTikTokRenewalSelection = () =>
  requestApi({ method: 'get', url: productionRenewalSelectionUrl, noMockFallback: true });
export const saveProductionTikTokRenewalSelection = (data) =>
  requestApi({ method: 'post', url: productionRenewalSelectionUrl, data, timeout: 30000, noMockFallback: true });

export const createProductionIntegrationSettingsVersion = (payload = {}) =>
  requestWithMockFallback(
    { method: 'post', url: '/api/internal/integrations/production-settings/versions/', data: payload, timeout: 30000 },
    () => mockCreateProductionIntegrationSettingsVersion(payload),
    'integrations.production_settings.create'
  );

export const approveProductionIntegrationSettingsVersion = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/production-settings/versions/${id}/approve/` },
    () => mockApproveProductionIntegrationSettingsVersion(id),
    'integrations.production_settings.approve'
  );

export const rollbackProductionIntegrationSettingsVersion = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/production-settings/versions/${id}/rollback/` },
    () => mockRollbackProductionIntegrationSettingsVersion(id),
    'integrations.production_settings.rollback'
  );

// Short aliases keep the API discoverable for settings-page adapters while
// retaining the explicit integration-oriented names above.
export const fetchProductionSettings = fetchProductionIntegrationSettings;
export const createProductionSettingsVersion = createProductionIntegrationSettingsVersion;
export const approveProductionSettingsVersion = approveProductionIntegrationSettingsVersion;
export const rollbackProductionSettingsVersion = rollbackProductionIntegrationSettingsVersion;

export const fetchModuleRelease = () => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/module-release/' },
  mockModuleRelease,
  'integrations.module_release'
);

export const createModuleReleaseVersion = (payload = {}) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/module-release/versions/', data: payload, timeout: 30000 },
  () => mockCreateModuleReleaseVersion(payload),
  'integrations.module_release.create'
);

export const approveModuleReleaseVersion = (id) => requestWithMockFallback(
  { method: 'post', url: `/api/internal/integrations/module-release/versions/${id}/` },
  () => mockApproveModuleReleaseVersion(id),
  'integrations.module_release.approve'
);

export const rollbackModuleReleaseVersion = (id) => requestWithMockFallback(
  { method: 'post', url: `/api/internal/integrations/module-release/versions/${id}/rollback/` },
  () => mockRollbackModuleReleaseVersion(id),
  'integrations.module_release.rollback'
);

export const repairPlatformIntegrationContract = (id, payload) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/readiness/configs/${id}/repair-contract/`, data: payload },
    () => ({ success: false, code: 'MOCK_UNAVAILABLE', message: '模拟模式不修改生产接入配置。', data: null }),
    'integrations.readiness.repair_contract'
  );

export const setPlatformIntegrationReadonlyApproval = (id, payload) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/readiness/configs/${id}/readonly-approval/`, data: payload },
    () => ({ success: false, code: 'MOCK_UNAVAILABLE', message: '模拟模式不执行生产只读审批。', data: null }),
    'integrations.readiness.readonly_approval'
  );

export const fetchIntegrationConfigDetail = (id = 1) =>
  requestWithMockFallback(
    { method: 'get', url: `/api/internal/integrations/configs/${id}/` },
    () => mockIntegrationConfigDetail(id),
    'integrations.configs.detail'
  );

// Subject-scoped access is used by the master-data pages to show the
// currently bound API capabilities and to keep authorization in the same
// guarded integration workflow as the configuration pages.
export const fetchSubjectApiAccess = (subjectType, subjectId) =>
  requestWithMockFallback(
    {
      method: 'get',
      url: '/api/internal/integrations/subject-api-access/',
      params: { subject_type: subjectType, subject_id: subjectId }
    },
    () => mockSubjectApiAccess(subjectType, subjectId),
    'integrations.subject_api_access'
  );

export const startStoreAuthorization = (payload) =>
  requestWithMockFallback(
    { method: 'post', url: '/api/internal/integrations/store-authorizations/oauth/start/', data: payload },
    () => mockStartStoreAuthorizationOAuth(payload),
    'integrations.store_authorizations.oauth_start'
  );

export const completeSyntheticStoreAuthorization = (platform, params) =>
  requestWithMockFallback(
    {
      method: 'get',
      // The provider callback is a GET transport but consumes the one-time
      // OAuth state and creates/replaces an authorization.  It must never be
      // reported as a successful Mock write when production networking fails.
      mutation: true,
      noMockFallback: true,
      url: `/api/internal/integrations/store-authorizations/oauth/callback/${platform}/`,
      params,
    },
    () => mockCompleteSyntheticStoreAuthorization(platform, params),
    'integrations.store_authorizations.oauth_callback'
  );

export const createIntegrationConfig = (payload) =>
  requestWithMockFallback(
    { method: 'post', url: '/api/internal/integrations/workspace-configs/', data: payload },
    mockIntegrationConfigDetail,
    'integrations.configs.create'
  );

export const rotateIntegrationSecretValues = (id, payload, idempotencyKey) =>
  requestWithMockFallback(
    {
      method: 'post',
      url: `/api/internal/integrations/configs/${id}/credentials/rotate/`,
      data: payload,
      headers: { 'Idempotency-Key': idempotencyKey }
    },
    mockIntegrationConfigDetail,
    'integrations.configs.credentials.rotate'
  );

export const checkIntegrationReference = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/reference-check/`, data: {} },
    mockIntegrationConfigDetail,
    'integrations.configs.reference_check'
  );

export const checkIntegrationConsistency = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/consistency-check/`, data: {} },
    mockIntegrationConfigDetail,
    'integrations.configs.consistency_check'
  );

export const checkIntegrationReadonlyConnection = (id, payload = {}) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/readonly-check/`, data: payload, timeout: 60000 },
    () => mockCheckIntegrationReadonlyConnection(id, payload),
    'integrations.configs.readonly_check'
  );

export const updateIntegrationConfig = (id, payload) =>
  requestWithMockFallback(
    { method: 'patch', url: `/api/internal/integrations/configs/${id}/`, data: payload },
    () => mockIntegrationConfigDetail(id),
    'integrations.configs.update'
  );

export const disableIntegrationConfig = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/disable/`, data: {} },
    () => mockIntegrationConfigDetail(id),
    'integrations.configs.disable'
  );

export const deleteIntegrationConfig = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/delete/`, data: {} },
    () => ({ success: true, code: 'OK', message: 'deleted', data: { id, deleted: true } }),
    'integrations.configs.delete'
  );

export const verifyIntegrationConfig = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/configs/${id}/verify/`, data: {} },
    () => mockIntegrationConfigDetail(id),
    'integrations.configs.verify'
  );

export const fetchIntegrationWorkspace = (mode = 'sync-jobs', params = {}) => {
  const workspaceParams = { page: 1, page_size: 100, ...params, mode };
  return requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/workspace/', params: workspaceParams, noMockFallback: true, timeout: 30000 },
    () => mockIntegrationWorkspace(mode, workspaceParams),
    `integrations.workspace.${mode}`
  );
};

export const fetchSyncJobs = (params = {}) => fetchIntegrationWorkspace('sync-jobs', params);

export const previewSyncRunDateCleanup = (payload) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/sync-runs/date-cleanup/preview/', data: payload, noMockFallback: true },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '运行记录清理需要真实 API', data: null }),
  'integrations.sync_runs.cleanup'
);
export const deleteSyncRunsByDate = (payload) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/sync-runs/date-cleanup/delete/', data: payload, noMockFallback: true },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '运行记录清理需要真实 API', data: null }),
  'integrations.sync_runs.cleanup'
);

// Historical Shopee imports use explicit endpoints and never report a mock write as success.
export const fetchHistorySyncBatches = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/history-batches/', params, noMockFallback: true },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '历史同步需要真实 API', data: null }),
  'integrations.history_batches'
);
export const createHistorySyncBatch = (payload) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/history-batches/', noMockFallback: true, data: payload },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '历史同步需要真实 API', data: null }),
  'integrations.history_batches.create'
);
export const actOnHistorySyncBatch = (id, action, payload = {}) => requestWithMockFallback(
  { method: 'post', url: `/api/internal/integrations/history-batches/${id}/action/`, noMockFallback: true, data: { action, ...payload } },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '历史同步需要真实 API', data: null }),
  'integrations.history_batches.action'
);

export const createSyncJob = (payload) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/sync-jobs/', data: payload },
  () => mockCreateSyncJob(payload),
  'integrations.sync_jobs.create'
);

export const fetchSyncAlertIncidents = (filters = {}) => {
  const params = typeof filters === 'string' ? { status: filters } : { ...(filters || {}) };
  return requestWithMockFallback(
    {
      method: 'get',
      url: '/api/internal/integrations/sync-alert-incidents/',
      params: {
        status: params.status || '',
        ...(params.store_id ? { store_id: params.store_id } : {}),
        ...(params.resource_type ? { resource_type: params.resource_type } : {}),
      }
    },
    () => mockSyncAlertIncidents(params),
    'integrations.sync_alert_incidents'
  );
};

export const fetchWarehouseAuthorizations = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/warehouse-authorizations/', params },
  () => mockWarehouseAuthorizations(params),
  'integrations.warehouse_authorizations'
);

export const fetchWarehouseAuthorizationDetail = (id) => requestWithMockFallback(
  { method: 'get', url: `/api/internal/integrations/warehouse-authorizations/${id}/` },
  () => {
    const response = mockWarehouseAuthorizations();
    const row = response.data?.results?.find(item => String(item.id) === String(id));
    return row ? { ...response, data: row } : { success: false, message: '仓库授权不存在' };
  },
  'integrations.warehouse_authorizations.detail'
);

export const bindWarehouseAuthorization = (payload, idempotencyKey = '') => requestWithMockFallback(
  {
    method: 'post',
    url: '/api/internal/integrations/warehouse-authorizations/',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined
  },
  () => mockBindWarehouseAuthorization(payload),
  'integrations.warehouse_authorizations.bind'
);

export const rebindWarehouseAuthorization = (authorizationId, payload, idempotencyKey = '') => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/warehouse-authorizations/${authorizationId}/rebind/`,
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined
  },
  () => mockBindWarehouseAuthorization({ ...payload, replace: true, expected_authorization_id: authorizationId }),
  'integrations.warehouse_authorizations.rebind'
);

export const revokeWarehouseAuthorization = (authorizationId) => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/warehouse-authorizations/${authorizationId}/revoke/`,
    data: {}
  },
  () => mockRevokeWarehouseAuthorization(authorizationId),
  'integrations.warehouse_authorizations.revoke'
);

export const actOnSyncAlertIncident = (id, payload) => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/sync-alert-incidents/${id}/action/`,
    data: payload
  },
  () => mockSyncAlertIncidentAction(id, payload),
  'integrations.sync_alert_incidents.action'
);

export const fetchSyncAlertIncidentRetryPreview = (id) => requestWithMockFallback(
  {
    method: 'get',
    url: `/api/internal/integrations/sync-alert-incidents/${id}/retry/`
  },
  () => mockSyncAlertIncidentRetryPreview(id),
  'integrations.sync_alert_incidents.retry_preview'
);

export const retrySyncAlertIncident = (id, idempotencyKey) => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/sync-alert-incidents/${id}/retry/`,
    data: { confirmed: true, idempotency_key: idempotencyKey }
  },
  () => mockSyncAlertIncidentRetry(id, { confirmed: true, idempotency_key: idempotencyKey }),
  'integrations.sync_alert_incidents.retry'
);

// Compatibility aliases keep the incident API discoverable to callers that
// use update/retry naming while preserving one endpoint implementation.
export const updateSyncAlertIncident = actOnSyncAlertIncident;
export const fetchSyncAlertRetryPreview = fetchSyncAlertIncidentRetryPreview;
export const retrySyncAlert = retrySyncAlertIncident;

export const fetchSyncRuns = (params = {}) =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/sync-runs/', params },
    mockSyncRuns,
    'integrations.sync_runs'
  );

export const fetchSyncRunDetail = (id = 1) =>
  requestWithMockFallback(
    { method: 'get', url: `/api/internal/integrations/sync-runs/${id}/` },
    mockSyncRunDetail,
    'integrations.sync_runs.detail'
  );

export const runSyncJobMock = (id = 1) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/sync-jobs/${id}/run-mock/` },
    mockSyncRunDetail,
    'integrations.sync_jobs.run_mock'
  );

export const disableSyncJob = (id = 1) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/sync-jobs/${id}/disable/` },
    mockSyncJobs,
    'integrations.sync_jobs.disable'
  );

export const runSyncJob = (id, idempotencyKey) =>
  requestWithMockFallback(
    {
      method: 'post',
      url: `/api/internal/integrations/sync-jobs/${id}/run/`,
      noMockFallback: true,
      data: idempotencyKey ? { idempotency_key: idempotencyKey } : {}
    },
    mockSyncRunDetail,
    'integrations.sync_jobs.run'
  );

export const updateSyncJob = (id, payload) =>
  requestWithMockFallback(
    { method: 'patch', url: `/api/internal/integrations/sync-jobs/${id}/`, data: payload },
    mockSyncJobs,
    'integrations.sync_jobs.update'
  );

export const toggleSyncJob = (id, enabled) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/sync-jobs/${id}/toggle/`, data: { enabled } },
    mockSyncJobs,
    'integrations.sync_jobs.toggle'
  );

export const previewSyncJobDelete = (id) =>
  requestWithMockFallback(
    { method: 'get', url: `/api/internal/integrations/sync-jobs/${id}/delete/` },
    () => ({ success: true, code: 'OK', message: 'preview', data: { can_delete: false, blockers: [] } }),
    'integrations.sync_jobs.delete_preview'
  );

export const deleteSyncJob = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/sync-jobs/${id}/delete/`, data: {} },
    mockSyncJobs,
    'integrations.sync_jobs.delete'
  );

export const retrySyncRun = (id) =>
  requestWithMockFallback(
    { method: 'post', url: `/api/internal/integrations/sync-runs/${id}/retry/`, data: {} },
    mockSyncRunDetail,
    'integrations.sync_runs.retry'
  );

export const fetchApiSyncTasks = () =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/sync-jobs/' },
    mockApiSyncTasks,
    'integrations.sync_jobs'
  );

export const fetchApiSyncLogs = (params = {}) =>
  requestWithMockFallback(
    { method: 'get', url: '/api/internal/integrations/sync-runs/', params },
    mockApiSyncLogs,
    'integrations.sync_runs'
  );

export const fetchStoreAuthorizations = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/store-authorizations/', params },
  () => mockStoreAuthorizations(params),
  'integrations.store_authorizations'
);

export const fetchStoreAuthorizationDetail = (authorizationId) => requestWithMockFallback(
  {
    method: 'get',
    url: `/api/internal/integrations/store-authorizations/${authorizationId}/`
  },
  () => mockStoreAuthorizationDetail(authorizationId),
  'integrations.store_authorizations.detail'
);

export const refreshStoreAuthorization = (authorizationId, payload = {}) => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/store-authorizations/${authorizationId}/refresh/`,
    data: payload
  },
  () => mockRefreshStoreAuthorization(authorizationId, payload),
  'integrations.store_authorizations.refresh'
);

export const revokeStoreAuthorization = (authorizationId) => requestWithMockFallback(
  {
    method: 'post',
    url: `/api/internal/integrations/store-authorizations/${authorizationId}/revoke/`,
    data: {}
  },
  () => mockRevokeStoreAuthorization(authorizationId),
  'integrations.store_authorizations.revoke'
);

export const startStoreAuthorizationOAuth = (payload = {}) => requestWithMockFallback(
  {
    method: 'post',
    url: '/api/internal/integrations/store-authorizations/oauth/start/',
    data: payload
  },
  () => mockStartStoreAuthorizationOAuth(payload),
  'integrations.store_authorizations.oauth_start'
);

// Keep the provider-oriented alias available to callers using the backend name.
export const startMarketplaceStoreOAuth = startStoreAuthorizationOAuth;

export const fetchConnectionCapabilities = (authorizationId) => requestWithMockFallback(
  { method: 'get', url: `/api/internal/integrations/store-authorizations/${authorizationId}/capabilities/` },
  () => mockConnectionCapabilities(authorizationId),
  'integrations.connection_capabilities'
);

export const updateConnectionCapabilities = (authorizationId, capabilities) => requestWithMockFallback(
  { method: 'put', url: `/api/internal/integrations/store-authorizations/${authorizationId}/capabilities/`, data: { capabilities } },
  () => mockConnectionCapabilities(authorizationId, capabilities),
  'integrations.connection_capabilities.update'
);

export const fetchStoreCapabilityMatrix = (storeId) => requestWithMockFallback(
  { method: 'get', url: `/api/internal/integrations/store-capability-matrix/${storeId}/` },
  () => mockStoreCapabilityMatrix(storeId),
  'integrations.store_capability_matrix'
);

export const updateStoreCapabilityMatrix = (storeId, capabilities) => requestWithMockFallback(
  { method: 'put', url: `/api/internal/integrations/store-capability-matrix/${storeId}/`, data: { capabilities } },
  () => mockStoreCapabilityMatrix(storeId, capabilities),
  'integrations.store_capability_matrix.update'
);

export const fetchStoreMappings = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/store-mappings/', params, noMockFallback: true },
  () => mockStoreMappings(params),
  'integrations.store_mappings'
);

export const fetchStoreMappingDetail = (mappingId) => requestWithMockFallback(
  { method: 'get', url: `/api/internal/integrations/store-mappings/${mappingId}/`, noMockFallback: true },
  () => mockStoreMappingDetail(mappingId),
  'integrations.store_mappings.detail'
);

export const createStoreMapping = (payload = {}) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/store-mappings/', data: payload },
  () => mockCreateStoreMapping(payload),
  'integrations.store_mappings.create'
);

export const updateStoreMapping = (mappingId, payload = {}) => requestWithMockFallback(
  { method: 'patch', url: `/api/internal/integrations/store-mappings/${mappingId}/`, data: payload },
  () => mockUpdateStoreMapping(mappingId, payload),
  'integrations.store_mappings.update'
);

export const fetchProductMappings = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/product-mappings/', params, noMockFallback: true },
  () => mockProductMappings(params),
  'integrations.product_mappings'
);

export const fetchProductMappingDetail = (mappingId) => requestWithMockFallback(
  { method: 'get', url: `/api/internal/integrations/product-mappings/${mappingId}/`, noMockFallback: true },
  () => mockProductMappingDetail(mappingId),
  'integrations.product_mappings.detail'
);

export const createProductMapping = (payload = {}) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/product-mappings/', data: payload },
  () => mockCreateProductMapping(payload),
  'integrations.product_mappings.create'
);

export const updateProductMapping = (mappingId, payload = {}) => requestWithMockFallback(
  { method: 'patch', url: `/api/internal/integrations/product-mappings/${mappingId}/`, data: payload },
  () => mockUpdateProductMapping(mappingId, payload),
  'integrations.product_mappings.update'
);

export const confirmProductMapping = (mappingId, payload = {}) => updateProductMapping(
  mappingId,
  { ...payload, manually_confirmed: true }
);

export const fetchStoreMappingOptions = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/store-mappings/options/', params, noMockFallback: true },
  () => mockStoreMappingOptions(params),
  'integrations.store_mapping.options'
);

export const fetchProductMappingOptions = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/product-mappings/options/', params, noMockFallback: true },
  () => mockProductMappingOptions(params),
  'integrations.product_mapping.options'
);

// An unmapped product may only be registered as a suggestion first. Keeping
// this helper separate from confirmation makes the two backend state
// transitions explicit and prevents an accidental direct unmapped -> mapped
// action from the UI.
export const suggestProductMapping = (mappingId, payload = {}) => updateProductMapping(
  mappingId,
  { ...payload, manually_confirmed: false }
);

export const deactivateProductMapping = (mappingId) => updateProductMapping(
  mappingId,
  { status: 'inactive' }
);

export const fetchIntegrationAudit = (params = {}) => {
  const config = { method: 'get', url: '/api/internal/integrations/audit/', params };
  // A failed production audit read must never become sandbox fixture events.
  if (import.meta.env.VITE_USE_MOCK === 'false') return requestApi(config);
  return requestWithMockFallback(config, () => mockCollectionResponse(mockIntegrationAuditRows), 'integrations.audit');
};

// Keep the backend's collection naming discoverable to consumers that use
// "list" terminology in page adapters.
export const fetchIntegrationAuditLogs = fetchIntegrationAudit;

export const fetchMarketplaceStoreMappings = fetchStoreMappings;
export const createMarketplaceStoreMapping = createStoreMapping;
export const updateMarketplaceStoreMapping = updateStoreMapping;
export const fetchMarketplaceProductMappings = fetchProductMappings;
export const createMarketplaceProductMapping = createProductMapping;
export const updateMarketplaceProductMapping = updateProductMapping;

export const fetchAuthorizationSubjectCandidates = (params = {}) => requestWithMockFallback(
  { method: 'get', url: '/api/internal/integrations/subject-candidates/', params, noMockFallback: true },
  () => {
    const response = masterDataMocks[params.type === 'warehouse' ? 'warehouses' : 'stores']();
    const search = String(params.search || '').toLowerCase();
    const rows = (response.data?.results || []).filter(row => !search || `${row.code} ${row.name}`.toLowerCase().includes(search));
    const size = Math.min(100, Math.max(1, Number(params.page_size) || 20));
    const page = Math.max(1, Number(params.page) || 1);
    return { ...response, data: { count: rows.length, results: rows.slice((page - 1) * size, page * size).map(({ id, code, name, api_access_available }) => ({ id, code, name, api_access_available })) } };
  }, 'integrations.subject_candidates'
);

export const bindStaticStoreAuthorization = (payload) => requestWithMockFallback(
  { method: 'post', url: '/api/internal/integrations/store-authorizations/static/bind/', data: payload, noMockFallback: true },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '静态店铺绑定需要真实服务。', data: null }),
  'integrations.store.authorize'
);

export const verifyStaticStoreAuthorization = (id) => requestWithMockFallback(
  { method: 'post', url: `/api/internal/integrations/store-authorizations/static/${id}/verify/`, data: {}, noMockFallback: true },
  () => ({ success: false, code: 'LIVE_API_REQUIRED', message: '凭据验证需要真实服务。', data: null }),
  'integrations.store.authorize'
);
