from . import static_store_access
from django.urls import path

from . import views
from . import warehouse_document_api
from . import tiktok_ads_oauth_api as ads_oauth
from . import tiktok_ads_views as ads_direct
from . import ads_capability_api
from . import history_api
from .manual_callback import manual_store_callback
from .tiktok_browser_bridge import complete_browser_authorization
from .tiktok_direct_callback import complete_direct_authorization, binding_status, binding_confirm, binding_cancel
from . import production_settings_api
from . import hualei_production_settings
from . import module_release_api
from . import warehouse_credential_views
from . import warehouse_api_views
from . import best_access, hualei_access
from . import estp_production, estp_settings, estp_virtual, warehouse_api_views
from . import lazada_api_views
from . import feishu_api, feishu_reminders
from . import internal_api_clients
from . import internal_sso
from . import developer_apps


urlpatterns = [
    path("store-authorizations/static/bind/", static_store_access.bind, name="static-store-authorization-bind"),
    path("store-authorizations/static/<int:pk>/verify/", static_store_access.verify, name="static-store-authorization-verify"),
    path("warehouse-documents/", warehouse_document_api.collection, name="warehouse-document-collection"),
    path("warehouse-documents/<int:pk>/", warehouse_document_api.detail, name="warehouse-document-detail"),
    path("sync-jobs/<int:pk>/document-query/", warehouse_document_api.query_scope, name="warehouse-document-query"),
    path("production-settings/hualei/", hualei_production_settings.collection),
    path("production-settings/hualei/versions/<int:pk>/approve/", hualei_production_settings.approve),
    path("production-settings/hualei/versions/<int:pk>/rollback/", hualei_production_settings.rollback),
    path("warehouses/<int:pk>/hualei-access/", hualei_access.access),
    path("warehouses/<int:pk>/hualei-access/check/", hualei_access.check_connection),
    path("warehouses/<int:pk>/best-access/", best_access.access),
    path("warehouses/<int:pk>/best-access/check/", best_access.check_connection),
    path("lazada-api/operations/", lazada_api_views.catalog),
    path("lazada-authorizations/<int:pk>/operations/", lazada_api_views.operations),
    path("warehouse-api/operations/", warehouse_api_views.catalog),
    path("warehouse-api/preview/", warehouse_api_views.preview),
    path("warehouse-authorizations/<int:pk>/best-notifications/", warehouse_api_views.best_notifications),
    path("warehouse-api/estp/virtual-push/", estp_virtual.virtual_push),
    path("warehouse-api/estp/status/", estp_virtual.status),
    path("warehouses/<int:pk>/estp-access/", estp_settings.estp_settings),
    path("warehouses/<int:pk>/estp-production/submit/", estp_production.submit_production_approval),
    path("warehouse-api/estp/production-order/", estp_production.create_production_order),
    path("warehouse-authorizations/<int:pk>/operations/", warehouse_api_views.execute),
    path("developer-apps/", developer_apps.collection),
    path("developer-apps/<int:pk>/", developer_apps.detail),
    path("developer-apps/<int:pk>/review/", developer_apps.review),
    path("developer-apps/<int:pk>/token/", developer_apps.token),
    path("developer-apps/<int:pk>/revoke/", developer_apps.revoke),
    path("developer-apps/<int:pk>/logs/", developer_apps.logs),
    path("developer-apps/<int:pk>/docs/", developer_apps.docs),
    path("developer-catalog/", developer_apps.catalog),
    path("tiktok-ads/capabilities/", ads_capability_api.capabilities),
    path("tiktok-ads/mappings/<int:pk>/capability/", ads_capability_api.capability),
    path("tiktok-ads/oauth/start/", ads_direct.start),
    path("tiktok-ads/oauth/direct-callback/", ads_direct.direct_callback),
    path("tiktok-ads/oauth/complete/", ads_oauth.complete),
    path("tiktok-ads/oauth/sessions/<uuid:session_id>/", ads_oauth.detail),
    path("tiktok-ads/oauth/sessions/<uuid:session_id>/discover/", ads_oauth.discover),
    path("tiktok-ads/oauth/sessions/<uuid:session_id>/advertisers/<str:advertiser_id>/verify/", ads_oauth.verify),
    path("tiktok-ads/oauth/sessions/<uuid:session_id>/bind/", ads_oauth.bind),
    path("history-batches/", history_api.collection, name="history-batch-collection"),
    path("history-batches/<int:pk>/action/", history_api.action, name="history-batch-action"),
    path("sso/authorize/", internal_sso.authorize, name="internal-sso-authorize"),
    path("internal-api-clients/", internal_api_clients.client_collection, name="internal-api-client-collection"),
    path("internal-api-clients/<int:pk>/", internal_api_clients.client_detail, name="internal-api-client-detail"),
    path("internal-api-clients/<int:pk>/status/", internal_api_clients.client_status, name="internal-api-client-status"),
    path("internal-api-clients/<int:pk>/review/", internal_api_clients.client_review, name="internal-api-client-review"),
    path("internal-api-clients/<int:pk>/rotate/", internal_api_clients.client_rotate, name="internal-api-client-rotate"),
    path("internal-api-clients/<int:pk>/audit/", internal_api_clients.client_audit, name="internal-api-client-audit"),
    path("feishu/business-reminders/options/", feishu_reminders.options),
    path("feishu/business-reminders/preview/", feishu_reminders.preview_view),
    path("feishu/business-reminders/send/", feishu_reminders.send_view),
    path("feishu/business-reminders/", feishu_reminders.history_view),
    path("feishu/business-reminders/<int:pk>/", feishu_reminders.status_view),
    path("feishu/connection/", feishu_api.connection_detail, name="feishu-connection"),
    path("feishu/connection/test/", feishu_api.connection_test),
    path("feishu/identities/", feishu_api.identity_collection, name="feishu-identity-collection"),
    path("feishu/identities/system-users/<int:system_user_id>/candidates/", feishu_api.identity_candidates, name="feishu-identity-candidates"),
    path("feishu/identities/system-users/<int:system_user_id>/bind/", feishu_api.identity_bind, name="feishu-identity-bind"),
    path("feishu/identities/system-users/<int:system_user_id>/binding/", feishu_api.identity_bind, name="feishu-identity-binding"),
    path("feishu/identities/<int:pk>/", feishu_api.identity_detail, name="feishu-identity-detail"),
    path("feishu/notifications/", feishu_api.notification_collection, name="feishu-notification-collection"),
    path("feishu/notifications/<int:pk>/", feishu_api.notification_detail, name="feishu-notification-detail"),
    path("feishu/notifications/<int:pk>/run/", feishu_api.notification_run),
    path("feishu/reports/", feishu_api.report_collection, name="feishu-report-collection"),
    path("feishu/reports/<int:pk>/", feishu_api.report_detail, name="feishu-report-detail"),
    path("feishu/reports/<int:pk>/preview/", feishu_api.report_preview),
    path("feishu/reports/<int:pk>/run/", feishu_api.report_run),
    path("feishu/approvals/", feishu_api.approval_collection, name="feishu-approval-collection"),
    path("feishu/approvals/<int:pk>/", feishu_api.approval_detail, name="feishu-approval-detail"),
    path("feishu/operations/", feishu_api.operation_collection, name="feishu-operation-collection"),
    path("feishu/operations/<int:pk>/retry/", feishu_api.operation_retry),
    path("feishu/approvals/requests/<int:approval_id>/notify/", feishu_api.approval_notify),
    path("warehouse-authorizations/<int:pk>/credentials/", warehouse_credential_views.warehouse_credentials),
    path("warehouse-authorizations/<int:pk>/authorize/", warehouse_credential_views.warehouse_first_authorization),
    path("warehouse-authorizations/<int:pk>/warehouses/", warehouse_credential_views.warehouse_discovery),
    path("warehouse-authorizations/<int:pk>/refresh/", warehouse_credential_views.warehouse_refresh_authorization),
    path("warehouse-authorizations/<int:pk>/readonly-check/", warehouse_credential_views.warehouse_readonly_check),
    path("store-authorizations/oauth/manual-callback/", manual_store_callback),
    path("store-authorizations/oauth/tiktok-browser-callback/", complete_browser_authorization),
    path("store-authorizations/oauth/tiktok-direct-callback/", complete_direct_authorization),
    path("store-authorizations/oauth/tiktok-shop-bindings/<uuid:binding_id>/", binding_status),
    path("store-authorizations/oauth/tiktok-shop-bindings/<uuid:binding_id>/confirm/", binding_confirm),
    path("store-authorizations/oauth/tiktok-shop-bindings/<uuid:binding_id>/cancel/", binding_cancel),
    path(
        "production-settings/",
        production_settings_api.production_settings_collection,
        name="integration-production-settings",
    ),
    path(
        "production-settings/versions/<int:pk>/",
        production_settings_api.production_settings_version,
        name="integration-production-settings-version",
    ),
    path(
        "production-settings/versions/",
        # Map the alias directly to the already decorated view.  Calling one
        # @api_view wrapper from another makes DRF try to initialise a
        # Request object twice and breaks POSTs from APIClient/browser clients.
        production_settings_api.production_settings_collection,
        name="integration-production-settings-versions",
    ),
    path(
        "production-settings/versions/<int:pk>/approve/",
        production_settings_api.production_settings_version,
        name="integration-production-settings-version-approve",
    ),
    path(
        "production-settings/versions/<int:pk>/rollback/",
        production_settings_api.production_settings_version_rollback,
        name="integration-production-settings-version-rollback",
    ),
    path(
        "module-release/",
        module_release_api.module_release_collection,
        name="integration-module-release",
    ),
    path(
        "module-release/versions/",
        module_release_api.module_release_collection,
        name="integration-module-release-versions",
    ),
    path(
        "module-release/versions/<int:pk>/",
        module_release_api.module_release_version,
        name="integration-module-release-version",
    ),
    path(
        "module-release/versions/<int:pk>/approve/",
        module_release_api.module_release_version,
        name="integration-module-release-version-approve",
    ),
    path(
        "module-release/versions/<int:pk>/rollback/",
        module_release_api.module_release_version_rollback,
        name="integration-module-release-version-rollback",
    ),
    path("workspace/", views.integration_workspace_view, name="integration-workspace"),
    path("readiness/", views.platform_integration_readiness, name="platform-integration-readiness"),
    path("audit/", views.integration_audit_collection, name="integration-audit-collection"),
    path(
        "readiness/configs/<int:pk>/repair-contract/",
        views.repair_readiness_contract,
        name="platform-readiness-contract-repair",
    ),
    path(
        "readiness/configs/<int:pk>/readonly-approval/",
        views.set_readiness_readonly_approval,
        name="platform-readiness-readonly-approval",
    ),
    path("subject-api-access/", views.subject_api_access_detail, name="subject-api-access-detail"),
    path("subject-candidates/", views.subject_candidates, name="subject-candidates"),
    path(
        "warehouse-authorizations/",
        views.warehouse_authorization_collection,
        name="warehouse-authorization-collection",
    ),
    path(
        "warehouse-authorizations/<int:pk>/",
        views.warehouse_authorization_detail,
        name="warehouse-authorization-detail",
    ),
    path(
        "warehouse-authorizations/<int:pk>/rebind/",
        views.rebind_warehouse_authorization,
        name="warehouse-authorization-rebind",
    ),
    path(
        "warehouse-authorizations/<int:pk>/revoke/",
        views.revoke_warehouse_authorization,
        name="warehouse-authorization-revoke",
    ),
    path("platform-schemas/<str:platform>/", views.platform_config_schema, name="platform-config-schema"),
    path("configs/", views.integration_config_collection, name="integration-config-collection"),
    path("workspace-configs/", views.create_handoff_integration_config, name="integration-workspace-config-create"),
    path("configs/<int:pk>/", views.integration_config_detail, name="integration-config-detail"),
    path("configs/<int:pk>/rotate/", views.rotate_integration_credentials, name="integration-config-rotate"),
    path(
        "configs/<int:pk>/credentials/rotate/",
        views.rotate_integration_secret_values,
        name="integration-config-secret-rotate",
    ),
    path(
        "configs/<int:pk>/credentials/clear/",
        views.clear_integration_secret_values,
        name="integration-config-secret-clear",
    ),
    path("configs/<int:pk>/audit/", views.integration_config_audit, name="integration-config-audit"),
    path("configs/<int:pk>/disable/", views.disable_integration_config, name="integration-config-disable"),
    path("configs/<int:pk>/delete/", views.delete_integration_config, name="integration-config-delete"),
    path("configs/<int:pk>/verify/", views.verify_integration_config, name="integration-config-verify"),
    path("configs/<int:pk>/reference-check/", views.check_integration_reference, name="integration-config-reference-check"),
    path("configs/<int:pk>/consistency-check/", views.check_integration_consistency, name="integration-config-consistency-check"),
    path("configs/<int:pk>/readonly-check/", views.check_integration_readonly_connection, name="integration-config-readonly-check"),
    path(
        "store-authorizations/",
        views.store_authorization_collection,
        name="store-authorization-collection",
    ),
    path(
        "store-authorizations/oauth/start/",
        views.start_marketplace_store_oauth,
        name="store-authorization-oauth-start",
    ),
    path(
        "store-authorizations/oauth/callback/lazada/",
        views.marketplace_oauth_callback_lazada,
        name="store-authorization-oauth-callback-lazada",
    ),
    path(
        "store-authorizations/oauth/callback/shopee/",
        views.marketplace_oauth_callback_shopee,
        name="store-authorization-oauth-callback-shopee",
    ),
    path(
        "store-authorizations/oauth/callback/tiktok/",
        views.marketplace_oauth_callback_tiktok,
        name="store-authorization-oauth-callback-tiktok",
    ),
    path(
        "store-authorizations/<int:pk>/refresh/",
        views.refresh_store_authorization,
        name="store-authorization-refresh",
    ),
    path(
        "store-authorizations/<int:pk>/revoke/",
        views.revoke_store_authorization,
        name="store-authorization-revoke",
    ),
    path(
        "store-authorizations/<int:pk>/",
        views.store_authorization_detail,
        name="store-authorization-detail",
    ),
    path(
        "store-authorizations/<int:pk>/capabilities/",
        views.store_authorization_capabilities,
        name="store-authorization-capabilities",
    ),
    path(
        "store-capability-matrix/<int:store_id>/",
        views.store_capability_matrix,
        name="store-capability-matrix",
    ),
    path("store-mappings/options/", views.store_mapping_options, name="store-mapping-options"),
    path("store-mappings/", views.store_mapping_collection, name="store-mapping-collection"),
    path("store-mappings/<int:pk>/", views.store_mapping_detail, name="store-mapping-detail"),
    path("product-mappings/options/", views.product_mapping_options, name="product-mapping-options"),
    path("product-mappings/", views.product_mapping_collection, name="product-mapping-collection"),
    path("product-mappings/<int:pk>/", views.product_mapping_detail, name="product-mapping-detail"),
    path("sync-jobs/", views.sync_job_collection, name="sync-job-collection"),
    path("sync-jobs/missing-preview/", views.missing_sync_jobs_preview, name="sync-job-missing-preview"),
    path("sync-jobs/<int:pk>/", views.sync_job_detail, name="sync-job-detail"),
    path("sync-jobs/<int:pk>/schedule-preview/", views.preview_sync_schedule, name="sync-schedule-preview"),
    path("sync-jobs/<int:pk>/product-gaps/", views.sync_job_product_gaps, name="sync-job-product-gaps"),
    path("sync-jobs/<int:pk>/toggle/", views.toggle_sync_job, name="sync-job-toggle"),
    path("sync-jobs/<int:pk>/delete/", views.sync_job_delete, name="sync-job-delete"),
    path("sync-jobs/<int:pk>/run/", views.enqueue_sync_job, name="sync-job-run"),
    path("sync-jobs/<int:pk>/run-mock/", views.run_mock_sync_job, name="sync-job-run-mock"),
    path("sync-jobs/<int:pk>/disable/", views.disable_sync_job, name="sync-job-disable"),
    path("sync-runs/", views.sync_run_collection, name="sync-run-collection"),
    path("sync-runs/date-cleanup/preview/", views.sync_run_date_cleanup_preview, name="sync-run-date-cleanup-preview"),
    path("sync-runs/date-cleanup/delete/", views.sync_run_date_cleanup_delete, name="sync-run-date-cleanup-delete"),
    path("sync-runs/<int:pk>/", views.sync_run_detail, name="sync-run-detail"),
    path("sync-runs/<int:pk>/retry/", views.retry_sync_run, name="sync-run-retry"),
    path("sync-alert-incidents/", views.sync_alert_incident_collection, name="sync-alert-incident-collection"),
    path("sync-alert-incidents/<int:pk>/action/", views.sync_alert_incident_action, name="sync-alert-incident-action"),
    path("sync-alert-incidents/<int:pk>/retry/", views.sync_alert_incident_retry, name="sync-alert-incident-retry"),
]
