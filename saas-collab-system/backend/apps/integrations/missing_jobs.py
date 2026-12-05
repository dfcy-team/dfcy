"""Read-only missing-task preview. Never creates jobs or resolves credentials."""
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.permissions.ui_p6_scopes import integration_values_allowed
from apps.permissions.ui_p6_scopes import filter_sync_jobs

from .capability_gate import require_sync_read_capability
from .models import MarketplaceStoreAuthorization, SyncJob, WarehouseAuthorization
from .platform_capabilities import CAPABILITY_REGISTRY
from .warehouse_credential_service import require_verified_warehouse


def preview_missing_jobs(user, include_existing=False):
    rows = []
    subjects = (
        ("store", MarketplaceStoreAuthorization.objects.filter(tenant=user.tenant)
         .exclude(status=MarketplaceStoreAuthorization.Status.REVOKED)
         .select_related("integration_config", "store")),
        ("warehouse", WarehouseAuthorization.objects.filter(tenant=user.tenant)
         .exclude(status=WarehouseAuthorization.Status.REVOKED)
         .select_related("integration_config", "warehouse")),
    )
    from apps.masterdata.models import WarehouseMaster
    visible_jobs = filter_sync_jobs(user, SyncJob.objects.filter(tenant=user.tenant).select_related(
        "integration_config", "store_authorization"), "integrations.manage")
    existing = {}
    static_existing = {}
    for job in visible_jobs:
        key = (job.store_authorization_id, job.warehouse_authorization_id, job.resource_type)
        if job.integration_config.platform in {"wildberries", "ozon"} and job.resource_type == "inventory_snapshot" and job.store_authorization_id:
            warehouse_id = (job.sync_scope or {}).get("warehouse_id")
            if (isinstance(warehouse_id, int) and not isinstance(warehouse_id, bool) and warehouse_id > 0
                    and WarehouseMaster.objects.filter(pk=warehouse_id, tenant=user.tenant,
                        owner_store_id=job.store_authorization.store_id,
                        warehouse_type=WarehouseMaster.WarehouseType.PLATFORM, status="active").exists()):
                static_existing[(job.store_authorization_id, job.resource_type, warehouse_id)] = job.pk
            continue
        existing[key] = job.pk
    for kind, authorizations in subjects:
        for authorization in authorizations.order_by("id"):
            config = authorization.integration_config
            if config.tenant_id != user.tenant_id:
                continue
            capability = CAPABILITY_REGISTRY.get(config.platform)
            if capability is None:
                continue
            store_id = authorization.store_id if kind == "store" else None
            warehouse_id = authorization.warehouse_id if kind == "warehouse" else None
            subject = authorization.store if kind == "store" else authorization.warehouse
            if subject.tenant_id != user.tenant_id:
                continue
            region = authorization.region if kind == "store" else subject.country_code
            regions = list(dict.fromkeys([*(config.regions or []), region or "__UNKNOWN__"]))
            for resource, modes in capability.resources.items():
                if resource == "advertising_report" and (config.platform == "tiktok" or (config.platform_config or {}).get("api_type") != "advertising"):
                    continue  # Ads accounts are not Marketplace authorization subjects.
                if "live_readonly" not in modes:
                    continue
                store_stock = kind == "store" and config.platform in {"wildberries", "ozon"} and resource == "inventory_snapshot"
                if store_stock and subject.fulfillment_modes and not (set(subject.fulfillment_modes) & {"platform_fulfillment", "hybrid"}):
                    continue
                if not store_stock and (kind == "warehouse") != (resource == "inventory_snapshot"):
                    continue
                warehouse_options = []
                if store_stock:
                    owned_warehouses = WarehouseMaster.objects.filter(tenant=user.tenant, owner_store_id=store_id,
                        warehouse_type="platform", status="active").order_by("code", "id")
                    for warehouse in owned_warehouses:
                        if integration_values_allowed(user, "integrations.manage", platform=config.platform,
                                environment=config.environment, regions=regions, config_id=config.id,
                                resource_type=resource, store_id=store_id, warehouse_id=warehouse.pk):
                            existing_job_id = static_existing.get((authorization.pk, resource, warehouse.pk))
                            if existing_job_id and not include_existing:
                                continue
                            warehouse_options.append({"id": warehouse.pk, "name": warehouse.name, "code": warehouse.code,
                                                      "owner_store_id": store_id, "existing_job_id": existing_job_id})
                    # Store scoped roles may see the subject without a warehouse
                    # restriction; warehouse-only roles see it only when one of
                    # their own scoped warehouses is actually attached.
                    store_visible = integration_values_allowed(user, "integrations.manage", platform=config.platform,
                        environment=config.environment, regions=regions, config_id=config.id,
                        resource_type=resource, store_id=store_id, warehouse_id=None)
                    if not store_visible and not warehouse_options:
                        continue
                    if not warehouse_options:
                        continue
                elif not integration_values_allowed(
                    user, "integrations.manage", platform=config.platform,
                    environment=config.environment, regions=regions, config_id=config.id,
                    resource_type=resource, store_id=store_id, warehouse_id=warehouse_id,
                ):
                    continue
                key = (authorization.id if kind == "store" else None,
                       authorization.id if kind == "warehouse" else None, resource)
                if key in existing and not include_existing:
                    continue
                blockers = []
                if store_stock and not warehouse_options:
                    blockers.append("缺少可管理的店铺平台仓")
                if subject.status != "active":
                    blockers.append("店铺或仓库档案未启用")
                if config.status not in ("active", "verified") or not config.sync_read_enabled:
                    blockers.append("公共配置未启用只读同步")
                if config.credential_status != "configured" or not config.credential_id:
                    blockers.append("公共凭据尚未配置")
                if authorization.status != "active":
                    blockers.append("主体授权未启用")
                if not authorization.credential_id or not authorization.token_id:
                    blockers.append("主体凭据引用缺失")
                if config.sync_write_enabled:
                    blockers.append("公共配置启用了写同步")
                if config.environment not in ("pilot", "production"):
                    blockers.append("公共配置不是试运行或生产类型")
                job = SyncJob(tenant=user.tenant, integration_config=config, resource_type=resource)
                if kind == "store":
                    job.store_authorization = authorization
                    if authorization.expires_at and authorization.expires_at <= timezone.now():
                        blockers.append("主体授权已过期")
                    try:
                        require_sync_read_capability(job, "live_readonly")
                    except ValidationError:
                        blockers.append("只读能力未启用或当前授权不是选定来源")
                else:
                    try:
                        require_verified_warehouse(authorization)
                    except ValidationError:
                        blockers.append("仓库凭据不完整或尚未通过只读校验")
                rows.append({
                    "platform": config.platform, "config_name": config.account_alias,
                    "existing_job_id": None if store_stock else existing.get(key),
                    "subject_type": kind, "subject_id": subject.id, "subject_name": subject.name,
                    "authorization_id": authorization.id, "integration_config_id": config.id,
                    "resource_type": resource, "status": "blocked" if blockers else "missing",
                    "blockers": blockers,
                    **({"warehouse_options": warehouse_options} if store_stock else {}),
                })
    from .ads_subject import mapping_allowed, subject as ads_subject
    from .ads_sync import validate_mapping
    from .models import TikTokAdsAdvertiserMapping
    for mapping in TikTokAdsAdvertiserMapping.objects.filter(tenant=user.tenant).select_related(
            "store__platform", "integration_config", "tenant").order_by("store_id", "id"):
        if not mapping_allowed(user, mapping, "integrations.manage"):
            continue
        job = mapping.sync_jobs.filter(tenant=user.tenant, resource_type="advertising_report").first()
        if job and not include_existing:
            continue
        blockers = []
        try:
            validate_mapping(mapping)
        except Exception:
            blockers.append("Ads mapping is disabled or lacks approved configuration/verified binding.")
        rows.append({"subject_type": "store", "subject_id": mapping.store_id,
            "subject_name": ads_subject(mapping)["subject_name"], "platform": "tiktok",
            "resource_type": "advertising_report", "ads_mapping_id": mapping.pk,
            "authorization_id": None, "advertiser_id": mapping.advertiser_id,
            "config_name": mapping.integration_config.account_alias,
            "integration_config_id": mapping.integration_config_id, "existing_job_id": job.pk if job else None,
            "status": "blocked" if blockers else "missing", "blockers": blockers})
    return {"items": rows, "preview_only": True, "created_count": 0,
            "notice": "仅预览缺失任务；不创建、启用或执行任务。无阻断不代表已连通，执行仍须通过现有门禁。"}
