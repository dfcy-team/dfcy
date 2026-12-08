import { isApiAccessAdmin, isApiAccessPermission } from '../utils/apiAccessAdmin.js';
import { buildMenuPermissionRegistry, menuPermissionCodesForItem } from './menuRegistry.js';

export const menuItems = [
  { path: '/', label: '工作台' },
  {
    label: '产品开发',
    permissions: ['development.requirement.view','development.project.view','development.product_archive.view','development.cost.view','development.sales.view','development.review.view','development.dashboard.view', 'products.research.view'],
    children: [
      { menuPermissions: ["menu.products.products_research.view"], path: '/products/research', label: '新品市调', permissions: ['products.research.view'] },
      { menuPermissions: ["menu.development.development_requirements.view"], path: '/development/requirements', label: '选品提报', permissions: ['development.requirement.view'] },
      { menuPermissions: ["menu.development.development_review.view"], path: '/development/review', label: '需求审核', permissions: ['development.requirement.review'] },
      { menuPermissions: ["menu.development.development_projects.view"], path: '/development/projects', label: '开发项目', permissions: ['development.project.view'] },
      { menuPermissions: ["menu.development.development_projects_archives.view"], path: '/development/projects/archives', label: '开发产品档案', permissions: ['development.product_archive.view', 'development.project.view'] },
      { menuPermissions: ["menu.development.development_costs.view"], path: '/development/costs', label: '成本核算', permissions: ['development.cost.view'] },
      { menuPermissions: ["menu.development.development_sales.view"], path: '/development/sales', label: '销售数据', permissions: ['development.sales.view'] },
      { menuPermissions: ["menu.development.development_retrospectives.view"], path: '/development/retrospectives', label: '选品复盘', permissions: ['development.review.view'] },
      { menuPermissions: ["menu.development.development_dashboard.view"], path: '/development/dashboard', label: '效能看板', permissions: ['development.dashboard.view'] }
    ]
  },
  {
    label: '供应链协同',
    internal: true,
    permissions: ['supply.v2.view'],
    children: [
      { menuPermissions: ['menu.supply.supply_chain_dashboard.view'], path: '/supply-chain/dashboard', label: '供应链驾驶舱', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.supply.supply_chain_purchase_orders.view"], path: '/supply-chain/purchase-orders', label: '采购协同', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.supply.supply_chain_supplier_shipments.view"], path: '/supply-chain/supplier-shipments', label: '供应商发货单', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.supply.supply_chain_logistics.view"], path: '/supply-chain/logistics', label: '集货发运与入库', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.supply.supply_chain_costs.view"], path: '/supply-chain/costs', label: '费用与结算', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.supply.supply_chain_notifications.view"], path: '/supply-chain/notifications', label: '供应商订单通知', permissions: ['supply.v2.view'] },
      { menuPermissions: ['menu.supply.supply_chain_settings.view'], path: '/supply-chain/settings', label: '供应链设置', permissions: ['supply.v2.view'] },
    ]
  },
  {
    label: '库存管理',
    internal: true,
    permissions: ['sales_management.view', 'alerts.view', 'replenishment.view', 'products.cost.view', 'inventory.settings.manage'],
    children: [
      { menuPermissions: ["menu.sales_management.inventory_workbench.view"], path: '/inventory/workbench', label: '库存工作台', permissions: ['sales_management.view'] },
      { menuPermissions: ['menu.sales_management.inventory_age_turnover.view'], path: '/inventory/age-turnover', label: '库龄与周转分析', permissions: [] },
      { menuPermissions: ['menu.inventory.settings.view'], path: '/inventory/settings', label: '库存设置', permissions: ['inventory.settings.manage'] },
      { menuPermissions: ['menu.sales_management.warehouse_details.view'], path: '/inventory/warehouse-details', label: '仓库库存明细', permissions: ['sales_management.view'] },
      { menuPermissions: ['menu.products.inventory_cost_ledger.view'], path: '/inventory/cost-ledger', label: '库存成本台账', permissions: ['products.cost.view'] },
      { menuPermissions: ['menu.sales_management.category_inventory.view'], path: '/inventory/category-query', label: '分类库存查询', sidebarHidden: true, secondaryTo: '/inventory/warehouse-details', permissions: ['sales_management.view'], allPermissions: ['sales_management.skus.view'] },
      { menuPermissions: ['menu.sales_management.inventory_movements.view'], path: '/inventory/movements', label: '出入库明细', permissions: ['sales_management.view'], allPermissions: ['supply.v2.view'] },
      { menuPermissions: ['menu.sales_management.inventory_operations.view'], path: '/inventory/operations', label: '库存经营', permissions: ['sales_management.skus.view'] },
      { menuPermissions: ["menu.alerts.decision_inventory_alerts.view"], path: '/decision/inventory/alerts', label: '库存预警', permissions: ['alerts.view'] },
      { menuPermissions: ["menu.replenishment.decision_inventory_replenishment.view"], path: '/decision/inventory/replenishment', label: '补货建议', permissions: ['replenishment.view'] }
    ]
  },
  {
    label: '全球刊登',
    permissions: ['listings.profile.view', 'listings.template.view', 'listings.workbench.view', 'listings.mapping.view', 'listings.task.view'],
    children: [
      { menuPermissions: ["menu.listings.listings_workbench.view"], path: '/listings/workbench', label: '全球刊登工作台', permissions: ['listings.workbench.view'] },
      { menuPermissions: ["menu.listings.listings_tasks.view"], path: '/listings/tasks', label: '刊登任务', permissions: ['listings.task.view'] },
      { menuPermissions: ["menu.listings.listings_online_products.view"], path: '/listings/online-products', label: '在线商品', permissions: ['listings.profile.view'] },
      { menuPermissions: ["menu.listings.listings_category_mappings.view"], path: '/listings/category-mappings', label: '平台类目映射', permissions: ['listings.mapping.view'] },
      { menuPermissions: ["menu.listings.listings_attribute_mappings.view"], path: '/listings/attribute-mappings', label: '商品属性映射', permissions: ['listings.mapping.view'] },
      { menuPermissions: ["menu.listings.listings_logs.view"], path: '/listings/logs', label: '刊登日志', permissions: ['listings.task.view'] },
      { menuPermissions: ["menu.listings.listings_exceptions.view"], path: '/listings/exceptions', label: '刊登异常', permissions: ['listings.task.view'] },
      { menuPermissions: ["menu.listings.listings_sites.view"], path: '/listings/sites', label: '刊登资料', permissions: ['listings.profile.view'] },
      { menuPermissions: ["menu.listings.listings_templates.view"], path: '/listings/templates', label: '刊登模板', permissions: ['listings.template.view'] }
    ]
  },
  {
    label: '经营分析',
    permissions: ['analytics.view'],
    children: [
      { menuPermissions: ["menu.analytics.analytics_overview.view"], path: '/analytics/overview', label: '经营总览', permissions: ['analytics.view'] },
      { menuPermissions: ["menu.analytics.analytics_sales.view"], path: '/analytics/sales', label: '销售分析', permissions: ['analytics.view'] },
      { menuPermissions: ["menu.analytics.analytics_inventory.view"], path: '/analytics/inventory', label: '库存分析', permissions: ['analytics.view'] },
      { menuPermissions: ["menu.analytics.analytics_advertising_overview.view"], path: '/analytics/advertising-overview', label: '广告分析', permissions: ['analytics.view'] },
      { menuPermissions: ["menu.analytics.analytics_advertising_performance.view"], path: '/analytics/advertising-performance', label: '广告投放分析', permissions: ['analytics.view'], sidebarHidden: true }
    ]
  },
  {
    label: '营销管理',
    permissions: ['analytics.view'],
    children: [
      { menuPermissions: ['menu.marketing.platform_campaigns.view'], path: '/marketing/campaigns', label: '平台活动', permissions: ['analytics.view', 'marketing.flash_sales.view', 'marketing.discounts.view'] },
      { label: '广告管理', permissions: ['analytics.view'], children: [
        { label: 'Shopee广告', permissions: ['analytics.view'], children: [
          { menuPermissions: ['menu.marketing.shopee_advertising_overview.view'], path: '/marketing/advertising/shopee/overview', label: '广告总览', permissions: ['analytics.view'] },
          { menuPermissions: ['menu.marketing.shopee_advertising_performance.view'], path: '/marketing/advertising/shopee/performance', label: '广告投放分析', permissions: ['analytics.view'] }
        ] },
        { label: 'TikTok广告', permissions: ['analytics.view'], children: [
          { menuPermissions: ['menu.marketing.tiktok_advertising_overview.view'], path: '/marketing/advertising/tiktok/overview', label: '广告总览', permissions: ['analytics.view'] },
          { menuPermissions: ['menu.marketing.tiktok_advertising_performance.view'], path: '/marketing/advertising/tiktok/performance', label: '广告投放分析', permissions: ['analytics.view'] }
        ] }
      ] }
    ]
  },
  {
    label: '经营决策',
    children: [
      { menuPermissions: ["menu.products.decision_lifecycle_reviews.view"], path: '/decision/lifecycle/reviews', label: '生命周期复盘', permissions: ['products.lifecycle.view'] },
      { menuPermissions: ["menu.products.decision_lifecycle_history.view"], path: '/decision/lifecycle/history', label: '复盘历史', permissions: ['products.lifecycle.view'] },
      { menuPermissions: ["menu.workflow.decision_lifecycle_clearance_requests.view"], path: '/decision/lifecycle/clearance-requests', label: '清仓申请', permissions: ['workflow.approvals.view'] },
      { menuPermissions: ["menu.alerts.decision_alerts_business.view"], path: '/decision/alerts/business', label: '经营预警', permissions: ['alerts.view'] }
    ]
  },
  {
    label: '销售管理',
    internal: true,
    showWhenChildAccessible: true,
    permissions: [
      'sales_management.view',
      'sales_management.orders.view',
      'sales_management.operating_orders.view',
      'sales_management.returns.view',
      'sales_management.stores.view',
      'sales_management.skus.view',
      'sales_management.export',
      'sales_management.data_quality.view',
      'sales_management.sync.view',
      'sales_management.exchange.view',
      'sales_management.promotion.view'
    ],
    children: [
      { menuPermissions: ["menu.sales_management.sales_management_overview.view"], path: '/sales-management/overview', label: '销售工作台', permissions: ['sales_management.view'] },
      { menuPermissions: ['menu.sales_management.sales_management_realtime_board.view'], path: '/sales-management/realtime-board', label: '实时数据大屏', permissions: ['sales_management.view'] },
      { menuPermissions: ["menu.sales_management.sales_management_orders.view"], path: '/sales-management/orders', label: '销售订单', permissions: ['sales_management.orders.view'] },
      { menuPermissions: ['menu.sales_management.sales_management_operating_orders.view'], path: '/sales-management/operating-orders', label: '运营订货单', permissions: ['sales_management.operating_orders.view'] },
      { menuPermissions: ['menu.sales_management.sales_pre_shipment_adjustments.view'], path: '/sales/pre-shipment-adjustments', label: '换货登记', permissions: ['sales_management.exchange.view'] },
      { menuPermissions: ['menu.sales_management.sales_special_order_registrations.view'], path: '/sales/special-order-registrations', label: '订单推广登记', permissions: ['sales_management.promotion.view'] },
      { menuPermissions: ["menu.sales_management.sales_management_returns.view"], path: '/sales-management/returns', label: '订单售后', permissions: ['sales_management.returns.view'] },
      { menuPermissions: ["menu.sales_management.sales_management_stores.view"], path: '/sales-management/stores', label: '门店销售', permissions: ['sales_management.stores.view'], sidebarHidden: true },
      { menuPermissions: ["menu.sales_management.sales_management_skus.view"], path: '/sales-management/skus', label: 'SKU销售', permissions: ['sales_management.skus.view'], sidebarHidden: true },
      { menuPermissions: ["menu.sales_management.sales_management_exports.view"], path: '/sales-management/exports', label: '销售明细导出', permissions: ['sales_management.export'] },
      {
        path: '/pricing/prices', label: '价格中心', internal: true,
        menuPermissions: ['menu.sales_management.pricing_prices.view']
      }
    ]
  },
  {
    label: '达人管理',
    permissions: ['influencers.view', 'influencers.outreach.view', 'influencers.fulfillment.view'],
    children: [
      { menuPermissions: ["menu.influencers.influencers.view"], path: '/influencers', label: '达人档案', permissions: ['influencers.view'] },
      { menuPermissions: ["menu.influencers.influencers_outreach_tasks.view"], path: '/influencers/outreach-tasks', label: '建联任务', permissions: ['influencers.outreach.view'] },
      { menuPermissions: ["menu.influencers.influencers_sample_fulfillments.view"], path: '/influencers/sample-fulfillments', label: '送样履约', permissions: ['influencers.fulfillment.view'] },
      {
        menuPermissions: ["menu.influencers.influencers_bd_performance.view"], path: '/influencers/bd-performance',
        label: 'BD绩效',
        permissions: ['influencers.outreach.view', 'influencers.fulfillment.view'],
        allPermissions: ['influencers.outreach.view', 'influencers.fulfillment.view']
      },
      { menuPermissions: ["menu.config.influencers_bd_config.view"], path: '/influencers/bd-config', label: 'BD配置', permissions: ['config.view'] },
      { path: '/influencers/requirements', label: '达人模块需求反馈', menuPermissions: ['menu.influencers.influencers_requirements.view'], permissions: ['influencers.requirements.submit', 'influencers.requirements.review'] }
    ]
  },
  {
    label: '流程协同',
    children: [
      { menuPermissions: ["menu.workflow.workflow_approvals.view"], path: '/workflow/approvals', label: '审批中心', permissions: ['workflow.approvals.view'] },
      { menuPermissions: ['menu.workflow.payment_flows.view'], path: '/workflow/payment-flows', label: '流程管理', permissions: ['workflow.approvals.manage'] },
      { menuPermissions: ["menu.workflow.workflow_exceptions.view"], path: '/workflow/exceptions', label: '异常中心', permissions: ['workflow.exceptions.view'] },
      { menuPermissions: ["menu.workflow.workflow_collaboration_events.view"], path: '/workflow/collaboration-events', label: '协同回填', permissions: ['workflow.collaboration.view'] }
    ]
  },
  {
    label: 'RPA协同',
    internal: true,
    children: [
      { menuPermissions: ["menu.rpa.rpa_tasks.view"], path: '/rpa/tasks', label: '任务中心', permissions: ['rpa.tasks.view'] },
      { menuPermissions: ["menu.rpa.rpa_runs.view"], path: '/rpa/runs', label: '运行记录', permissions: ['rpa.tasks.view'] },
      { menuPermissions: ["menu.rpa.rpa_devices.view"], path: '/rpa/devices', label: '设备管理', permissions: ['rpa.devices.view'] },
      { menuPermissions: ["menu.rpa.rpa_manual_queue.view"], path: '/rpa/manual-queue', label: '人工队列', permissions: ['rpa.tasks.view'] },
      { menuPermissions: ["menu.rpa.rpa_stability.view"], path: '/rpa/stability', label: '稳定性', permissions: ['rpa.stability.view'] },
      { menuPermissions: ["menu.rpa.rpa_account_locks.view"], path: '/rpa/account-locks', label: '账号串行锁', permissions: ['rpa.stability.view'] },
      { menuPermissions: ["menu.rpa.rpa_page_signatures.view"], path: '/rpa/page-signatures', label: '页面签名', permissions: ['rpa.stability.view'] }
    ]
  },
  {
    label: '授权中心',
    permissions: ['integrations.view', 'integrations.store.view', 'integrations.audit.view', 'integrations.config.view', 'feishu.view', 'config.system.manage', 'masterdata.view', 'sales_management.data_quality.view', 'sales_management.sync.view'],
    children: [
      { menuPermissions: ["menu.masterdata.master_data_platforms.view"], path: '/master-data/platforms', label: '平台档案', permissions: ['masterdata.view'] },
      { menuPermissions: ["menu.integrations.integrations_readiness.view"], path: '/integrations/readiness', label: '生产准入', permissions: ['integrations.view'] },
      { menuPermissions: ["menu.config.integrations_ai_open_api.view"], path: '/integrations/ai-open-api', label: '内部系统数据接口', permissions: ['integrations.internal_api_client.view'] },
      { menuPermissions: ["menu.integrations.developer_apps.view"], path: '/integrations/developer-apps', label: '内部开发对接', permissions: ['integrations.developer_app.view'] },
      { menuPermissions: ["menu.integrations.integrations_capabilities.view"], path: '/integrations/capabilities', label: '能力矩阵', permissions: ['integrations.store.view'] },
      { menuPermissions: ["menu.integrations.integrations_incidents.view"], path: '/integrations/incidents', label: '同步异常', permissions: ['integrations.view'] },
      { menuPermissions: ["menu.integrations.integrations_audit.view"], path: '/integrations/audit', label: '集成审计', permissions: ['integrations.audit.view'] },
      { menuPermissions: ["menu.integrations.integrations_platform_drill.view"], path: '/integrations/platform-drill', label: '平台操作演练', permissions: ['integrations.view'] },
      { menuPermissions: ["menu.integrations.integrations_configs.view"], path: '/integrations/configs', label: '连接配置', permissions: ['integrations.config.view'] },
      { menuPermissions: ["menu.feishu.integrations_feishu.view"], path: '/integrations/feishu', label: '飞书协同', permissions: ['feishu.view'] },
      { menuPermissions: ["menu.integrations.integrations_sync_jobs.view"], path: '/integrations/sync-jobs', label: '同步任务', permissions: ['integrations.view'] },
      { menuPermissions: ["menu.integrations.integrations_sync_runs.view"], path: '/integrations/sync-runs', label: '同步运行记录', permissions: ['integrations.view'] },
      {
        menuPermissions: ["menu.sales_management.sales_management_data_quality.view"], path: '/sales-management/data-quality',
        label: '数据同步与质量',
        permissions: ['sales_management.data_quality.view', 'sales_management.sync.view']
      }
    ]
  },
  {
    label: '财务中心',
    permissions: ['finance.view', 'finance.import', 'finance.gcash.view', 'finance.warehouse_fees.view'],
    children: [
      { menuPermissions: ["menu.finance.finance_imports.view"], path: '/finance/imports', label: '财务导入', permissions: ['finance.import'] },
      { menuPermissions: ['menu.finance.finance_gcash_refunds.view'], path: '/finance/gcash-refunds', label: 'GCash退款登记', permissions: ['finance.gcash.view'] },
      { menuPermissions: ['menu.finance.finance_warehouse_fees.view'], path: '/finance/warehouse-fees', label: '处理费登记', permissions: ['finance.warehouse_fees.view'] },
      { menuPermissions: ["menu.finance.finance_analytics.view"], path: '/finance/analytics', label: '财务分析', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_statements.view"], path: '/finance/statements', label: '平台账单', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_withdrawals.view"], path: '/finance/withdrawals', label: '提现记录', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_bank_receipts.view"], path: '/finance/bank-receipts', label: '银行到账', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_reconciliation_exceptions.view"], path: '/finance/reconciliation/exceptions', label: '对账异常', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_reconciliation_matches.view"], path: '/finance/reconciliation/matches', label: '对账差异', permissions: ['finance.view'] },
      { menuPermissions: ["menu.finance.finance_advertising_reconciliation.view"], path: '/finance/advertising-reconciliation', label: '广告费用对账', permissions: ['finance.view'] }
    ]
  },
  {
    label: '报表中心',
    permissions: ['reports.view'],
    children: [
      { menuPermissions: ["menu.reports.reports_basic.view"], path: '/reports/basic', label: '基础报表', permissions: ['reports.view'] },
      { menuPermissions: ["menu.reports.reports_exports.view"], path: '/reports/exports', label: '报表导出', permissions: ['reports.view'] }
    ]
  },
  {
    label: '基础档案',
    permissions: [
      'masterdata.view',
      'listings.product_detail.view',
      'integrations.store_mapping.view',
      'integrations.product_mapping.view',
      'products.master.view',
      'products.cost.view',
      'products.category.view',
      'products.attribute.view',
      'products.color.view',
      'products.specification.view',
      'products.bundle.view',
      'masterdata.settings.view'
    ],
    children: [
      { menuPermissions: ["menu.products.products_master.view"], path: '/products/master', label: '商品主数据', permissions: ['products.master.view'] },
      { menuPermissions: ["menu.products.products_details.view"], path: '/products/details', label: '商品明细数据', permissions: ['products.master.view', 'products.bundle.view'] },
      { menuPermissions: ["menu.products.products_costs.view"], path: '/products/costs', label: '商品成本', permissions: ['products.cost.view'] },
      { menuPermissions: ["menu.listings.products_platform_details.view"], path: '/products/platform-details', label: '平台商品明细数据', permissions: ['listings.product_detail.view', 'integrations.product_mapping.view'] },
      { menuPermissions: ["menu.products.products_categories.view"], path: '/products/categories', label: '分类设置', permissions: ['products.category.view'] },
      { menuPermissions: ["menu.products.products_attributes.view"], path: '/products/attributes', label: '属性设置', permissions: ['products.attribute.view'] },
      { menuPermissions: ["menu.products.products_colors.view"], path: '/products/colors', label: '颜色设置', permissions: ['products.color.view'] },
      { menuPermissions: ["menu.products.products_specifications.view"], path: '/products/specifications', label: '规格设置', permissions: ['products.specification.view'] },
      { menuPermissions: ["menu.masterdata.master_data_platforms.view"], path: '/master-data/platforms', label: '平台档案', permissions: ['masterdata.view'] },
      { menuPermissions: ["menu.masterdata.integrations_platform_sites.view"], path: '/integrations/platform-sites', label: '平台站点', permissions: ['masterdata.view'] },
      { menuPermissions: ["menu.masterdata.master_data_sites.view"], path: '/master-data/sites', label: '国家信息', permissions: ['masterdata.view'] },
      { menuPermissions: ["menu.masterdata.master_data_stores.view"], path: '/master-data/stores', label: '店铺档案', permissions: ['masterdata.view', 'integrations.store_mapping.view'] },
      { menuPermissions: ['menu.masterdata.master_data_warehouses.view','menu.supply.supply_archive_warehouses.view'], path: '/master-data/warehouses', label: '仓库档案', permissions: ['masterdata.view','supply.v2.view'], menuActionPermissions: {'menu.masterdata.master_data_warehouses.view':['masterdata.view'],'menu.supply.supply_archive_warehouses.view':['supply.v2.view']} },
      { menuPermissions: ['menu.masterdata.master_data_suppliers.view', 'menu.supply.supply_archive_suppliers.view'], path: '/master-data/suppliers', label: '供应商档案', permissions: ['masterdata.view', 'supply.v2.view'], menuActionPermissions: {'menu.masterdata.master_data_suppliers.view':['masterdata.view'], 'menu.supply.supply_archive_suppliers.view':['supply.v2.view']} },
      { menuPermissions: ['menu.supply.supply_archive_supplier_prices.view'], path: '/master-data/supplier-prices', label: '供应商价格', permissions: ['supply.v2.view'] },
      { menuPermissions: ['menu.supply.supply_archive_freight_companies.view'], path: '/master-data/freight-companies', label: '货运公司', permissions: ['supply.v2.view'] },
      { menuPermissions: ["menu.masterdata.master_data_settings.view"], path: '/master-data/settings', label: '基础档案设置', permissions: ['masterdata.settings.view'] }
    ]
  },
  {
    label: '系统管理',
    internal: true,
    children: [
      { path: '/system/issue-tracking', label: '事件跟踪配置', permissions: ['issue_tracking.configure'], menuPermissions: ['menu.system.issue_tracking.view'] },
      { path: '/system/automation-tasks', label: '自动化任务', superuserOnly: true, menuPermissions: ['menu.system.automation_tasks.view'] },
      {
        path: '/system/tenants', label: '租户管理', superuserOnly: true,
        menuPermissions: ['menu.system.tenants.view']
      },
      {
        path: '/system/departments', label: '组织架构', permissions: ['system.organization.view'],
        menuPermissions: ['menu.system.organization.view']
      },
      {
        path: '/system/users', label: '用户目录', permissions: ['system.users.view'],
        menuPermissions: ['menu.system.users.view']
      },
      {
        path: '/system/roles', label: '角色权限', permissions: ['system.roles.view'],
        menuPermissions: ['menu.system.roles.view']
      },
      {
        path: '/system/security-operations', label: '安全运维', permissions: ['security.operations.view'],
        menuPermissions: ['menu.system.security_operations.view']
      },
      { menuPermissions: ["menu.config.integrations_production_settings.view"], path: '/integrations/production-settings', label: '生产环境配置', permissions: ['config.system.manage'], allPermissions: ['config.view'] },
      { menuPermissions: ["menu.config.settings_config_center.view"], path: '/settings/config-center', label: '配置中心', permissions: ['config.view'] },
      { menuPermissions: ["menu.config.settings_config_versions.view"], path: '/settings/config-versions', label: '配置版本', permissions: ['config.view'] },
      { menuPermissions: ["menu.config.settings_module_controls.view"], path: '/settings/module-controls', label: '模块发布控制', permissions: ['config.system.manage'], allPermissions: ['config.view'] },
      { menuPermissions: ["menu.integrations.settings_platform_readiness.view"], path: '/settings/platform-readiness', label: '平台准入', permissions: ['integrations.view'] },
      { menuPermissions: ["menu.release.releases_contracts.view"], path: '/releases/contracts', label: '发布合同', permissions: ['release.contract.view'] },
      { menuPermissions: ["menu.audit.audit_operations.view"], path: '/audit/operations', label: '日志审计', permissions: ['audit.operation_logs.view'], userTypes: ['internal'] },
      { menuPermissions: ['menu.system.demo_data_sync.view'], path: '/system/demo-data-sync', label: '开发环境数据同步', permissions: ['system.demo_sync.view'], userTypes: ['internal'] }
    ]
  },
  {
    label: '治理与试点',
    internal: true,
    permissions: [
      'governance.api.view',
      'governance.assistants.view',
      'pilot.readiness.view',
      'pilot.topology.view',
      'pilot.recovery.view',
      'pilot.release.view',
      'pilot.capacity.view',
      'pilot.control.view',
      'pilot.security_review.view',
      'pilot.verification.view',
      'pilot.performance.view',
      'pilot.entry.view'
    ],
    children: [
      { menuPermissions: ["menu.governance.governance.view"], path: '/governance', label: '治理中心', internal: true, permissions: ['governance.api.view', 'governance.assistants.view'] },
      { menuPermissions: ["menu.pilot.pilot_validation.view"], path: '/pilot/validation', label: '验证中心', internal: true, permissions: ['pilot.security_review.view', 'pilot.verification.view', 'pilot.performance.view'] },
      { menuPermissions: ["menu.pilot.pilot_releases.view"], path: '/pilot/releases', label: '发布中心', internal: true, permissions: ['pilot.release.view', 'pilot.recovery.view'] },
      { menuPermissions: ["menu.pilot.pilot_control_room.view"], path: '/pilot/control-room', label: '运维控制台', internal: true, permissions: ['pilot.control.view', 'pilot.topology.view', 'pilot.capacity.view'] }
    ]
  }
];

const topLevelMenuOrder = [
  '工作台',
  '基础档案',
  '产品开发',
  '供应链协同',
  '库存管理',
  '全球刊登',
  '销售管理',
  '营销管理',
  '达人管理',
  '财务中心',
  '经营分析',
  '经营决策',
  '报表中心',
  '流程协同',
  'RPA协同',
  '授权中心',
  '系统管理',
  '治理与试点'
];

menuItems.sort((left, right) => topLevelMenuOrder.indexOf(left.label) - topLevelMenuOrder.indexOf(right.label));

// The sidebar itself is the registration source. Derived menu.* codes are
// collected without mutating the declaration; npm run permissions:export
// snapshots the same registry for the backend release sync.
export const menuPermissionRegistry = buildMenuPermissionRegistry(menuItems);

// Every authenticated route must be registered here. The guard deliberately
// denies paths without a contract so a newly added page cannot bypass RBAC.
export const routeCapabilities = [
  { path: '/integrations/authorization-center', exact: true, permissions: ['integrations.store.view', 'integrations.warehouse.view'], userTypes: ['internal'] },
  { path: '/', exact: true, userTypes: ['internal', 'external'] },
  { path: '/forbidden', exact: true },
  { path: '/sso/authorize', exact: true, userTypes: ['internal'] },
  { path: '/inbound-result', userTypes: ['internal'] },
  { path: '/inbound-notices', userTypes: ['internal'] },
  { path: '/integrations/tiktok/authorization-result', exact: true, userTypes: ['internal'] },
  { path: '/integrations/tiktok/shop-callback', exact: true, userTypes: ['internal'] },
  { path: '/integrations/tiktok-ads/direct-callback', exact: true, userTypes: ['internal'] },
  { path: '/integrations/tiktok-ads/authorization-result', exact: true, userTypes: ['internal'] },
  { path: '/marketing/campaigns', permissions: ['analytics.view', 'marketing.flash_sales.view', 'marketing.discounts.view'], userTypes: ['internal'] },
  { path: '/marketing/advertising/shopee/overview', menuPermissions: ['menu.marketing.shopee_advertising_overview.view'], permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/marketing/advertising/shopee/performance', menuPermissions: ['menu.marketing.shopee_advertising_performance.view'], permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/marketing/advertising/tiktok/overview', menuPermissions: ['menu.marketing.tiktok_advertising_overview.view'], permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/marketing/advertising/tiktok/performance', menuPermissions: ['menu.marketing.tiktok_advertising_performance.view'], permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/development/requirements', permissions: ['development.requirement.view'], userTypes: ['internal'] },
  { path: '/development/review', permissions: ['development.requirement.review'], userTypes: ['internal'] },
  { path: '/development/projects', permissions: ['development.project.view'], userTypes: ['internal'] },
  { path: '/development/projects/archives', permissions: ['development.product_archive.view', 'development.project.view'], userTypes: ['internal'] },
  { path: '/development/costs', permissions: ['development.cost.view'], userTypes: ['internal'] },
  { path: '/development/sales', permissions: ['development.sales.view'], userTypes: ['internal'] },
  { path: '/development/retrospectives', permissions: ['development.review.view'], userTypes: ['internal'] },
  { path: '/development/dashboard', permissions: ['development.dashboard.view'], userTypes: ['internal'] },
  { path: '/analytics/overview', permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/analytics/sales', permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/analytics/inventory', permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/inventory/category-query', permissions: ['sales_management.view'], allPermissions: ['sales_management.skus.view'], userTypes: ['internal'] },
  { path: '/inventory/cost-ledger', permissions: ['products.cost.view'], menuPermissions: ['menu.products.inventory_cost_ledger.view'], userTypes: ['internal'] },
  { path: '/inventory/age-turnover', permissions: [], menuPermissions: ['menu.sales_management.inventory_age_turnover.view'], userTypes: ['internal'] },
  { path: '/inventory/settings', exact: true, permissions: ['inventory.settings.manage'], menuPermissions: ['menu.inventory.settings.view'], userTypes: ['internal'] },
  { path: '/inventory/reminder-reports', label: '库存提醒报表', internal: true, permissions: [], userTypes: ['internal'] },
  { path: '/inventory/workbench', permissions: ['sales_management.view'], userTypes: ['internal'] },
  { path: '/inventory/snapshots', permissions: ['sales_management.view'], menuPermissions: ['menu.sales_management.inventory_workbench.view'], userTypes: ['internal'] },
  { path: '/inventory/operations', permissions: ['sales_management.skus.view'], menuPermissions: ['menu.sales_management.inventory_operations.view'], userTypes: ['internal'] },
  { path: '/inventory/warehouse-details', permissions: ['sales_management.view'], menuPermissions: ['menu.sales_management.warehouse_details.view'], userTypes: ['internal'] },
  { path: '/inventory/movements', permissions: ['sales_management.view'], allPermissions: ['supply.v2.view'], userTypes: ['internal'] },
  { path: '/analytics/advertising-overview', permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/analytics/advertising-performance', permissions: ['analytics.view'], userTypes: ['internal'] },
  { path: '/decision/inventory/alerts', permissions: ['alerts.view'], userTypes: ['internal'] },
  { path: '/decision/inventory/replenishment', permissions: ['replenishment.view'], userTypes: ['internal'] },
  { path: '/decision/lifecycle/reviews', permissions: ['products.lifecycle.view'], userTypes: ['internal'] },
  { path: '/decision/lifecycle/history', permissions: ['products.lifecycle.view'], userTypes: ['internal'] },
  { path: '/decision/lifecycle/clearance-requests', permissions: ['workflow.approvals.view'], userTypes: ['internal'] },
  { path: '/decision/alerts/business', permissions: ['alerts.view'], userTypes: ['internal'] },
  { path: '/inventory/alerts', permissions: ['alerts.view'], userTypes: ['internal'] },
  { path: '/inventory/replenishment', permissions: ['replenishment.view'], userTypes: ['internal'] },
  { path: '/lifecycle/reviews', permissions: ['products.lifecycle.view'], userTypes: ['internal'] },
  { path: '/lifecycle/history', permissions: ['products.lifecycle.view'], userTypes: ['internal'] },
  { path: '/lifecycle/clearance-requests', permissions: ['workflow.approvals.view'], userTypes: ['internal'] },
  { path: '/alerts/business', permissions: ['alerts.view'], userTypes: ['internal'] },
  { path: '/sales-management/overview', permissions: ['sales_management.view'], userTypes: ['internal'] },
  { path: '/sales-management/realtime-board', permissions: ['sales_management.view'], userTypes: ['internal'] },
  { path: '/sales-management/orders', permissions: ['sales_management.orders.view'], userTypes: ['internal'] },
  { path: '/sales-management/operating-orders', permissions: ['sales_management.operating_orders.view'], userTypes: ['internal'] },
  { path: '/sales/pre-shipment-adjustments', permissions: ['sales_management.exchange.view'], userTypes: ['internal'] },
  { path: '/sales/special-order-registrations', permissions: ['sales_management.promotion.view'], userTypes: ['internal'] },
  { path: '/finance/gcash-refunds', permissions: ['finance.gcash.view'], userTypes: ['internal'] },
  { path: '/finance/warehouse-fees', permissions: ['finance.warehouse_fees.view'], userTypes: ['internal'] },
  { path: '/sales-management/returns', permissions: ['sales_management.returns.view'], userTypes: ['internal'] },
  { path: '/sales-management/stores', permissions: ['sales_management.stores.view'], userTypes: ['internal'] },
  { path: '/sales-management/skus', permissions: ['sales_management.skus.view'], userTypes: ['internal'] },
  { path: '/sales-management/exports', permissions: ['sales_management.export'], userTypes: ['internal'] },
  {
    path: '/sales-management/data-quality',
    permissions: ['sales_management.data_quality.view', 'sales_management.sync.view'],
    userTypes: ['internal']
  },
  { path: '/workflow/approvals', permissions: ['workflow.approvals.view'], userTypes: ['internal'] },
  { path: '/workflow/payment-flows', permissions: ['workflow.approvals.manage'], userTypes: ['internal'] },
  { path: '/workflow/exceptions', permissions: ['workflow.exceptions.view'], userTypes: ['internal'] },
  { path: '/workflow/collaboration-events', permissions: ['workflow.collaboration.view'], userTypes: ['internal'] },
  { path: '/products/research', permissions: ['products.research.view'], userTypes: ['internal'] },
  { path: '/products/master', permissions: ['products.master.view'], userTypes: ['internal'] },
  { path: '/products/details', permissions: ['products.master.view', 'products.bundle.view'], userTypes: ['internal'] },
  { path: '/products/costs', permissions: ['products.cost.view'], userTypes: ['internal'] },
  { path: '/products/platform-details', permissions: ['listings.product_detail.view', 'integrations.product_mapping.view'], userTypes: ['internal'] },
  { path: '/products/categories', permissions: ['products.category.view'], userTypes: ['internal'] },
  { path: '/master-data/settings', permissions: ['masterdata.settings.view'], userTypes: ['internal'] },
  { path: '/products/colors', permissions: ['products.color.view'], userTypes: ['internal'] },
  { path: '/products/attributes', permissions: ['products.attribute.view'], userTypes: ['internal'] },
  { path: '/products/specifications', permissions: ['products.specification.view'], userTypes: ['internal'] },
  // Bundle editing now belongs to Product Details; the standalone bundle menu is retired.
  { path: '/products/bundles', menuPermissions: ['menu.products.products_details.view'], permissions: ['products.bundle.view'], userTypes: ['internal'] },
  { path: '/products/status-dashboard', permissions: ['products.status.view'], userTypes: ['internal'] },
  { path: '/products/status-recommendations', permissions: ['products.status.view'], userTypes: ['internal'] },
  { path: '/products/status-transitions', permissions: ['products.status.view'], userTypes: ['internal'] },
  { path: '/products/status', permissions: ['products.master.view'], userTypes: ['internal'] },
  { path: '/listings/sites', permissions: ['listings.profile.view'], userTypes: ['internal'] },
  { path: '/listings/templates', permissions: ['listings.template.view'], userTypes: ['internal'] },
  { path: '/listings/workbench', permissions: ['listings.workbench.view'], userTypes: ['internal'] },
  { path: '/listings/tasks', permissions: ['listings.task.view'], userTypes: ['internal'] },
  { path: '/listings/online-products', permissions: ['listings.profile.view'], userTypes: ['internal'] },
  { path: '/listings/category-mappings', permissions: ['listings.mapping.view'], userTypes: ['internal'] },
  { path: '/listings/attribute-mappings', permissions: ['listings.mapping.view'], userTypes: ['internal'] },
  { path: '/listings/logs', permissions: ['listings.task.view'], userTypes: ['internal'] },
  { path: '/listings/exceptions', permissions: ['listings.task.view'], userTypes: ['internal'] },
  { path: '/pricing/prices', userTypes: ['internal'] },
  { path: '/rpa/tasks', permissions: ['rpa.tasks.view'], userTypes: ['internal'] },
  { path: '/rpa/runs', permissions: ['rpa.tasks.view'], userTypes: ['internal'] },
  { path: '/rpa/attempts', permissions: ['rpa.tasks.view'], userTypes: ['internal'] },
  { path: '/rpa/devices', permissions: ['rpa.devices.view'], userTypes: ['internal'] },
  { path: '/rpa/manual-queue', permissions: ['rpa.tasks.view'], userTypes: ['internal'] },
  { path: '/rpa/stability', permissions: ['rpa.stability.view'], userTypes: ['internal'] },
  { path: '/rpa/account-locks', permissions: ['rpa.stability.view'], userTypes: ['internal'] },
  { path: '/rpa/page-signatures', permissions: ['rpa.stability.view'], userTypes: ['internal'] },
  { path: '/integrations/configs', permissions: ['integrations.config.view'], userTypes: ['internal'] },
  { path: '/integrations/feishu', permissions: ['feishu.view'], userTypes: ['internal'] },
  { path: '/integrations/readiness', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/integrations/production-settings', permissions: ['config.system.manage'], allPermissions: ['config.view'], userTypes: ['internal'] },
  { path: '/integrations/ai-open-api', permissions: ['integrations.internal_api_client.view'], userTypes: ['internal'] },
  { path: '/integrations/developer-apps', permissions: ['integrations.developer_app.view'], userTypes: ['internal'] },
  { path: '/integrations/capabilities', permissions: ['integrations.store.view'], userTypes: ['internal'] },
  { path: '/integrations/store-mappings', permissions: ['integrations.store_mapping.view'], userTypes: ['internal'] },
  { path: '/integrations/product-mappings', permissions: ['integrations.product_mapping.view'], userTypes: ['internal'] },
  { path: '/integrations/incidents', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/integrations/audit', permissions: ['integrations.audit.view'], userTypes: ['internal'] },
  { path: '/integrations/platform-sites', permissions: ['masterdata.view'], userTypes: ['internal'] },
  { path: '/integrations/platform-drill', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/integrations/sync-jobs', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/integrations/sync-runs', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/integrations/api-sync', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/finance/imports', permissions: ['finance.import'], userTypes: ['internal'] },
  { path: '/finance/statements', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/finance/withdrawals', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/finance/bank-receipts', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/finance/reconciliation/matches', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/finance/reconciliation/exceptions', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/finance/analytics', permissions: ['finance.view'], allPermissions: ['reports.view'], userTypes: ['internal'] },
  { path: '/finance/advertising-reconciliation', permissions: ['finance.view'], userTypes: ['internal'] },
  { path: '/reports/basic', permissions: ['reports.view'], userTypes: ['internal'] },
  { path: '/reports/exports', permissions: ['reports.view'], userTypes: ['internal'] },
  { path: '/settings/platform-risk', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/settings/platform-readiness', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/settings/security-review', permissions: ['integrations.view'], userTypes: ['internal'] },
  { path: '/settings/config-center', permissions: ['config.view'], userTypes: ['internal'] },
  { path: '/settings/config-versions', permissions: ['config.view'], userTypes: ['internal'] },
  { path: '/settings/module-controls', permissions: ['config.system.manage'], allPermissions: ['config.view'], userTypes: ['internal'] },
  { path: '/system/automation-tasks', superuserOnly: true, userTypes: ['internal'] },
  { path: '/system/tenants', superuserOnly: true, userTypes: ['internal'] },
  { path: '/system/departments', permissions: ['system.organization.view'], userTypes: ['internal'] },
  { path: '/system/users', permissions: ['system.users.view'], userTypes: ['internal'] },
  { path: '/system/roles', permissions: ['system.roles.view'], userTypes: ['internal'] },
  { path: '/system/security-operations', permissions: ['security.operations.view'], userTypes: ['internal'] },
  { path: '/system/demo-data-sync', permissions: ['system.demo_sync.view'], userTypes: ['internal'] },
  { path: '/master-data/platforms', permissions: ['masterdata.view'], userTypes: ['internal'] },
  { path: '/master-data/stores', permissions: ['masterdata.view', 'integrations.store_mapping.view'], userTypes: ['internal'] },
  { path: '/master-data/warehouses', permissions: ['masterdata.view','supply.v2.view'], userTypes: ['internal'] },
  { path: '/master-data/suppliers', permissions: ['masterdata.view', 'supply.v2.view'], userTypes: ['internal'] },
  { path: '/master-data/supplier-prices', permissions: ['supply.v2.view'], userTypes: ['internal'] },
  { path: '/master-data/freight-companies', permissions: ['supply.v2.view'], userTypes: ['internal'] },
  { path: '/master-data/sites', permissions: ['masterdata.view'], userTypes: ['internal'] },
  { path: '/suppliers/tasks', userTypes: ['external'] },
  { path: '/suppliers/shipments', userTypes: ['external'] },
  { path: '/influencers', permissions: ['influencers.view'], userTypes: ['internal'] },
  { path: '/influencers/outreach-tasks', permissions: ['influencers.outreach.view'], userTypes: ['internal'] },
  { path: '/influencers/sample-fulfillments', permissions: ['influencers.fulfillment.view'], userTypes: ['internal'] },
  {
    path: '/influencers/bd-performance',
    permissions: ['influencers.outreach.view', 'influencers.fulfillment.view'],
    allPermissions: ['influencers.outreach.view', 'influencers.fulfillment.view'],
    userTypes: ['internal']
  },
  { path: '/influencers/bd-config', permissions: ['config.view'], userTypes: ['internal'] },
  { path: '/influencers/requirements', permissions: ['influencers.requirements.submit', 'influencers.requirements.review'], userTypes: ['internal'] },
  { path: '/supply-chain/purchase-orders', permissions: ['supply.v2.view'], userTypes: ['internal'] },
  { path: '/supply-chain/dashboard', permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/supplier-shipments', permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/count-differences', menuPermissions: ['menu.supply.supply_chain_supplier_shipments.view'], permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/logistics', permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/costs', permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/notifications', permissions: ['supply.v2.view'], userTypes: ['internal'] },
    { path: '/supply-chain/settings', permissions: ['supply.v2.view'], userTypes: ['internal'] },
  { path: '/audit/operations', permissions: ['audit.operation_logs.view'], userTypes: ['internal'] },
  { path: '/releases/contracts', permissions: ['release.contract.view'], userTypes: ['internal'] },
  { path: '/governance', permissions: ['governance.api.view', 'governance.assistants.view'], userTypes: ['internal'] },
  { path: '/governance/api-contracts', permissions: ['governance.api.view'], userTypes: ['internal'] },
  { path: '/governance/assistants', permissions: ['governance.assistants.view'], userTypes: ['internal'] },
  { path: '/pilot/validation', permissions: ['pilot.security_review.view', 'pilot.verification.view', 'pilot.performance.view'], userTypes: ['internal'] },
  { path: '/pilot/readiness', permissions: ['pilot.readiness.view'], userTypes: ['internal'] },
  { path: '/issue-tracking', userTypes: ['internal'] },
  { path: '/system/issue-tracking', permissions: ['issue_tracking.configure'], userTypes: ['internal'] },
  { path: '/pilot/topology', permissions: ['pilot.topology.view'], userTypes: ['internal'] },
  { path: '/pilot/recovery', permissions: ['pilot.recovery.view'], userTypes: ['internal'] },
  { path: '/pilot/releases', permissions: ['pilot.release.view', 'pilot.recovery.view'], userTypes: ['internal'] },
  { path: '/pilot/capacity', permissions: ['pilot.capacity.view'], userTypes: ['internal'] },
  { path: '/pilot/control-room', permissions: ['pilot.control.view', 'pilot.topology.view', 'pilot.capacity.view'], userTypes: ['internal'] },
  { path: '/pilot/security-reviews', permissions: ['pilot.security_review.view'], userTypes: ['internal'] },
  { path: '/pilot/verification-runs', permissions: ['pilot.verification.view'], userTypes: ['internal'] },
  { path: '/pilot/performance-runs', permissions: ['pilot.performance.view'], userTypes: ['internal'] },
  { path: '/pilot/entry-decisions', permissions: ['pilot.entry.view'], userTypes: ['internal'] }
];

// A route contract may carry both surfaces: menu permissions control whether
// the entry is discoverable, while action/allPermissions continue to control
// the operation behind the page.  Derive the menu side from the same registry
// used by the sidebar so a newly registered page cannot accidentally bypass
// menu gating on a deep link.
const menuCodesByRoute = new Map();
for (const definition of menuPermissionRegistry) {
  const path = definition.metadata?.path || definition.metadata?.route;
  if (!path) continue;
  const codes = menuCodesByRoute.get(path) || [];
  codes.push(definition.code);
  menuCodesByRoute.set(path, codes);
}
for (const capability of routeCapabilities) {
  const menuCodes = menuCodesByRoute.get(capability.path);
  if (menuCodes?.length && !capability.menuPermissions?.length) {
    capability.menuPermissions = [...new Set(menuCodes)];
  }
}

function matchesPath(contract, path) {
  return contract.exact
    ? path === contract.path
    : path === contract.path || path.startsWith(`${contract.path}/`);
}

export function findRouteCapability(path) {
  return routeCapabilities
    .filter((contract) => matchesPath(contract, path))
    .sort((a, b) => b.path.length - a.path.length)[0] || null;
}

export function hasRouteCapability(path) {
  return Boolean(findRouteCapability(path));
}

function findMenuEntry(path, items = menuItems) {
  for (const item of items) {
    if (item.path === path) return item;
    if (item.children) {
      const match = findMenuEntry(path, item.children);
      if (match) return match;
    }
  }
  return null;
}

function isViewPermission(code) {
  return String(code || '').endsWith('.view');
}

// New independent ledger registration; preserve old roles without DB grants.
// Explicit new-code visibility/retirement decisions take priority over fallback.
function runtimeMenuCodes(user, capability) {
  const codes = capability?.menuPermissions?.length ? capability.menuPermissions : menuPermissionCodesForItem(capability);
  const current = 'menu.products.inventory_cost_ledger.view';
  const legacy = 'menu.products.products_costs.view';
  if (capability?.path !== '/inventory/cost-ledger' || !codes.includes(current)) return codes;
  const grants = new Set(Array.isArray(user?.menu_permission_codes) ? user.menu_permission_codes : (user?.permissions || []));
  if (grants.has(current) || (user?.hidden_menu_permission_codes || []).includes(current)
    || (user?.inactive_permission_codes || []).includes(current)) return [current];
  return grants.has(legacy) ? [legacy] : [current];
}

function menuGrantedViewPermissions(user, capability) {
  if (!Array.isArray(user?.menu_permission_codes) || !capability?.path) return new Set();
  const entry = findMenuEntry(capability.path);
  const grantedMenus = new Set(user.menu_permission_codes);
  const menuCodes = new Set(runtimeMenuCodes(user, capability.menuPermissions?.length ? capability : (entry || capability)));
  return new Set(
    menuPermissionRegistry
      .filter((definition) => menuCodes.has(definition.code) && grantedMenus.has(definition.code))
      .flatMap((definition) => (definition.metadata?.action_codes || []).filter(isViewPermission)),
  );
}

function canAccessCapability(user, capability, { menuEntry = false } = {}) {
  if (!user || !capability) return false;
  const apiManagement = capability.path?.startsWith('/integrations/') && (capability.permissions || []).some(isApiAccessPermission);
  if (apiManagement && capability.path !== '/integrations/developer-apps' && !isApiAccessAdmin(user)) return false;
  const retired = new Set(user.inactive_permission_codes || []);
  const menuCodes = runtimeMenuCodes(user, capability);
  if (menuCodes.length && menuCodes.every((code) => retired.has(code))) return false;
  if (capability.permissions?.length && capability.permissions.every((code) => retired.has(code))) return false;
  if (capability.allPermissions?.some((code) => retired.has(code))) return false;
  if (menuEntry && (capability.navigationHidden || menuCodes.some((code) => (user.hidden_menu_permission_codes || []).includes(code)))) return false;
  const moduleCode = capability.module_code
    || moduleCodeForMenuLabel(capability.label)
    || moduleCodeForPath(capability.path);
  if (moduleCode && !isModuleVisible(user, moduleCode)) return false;
  if (capability.userTypes?.length && !capability.userTypes.includes(user.user_type)) return false;
  if (capability.internal && user.user_type !== 'internal') return false;
  if (capability.superuserOnly) return user.user_type === 'internal' && Boolean(user.is_superuser);
  if (user.is_superuser) return true;
  if (apiManagement && isApiAccessAdmin(user)) return true;

  // Keep the two authorization surfaces independent. A menu grant can open
  // the corresponding page in read-only mode (for ``*.view`` actions), but
  // it must never satisfy an operation requirement. Older sessions only
  // expose ``permissions`` so they continue to work against the legacy
  // union as a compatibility fallback.
  const hasMenuSurface = Array.isArray(user.menu_permission_codes);
  const hasActionSurface = Array.isArray(user.action_permission_codes);
  const menuPermissions = new Set(hasMenuSurface ? user.menu_permission_codes : (user.permissions || []));
  const actionPermissions = new Set(hasActionSurface ? user.action_permission_codes : (user.permissions || []));
  const requiredMenu = capability.menuPermissions?.length
    ? menuCodes
    : (menuEntry ? menuPermissionCodesForItem(capability) : []);
  const requiredActions = capability.permissions || [];
  const menuViewPermissions = menuEntry ? new Set() : menuGrantedViewPermissions(user, capability);
  const hasEffectiveAction = (code) => !retired.has(code) && (actionPermissions.has(code)
    || (isViewPermission(code) && menuViewPermissions.has(code)));
  if (menuEntry && capability.path === "/finance/analytics" && !canAccessCapability(user, findRouteCapability(capability.path))) return false;
  // Menu entries use only the menu surface. This is important for the new
  // model: checking a concrete menu item must make that entry discoverable
  // even when its action grant is intentionally configured separately.
  // Deep-link/route checks below accept menu-implied view grants only.
  if (menuEntry && hasMenuSurface && requiredMenu.length) {
    return requiredMenu.some((code) => menuPermissions.has(code));
  }
  // A registered read-only/pending page may intentionally have no action
  // permission yet. In the split-surface model its menu grant is therefore
  // the complete route gate; legacy sessions without a menu surface retain
  // their previous compatibility behaviour below.
  if (!menuEntry && hasMenuSurface && requiredMenu.length && !requiredActions.length) {
    return requiredMenu.some((code) => menuPermissions.has(code));
  }
  // If a declaration has no registered menu code (for example an internal
  // utility entry), retain its legacy action-based visibility behavior.
  if (menuEntry && !requiredActions.length) return true;
  if (capability.allPermissions?.length && !capability.allPermissions.every(hasEffectiveAction)) {
    return false;
  }
  if (!requiredActions.length) return true;
  return requiredActions.some(hasEffectiveAction);
}

// Keep the existing menu and permission surfaces stable while allowing the
// approved module-status payload to hide a whole business area consistently.
const moduleByMenuLabel = {
  '工作台': 'core',
  '基础档案': 'masterdata',
  '产品开发': 'product_development',
  '供应链协同': 'supply_chain',
  '库存管理': 'inventory',
  '全球刊登': 'global_listing',
  '销售管理': 'sales',
  '达人管理': 'influencer',
  '财务中心': 'finance',
  '经营分析': 'analytics',
  '营销管理': 'marketing',
  '经营决策': 'decision',
  '报表中心': 'reports',
  '流程协同': 'workflow',
  'RPA协同': 'rpa',
  '授权中心': 'api_integrations',
  '系统管理': 'system',
  '治理与试点': 'governance'
};

function moduleCodeForMenuLabel(label) {
  return moduleByMenuLabel[label] || '';
}

const modulePathPrefixes = [
  ['/analytics/advertising-overview', 'analytics'],
  ['/analytics/advertising-performance', 'marketing'],
  ['/marketing', 'marketing'],
  ['/integrations', 'api_integrations'],
  ['/listings', 'global_listing'],
  ['/influencers', 'influencer'],
  ['/sales-management', 'sales'],
  ['/sales', 'sales'],
  ['/pricing', 'sales'],
  ['/finance', 'finance'],
  ['/analytics', 'analytics'],
  ['/decision/inventory', 'inventory'],
  ['/inventory', 'inventory'],
  ['/decision/lifecycle', 'decision'],
  ['/decision/alerts', 'decision'],
  ['/lifecycle', 'decision'],
  ['/alerts/business', 'decision'],
  ['/reports', 'reports'],
  ['/workflow', 'workflow'],
  ['/rpa', 'rpa'],
  ['/development', 'product_development'],
  ['/products/research', 'product_development'],
  ['/products', 'masterdata'],
  ['/purchasing', 'supply_chain'],
  ['/supply-chain', 'supply_chain'],
  ['/master-data', 'masterdata'],
  ['/system', 'system'],
  ['/audit', 'system'],
  ['/releases', 'system'],
  ['/settings/platform-readiness', 'api_integrations'],
  ['/settings/platform-risk', 'api_integrations'],
  ['/settings/security-review', 'api_integrations'],
  ['/settings', 'system'],
  ['/governance', 'governance'],
  ['/pilot', 'governance']
];

export function moduleCodeForPath(path = '') {
  return modulePathPrefixes.find(([prefix]) => path === prefix || path.startsWith(`${prefix}/`))?.[1] || '';
}

function isModuleVisible(user, code) {
  const statuses = user?.module_statuses || user?.modules;
  if (!statuses || typeof statuses !== 'object' || !Object.prototype.hasOwnProperty.call(statuses, code)) {
    return true;
  }
  return statuses[code] !== 'disabled';
}

export function canAccessMenuItem(user, item) {
  if (item.path === '/inventory/warehouse-details' && canAccessPath(user, '/inventory/category-query')) {
    const categoryEntry = findMenuEntry('/inventory/category-query');
    if (canAccessCapability(user, categoryEntry, { menuEntry: true })) return true;
  }
  return canAccessCapability(user, item, { menuEntry: true });
}

export function filterMenuItems(user, items = menuItems) {
  return items.flatMap((item) => {
    if (item.children) {
      let children = filterMenuItems(user, item.children);
      // The master-data-only role keeps the long-standing site-first order in
      // its filtered workspace. Full product roles retain the canonical
      // foundation order, which starts with product dictionaries.
      if (item.label === '基础档案' && !user?.is_superuser && !(user?.permissions || []).some((code) => code.startsWith('products.'))) {
        const order = ['/master-data/sites', '/master-data/platforms'];
        children = [...children].sort((left, right) => {
          const leftIndex = order.indexOf(left.path);
          const rightIndex = order.indexOf(right.path);
          return (leftIndex < 0 ? order.length : leftIndex) - (rightIndex < 0 ? order.length : rightIndex);
        });
      }
      // A parent is a visual container, but a disabled rollout module must not
      // become visible merely because one of its children has a grant.
      const moduleCode = moduleCodeForMenuLabel(item.label);
      const moduleEnabled = !moduleCode || isModuleVisible(user, moduleCode);
      const canSeeParent = moduleEnabled && (canAccessMenuItem(user, item) || children.length > 0);
      return children.length && canSeeParent ? [{ ...item, children }] : [];
    }
    return canAccessMenuItem(user, item) ? [item] : [];
  });
}

export function filterSidebarMenuItems(user, items = menuItems) {
  return filterMenuItems(user, items).flatMap((item) => {
    // Secondary navigation must not orphan a separately granted route.
    if (item.path && item.sidebarHidden && (!item.secondaryTo || canAccessPath(user, item.secondaryTo))) return [];
    if (!item.children) return [item];
    const children = filterSidebarMenuItems(user, item.children);
    return children.length ? [{ ...item, children }] : [];
  });
}

export const pendingReportPaths = [
  '/analytics/advertising-overview',
  '/analytics/advertising-performance',
  '/finance/advertising-reconciliation'
];

export function findMenuLabel(path, items = menuItems) {
  for (const item of items) {
    if (item.path === path) return item.label;
    const childLabel = item.children ? findMenuLabel(path, item.children) : '';
    if (childLabel) return childLabel;
  }
  return '';
}

export function flattenMenuItems(items) {
  return items.flatMap((item) => (item.children ? flattenMenuItems(item.children) : [item]));
}

export function canAccessWarehouseExceptions(user) {
  return canAccessCapability(user, findRouteCapability('/inventory/warehouse-details'));
}

export function canAccessPath(user, path) {
  const moduleCode = moduleCodeForPath(path);
  if (moduleCode && !isModuleVisible(user, moduleCode)) return false;
  if (path === '/inventory/warehouse-details') {
    return canAccessWarehouseExceptions(user) || canAccessPath(user, '/inventory/category-query');
  }
  return canAccessCapability(user, findRouteCapability(path));
}
