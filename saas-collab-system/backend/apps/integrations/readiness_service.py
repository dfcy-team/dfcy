"""Read-only production readiness projection for marketplace integrations.

The projection intentionally reports facts already enforced by the OAuth/live
provider gates.  It never enables network access, approves a configuration, or
returns credential material.
"""

from collections import defaultdict
from django.utils import timezone
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError

from .capability import approved_custody_configured, live_network_mode_enabled
from .live_providers import integration_config_oauth_blockers
from .platform_schema_service import get_platform_schema
from .platform_capabilities import get_platform_capability
from .production_settings import get_runtime_platform_config, get_runtime_setting
from .warehouse_readiness import WAREHOUSE_BLOCKER_LABELS, warehouse_config_blockers


MARKETPLACE_PLATFORMS = (
    ("lazada", "Lazada"),
    ("shopee", "Shopee"),
    ("tiktok", "TikTok Shop"),
    ("jifeng_wms", "极风 WMS · 仓库"),
    ("best_ecapi", "百世海外仓 · 仓库"),
    ("hualei_wms", "华磊 WMS · 仓库"),
    ("ozon", "Ozon Seller · 店铺"),
    ("wildberries", "Wildberries · 店铺"),
)

BLOCKER_LABELS = {
    **WAREHOUSE_BLOCKER_LABELS,
    "config_missing": "尚未创建接入配置",
    "platform_mismatch": "配置平台不匹配",
    "environment_not_live": "配置不是试运行或生产环境",
    "platform_network_mode_disabled": "生产平台只读网络模式未启用",
    "platform_security_not_approved": "生产平台安全审批未通过",
    "credential_custody_not_approved": "密钥托管服务未通过检查",
    "outbound_host_allowlist_missing": "平台出站域名白名单未配置",
    "platform_contract_not_enabled": "平台合同开关未启用",
    "readonly_sync_feature_disabled": "生产只读同步功能未启用",
    "network_not_approved": "当前配置的网络访问未批准",
    "write_sync_enabled": "当前配置异常启用了写同步",
    "config_not_approved": "接入配置尚未审核通过",
    "credential_not_configured": "开发者凭据尚未配置",
    "credential_reference_missing": "开发者凭据引用缺失",
    "contract_not_approved": "接口合同版本不符合当前平台要求",
    "callback_missing": "授权回调地址未填写",
    "callback_allowlist_missing": "授权回调白名单未配置",
    "callback_mismatch": "授权回调地址与服务器配置不一致",
    "callback_not_allowlisted": "授权回调地址不在白名单内",
    "public_app_id_missing": "平台应用 ID 未填写",
    "readonly_not_approved": "生产只读能力尚未审批",
    "product_contract_not_approved": "平台商品只读接口合同尚未单独审批",
    "store_authorization_missing": "没有有效的店铺授权绑定",
    "store_authorization_mismatch": "店铺授权与当前配置或店铺档案不匹配",
    "static_platform_fulfillment_unknown": "店铺发货模式未维护",
    "inventory_contract_not_approved": "平台仓库存只读接口合同尚未审批",
}

READINESS_ACTION_LABELS = {
    "repair_contract": "修复合同版本",
    "approve_readonly": "审批生产只读",
    "revoke_readonly": "撤销只读审批",
}


def _expected_contract(config):
    """Return the currently approved contract for a marketplace config."""
    platform = str(getattr(config, "platform", "") or "").lower()
    if platform not in {"lazada", "shopee", "tiktok", "wildberries", "ozon"}:
        return ""
    return str(
        get_platform_schema(platform, environment=getattr(config, "environment", None))["contract_versions"][0]
    )


def _contract_approved(platform):
    if platform == "hualei_wms":
        from .hualei_wms import contract_approved
        return contract_approved()
    return bool(get_runtime_platform_config(platform).get("contract_approved", False))


def _supported_readonly_resources(platform):
    """Expose registry-backed resource support without exposing credentials."""
    try:
        capability = get_platform_capability(platform)
    except DjangoValidationError:
        return []
    return sorted(
        resource
        for resource, execution_modes in capability.resources.items()
        if "live_readonly" in execution_modes
    )


STATIC_MARKETPLACE_PLATFORMS = {"ozon", "wildberries"}

PLATFORM_API_HOSTS = {
    "ozon": {"api-seller.ozon.ru"},
    "wildberries": {"common-api.wildberries.ru", "marketplace-api.wildberries.ru"},
}

WB_ANALYTICS_HOST = "seller-analytics-api.wildberries.ru"

def _allowed_host_names():
    values = get_runtime_setting("network", "allowed_hosts", default=[]) or []
    hosts = set()
    for value in values:
        candidate = str(value or "").strip().lower()
        if not candidate:
            continue
        parsed = urlparse(candidate if "://" in candidate else f"//{candidate}")
        host = (parsed.hostname or "").rstrip(".")
        if host:
            hosts.add(host)
    return hosts

def _static_store_access(config):
    """Validate current store bindings without returning their identities."""
    from .models import MarketplaceStoreAuthorization

    platform = str(getattr(config, "platform", "") or "").lower()
    config_regions = {str(item or "").strip().upper() for item in (getattr(config, "regions", None) or [])}
    valid = []
    mismatched = False
    authorizations = getattr(config, "store_authorizations", None)
    records = authorizations.filter(status=MarketplaceStoreAuthorization.Status.ACTIVE).select_related("store__platform").all() if authorizations is not None else []
    for auth in records:
        store = getattr(auth, "store", None)
        region = str(getattr(auth, "region", "") or "").strip().upper()
        store_region = str(getattr(store, "country_code", "") or "").strip().upper()
        modes = set(getattr(store, "fulfillment_modes", None) or [])
        refs_match = bool(
            getattr(config, "credential_id", "")
            and getattr(config, "token_id", "")
            and auth.credential_id == config.credential_id
            and auth.token_id == config.token_id
            and auth.credential_reference_version == config.credential_reference_version
        )
        identity_match = bool(
            store
            and getattr(store, "status", "") == "active"
            and str(getattr(auth, "platform_store_id", "") or "").strip()
            and auth.platform_store_id == getattr(store, "external_store_id", None)
            and region
            and region == store_region
            and region in config_regions
            and str(getattr(auth, "platform", "")).lower() == platform
            and str(getattr(getattr(store, "platform", None), "platform_type", "")).lower() == platform
            and auth.tenant_id == config.tenant_id == store.tenant_id
            and auth.integration_config_id == config.id
        )
        if platform == "ozon":
            client_id = str((getattr(config, "platform_config", None) or {}).get("client_id") or "").strip()
            identity_match = identity_match and bool(client_id.isascii() and client_id.isdigit() and int(client_id) > 0 and client_id == auth.platform_store_id)
        if getattr(auth, "expires_at", None) and auth.expires_at <= timezone.now():
            identity_match = False
        if refs_match and identity_match:
            valid.append(modes)
        else:
            mismatched = True
    if not valid:
        return {"blocker_codes": ["store_authorization_mismatch" if mismatched else "store_authorization_missing"], "fulfillment_modes": set()}
    modes = set().union(*valid)
    if platform == "wildberries" and not modes.intersection({"third_party_warehouse", "platform_fulfillment", "hybrid"}):
        return {"blocker_codes": ["static_platform_fulfillment_unknown"], "fulfillment_modes": modes}
    return {"blocker_codes": [], "fulfillment_modes": modes}

def _static_platform_readiness(config):
    platform = str(getattr(config, "platform", "") or "").lower()
    runtime = get_runtime_platform_config(platform)
    blockers = []
    if platform not in STATIC_MARKETPLACE_PLATFORMS:
        blockers.append("platform_mismatch")
    if getattr(config, "environment", "") not in {"pilot", "production"}:
        blockers.append("environment_not_live")
    if getattr(config, "status", "") not in {"verified", "active"}:
        blockers.append("config_not_approved")
    if getattr(config, "credential_status", "") != "configured":
        blockers.append("credential_not_configured")
    if getattr(config, "credential_revoked_at", None):
        blockers.append("credential_not_configured")
    if getattr(config, "credential_expires_at", None) and config.credential_expires_at <= timezone.now():
        blockers.append("credential_not_configured")
    if not getattr(config, "credential_id", "") or not getattr(config, "token_id", ""):
        blockers.append("credential_reference_missing")
    if not _contract_approved(platform):
        blockers.append("platform_contract_not_enabled")
    if not getattr(config, "network_enabled", False) or not getattr(config, "sync_read_enabled", False):
        blockers.append("network_not_approved")
    if getattr(config, "sync_write_enabled", False):
        blockers.append("write_sync_enabled")
    if not live_network_mode_enabled() or bool(getattr(settings, "DEBUG", False)):
        blockers.append("platform_network_mode_disabled")
    if not get_runtime_setting("network", "security_approved", default=False):
        blockers.append("platform_security_not_approved")
    if not approved_custody_configured():
        blockers.append("credential_custody_not_approved")
    if not get_runtime_setting("network", "readonly_sync_enabled", default=False):
        blockers.append("readonly_sync_feature_disabled")
    hosts = _allowed_host_names()
    required_hosts = set(PLATFORM_API_HOSTS[platform])
    binding = _static_store_access(config)
    blockers.extend(binding["blocker_codes"])
    modes = binding["fulfillment_modes"]
    wb_platform_fulfillment = platform == "wildberries" and bool(modes.intersection({"platform_fulfillment", "hybrid"}))
    if wb_platform_fulfillment:
        required_hosts.add(WB_ANALYTICS_HOST)
    if not required_hosts.issubset(hosts):
        blockers.append("outbound_host_allowlist_missing")
    if platform == "ozon" or wb_platform_fulfillment:
        if not runtime.get("inventory_contract_approved", False):
            blockers.append("inventory_contract_not_approved")
    resources = _supported_readonly_resources(platform)
    if platform == "wildberries" and modes and not wb_platform_fulfillment:
        resources = [resource for resource in resources if resource != "inventory_snapshot"]
    return {
        "blocker_codes": list(dict.fromkeys(blockers)),
        "supported_readonly_resources": resources,
        "fulfillment_hint": (
            "Ozon FBO" if platform == "ozon" and "platform_fulfillment" in modes else
            "平台仓 FBO/FBW"
            if wb_platform_fulfillment else
            "三方仓 FBS，共用三方仓库存" if platform == "wildberries" and "third_party_warehouse" in modes else
            "店铺仓库/平台仓"
        ),
        "static_api_key_authorization": True,
        "is_third_party_fbs_only": bool(
            platform == "wildberries"
            and "third_party_warehouse" in modes
            and not modes.intersection({"platform_fulfillment", "hybrid"})
        ),
    }


def _resource_readiness(platform, resources=None):
    """Expose resource-level gates without making order approval contagious."""
    resources = _supported_readonly_resources(platform) if resources is None else list(resources)
    runtime_platform = get_runtime_platform_config(platform)
    base_contract_approved = _contract_approved(platform) if resources else False
    result = {}
    for resource in resources:
        if resource == "inventory_snapshot" and platform in {"wildberries", "ozon"}:
            approved = bool(runtime_platform.get("inventory_contract_approved", False))
            result[resource] = {"contract_approved": approved,
                "blocker_codes": [] if approved else ["inventory_contract_not_approved"]}
        elif resource == "platform_product":
            approved = bool(runtime_platform.get("product_contract_approved", False))
            blockers = [] if approved else ["product_contract_not_approved"]
            result[resource] = {
                "contract_approved": approved,
                "blocker_codes": blockers,
                "blocker_summary": "；".join(BLOCKER_LABELS.get(code, code) for code in blockers),
            }
        else:
            result[resource] = {"contract_approved": base_contract_approved, "blocker_codes": []}
    return result


def _readonly_state(config):
    """Return the persisted approval state, independent of transient global gates."""
    return bool(
        getattr(config, "network_enabled", False)
        and getattr(config, "sync_read_enabled", False)
        and not getattr(config, "sync_write_enabled", False)
    )


def _config_action(code, config, *, available, blocker_codes=()):
    path_by_code = {
        "repair_contract": f"/api/internal/integrations/readiness/configs/{config.id}/repair-contract/",
        "approve_readonly": f"/api/internal/integrations/readiness/configs/{config.id}/readonly-approval/",
        "revoke_readonly": f"/api/internal/integrations/readiness/configs/{config.id}/readonly-approval/",
    }
    blockers = list(dict.fromkeys(str(code) for code in blocker_codes if code))
    return {
        "code": code,
        "label": READINESS_ACTION_LABELS[code],
        "available": bool(available),
        "requires_confirmation": True,
        "method": "POST",
        "path": path_by_code[code],
        "blocker_codes": blockers,
        "disabled_reason": "；".join(BLOCKER_LABELS.get(item, item) for item in blockers),
    }


def _config_readiness(config):
    """Build a non-secret, actionable readiness row for one config."""
    platform = str(getattr(config, "platform", "") or "").lower()
    static = _static_platform_readiness(config) if platform in STATIC_MARKETPLACE_PLATFORMS else None
    provider_blockers = static["blocker_codes"] if static else warehouse_config_blockers(config) if platform in {"jifeng_wms", "best_ecapi", "hualei_wms"} else list(
        integration_config_oauth_blockers(
            platform,
            config,
        )
    )
    provider_blockers = list(dict.fromkeys(provider_blockers))
    if not bool(get_runtime_setting("network", "readonly_sync_enabled", default=False)):
        provider_blockers.append("readonly_sync_feature_disabled")
    provider_blockers = list(dict.fromkeys(provider_blockers))
    readonly_approved = _readonly_state(config)
    blocker_codes = list(provider_blockers)
    if not readonly_approved:
        blocker_codes.append("readonly_not_approved")
    blocker_codes = list(dict.fromkeys(blocker_codes))

    target_contract = _expected_contract(config)
    repair_available = bool(
        platform in {"lazada", "shopee", "tiktok"}
        and target_contract
        and str(getattr(config, "contract_version", "") or "") != target_contract
    )
    approval_blockers = [
        code
        for code in provider_blockers
        if code not in {"network_not_approved", "readonly_not_approved"}
    ]
    approve_available = bool(
        not static and platform in {"lazada", "shopee", "tiktok", "jifeng_wms", "best_ecapi", "hualei_wms"}
        and not readonly_approved
        and not approval_blockers
    )
    revoke_available = bool(not static and (
        getattr(config, "network_enabled", False)
        or getattr(config, "sync_read_enabled", False)
    ))
    actions = [
        _config_action(
            "repair_contract",
            config,
            available=repair_available,
            blocker_codes=() if repair_available else ("contract_not_approved",),
        ),
        _config_action(
            "approve_readonly",
            config,
            available=approve_available,
            blocker_codes=approval_blockers,
        ),
        _config_action(
            "revoke_readonly",
            config,
            available=revoke_available,
        ),
    ]
    return {
        "id": config.id,
        "platform_code": config.platform,
        "subject_type": "warehouse" if platform in {"jifeng_wms", "best_ecapi", "hualei_wms"} else "store",
        "contract_approved": _contract_approved(config.platform),
        "account_alias": config.account_alias,
        "environment": config.environment,
        "status": config.status,
        "contract_version": config.contract_version,
        "callback_url": config.callback_url,
        "network_enabled": bool(config.network_enabled),
        "sync_read_enabled": bool(config.sync_read_enabled),
        "sync_write_enabled": bool(config.sync_write_enabled),
        "readonly_approved": readonly_approved,
        "supported_readonly_resources": static["supported_readonly_resources"] if static else _supported_readonly_resources(platform),
        "readonly_resource_readiness": _resource_readiness(platform, static["supported_readonly_resources"]) if static else _resource_readiness(platform),
        "static_api_key_authorization": static["static_api_key_authorization"] if static else False,
        "fulfillment_hint": static["fulfillment_hint"] if static else "",
        "is_third_party_fbs_only": static["is_third_party_fbs_only"] if static else False,
        "config_version": config.config_version,
        "blocker_codes": blocker_codes,
        "blocker_summary": "；".join(BLOCKER_LABELS.get(code, code) for code in blocker_codes),
        "can_repair_contract": repair_available,
        "can_approve_readonly": approve_available,
        "actions": actions,
    }


def build_config_readiness(config):
    """Return the non-sensitive readiness projection for one configuration."""
    return _config_readiness(config)


def _config_summary(configs):
    if not configs:
        return "未配置"
    live = sum(config.environment in {"pilot", "production"} for config in configs)
    return f"共 {len(configs)} 个配置，试运行/生产 {live} 个"


def build_platform_readiness(configs):
    """Build a non-sensitive readiness response from already scoped configs."""
    grouped = defaultdict(list)
    for config in configs:
        grouped[str(config.platform or "").lower()].append(config)

    security_ready = bool(get_runtime_setting("network", "security_approved", default=False))
    custody_ready = approved_custody_configured()
    network_ready = (
        live_network_mode_enabled()
        and bool(get_runtime_setting("network", "allowed_hosts", default=[]))
        and not bool(getattr(settings, "DEBUG", False))
    )
    readonly_sync_ready = bool(get_runtime_setting("network", "readonly_sync_enabled", default=False))
    items = []
    for platform, label in MARKETPLACE_PLATFORMS:
        platform_configs = grouped.get(platform, [])
        config_rows = [_config_readiness(config) for config in platform_configs]
        evaluated = [
            (config, row["blocker_codes"])
            for config, row in zip(platform_configs, config_rows)
        ]
        ready_configs = [config for config, blockers in evaluated if not blockers]
        if evaluated:
            _best_config, blockers = min(evaluated, key=lambda entry: len(entry[1]))
        else:
            blockers = ["config_missing"]
        has_sandbox = any(config.environment in {"mock", "sandbox"} for config in platform_configs)
        items.append(
            {
                "platform": label,
                "platform_code": platform,
                "current_access_status": "read_only_ready" if ready_configs else "blocked",
                "current_access_status_label": "只读接入就绪" if ready_configs else "暂不可接入",
                "mock_sandbox_status": "sandbox_configured" if has_sandbox else "not_configured",
                "mock_sandbox_status_label": "已配置测试环境" if has_sandbox else "未配置测试环境",
                "production_status": "production_readonly_ready" if ready_configs else "production_disabled",
                "production_status_label": "生产只读就绪" if ready_configs else "生产接入关闭",
                "config_summary": _config_summary(platform_configs),
                "supported_readonly_resources": _supported_readonly_resources(platform),
                "readonly_resource_readiness": _resource_readiness(platform),
                "configs": config_rows,
                "blocker_codes": blockers,
                "blocker_summary": "；".join(BLOCKER_LABELS.get(code, code) for code in blockers),
                "security_review_done": security_ready,
                "credential_custody_done": custody_ready,
                "network_isolation_done": network_ready,
                "readonly_sync_enabled": readonly_sync_ready,
                "high_risk_action_allowed": False,
                "actions": {
                    code: {
                        "available": any(
                            action["code"] == code and action["available"]
                            for row in config_rows
                            for action in row["actions"]
                        ),
                        "config_ids": [
                            row["id"]
                            for row in config_rows
                            if any(
                                action["code"] == code and action["available"]
                                for action in row["actions"]
                            )
                        ],
                    }
                    for code in READINESS_ACTION_LABELS
                },
            }
        )

    return {
        "api_status": "connected",
        "mode": "production_readonly",
        "production_write_enabled": False,
        "global_gates": {
            "security_review_done": security_ready,
            "credential_custody_done": custody_ready,
            "network_isolation_done": network_ready,
            "readonly_sync_enabled": readonly_sync_ready,
        },
        "items": items,
    }
