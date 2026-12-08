import InventoryAgeTurnover from '../views/inventory/InventoryAgeTurnover.vue';
import { createRouter, createWebHistory } from 'vue-router';
import '../utils/tiktokBrowserBridge';
import '../utils/tiktokAdsDirect';
import { useAuthStore } from '../stores/auth';
import { pinia } from '../stores';
import { canAccessPath } from './menu';
import { safeLocalRedirect } from '../utils/ssoRedirect';
import { supplierRedirect } from '../utils/supplierPortal';
import { readAuthSession } from '../utils/authSession';
const MainLayout = () => import('../layouts/MainLayout.vue');
const AuthorizationCenter = () => import('../views/integrations/AuthorizationCenter.vue');
const Login = () => import('../views/auth/Login.vue');
const SupplierLogin = () => import('../views/auth/SupplierLogin.vue');
const SupplierPortalLayout = () => import('../layouts/SupplierPortalLayout.vue');
const SupplierOrdersV2 = () => import('../views/suppliers/SupplierOrdersV2.vue');
const SupplyShipmentsV2 = () => import('../views/purchasing/SupplyShipmentsV2.vue');
const CountDifferenceChoices = () => import('../views/purchasing/CountDifferenceChoices.vue');
const SupplyLogisticsV2 = () => import('../views/purchasing/SupplyLogisticsV2.vue');
const SupplyCostsV2 = () => import('../views/purchasing/SupplyCostsV2.vue');
const SupplyDashboardV2 = () => import('../views/purchasing/SupplyDashboardV2.vue');
const SupplyNotificationsV2 = () => import('../views/purchasing/SupplyNotificationsV2.vue');
const SupplySettingsV2 = () => import('../views/purchasing/SupplySettingsV2.vue');
const SupplierTaskList = () => import('../views/suppliers/SupplierTaskList.vue');
const SupplierTaskDetail = () => import('../views/suppliers/SupplierTaskDetail.vue');
const SupplierShipmentList = () => import('../views/suppliers/SupplierShipmentList.vue');
const SupplierShipmentDetail = () => import('../views/suppliers/SupplierShipmentDetail.vue');
const SsoAuthorize = () => import('../views/auth/SsoAuthorize.vue');
const Forbidden = () => import('../views/auth/Forbidden.vue');
const IssueTracking = () => import('../views/issueTracking/Index.vue');
const IssueTrackingSettings = () => import('../views/issueTracking/Settings.vue');
const Dashboard = () => import('../views/dashboard/Index.vue');
const BusinessOverview = () => import('../views/analytics/BusinessOverview.vue');
const SalesAnalysis = () => import('../views/analytics/SalesAnalysis.vue');
const InventoryAnalysis = () => import('../views/analytics/InventoryAnalysis.vue');
const WarehouseInventoryDetails = () => import('../views/inventory/WarehouseInventoryDetails.vue');
const InventoryWorkbench = () => import('../views/inventory/InventoryWorkbench.vue');
const InventoryMovements = () => import('../views/inventory/InventoryMovements.vue');
const AdvertisingOverview = () => import('../views/analytics/AdvertisingOverview.vue');
const AdvertisingPerformance = () => import('../views/analytics/AdvertisingPerformance.vue');
const MarketingAdvertising = () => import('../views/analytics/MarketingAdvertising.vue');
const PlatformCampaigns = () => import('../views/marketing/PlatformCampaigns.vue');
const InventoryAlertList = () => import('../views/inventory/InventoryAlertList.vue');
const ReplenishmentSuggestionList = () => import('../views/inventory/ReplenishmentSuggestionList.vue');
const LifecycleReviewList = () => import('../views/lifecycle/LifecycleReviewList.vue');
const LifecycleReviewHistory = () => import('../views/lifecycle/LifecycleReviewHistory.vue');
const ClearanceRequestList = () => import('../views/lifecycle/ClearanceRequestList.vue');
const BusinessAlertList = () => import('../views/alerts/BusinessAlertList.vue');
const SalesOverview = () => import('../views/sales-management/SalesOverview.vue');
const RealtimeBoard = () => import('../views/sales-management/RealtimeBoard.vue');
const SalesOrderList = () => import('../views/sales-management/SalesOrderList.vue');
const OrderRegistrations = () => import('../views/sales-management/OrderRegistrations.vue');
const WarehouseFees = () => import('../views/finance/WarehouseFees.vue');
const OperatingOrdersV2 = () => import('../views/sales-management/OperatingOrdersV2.vue');
const SalesReturnList = () => import('../views/sales-management/SalesReturnList.vue');
const StoreSalesList = () => import('../views/sales-management/StoreSalesList.vue');
const SkuSalesList = () => import('../views/sales-management/SkuSalesList.vue');
const SalesExportList = () => import('../views/sales-management/SalesExportList.vue');
const SalesDataQualityList = () => import('../views/sales-management/SalesDataQualityList.vue');
const ResearchList = () => import('../views/products/ResearchList.vue');
const ResearchDetail = () => import('../views/products/ResearchDetail.vue');
const ProductMasterList = () => import('../views/products/ProductMasterList.vue');
const ProductMasterDetail = () => import('../views/products/ProductMasterDetail.vue');
const ProductDetailData = () => import('../views/products/ProductDetailData.vue');
const MonthlyCostLedger = () => import('../views/products/MonthlyCostLedger.vue');
const ProductCostLedger = () => import('../views/products/ProductCostLedger.vue');
const ProductSkuEditor = () => import('../views/products/ProductSkuEditor.vue');
const ProductBundleEditor = () => import('../views/products/ProductBundleEditor.vue');
const ProductDictionarySettings = () => import('../views/products/ProductDictionarySettings.vue');
const FoundationSettings = () => import('../views/masterdata/FoundationSettings.vue');
const ProductStatusList = () => import('../views/products/ProductStatusList.vue');
const ProductStatusDashboard = () => import('../views/products/ProductStatusDashboard.vue');
const ProductStatusRecommendationList = () => import('../views/products/ProductStatusRecommendationList.vue');
const ProductStatusRecommendationDetail = () => import('../views/products/ProductStatusRecommendationDetail.vue');
const ProductStatusTransitionHistory = () => import('../views/products/ProductStatusTransitionHistory.vue');
const SupplyProcurementV2 = () => import('../views/purchasing/SupplyProcurementV2.vue');
const SiteProfileList = () => import('../views/listings/SiteProfileList.vue');
const SiteProfileDetail = () => import('../views/listings/SiteProfileDetail.vue');
const ListingTemplateList = () => import('../views/listings/ListingTemplateList.vue');
const ListingWorkbench = () => import('../views/listings/ListingWorkbench.vue');
const ListingTaskList = () => import('../views/listings/ListingTaskList.vue');
const ListingMappingList = () => import('../views/listings/ListingMappingList.vue');
const ListingLogList = () => import('../views/listings/ListingLogList.vue');
const ListingExceptionList = () => import('../views/listings/ListingExceptionList.vue');
const DevelopmentWorkspace = () => import('../views/development/DevelopmentWorkspace.vue');
const DevelopmentProductArchiveList = () => import('../views/development/DevelopmentProductArchiveList.vue');
const CountrySiteMasterList = () => import('../views/masterdata/CountrySiteMasterList.vue');
const PlatformProductDetailList = () => import('../views/masterdata/PlatformProductDetailList.vue');
const PriceList = () => import('../views/pricing/PriceList.vue');
const PriceDetail = () => import('../views/pricing/PriceDetail.vue');
const RPATaskList = () => import('../views/rpa/RPATaskList.vue');
const RPATaskDetail = () => import('../views/rpa/RPATaskDetail.vue');
const RPAStabilityDashboard = () => import('../views/rpa/RPAStabilityDashboard.vue');
const RPAAttemptList = () => import('../views/rpa/RPAAttemptList.vue');
const RPAAttemptDetail = () => import('../views/rpa/RPAAttemptDetail.vue');
const RPAManualQueue = () => import('../views/rpa/RPAManualQueue.vue');
const RPADeviceList = () => import('../views/rpa/RPADeviceList.vue');
const RPADeviceDetail = () => import('../views/rpa/RPADeviceDetail.vue');
const RPAAccountLockList = () => import('../views/rpa/RPAAccountLockList.vue');
const RPAPageSignatureAlertList = () => import('../views/rpa/RPAPageSignatureAlertList.vue');
const APISyncTaskList = () => import('../views/integrations/APISyncTaskList.vue');
const APISyncLogList = () => import('../views/integrations/APISyncLogList.vue');
const IntegrationConfigDetail = () => import('../views/integrations/IntegrationConfigDetail.vue');
const IntegrationWorkspace = () => import('../views/integrations/IntegrationWorkspace.vue');
const PlatformDrillWorkbench = () => import('../views/integrations/PlatformDrillWorkbench.vue');
const IntegrationCapabilityMatrix = () => import('../views/integrations/IntegrationCapabilityMatrix.vue');
const StoreMappingList = () => import('../views/integrations/StoreMappingList.vue');
const ProductMappingList = () => import('../views/integrations/ProductMappingList.vue');
const SyncIncidentList = () => import('../views/integrations/SyncIncidentList.vue');
const IntegrationAuditList = () => import('../views/integrations/IntegrationAuditList.vue');
const PlatformSiteList = () => import('../views/integrations/PlatformSiteList.vue');
const SyncJobList = () => import('../views/integrations/SyncJobList.vue');
const SyncRunDetail = () => import('../views/integrations/SyncRunDetail.vue');
const FeishuCollaboration = () => import('../views/integrations/FeishuCollaboration.vue');
const OperationLogList = () => import('../views/audit/OperationLogList.vue');
const FinanceImportList = () => import('../views/finance/FinanceImportList.vue');
const PlatformStatementList = () => import('../views/finance/PlatformStatementList.vue');
const WithdrawalRecordList = () => import('../views/finance/WithdrawalRecordList.vue');
const BankReceiptList = () => import('../views/finance/BankReceiptList.vue');
const ReconciliationMatchList = () => import('../views/finance/ReconciliationMatchList.vue');
const ReconciliationMatchDetail = () => import('../views/finance/ReconciliationMatchDetail.vue');
const ReconciliationExceptionList = () => import('../views/finance/ReconciliationExceptionList.vue');
const FinanceAnalyticsOverview = () => import('../views/finance/FinanceAnalyticsOverview.vue');
const AdvertisingReconciliation = () => import('../views/finance/AdvertisingReconciliation.vue');
const BasicReportIndex = () => import('../views/reports/BasicReportIndex.vue');
const ReportExportCenter = () => import('../views/reports/ReportExportCenter.vue');
const PlatformAccessRisk = () => import('../views/settings/PlatformAccessRisk.vue');
const PlatformIntegrationReadiness = () => import('../views/settings/PlatformIntegrationReadiness.vue');
const ProductionIntegrationSettings = () => import('../views/settings/ProductionIntegrationSettings.vue');
const DeveloperApps = () => import('../views/integrations/DeveloperApps.vue');
const AIExternalApiSettings = () => import('../views/integrations/AIExternalApiSettings.vue');
const ModuleReleaseControl = () => import('../views/settings/ModuleReleaseControl.vue');
const SecurityReviewChecklist = () => import('../views/settings/SecurityReviewChecklist.vue');
const ConfigCenterList = () => import('../views/settings/ConfigCenterList.vue');
const ConfigVersionHistory = () => import('../views/settings/ConfigVersionHistory.vue');
const DepartmentDirectory = () => import('../views/system/DepartmentDirectory.vue');
const UserDirectory = () => import('../views/system/UserDirectory.vue');
const RolePermissionMatrix = () => import('../views/system/RolePermissionMatrix.vue');
const TenantManagement = () => import('../views/system/TenantManagement.vue');
const SecurityOperations = () => import('../views/system/SecurityOperations.vue');
const PlatformMasterList = () => import('../views/masterdata/PlatformMasterList.vue');
const StoreMasterList = () => import('../views/masterdata/StoreMasterList.vue');
const WarehouseMasterList = () => import('../views/masterdata/WarehouseMasterList.vue');
const SupplierMasterList = () => import('../views/masterdata/SupplierMasterList.vue');
const SupplyArchiveV2 = () => import('../views/masterdata/SupplyArchiveV2.vue');
const InfluencerList = () => import('../views/influencers/InfluencerList.vue');
const OutreachTaskList = () => import('../views/influencers/OutreachTaskList.vue');
const SampleFulfillmentList = () => import('../views/influencers/SampleFulfillmentList.vue');
const BdPerformance = () => import('../views/influencers/BdPerformance.vue');
const BdPerformanceConfig = () => import('../views/influencers/BdPerformanceConfig.vue');
const ApprovalList = () => import('../views/workflow/ApprovalList.vue');
const PaymentFlowManagement = () => import('../views/workflow/PaymentFlowManagement.vue');
const ApprovalDetail = () => import('../views/workflow/ApprovalDetail.vue');
const ExceptionList = () => import('../views/workflow/ExceptionList.vue');
const ExceptionDetail = () => import('../views/workflow/ExceptionDetail.vue');
const CollaborationEventList = () => import('../views/workflow/CollaborationEventList.vue');
const GovernanceCatalog = () => import('../views/governance/GovernanceCatalog.vue');
const GovernanceCenter = () => import('../views/governance/GovernanceCenter.vue');
const ValidationCenter = () => import('../views/pilot/ValidationCenter.vue');
const PilotReadiness = () => import('../views/pilot/ReadinessDashboard.vue');
const PilotTopology = () => import('../views/pilot/TopologyOverview.vue');
const PilotWorkflow = () => import('../views/pilot/PilotWorkflow.vue');
const PilotCapacity = () => import('../views/pilot/CapacityDashboard.vue');
const PilotControlRoom = () => import('../views/pilot/ControlRoom.vue');
const PilotSecurityReviews = () => import('../views/pilot/SecurityReviewWorkspace.vue');
const PilotVerificationRuns = () => import('../views/pilot/VerificationRunWorkspace.vue');
const PilotPerformanceRuns = () => import('../views/pilot/PerformanceRunWorkspace.vue');
const PilotEntryDecisions = () => import('../views/pilot/EntryDecisionWorkspace.vue');
const ReleaseContractConsole = () => import('../views/releases/ReleaseContractConsole.vue');

const routes = [
  { path: '/integrations/tiktok/authorization-result', component: () => import('../views/integrations/TikTokAuthorizationResult.vue'), meta: { public: true } },
  { path: '/integrations/tiktok/shop-callback', component: () => import('../views/integrations/TikTokAuthorizationResult.vue'), meta: { public: true } },
  { path: '/integrations/tiktok-ads/authorization-result', component: () => import('../views/integrations/TikTokAdsAuthorizationResult.vue'), meta: { public: true } },
  { path: '/integrations/tiktok-ads/direct-callback', component: () => import('../views/integrations/TikTokAdsAuthorizationResult.vue'), meta: { public: true } },
  { path: '/inbound-result/:token', component: () => import('../views/purchasing/InboundResult.vue') },
  { path: '/login', component: Login, meta: { public: true } },
  { path: '/supplier/login', component: SupplierLogin, meta: { public: true, supplierPortal: true } },
  { path: '/supplier', component: SupplierPortalLayout, meta: { supplierPortal: true }, children: [
    { path: '', redirect: '/supplier/orders' },
    { path: 'orders', component: SupplierOrdersV2 },
    { path: 'orders/:id', component: SupplierOrdersV2 },
    { path: 'shipments', component: SupplyShipmentsV2, props: { supplier: true } }
  ] },
  { path: '/sso/authorize', component: SsoAuthorize },
  {
    path: '/',
    component: MainLayout,
    children: [
      { path: '', component: Dashboard },
      { path: 'forbidden', component: Forbidden },
      { path: 'analytics/overview', component: BusinessOverview },
      { path: 'analytics/sales', component: SalesAnalysis },
      { path: 'analytics/inventory', component: InventoryAnalysis },
      { path: 'inventory/age-turnover', component: InventoryAgeTurnover },
      { path: 'inventory/settings', component: () => import('../views/inventory/InventorySettings.vue') },
      { path: 'inventory/reminder-reports/:id', component: () => import('../views/inventory/InventoryReminderReport.vue') },
      { path: 'inventory/workbench', component: () => import('../views/inventory/InventoryDashboard.vue') },
      { path: 'inventory/snapshots', component: InventoryWorkbench, props: { snapshotOnly: true } },
      { path: 'inventory/operations', component: () => import('../views/inventory/InventoryOperations.vue') },
      { path: 'inventory/warehouse-details', component: WarehouseInventoryDetails },
      { path: 'inventory/category-query', redirect: '/inventory/warehouse-details' },
      { path: 'inventory/movements', component: InventoryMovements },
      { path: 'analytics/advertising-overview', component: AdvertisingOverview },
      { path: 'analytics/advertising-performance', component: AdvertisingPerformance },
      { path: 'marketing/campaigns', component: PlatformCampaigns },
      { path: 'marketing/advertising/shopee/overview', component: MarketingAdvertising, props: { platform: 'shopee' } },
      { path: 'marketing/advertising/shopee/performance', component: MarketingAdvertising, props: { platform: 'shopee', performance: true } },
      { path: 'marketing/advertising/tiktok/overview', component: MarketingAdvertising, props: { platform: 'tiktok' } },
      { path: 'marketing/advertising/tiktok/performance', component: MarketingAdvertising, props: { platform: 'tiktok', performance: true } },
      { path: 'decision/inventory/alerts', component: InventoryAlertList },
      { path: 'decision/inventory/replenishment', component: ReplenishmentSuggestionList },
      { path: 'decision/lifecycle/reviews', component: LifecycleReviewList },
      { path: 'decision/lifecycle/history', component: LifecycleReviewHistory },
      { path: 'decision/lifecycle/clearance-requests', component: ClearanceRequestList },
      { path: 'decision/alerts/business', component: BusinessAlertList },
      { path: 'inventory/alerts', component: InventoryAlertList },
      { path: 'inventory/replenishment', component: ReplenishmentSuggestionList },
      { path: 'lifecycle/reviews', component: LifecycleReviewList },
      { path: 'lifecycle/history', component: LifecycleReviewHistory },
      { path: 'lifecycle/clearance-requests', component: ClearanceRequestList },
      { path: 'alerts/business', component: BusinessAlertList },
      { path: 'sales-management/overview', component: SalesOverview },
      { path: 'sales-management/realtime-board', component: RealtimeBoard },
      { path: 'sales-management/orders', component: SalesOrderList },
      { path: 'sales-management/operating-orders', component: OperatingOrdersV2 },
      { path: 'sales/pre-shipment-adjustments', component: OrderRegistrations, meta: { registrationKind: 'exchange' } },
      { path: 'sales/special-order-registrations', component: OrderRegistrations, meta: { registrationKind: 'promotion' } },
      { path: 'finance/gcash-refunds', component: OrderRegistrations, meta: { registrationKind: 'gcash' } },
      { path: 'finance/warehouse-fees', component: WarehouseFees },
      { path: 'sales-management/returns', component: SalesReturnList },
      { path: 'sales-management/stores', component: StoreSalesList },
      { path: 'sales-management/skus', component: SkuSalesList },
      { path: 'sales-management/exports', component: SalesExportList },
      { path: 'sales-management/data-quality', component: SalesDataQualityList },
      { path: 'workflow/approvals', component: ApprovalList },
      { path: 'workflow/payment-flows', component: PaymentFlowManagement },
      { path: 'workflow/approvals/:id', component: ApprovalDetail },
      { path: 'workflow/exceptions', component: ExceptionList },
      { path: 'workflow/exceptions/:id', component: ExceptionDetail },
      { path: 'workflow/collaboration-events', component: CollaborationEventList },
      { path: 'governance', component: GovernanceCenter },
      { path: 'governance/api-contracts', component: GovernanceCatalog, props: { resource: 'api-contracts' } },
      { path: 'governance/api-contracts/:id', component: GovernanceCatalog, props: { resource: 'api-contracts' } },
      { path: 'governance/assistants', component: GovernanceCatalog, props: { resource: 'assistants' } },
      { path: 'governance/assistants/:id', component: GovernanceCatalog, props: { resource: 'assistants' } },
      { path: 'pilot/validation', component: ValidationCenter },
      { path: 'pilot/readiness', component: PilotReadiness },
      { path: 'pilot/topology', component: PilotTopology },
      { path: 'pilot/recovery', component: PilotWorkflow, props: { kind: 'recovery' } },
      {
        path: 'pilot/releases',
        component: PilotWorkflow,
        props: (route) => ({ kind: route.query.mode === 'recovery' ? 'recovery' : 'release' })
      },
      { path: 'pilot/capacity', component: PilotCapacity },
      { path: 'pilot/control-room', component: PilotControlRoom },
      { path: 'pilot/security-reviews', component: PilotSecurityReviews },
      { path: 'pilot/security-reviews/:id', component: PilotSecurityReviews },
      { path: 'pilot/verification-runs', component: PilotVerificationRuns },
      { path: 'pilot/verification-runs/:id', component: PilotVerificationRuns },
      { path: 'pilot/performance-runs', component: PilotPerformanceRuns },
      { path: 'pilot/performance-runs/:id', component: PilotPerformanceRuns },
      { path: 'pilot/entry-decisions', component: PilotEntryDecisions },
      { path: 'pilot/entry-decisions/:id', component: PilotEntryDecisions },
      { path: 'products/research', component: ResearchList },
      { path: 'products/research/:id', component: ResearchDetail },
      { path: 'products/master', component: ProductMasterList },
      { path: 'products/master/:id', component: ProductMasterDetail },
      { path: 'products/details', component: ProductDetailData },
      { path: 'products/costs', component: ProductCostLedger },
      { path: 'inventory/cost-ledger', component: MonthlyCostLedger },
      { path: 'products/details/:id/edit', component: ProductSkuEditor },
      { path: 'products/bundles/:id/edit', component: ProductBundleEditor },
      { path: 'products/platform-details', component: PlatformProductDetailList },
      { path: 'products/categories', component: ProductDictionarySettings, props: { kind: 'categories' } },
      { path: 'products/attributes', component: ProductDictionarySettings, props: { kind: 'attributes' } },
      { path: 'products/colors', component: ProductDictionarySettings, props: { kind: 'colors' } },
      { path: 'products/specifications', component: ProductDictionarySettings, props: { kind: 'specifications' } },
      {
        path: 'products/bundles',
        redirect: { path: '/products/details', query: { product_type: 'bundle' } },
      },
      { path: 'master-data/settings', component: FoundationSettings },
      { path: 'products/status', component: ProductStatusList },
      { path: 'products/status-dashboard', component: ProductStatusDashboard },
      { path: 'products/status-recommendations', component: ProductStatusRecommendationList },
      { path: 'products/status-recommendations/:id', component: ProductStatusRecommendationDetail },
      { path: 'products/status-transitions', component: ProductStatusTransitionHistory },
      { path: 'supply-chain/purchase-orders', component: SupplyProcurementV2 },
      { path: 'supply-chain/supplier-shipments', component: SupplyShipmentsV2 },
      { path: 'supply-chain/count-differences', component: CountDifferenceChoices },
      { path: 'count-difference-choices', redirect: to => ({ path: '/supply-chain/count-differences', query: to.query }) },
      { path: 'inbound-notices/:id(\\d+)', component: () => import('../views/notifications/InboundNotice.vue') },
      { path: 'supply-chain/logistics', component: SupplyLogisticsV2 },
      { path: 'supply-chain/costs', component: SupplyCostsV2 },
      { path: 'supply-chain/dashboard', component: SupplyDashboardV2 },
      { path: 'supply-chain/notifications', component: SupplyNotificationsV2 },
      { path: 'supply-chain/settings', component: SupplySettingsV2 },
      { path: 'suppliers/tasks', component: SupplierTaskList },
      { path: 'suppliers/tasks/:id', component: SupplierTaskDetail },
      { path: 'suppliers/shipments', component: SupplierShipmentList },
      { path: 'suppliers/shipments/:id', component: SupplierShipmentDetail },
      { path: 'listings/sites', component: SiteProfileList },
      { path: 'listings/sites/:id', component: SiteProfileDetail },
      { path: 'listings/templates', component: ListingTemplateList },
      { path: 'listings/workbench', component: ListingWorkbench },
      { path: 'listings/tasks', component: ListingTaskList },
      { path: 'listings/online-products', component: ListingWorkbench, props: { initialTab: 'online-products' } },
      { path: 'listings/category-mappings', component: ListingMappingList, props: { mappingType: 'category' } },
      { path: 'listings/attribute-mappings', component: ListingMappingList, props: { mappingType: 'attribute' } },
      { path: 'listings/logs', component: ListingLogList },
      { path: 'listings/exceptions', component: ListingExceptionList },
      { path: 'development/requirements', component: DevelopmentWorkspace, props: { mode: 'requirements' } },
      { path: 'development/review', component: DevelopmentWorkspace, props: { mode: 'review' } },
      { path: 'development/projects', component: DevelopmentWorkspace, props: { mode: 'projects' } },
      { path: 'development/projects/archives', component: DevelopmentProductArchiveList },
      { path: 'development/costs', component: DevelopmentWorkspace, props: { mode: 'costs' } },
      { path: 'development/sales', component: DevelopmentWorkspace, props: { mode: 'sales' } },
      { path: 'development/retrospectives', component: DevelopmentWorkspace, props: { mode: 'retrospectives' } },
      { path: 'development/dashboard', component: DevelopmentWorkspace, props: { mode: 'dashboard' } },
      { path: 'pricing/prices', component: PriceList },
      { path: 'pricing/prices/:id', component: PriceDetail },
      { path: 'rpa/tasks', component: RPATaskList },
      { path: 'rpa/tasks/:id', component: RPATaskDetail },
      { path: 'rpa/stability', component: RPAStabilityDashboard },
      { path: 'rpa/runs', component: RPAAttemptList },
      { path: 'rpa/runs/:id', component: RPAAttemptDetail },
      { path: 'rpa/attempts', redirect: '/rpa/runs' },
      { path: 'rpa/attempts/:id', redirect: (to) => `/rpa/runs/${to.params.id}` },
      { path: 'rpa/devices', component: RPADeviceList },
      { path: 'rpa/devices/:id', component: RPADeviceDetail },
      { path: 'rpa/manual-queue', component: RPAManualQueue },
      { path: 'rpa/account-locks', component: RPAAccountLockList },
      { path: 'rpa/page-signatures', component: RPAPageSignatureAlertList },
      { path: 'integrations/configs', component: IntegrationWorkspace, props: { mode: 'configs' } },
      { path: 'integrations/configs/:id', component: IntegrationConfigDetail },
      { path: 'integrations/readiness', component: PlatformIntegrationReadiness },
      { path: 'integrations/production-settings', component: ProductionIntegrationSettings },
      { path: 'integrations/ai-open-api', component: AIExternalApiSettings },
      { path: 'integrations/developer-apps', component: DeveloperApps },
      { path: 'settings/module-controls', component: ModuleReleaseControl },
      { path: 'integrations/authorizations', redirect: '/master-data/stores' },
      { path: 'integrations/authorization-center', component: AuthorizationCenter },
      { path: 'integrations/capabilities', component: IntegrationCapabilityMatrix },
      { path: 'integrations/store-mappings', component: StoreMappingList },
      { path: 'integrations/product-mappings', component: ProductMappingList },
      { path: 'integrations/incidents', component: SyncIncidentList },
      { path: 'integrations/audit', component: IntegrationAuditList },
      { path: 'integrations/platform-sites', component: PlatformSiteList },
      { path: 'integrations/platform-drill', component: PlatformDrillWorkbench },
      { path: 'integrations/sync-jobs', component: SyncJobList },
      { path: 'integrations/sync-runs', component: IntegrationWorkspace, props: { mode: 'sync-runs', runPermission: 'integrations.run_live_readonly', mockRunPermission: 'integrations.run' } },
      { path: 'integrations/sync-runs/:id', component: SyncRunDetail },
      { path: 'integrations/feishu', component: FeishuCollaboration },
      { path: 'integrations/api-sync', component: APISyncTaskList },
      { path: 'integrations/api-sync/logs', component: APISyncLogList },
      { path: 'finance/imports', component: FinanceImportList },
      { path: 'finance/statements', component: PlatformStatementList },
      { path: 'finance/withdrawals', component: WithdrawalRecordList },
      { path: 'finance/bank-receipts', component: BankReceiptList },
      { path: 'finance/reconciliation/matches', component: ReconciliationMatchList },
      { path: 'finance/reconciliation/matches/:id', component: ReconciliationMatchDetail },
      { path: 'finance/reconciliation/exceptions', component: ReconciliationExceptionList },
      { path: 'finance/analytics', component: FinanceAnalyticsOverview },
      { path: 'finance/advertising-reconciliation', component: AdvertisingReconciliation },
      { path: 'reports/basic', component: BasicReportIndex },
      { path: 'reports/exports', component: ReportExportCenter },
      { path: 'settings/platform-risk', component: PlatformAccessRisk },
      { path: 'settings/platform-readiness', component: PlatformIntegrationReadiness },
      { path: 'settings/security-review', component: SecurityReviewChecklist },
      { path: 'settings/config-center', component: ConfigCenterList },
      { path: 'settings/config-versions', component: ConfigVersionHistory },
      { path: 'system/departments', component: DepartmentDirectory },
      { path: 'issue-tracking', component: IssueTracking },
      { path: 'system/issue-tracking', component: IssueTrackingSettings },
      { path: 'system/users', component: UserDirectory },
      { path: 'system/automation-tasks', component: () => import('../views/system/AutomationTasks.vue') },
      { path: 'system/roles', component: RolePermissionMatrix },
      { path: 'system/tenants', component: TenantManagement },
      { path: 'system/security-operations', component: SecurityOperations },
      { path: 'system/demo-data-sync', component: () => import('../views/system/DemoDataSync.vue') },
      { path: 'master-data/platforms', component: PlatformMasterList },
      { path: 'master-data/stores', component: StoreMasterList },
      { path: 'master-data/warehouses', component: WarehouseMasterList },
      { path: 'master-data/suppliers', component: SupplierMasterList },
      { path: 'master-data/supplier-prices', component: SupplyArchiveV2, props: {kind:'prices'} },
      { path: 'master-data/freight-companies', component: SupplyArchiveV2, props: {kind:'freight'} },
      { path: 'master-data/sites', component: CountrySiteMasterList },
      { path: 'influencers', component: InfluencerList },
      { path: 'influencers/outreach-tasks', component: OutreachTaskList },
      { path: 'influencers/sample-fulfillments', component: SampleFulfillmentList },
      { path: 'influencers/bd-performance', component: BdPerformance },
      { path: 'influencers/requirements', component: () => import('../views/influencers/InfluencerRequirements.vue') },
      {
        path: 'influencers/bd-config',
        component: BdPerformanceConfig,
        props: {
          configKey: 'influencers.bd.performance',
          pageEyebrow: '达人管理',
          pageTitle: 'BD 配置',
          pageSubtitle: '维护 BD 绩效默认口径和每日订单归因补偿开关。'
        }
      },
      { path: 'releases/contracts', component: ReleaseContractConsole },
      { path: 'audit/operations', component: OperationLogList }
    ]
  }
];

const router = createRouter({
  history: createWebHistory(),
  routes
});

router.beforeEach(async (to) => {
  const auth = useAuthStore(pinia);
  await auth.initialize();

  // Older Feishu cards point to the logistics page with this exact query.
  // Keep the alias narrow so ordinary logistics navigation retains its access check.
  if (to.path === '/supply-chain/logistics' && /^\d+$/.test(String(to.query.inbound_id || '')) && Number(to.query.inbound_id) > 0) {
    return `/inbound-notices/${to.query.inbound_id}`;
  }

  if (to.meta.supplierPortal) {
    const supplierSession = readAuthSession()?.channel === 'supplier_web' && auth.currentUser?.user_type === 'external';
    if (to.path === '/supplier/login') return supplierSession ? supplierRedirect(to.query.redirect) : true;
    return supplierSession ? true : { path: '/supplier/login', query: { redirect: to.fullPath } };
  }
  if (readAuthSession()?.channel === 'supplier_web') return '/supplier/orders';

  if (to.meta.public) {
    if (to.path === '/login' && auth.isAuthenticated) return safeLocalRedirect(to.query.redirect);
    return true;
  }
  if (!auth.isAuthenticated) {
    return { path: '/login', query: { redirect: to.fullPath } };
  }
  // Reminder links carry the validated recipient organization context; the API
  // still validates the membership and every business permission after switching.
  if (['/sales-management/orders', '/sales-management/returns'].includes(to.path) && to.query.reminder_id && /^\d+$/.test(String(to.query.reminder_membership ?? ''))) {
    const target = String(to.query.reminder_membership) === '0' ? '' : String(to.query.reminder_membership);
    const previous = sessionStorage.getItem('saas-collab.active-membership.v1') || '';
    if (target !== previous) {
      sessionStorage.setItem('saas-collab.active-membership.v1', target);
      const result = await auth.refreshCurrentUser();
      if (!result?.success) {
        sessionStorage.setItem('saas-collab.active-membership.v1', previous);
        return '/forbidden';
      }
    }
  }
  if (to.path !== '/forbidden' && !canAccessPath(auth.currentUser, to.path)) {
    return '/forbidden';
  }
  return true;
});

export default router;
