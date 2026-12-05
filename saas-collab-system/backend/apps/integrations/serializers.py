from apps.masterdata.models import WarehouseMaster
import ipaddress
from urllib.parse import urlsplit

from django.conf import settings
from rest_framework import serializers

from .models import (
    ConnectionCapability,
    IntegrationAuditLog,
    InternalAPIClient,
    MarketplaceProductMapping,
    MarketplaceStoreAuthorization,
    MarketplaceStoreMapping,
    PlatformChoices,
    PlatformIntegrationConfig,
    SyncJob,
    SyncAlertIncident,
    SyncRun,
    WarehouseAuthorization,
)
from .audit_sanitizer import (
    _AUDIT_SENSITIVE_KEYS,
    is_sensitive_audit_key as _is_sensitive_audit_key,
    sanitize_audit_detail as _sanitize_audit_detail,
)
from .platform_schema_service import get_platform_schema, validate_platform_config
from .platform_capabilities import supports_resource
from .production_settings import get_runtime_platform_config, get_runtime_setting
from .oauth_diagnostics import callback_url_key
from .tiktok_callback_policy import expected_oauth_callback


PILOT_LOOPBACK_CALLBACKS = {
    PlatformChoices.LAZADA: "/api/internal/integrations/store-authorizations/oauth/callback/lazada/",
    PlatformChoices.SHOPEE: "/api/internal/integrations/store-authorizations/oauth/callback/shopee/",
    PlatformChoices.TIKTOK: "/api/internal/integrations/store-authorizations/oauth/callback/tiktok/",
}


INTERNAL_API_RESOURCE_FIELDS = {
    # V2 selection catalog only: not published by the machine read API READY map.
    "supplier_prices_v2": {"id", "supplier_id", "sku_id", "price", "updated_at"},
    "freight_companies_v2": {"id", "code", "name", "status", "updated_at"},
    "supply_purchase_orders_v2": {"id", "number", "supplier_id", "country_id", "status", "updated_at"},
    "supply_supplier_shipments_v2": {"id", "number", "supplier_id", "country_id", "status", "updated_at"},
    "supply_logistics_batches_v2": {"id", "number", "country_id", "status", "updated_at"},
    "supply_costs_v2": {"id", "status", "updated_at"},
    "supply_notifications_v2": {"id", "purchase_order_id", "status", "updated_at"},
    "supply_number_rules_v2": {"id", "kind", "updated_at"},
    "supply_dashboard_v2": {"id", "country_id", "updated_at"},
    "operating_orders_v2": {"id", "number", "country_id", "status", "updated_at"},
    "products": {"id", "sku", "legacy_spu_code", "name", "status", "updated_at"},
    "product_details": {"id", "product_id", "sku", "legacy_sku_code", "name", "specification", "image_url", "status", "updated_at"},
    "product_mappings": {"id", "product_id", "platform", "store_id", "platform_sku", "status", "updated_at"},
    "product_costs": {"id", "sku_id", "spu_id", "sku_code", "legacy_sku_code", "spu_code", "legacy_spu_code", "product_name", "warehouse_id", "warehouse_code", "warehouse_name", "warehouse_country_code", "version_no", "status", "source", "currency", "purchase_cost", "freight_cost", "duty_cost", "packaging_cost", "other_cost", "system_cost", "confirmed_cost", "effective_from", "effective_to", "reason", "created_at"},
    "product_bundles": {"id", "product_id", "sku", "component_sku", "quantity", "status", "updated_at"},
    "platform_products": {"id", "platform", "store_id", "platform_sku", "title", "status", "updated_at"},
    "product_categories": {"id", "code", "name", "parent_id", "status", "updated_at"},
    "product_attributes": {"id", "code", "name", "status", "updated_at"},
    "product_colors": {"id", "code", "name", "status", "updated_at"},
    "product_specifications": {"id", "code", "name", "status", "updated_at"},
    "platforms": {"id", "code", "name", "status", "updated_at"},
    "country_sites": {"id", "platform_id", "country_code", "name", "status", "updated_at"},
    "foundation_settings": {"id", "code", "name", "status", "updated_at"},
    "suppliers": {"id", "code", "name", "status", "updated_at"},
    "stores": {"id", "platform", "code", "name", "status", "updated_at"},
    "warehouses": {"id", "code", "name", "status", "updated_at"},
    "listing_tasks": {"id", "platform", "store_id", "product_id", "status", "updated_at"},
    "listing_workbench": {"id", "platform", "store_id", "status", "updated_at"},
    "online_products": {"id", "platform", "store_id", "platform_sku", "status", "updated_at"},
    "listing_category_mappings": {"id", "platform", "category_id", "platform_category_id", "status", "updated_at"},
    "listing_attribute_mappings": {"id", "platform", "attribute_id", "platform_attribute_id", "status", "updated_at"},
    "listing_logs": {"id", "task_id", "status", "created_at", "updated_at"},
    "listing_exceptions": {"id", "task_id", "code", "status", "created_at", "updated_at"},
    "listing_profiles": {"id", "platform", "site_id", "name", "status", "updated_at"},
    "listing_templates": {"id", "platform", "name", "status", "updated_at"},
    "consolidations": {"id", "supplier_id", "warehouse_id", "status", "updated_at"},
    "purchase_orders": {"id", "order_number", "supplier_id", "status", "ordered_at", "updated_at"},
    "supplier_shipments": {"id", "purchase_order_id", "tracking_number", "status", "shipped_at", "updated_at"},
    "supplier_performance": {"id", "supplier_id", "period", "score", "updated_at"},
    "sales_orders": {"id", "order_number", "store_id", "status", "ordered_at", "updated_at"},
    "sales_overview": {"id", "store_id", "period", "quantity", "amount", "updated_at"},
    "sales_returns": {"id", "sales_order_id", "return_number", "status", "created_at", "updated_at"},
    "store_sales": {"id", "store_id", "period", "amount", "currency", "updated_at"},
    "sku_sales": {"id", "sku", "store_id", "period", "quantity", "amount", "updated_at"},
    "sales_exports": {"id", "period", "status", "created_at", "updated_at"},
    "sales_data_quality": {"id", "store_id", "period", "status", "updated_at"},
    "inventory_snapshots": {"id", "warehouse_id", "sku", "available_quantity", "reserved_quantity", "snapshot_at", "updated_at"},
    "inventory_workbench": {"id", "warehouse_id", "sku", "available_quantity", "updated_at"},
    "inventory_alerts": {"id", "warehouse_id", "sku", "alert_type", "status", "updated_at"},
    "replenishment_suggestions": {"id", "warehouse_id", "sku", "suggested_quantity", "status", "updated_at"},
    "prices": {"id", "sku", "store_id", "currency", "amount", "effective_at", "updated_at"},
    "shipments": {"id", "shipment_number", "warehouse_id", "tracking_number", "status", "shipped_at", "updated_at"},
    "influencers": {"id", "platform", "handle", "display_name", "status", "updated_at"},
    "outreach_tasks": {"id", "influencer_id", "owner_id", "status", "due_at", "updated_at"},
    "sample_fulfillments": {"id", "influencer_id", "sku", "tracking_number", "status", "shipped_at", "updated_at"},
    "influencer_performance": {"id", "owner_id", "period", "score", "updated_at"},
    "influencer_bd_config": {"id", "code", "name", "status", "updated_at"},
    "advertising_overview": {"id", "platform", "store", "spend", "attributed_sales", "orders", "roas", "acos", "quality_status", "updated_at"},
    "advertising_performance": {"id", "campaign", "product", "sku", "impressions", "clicks", "ctr", "cpc", "orders", "quality_status", "updated_at"},
    "advertising_reconciliation": {"id", "platform", "account", "period_start", "period_end", "currency", "report_spend", "statement_charge", "booked_amount", "difference_amount", "reconciliation_status", "updated_at"},
    "product_research": {"id", "name", "status", "updated_at"},
    "selection_requirements": {"id", "name", "owner_id", "status", "updated_at"},
    "requirement_reviews": {"id", "requirement_id", "status", "updated_at"},
    "development_projects": {"id", "code", "name", "status", "updated_at"},
    "development_archives": {"id", "project_id", "sku", "status", "updated_at"},
    "development_costs": {"id", "project_id", "currency", "amount", "updated_at"},
    "development_sales": {"id", "project_id", "period", "amount", "updated_at"},
    "selection_retrospectives": {"id", "project_id", "status", "updated_at"},
    "development_dashboard": {"id", "period", "status", "updated_at"},
    "analytics_overview": {"id", "period", "amount", "status", "updated_at"},
    "analytics_sales": {"id", "period", "amount", "status", "updated_at"},
    "analytics_inventory": {"id", "period", "quantity", "status", "updated_at"},
    "lifecycle_reviews": {"id", "product_id", "status", "updated_at"},
    "lifecycle_history": {"id", "product_id", "status", "updated_at"},
    "clearance_requests": {"id", "product_id", "status", "updated_at"},
    "business_alerts": {"id", "code", "status", "updated_at"},
    "finance_imports": {"id", "platform", "period", "status", "updated_at"},
    "finance_analytics": {"id", "period", "currency", "amount", "updated_at"},
    "platform_statements": {"id", "platform", "period", "currency", "amount", "updated_at"},
    "withdrawal_records": {"id", "platform", "currency", "amount", "status", "updated_at"},
    "bank_receipts": {"id", "currency", "amount", "status", "updated_at"},
    "reconciliation_exceptions": {"id", "platform", "currency", "amount", "status", "updated_at"},
    "reconciliation_matches": {"id", "platform", "currency", "amount", "status", "updated_at"},
    "basic_reports": {"id", "code", "name", "period", "updated_at"},
    "report_exports": {"id", "report_id", "status", "created_at", "updated_at"},
    "approval_records": {"id", "subject_id", "status", "updated_at"},
    "workflow_exceptions": {"id", "code", "status", "updated_at"},
    "collaboration_events": {"id", "subject_id", "status", "updated_at"},
    "rpa_tasks": {"id", "code", "status", "updated_at"},
    "rpa_runs": {"id", "task_id", "status", "created_at", "updated_at"},
    "rpa_devices": {"id", "code", "status", "updated_at"},
    "rpa_manual_queue": {"id", "task_id", "status", "updated_at"},
    "rpa_stability": {"id", "period", "status", "updated_at"},
    "rpa_account_locks": {"id", "status", "updated_at"},
    "rpa_page_signatures": {"id", "status", "updated_at"},
}

_LEGACY_PRODUCT_COST_FIELDS = {"id", "product_id", "sku", "currency", "amount", "effective_at", "updated_at"}

# Accept saved legacy field-list payloads, but normalize new/updated clients to
# the complete server-defined block contract. Reader authorization is by block.
from .readonly_domains import CONTRACTS as _DOMAIN_CONTRACTS
_LEGACY_DOMAIN_FIELDS = {code: set(INTERNAL_API_RESOURCE_FIELDS.get(code, ())) for code in _DOMAIN_CONTRACTS}
INTERNAL_API_RESOURCE_FIELDS.update({code: set(fields) for code, (_, fields) in _DOMAIN_CONTRACTS.items()})


class InternalAPIClientSerializer(serializers.ModelSerializer):
    credential_configured = serializers.SerializerMethodField()

    class Meta:
        model = InternalAPIClient
        fields = (
            "id", "name", "caller_type", "client_id", "secret_prefix", "secret_fingerprint",
            "credential_configured", "resources", "tiktok_token_store", "allow_sso_login", "sso_redirect_uris", "allowed_cidrs", "rate_limit_per_minute",
            "page_size_limit", "expires_at", "status", "approval_status", "approved_by", "approved_at", "reviewed_at", "rejection_reason", "config_version", "last_rotated_at",
            "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "client_id", "secret_prefix", "secret_fingerprint", "credential_configured",
            "approval_status", "approved_by", "approved_at", "reviewed_at", "rejection_reason", "config_version", "last_rotated_at", "created_at", "updated_at",
        )

    def get_credential_configured(self, obj):
        return bool(obj.secret_hash)

    def validate_caller_type(self, value):
        if value == InternalAPIClient.CallerType.KNOWLEDGE_BASE:
            raise serializers.ValidationError("Use internal_system for all internal callers, including knowledge bases.")
        return value

    def to_internal_value(self, data):
        allowed = {
            "name", "caller_type", "resources", "tiktok_token_store", "allow_sso_login", "sso_redirect_uris", "allowed_cidrs", "rate_limit_per_minute",
            "page_size_limit", "expires_at",
        }
        if not isinstance(data, dict):
            raise serializers.ValidationError("Expected an object.")
        unsupported = set(data) - allowed
        if unsupported:
            raise serializers.ValidationError({"detail": f"Unsupported fields: {', '.join(sorted(unsupported))}."})
        return super().to_internal_value(data)

    def validate_resources(self, value):
        if isinstance(value, list):
            if any(not isinstance(resource, str) for resource in value):
                raise serializers.ValidationError("Select at least one data block.")
            resource_codes = value
        elif isinstance(value, dict) and value:
            resource_codes = list(value)
            # Accept the former field-list shape, but do not let it narrow or
            # expand a block beyond its server-defined readable field catalog.
            for resource, fields in value.items():
                if not isinstance(fields, list) or not fields or any(not isinstance(item, str) for item in fields):
                    raise serializers.ValidationError(f"{resource} must contain a non-empty field list.")
                if resource in INTERNAL_API_RESOURCE_FIELDS:
                    unknown_fields = set(fields) - INTERNAL_API_RESOURCE_FIELDS[resource]
                    unknown_fields -= _LEGACY_DOMAIN_FIELDS.get(resource, set())
                    if resource == "product_costs":
                        unknown_fields -= _LEGACY_PRODUCT_COST_FIELDS
                    if unknown_fields:
                        raise serializers.ValidationError(
                            f"Unsupported fields for {resource}: {', '.join(sorted(unknown_fields))}."
                        )
        elif value == {}:
            resource_codes = []
        else:
            raise serializers.ValidationError("Select at least one data block.")
        unknown_resources = set(resource_codes) - set(INTERNAL_API_RESOURCE_FIELDS)
        if unknown_resources:
            raise serializers.ValidationError(f"Unsupported resources: {', '.join(sorted(unknown_resources))}.")
        return {resource: sorted(INTERNAL_API_RESOURCE_FIELDS[resource]) for resource in sorted(set(resource_codes))}

    def validate_sso_redirect_uris(self, value):
        from urllib.parse import urlsplit
        if not isinstance(value, list) or len(value) > 10:
            raise serializers.ValidationError("Provide at most ten exact callback URLs.")
        normalized = []
        for item in value:
            if not isinstance(item, str) or len(item) > 2048 or item != item.strip():
                raise serializers.ValidationError("Invalid callback URL.")
            try:
                parsed = urlsplit(item)
                valid = parsed.scheme == "https" and bool(parsed.hostname) and parsed.port != 0
            except ValueError:
                raise serializers.ValidationError("Invalid callback URL.")
            if (not valid or "*" in item or any(ord(char) < 32 for char in item)
                    or parsed.username or parsed.password or parsed.fragment or parsed.query
                    or parsed.path == "/" or not parsed.path.startswith("/")):
                raise serializers.ValidationError("Callback URLs must be exact HTTPS URLs with a path and no query or fragment.")
            normalized.append(item)
        return sorted(set(normalized))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        enabled = attrs.get("allow_sso_login", getattr(self.instance, "allow_sso_login", False))
        uris = attrs.get("sso_redirect_uris", getattr(self.instance, "sso_redirect_uris", []))
        resources = attrs.get("resources", getattr(self.instance, "resources", {}))
        token_store = attrs.get("tiktok_token_store", getattr(self.instance, "tiktok_token_store", None))
        if token_store is not None:
            request = self.context.get("request")
            if (request is None or token_store.tenant_id != request.user.tenant_id
                    or token_store.code not in {"TK1PH", "TKKJ1PH"}
                    or token_store.platform.platform_type != "tiktok"):
                raise serializers.ValidationError({"tiktok_token_store": "Only an own-tenant TikTok pilot store is allowed."})
            if resources or enabled or attrs.get("caller_type", getattr(self.instance, "caller_type", None)) != InternalAPIClient.CallerType.INTERNAL_SYSTEM:
                raise serializers.ValidationError({"tiktok_token_store": "Token clients cannot also read resources or use shared login."})
        if enabled and not uris:
            raise serializers.ValidationError({"sso_redirect_uris": "At least one callback URL is required for shared login."})
        if not enabled and not resources and token_store is None:
            raise serializers.ValidationError({"resources": "Select at least one data block or enable shared login."})
        return attrs

    def validate_allowed_cidrs(self, value):
        if not isinstance(value, list) or not value:
            raise serializers.ValidationError("At least one source CIDR is required.")
        if any(not isinstance(item, str) for item in value):
            raise serializers.ValidationError("CIDRs must be strings.")
        try:
            return sorted({str(ipaddress.ip_network(item, strict=True)) for item in value})
        except ValueError as exc:
            raise serializers.ValidationError(f"Invalid canonical CIDR: {exc}") from exc

    def validate_rate_limit_per_minute(self, value):
        if not 1 <= value <= 10000:
            raise serializers.ValidationError("Must be between 1 and 10000.")
        return value

    def validate_page_size_limit(self, value):
        if not 1 <= value <= 1000:
            raise serializers.ValidationError("Must be between 1 and 1000.")
        return value

    def validate_expires_at(self, value):
        from django.utils import timezone
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError("Expiry must be in the future.")
        return value

def _is_approved_callback_transport(callback_url, environment, platform):
    try:
        parsed = urlsplit(str(callback_url))
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme == "https":
        return True
    return (
        environment == PlatformIntegrationConfig.Environment.PILOT
        and parsed.scheme == "http"
        and parsed.hostname == "127.0.0.1"
        and port == 8000
        and parsed.path == PILOT_LOOPBACK_CALLBACKS.get(platform)
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
    )


def validate_marketplace_callback_url(callback_url, *, environment, platform, api_type="marketplace"):
    """Validate a callback URL against transport, registration and allowlist policy."""

    callback_url = serializers.URLField(max_length=500).run_validation(callback_url)
    if not _is_approved_callback_transport(callback_url, environment, platform):
        raise serializers.ValidationError(
            "Callback URL must use HTTPS; controlled Pilot testing may use only the exact "
            "http://127.0.0.1:8000 marketplace callback."
        )
    redirect_allowlist = set(get_runtime_setting("network", "oauth_redirect_allowlist", default=[]) or [])
    expected_callback = expected_oauth_callback(
        platform, callback_url=callback_url, api_type=api_type,
        legacy_callback=(get_runtime_platform_config(str(platform or "").lower()) or {}).get("redirect_uri", ""),
    )
    if expected_callback and callback_url_key(callback_url) != callback_url_key(expected_callback):
        raise serializers.ValidationError("Callback URL does not match the platform registration.")
    if redirect_allowlist and callback_url_key(callback_url) not in {callback_url_key(url) for url in redirect_allowlist}:
        raise serializers.ValidationError("Callback URL is not in the approved allowlist.")
    if (
        environment
        in {
            PlatformIntegrationConfig.Environment.PILOT,
            PlatformIntegrationConfig.Environment.PRODUCTION,
        }
        and not redirect_allowlist
    ):
        raise serializers.ValidationError("Live callback allowlist approval is not configured.")
    return callback_url


class PlatformIntegrationConfigSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    created_by_id = serializers.IntegerField(source="created_by.id", read_only=True)

    class Meta:
        model = PlatformIntegrationConfig
        fields = (
            "id",
            "tenant_id",
            "platform",
            "account_alias",
            "environment",
            "status",
            "regions",
            "contract_version",
            "callback_url",
            "scopes",
            "platform_config",
            "connect_timeout_seconds",
            "read_timeout_seconds",
            "proxy_profile",
            "network_enabled",
            "sync_read_enabled",
            "sync_write_enabled",
            "config_version",
            "credential_key_version",
            "credential_fingerprint",
            "credential_mask",
            "credential_reference_version",
            "credential_status",
            "credential_expires_at",
            "credential_revoked_at",
            "credential_operation_id_hash",
            "last_rotated_at",
            "last_verified_at",
            "created_by_id",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "tenant_id",
            "credential_key_version",
            "credential_fingerprint",
            "credential_mask",
            "credential_reference_version",
            "credential_status",
            "config_version",
            "credential_expires_at",
            "credential_revoked_at",
            "credential_operation_id_hash",
            "last_rotated_at",
            "last_verified_at",
            "created_by_id",
            "created_at",
            "updated_at",
        )

    def validate_regions(self, value):
        regions = [str(region).strip().upper() for region in value]
        if not regions or len(regions) != len(set(regions)):
            raise serializers.ValidationError("Select one or more unique regions.")
        return regions

    def validate_scopes(self, value):
        scopes = [str(scope).strip() for scope in value if str(scope).strip()]
        if len(scopes) != len(set(scopes)):
            raise serializers.ValidationError("Scopes must be unique.")
        return scopes

    def validate(self, attrs):
        if {"credential_id", "token_id"}.intersection(self.initial_data):
            raise serializers.ValidationError(
                "Credential references must be changed through the rotate endpoint."
            )
        environment = attrs.get("environment", getattr(self.instance, "environment", None))
        platform = attrs.get("platform", getattr(self.instance, "platform", None))
        if self.instance and "platform" in attrs and attrs["platform"] != self.instance.platform:
            raise serializers.ValidationError({"platform": "Platform cannot be changed after creation."})
        if self.instance and "environment" in attrs and attrs["environment"] != self.instance.environment:
            raise serializers.ValidationError({"environment": "Environment changes require a new configuration."})
        marketplace_platforms = {PlatformChoices.LAZADA, PlatformChoices.SHOPEE, PlatformChoices.TIKTOK}
        candidate_values = attrs.get("platform_config", getattr(self.instance, "platform_config", {})) or {}
        if platform == "hualei_wms":
            from .hualei_access import validate_public_config, CONTRACT
            validate_public_config(candidate_values)
            if attrs.get("contract_version", getattr(self.instance, "contract_version", "")) != CONTRACT:
                raise serializers.ValidationError({"contract_version": "华磊协议版本必须为 hualei.v2.4。"})
        if platform == "best_ecapi":
            from .best_access import validate_gateway
            if not isinstance(candidate_values, dict) or set(candidate_values) - {"api_type", "partner_id", "customer_code", "api_host", "site_code", "business_time_zone"}:
                raise serializers.ValidationError({"platform_config": "百世配置仅接受公开接入参数，密钥须通过托管入口保存。"})
            if any(not isinstance(candidate_values.get(key), str) or not candidate_values[key].strip()
                   for key in ("partner_id", "customer_code", "api_host", "site_code")):
                raise serializers.ValidationError({"platform_config": "百世接入参数不完整。"})
            validate_gateway(candidate_values["api_host"])
        candidate_api_type = (
            str(candidate_values.get("api_type") or "marketplace").strip().lower()
            if isinstance(candidate_values, dict) else ""
        )
        if platform in marketplace_platforms:
            schema = get_platform_schema(platform, environment=environment)
            allowed_regions = {item["value"] for item in schema["regions"]}
            contract_version = attrs.get("contract_version", getattr(self.instance, "contract_version", ""))
            if contract_version not in schema["contract_versions"]:
                raise serializers.ValidationError({"contract_version": "Select an approved platform contract version."})
            regions = attrs.get("regions", getattr(self.instance, "regions", []))
            if not regions:
                raise serializers.ValidationError({"regions": "Select at least one approved platform region."})
            if not set(regions) <= allowed_regions:
                raise serializers.ValidationError({"regions": "Unsupported platform region."})
            scopes = attrs.get("scopes", getattr(self.instance, "scopes", []))
            allowed_scopes = {item["value"] for item in schema["scope_options"]}
            if scopes and not set(scopes) <= allowed_scopes:
                raise serializers.ValidationError({"scopes": "Unsupported or non-minimal scope."})
            if (
                platform == PlatformChoices.TIKTOK
                and candidate_api_type != "advertising"
                and "seller.authorization.info" not in scopes
            ):
                raise serializers.ValidationError({"scopes": "TikTok authorized-shop read scope is required."})
            platform_config = attrs.get("platform_config", getattr(self.instance, "platform_config", {}))
            attrs["platform_config"] = validate_platform_config(platform, platform_config)
        callback_url = attrs.get("callback_url", getattr(self.instance, "callback_url", ""))
        if platform in marketplace_platforms and not callback_url:
            raise serializers.ValidationError({"callback_url": "Platform callback URL is required."})
        if callback_url:
            try:
                if platform in marketplace_platforms:
                    attrs["callback_url"] = validate_marketplace_callback_url(
                        callback_url,
                        environment=environment,
                        platform=platform,
                        api_type=candidate_api_type,
                    )
                elif not _is_approved_callback_transport(callback_url, environment, platform):
                    raise serializers.ValidationError(
                        "Callback URL must use HTTPS; controlled Pilot testing may use only the exact "
                        "http://127.0.0.1:8000 marketplace callback."
                    )
            except serializers.ValidationError as exc:
                raise serializers.ValidationError({"callback_url": exc.detail}) from exc
        connect_timeout = attrs.get(
            "connect_timeout_seconds", getattr(self.instance, "connect_timeout_seconds", 3)
        )
        read_timeout = attrs.get("read_timeout_seconds", getattr(self.instance, "read_timeout_seconds", 8))
        if not 1 <= connect_timeout <= 10:
            raise serializers.ValidationError({"connect_timeout_seconds": "Connect timeout must be 1-10 seconds."})
        if not 1 <= read_timeout <= 30:
            raise serializers.ValidationError({"read_timeout_seconds": "Read timeout must be 1-30 seconds."})
        if attrs.get("network_enabled") and not (
            get_runtime_setting("network", "mode", default="") == "approved-live-test"
            and get_runtime_setting("network", "security_approved", default=False)
        ):
            raise serializers.ValidationError({"network_enabled": "Live network approval is not active."})
        if attrs.get("sync_write_enabled"):
            raise serializers.ValidationError("Marketplace synchronization is outside this task and must remain disabled.")
        if attrs.get("sync_read_enabled"):
            can_preserve_verified_static_read = (
                self.instance is not None
                and self.instance.platform in {PlatformChoices.WILDBERRIES, PlatformChoices.OZON}
                and self.instance.status == PlatformIntegrationConfig.Status.VERIFIED
                and self.instance.sync_read_enabled
            )
            if not can_preserve_verified_static_read:
                raise serializers.ValidationError("Marketplace synchronization is outside this task and must remain disabled.")
        status = attrs.get("status", getattr(self.instance, "status", PlatformIntegrationConfig.Status.DISABLED))
        if (
            environment == PlatformIntegrationConfig.Environment.PRODUCTION
            and status == PlatformIntegrationConfig.Status.ACTIVE
        ):
            raise serializers.ValidationError(
                {"status": "Production configs can only be disabled or pending review in phase 2."}
            )
        return attrs


class ReadinessContractRepairSerializer(serializers.Serializer):
    """Validate the explicit confirmation used by the readiness contract action."""

    confirm = serializers.BooleanField(required=True)
    dry_run = serializers.BooleanField(required=False, default=False)
    expected_version = serializers.IntegerField(required=True, min_value=1)


class ReadonlyApprovalSerializer(serializers.Serializer):
    """Validate the small, non-secret production-readonly state transition."""

    approved = serializers.BooleanField(required=True)
    confirm = serializers.BooleanField(required=True)
    expected_version = serializers.IntegerField(required=True, min_value=1)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=240, trim_whitespace=True)


class RotateCredentialsSerializer(serializers.Serializer):
    credential_id = serializers.CharField(max_length=160)
    token_id = serializers.CharField(max_length=160)
    credential_reference_version = serializers.IntegerField(min_value=1)


class CredentialPayloadSerializer(serializers.Serializer):
    partner_id = serializers.CharField(max_length=64, required=False, write_only=True)
    customer_code = serializers.CharField(max_length=64, required=False, write_only=True)
    api_host = serializers.URLField(max_length=300, required=False, write_only=True)
    site_code = serializers.CharField(max_length=8, required=False, write_only=True)
    partner_key = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    ads_app_id = serializers.CharField(max_length=255, required=False, write_only=True)
    ads_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    redirect_uri = serializers.URLField(max_length=500, required=False, write_only=True)
    app_key = serializers.CharField(max_length=255, required=False, write_only=True)
    service_id = serializers.CharField(max_length=255, required=False, write_only=True)
    api_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    app_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    api_base_url = serializers.URLField(max_length=500, required=False, write_only=True)
    domain = serializers.CharField(max_length=255, required=False, write_only=True)
    client_id = serializers.CharField(max_length=255, required=False, write_only=True)
    client_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    signing_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    webhook_secret = serializers.CharField(max_length=4096, required=False, write_only=True, trim_whitespace=False)
    access_token = serializers.CharField(max_length=8192, required=False, write_only=True, trim_whitespace=False)
    refresh_token = serializers.CharField(max_length=8192, required=False, write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide at least one credential value.")
        if any(not value for value in attrs.values()):
            raise serializers.ValidationError("Credential values cannot be blank.")
        if any(value == "********" for value in attrs.values()):
            raise serializers.ValidationError("The fixed credential mask is not a credential value.")
        return attrs


class CredentialRotateWriteSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(min_length=5, max_length=240, write_only=True)
    credentials = CredentialPayloadSerializer(write_only=True)
    verify_after_save = serializers.BooleanField(default=False, write_only=True)

    def validate_verify_after_save(self, value):
        if value:
            raise serializers.ValidationError("Connection verification must use the separate verify action.")
        return value


class CredentialClearSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(min_length=5, max_length=240, write_only=True)


class MarketplaceStoreAuthorizationSerializer(serializers.ModelSerializer):
    api_type = serializers.SerializerMethodField()
    account_alias = serializers.CharField(source="integration_config.account_alias", read_only=True)
    tenant_id = serializers.IntegerField(read_only=True)
    integration_config_id = serializers.IntegerField(read_only=True)
    store_id = serializers.IntegerField(read_only=True)
    store_code = serializers.CharField(source="store.code", read_only=True)
    store_name = serializers.CharField(source="store.name", read_only=True)
    created_by_id = serializers.IntegerField(read_only=True)
    updated_by_id = serializers.IntegerField(read_only=True)
    capabilities_summary = serializers.SerializerMethodField()

    class Meta:
        model = MarketplaceStoreAuthorization
        fields = (
            "id",
            "tenant_id",
            "integration_config_id",
            "api_type",
            "account_alias",
            "store_id",
            "store_code",
            "store_name",
            "platform",
            "region",
            "platform_store_id",
            "credential_mask",
            "credential_reference_version",
            "status",
            "scopes",
            "authorized_at",
            "expires_at",
            "refreshed_at",
            "revoked_at",
            "last_error_code",
            "created_by_id",
            "updated_by_id",
            "created_at",
            "updated_at",
            "capabilities_summary",
        )
        read_only_fields = fields

    def get_capabilities_summary(self, obj):
        items = list(obj.connection_capabilities.all())
        latest_success = max((item.last_success_at for item in items if item.last_success_at), default=None)
        return {
            "total": len(items),
            "active": sum(item.status == ConnectionCapability.Status.ACTIVE for item in items),
            "read_enabled": sum(item.read_enabled for item in items),
            "write_enabled": sum(item.write_enabled for item in items),
            "last_success_at": latest_success,
        }

    def get_api_type(self, obj):
        from .models import marketplace_authorization_api_type
        return marketplace_authorization_api_type(obj.integration_config)


class WarehouseAuthorizationSerializer(serializers.ModelSerializer):
    """Expose only masked warehouse binding metadata, never custody references."""

    tenant_id = serializers.IntegerField(read_only=True)
    integration_config_id = serializers.IntegerField(read_only=True)
    warehouse_id = serializers.IntegerField(read_only=True)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True)
    platform_name = serializers.CharField(source="warehouse.service_platform.name", read_only=True, default="")
    platform_code = serializers.CharField(source="warehouse.service_platform.code", read_only=True, default="")
    config_name = serializers.CharField(source="integration_config.account_alias", read_only=True)
    country_code = serializers.CharField(source="warehouse.country_code", read_only=True)
    created_by_id = serializers.IntegerField(read_only=True)
    updated_by_id = serializers.IntegerField(read_only=True)
    token_configured = serializers.SerializerMethodField()
    read_enabled = serializers.BooleanField(source="integration_config.sync_read_enabled", read_only=True)
    oauth_token_available = serializers.SerializerMethodField()

    def get_oauth_token_available(self, obj):
        return bool(obj.integration_config.credential_id) if obj.provider in {"best_ecapi", "hualei_wms"} else bool(obj.token_id)

    def get_token_configured(self, obj):
        return bool(obj.integration_config.credential_id) if obj.provider in {"best_ecapi", "hualei_wms"} else bool(obj.bootstrap_credential_id)

    class Meta:
        model = WarehouseAuthorization
        fields = (
            "id",
            "tenant_id",
            "integration_config_id",
            "warehouse_id",
            "warehouse_code",
            "warehouse_name",
            "platform_name", "platform_code", "config_name",
            "country_code",
            "provider",
            "email", "token_configured", "validation_status", "bootstrap_consumed_at",
            "read_enabled", "oauth_token_available", "oauth_expires_at",
            "external_warehouse_code",
            "external_warehouse_region",
            "status",
            "authorized_at",
            "last_verified_at",
            "revoked_at",
            "last_error_code",
            "created_by_id",
            "updated_by_id",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class WarehouseAuthorizationBindSerializer(serializers.Serializer):
    """Request contract for binding a managed config to a warehouse."""

    warehouse_id = serializers.IntegerField(min_value=1)
    email = serializers.EmailField(required=False)
    token = serializers.CharField(required=False, allow_blank=True, write_only=True, max_length=4096, trim_whitespace=False)
    integration_config_id = serializers.IntegerField(min_value=1)
    external_warehouse_code = serializers.CharField(required=False, allow_blank=True, max_length=160)
    replace = serializers.BooleanField(default=False)
    expected_authorization_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    idempotency_key = serializers.CharField(min_length=8, max_length=120, required=False, allow_blank=True)


class ConnectionCapabilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = ConnectionCapability
        fields = (
            "id", "authorization_id", "capability_code", "read_enabled", "write_enabled",
            "sync_mode", "sync_cursor", "last_success_at", "last_failure_at",
            "source_priority", "status", "created_at", "updated_at",
        )
        read_only_fields = fields


class ConnectionCapabilityWriteSerializer(serializers.Serializer):
    capability_code = serializers.ChoiceField(choices=ConnectionCapability.CapabilityCode.choices)
    read_enabled = serializers.BooleanField(default=False)
    write_enabled = serializers.BooleanField(default=False)
    sync_mode = serializers.ChoiceField(
        choices=ConnectionCapability.SyncMode.choices, default=ConnectionCapability.SyncMode.MANUAL
    )
    source_priority = serializers.IntegerField(min_value=1, max_value=65535, default=100)
    status = serializers.ChoiceField(
        choices=ConnectionCapability.Status.choices, default=ConnectionCapability.Status.DISABLED
    )

    def validate_write_enabled(self, value):
        if value:
            raise serializers.ValidationError("Live write capabilities are disabled in this phase.")
        return value

class MarketplaceOAuthStartSerializer(serializers.Serializer):
    """OAuth start request; raw credential fields are rejected by the view."""

    platform = serializers.ChoiceField(
        choices=[PlatformChoices.LAZADA, PlatformChoices.SHOPEE, PlatformChoices.TIKTOK]
    )
    integration_config_id = serializers.IntegerField(min_value=1)
    store_id = serializers.IntegerField(min_value=1)
    region = serializers.CharField(max_length=8)
    redirect_uri = serializers.CharField(max_length=500)
    scopes = serializers.ListField(child=serializers.CharField(max_length=64), required=False, default=list)
    tiktok_browser_verifier = serializers.RegexField(r"^[A-Za-z0-9_-]{43,128}$", required=False, write_only=True)

    def validate_region(self, value):
        region = str(value or "").strip().upper()
        if not region or len(region) > 8 or not all(ch.isalnum() or ch == "-" for ch in region):
            raise serializers.ValidationError("region must be a short alphanumeric region code.")
        return region

    def validate_redirect_uri(self, value):
        redirect_uri = str(value or "").strip()
        if not redirect_uri.startswith("https://"):
            raise serializers.ValidationError("OAuth redirect URI must be an https URL.")
        return redirect_uri

    def validate_scopes(self, value):
        scopes = [str(scope).strip() for scope in value if str(scope).strip()]
        if len(set(scopes)) != len(scopes):
            raise serializers.ValidationError("OAuth scopes must be unique.")
        if len(scopes) > 20:
            raise serializers.ValidationError("Too many OAuth scopes requested.")
        return scopes


class MarketplaceStoreMappingSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    store_code = serializers.CharField(source="store.code", read_only=True)
    store_name = serializers.CharField(source="store.name", read_only=True)
    authorization_id = serializers.IntegerField(read_only=True)
    mapped_by_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = MarketplaceStoreMapping
        fields = (
            "id",
            "tenant_id",
            "platform",
            "store_id",
            "store_code",
            "store_name",
            "authorization_id",
            "platform_store_id",
            "region",
            "timezone",
            "currency",
            "status",
            "mapping_source",
            "mapped_by_id",
            "mapped_at",
            "last_verified_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class StoreMappingCreateSerializer(serializers.Serializer):
    store_id = serializers.IntegerField(min_value=1)
    authorization_id = serializers.IntegerField(min_value=1)
    timezone = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    currency = serializers.CharField(max_length=3, required=False, allow_blank=True, default="")

    def validate_currency(self, value):
        currency = str(value or "").strip().upper()
        if currency and (len(currency) != 3 or not currency.isalpha()):
            raise serializers.ValidationError("Currency must be an uppercase ISO 4217 code.")
        return currency

    def validate(self, attrs):
        forbidden = {"tenant", "tenant_id", "mapped_by", "mapped_by_id", "platform_store_id", "platform_identity_key"}
        provided = forbidden.intersection({str(key).lower() for key in self.initial_data})
        if provided:
            raise serializers.ValidationError("Tenant, operator and platform identity fields are not accepted.")
        return attrs


class StoreMappingUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=MarketplaceStoreMapping.Status.choices, required=False)
    timezone = serializers.CharField(max_length=64, required=False, allow_blank=True)
    currency = serializers.CharField(max_length=3, required=False, allow_blank=True)

    def validate_currency(self, value):
        currency = str(value or "").strip().upper()
        if currency and (len(currency) != 3 or not currency.isalpha()):
            raise serializers.ValidationError("Currency must be an uppercase ISO 4217 code.")
        return currency


class MarketplaceProductMappingSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    store_mapping_id = serializers.IntegerField(read_only=True)
    store_id = serializers.IntegerField(source="store_mapping.store_id", read_only=True, allow_null=True)
    store_code = serializers.CharField(source="store_mapping.store.code", read_only=True, allow_null=True)
    store_name = serializers.CharField(source="store_mapping.store.name", read_only=True, allow_null=True)
    platform_detail_id = serializers.IntegerField(read_only=True, allow_null=True)
    product_id = serializers.IntegerField(read_only=True)
    sku_id = serializers.IntegerField(read_only=True)
    sku_code = serializers.CharField(source="sku.sku_code", read_only=True, default=None)
    mapping_history = serializers.SerializerMethodField()

    def get_fields(self):
        fields = super().get_fields()
        if not self.context.get("include_mapping_history", False):
            fields.pop("mapping_history", None)
        return fields

    def get_mapping_history(self, obj):
        return [
            {
                "id": item.id,
                "previous_sku_id": item.previous_sku_id,
                "previous_sku_code": item.previous_sku_code,
                "sku_id": item.sku_id,
                "sku_code": item.sku_code,
                "effective_at": item.effective_at,
                "created_at": item.created_at,
                "actor_id": item.actor_id,
            }
            for item in obj.mapping_history.all()
        ]

    class Meta:
        model = MarketplaceProductMapping
        fields = (
            "id",
            "tenant_id",
            "platform",
            "store_mapping_id",
            "store_id",
            "store_code",
            "store_name",
            "platform_detail_id",
            "platform_product_id",
            "platform_variant_id",
            "platform_sku",
            "product_id",
            "sku_id",
            "sku_code",
            "status",
            "mapping_source",
            "confidence",
            "manually_confirmed",
            "result_code",
            "first_seen_at",
            "last_verified_at",
            "created_at",
            "updated_at",
            "mapping_history",
        )
        read_only_fields = fields


class ProductMappingCreateSerializer(serializers.Serializer):
    # New UI flows select a canonical platform detail and no longer make
    # operators type internal numeric identities.  The legacy identity fields
    # remain accepted for existing integrations and imports.
    platform_detail_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    store_mapping_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    platform_product_id = serializers.CharField(max_length=160, required=False, allow_blank=True, default="")
    platform_variant_id = serializers.CharField(max_length=160, required=False, allow_blank=True, default="")
    platform_sku = serializers.CharField(max_length=160, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        forbidden = {
            "tenant",
            "tenant_id",
            "created_by",
            "updated_by",
            "status",
            "sku_id",
            "product_id",
            "manually_confirmed",
            "confidence",
        }
        provided = forbidden.intersection({str(key).lower() for key in self.initial_data})
        if provided:
            raise serializers.ValidationError("Status, identity and confirmation fields are not accepted on create.")
        if not attrs.get("platform_detail_id") and not attrs.get("store_mapping_id"):
            raise serializers.ValidationError({"store_mapping_id": "选择平台商品明细后可省略店铺映射，否则必须提供店铺映射。"})
        if not attrs.get("platform_detail_id") and not attrs.get("platform_variant_id"):
            raise serializers.ValidationError({"platform_variant_id": "平台变体 ID 不能为空。"})
        if not attrs.get("platform_detail_id") and not attrs.get("platform_product_id"):
            raise serializers.ValidationError({"platform_product_id": "平台商品 ID 不能为空。"})
        return attrs


class StrictBooleanField(serializers.BooleanField):
    """Do not coerce strings/numbers across the manage/confirm boundary."""

    def to_internal_value(self, data):
        if not isinstance(data, bool):
            self.fail("invalid", input=data)
        return data


class ProductMappingUpdateSerializer(serializers.Serializer):
    sku_id = serializers.IntegerField(min_value=1, required=False)
    expected_internal_sku_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    confidence = serializers.IntegerField(min_value=0, max_value=100, required=False)
    manually_confirmed = StrictBooleanField(required=False, default=False)
    replace_existing = StrictBooleanField(required=False, default=False)
    status = serializers.ChoiceField(choices=[MarketplaceProductMapping.Status.INACTIVE], required=False)

    def validate(self, attrs):
        if attrs.get("status") == MarketplaceProductMapping.Status.INACTIVE and attrs.get("manually_confirmed") is True:
            raise serializers.ValidationError("停用和人工确认不能在同一次请求中提交。")
        if attrs.get("replace_existing") is True and attrs.get("manually_confirmed") is not True:
            raise serializers.ValidationError("替换已有 SKU 仅允许与人工确认同时提交。")
        return attrs


class IntegrationAuditLogSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    integration_config_id = serializers.IntegerField(read_only=True)
    platform = serializers.CharField(source="integration_config.platform", read_only=True)
    environment = serializers.CharField(source="integration_config.environment", read_only=True)
    masked_detail = serializers.SerializerMethodField()

    def get_masked_detail(self, obj):
        return _sanitize_audit_detail(obj.masked_detail)

    class Meta:
        model = IntegrationAuditLog
        fields = (
            "id",
            "tenant_id",
            "integration_config_id",
            "platform",
            "environment",
            "action",
            "actor_id",
            "result",
            "masked_detail",
            "created_at",
        )
        read_only_fields = fields


class SyncJobSerializer(serializers.ModelSerializer):
    document_query = serializers.JSONField(required=False, write_only=True)
    document_query_scope = serializers.SerializerMethodField()

    def get_document_query_scope(self, job):
        return (job.sync_scope or {}).get("documents")

    is_enabled = serializers.BooleanField(default=False)
    warehouse_order_limit = serializers.IntegerField(min_value=1, max_value=100, required=False, write_only=True)
    warehouse_id = serializers.IntegerField(min_value=1, required=False, write_only=True)
    wb_token_profile = serializers.ChoiceField(choices=["personal", "service", "base_with_secret", "base"], required=False, write_only=True)
    include_logistics = serializers.SerializerMethodField()

    def get_include_logistics(self, job):
        scope = job.sync_scope or {}
        config_scope = (job.integration_config.platform_config or {}).get('sync_scope') or {}
        return (scope.get('query') or {}).get('include_logistics',
            scope.get('include_logistics', config_scope.get('include_logistics'))) is True
    strategy_profile = serializers.SerializerMethodField()
    incremental_anchor = serializers.SerializerMethodField()
    recommended_policy = serializers.SerializerMethodField()
    local_time = serializers.SerializerMethodField()
    local_times = serializers.SerializerMethodField()
    interval_offset_seconds = serializers.SerializerMethodField()

    def get_local_time(self, job):
        scope = job.sync_scope or {}
        schedule = scope.get("schedule") if isinstance(scope.get("schedule"), dict) else scope
        return schedule.get("local_time") or "02:00"

    def get_local_times(self, job):
        scope = job.sync_scope or {}
        schedule = scope.get("schedule") if isinstance(scope.get("schedule"), dict) else scope
        return schedule.get("local_times") or []

    def get_interval_offset_seconds(self, job):
        scope = job.sync_scope or {}
        schedule = scope.get("schedule") if isinstance(scope.get("schedule"), dict) else scope
        return schedule.get("interval_offset_seconds")

    def get_strategy_profile(self, job):
        return (job.sync_scope or {}).get("strategy_profile", "legacy")

    def get_incremental_anchor(self, job):
        return ((job.sync_scope or {}).get("query") or {}).get("incremental_anchor", "lookback")

    def get_recommended_policy(self, job):
        from .sync_policy import recommended_policy
        return recommended_policy(job)

    ads_mapping_id = serializers.IntegerField(required=False, allow_null=True)
    advertiser_id = serializers.CharField(source="ads_mapping.advertiser_id", read_only=True, default=None)
    advertiser_timezone = serializers.CharField(source="ads_mapping.timezone", read_only=True, default=None)
    store_id = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()
    subject_key = serializers.SerializerMethodField()
    execution_mode = serializers.ChoiceField(choices=["live_readonly", "simulation"], required=False, write_only=True)
    query_mode = serializers.ChoiceField(choices=["incremental", "range"], required=False, write_only=True)
    lookback_days = serializers.IntegerField(min_value=1, max_value=7, required=False, write_only=True)
    range_start_at = serializers.CharField(required=False, write_only=True)
    range_end_at = serializers.CharField(required=False, write_only=True)
    execution_budget_seconds = serializers.IntegerField(min_value=0, max_value=720, required=False, write_only=True)

    def to_internal_value(self, data):
        if (isinstance(data, dict) and (data.get("ads_mapping_id") is not None
                or data.get("resource_type") in {"advertising_report", "gmv_max_report"} or getattr(self.instance, "ads_mapping_id", None))):
            allowed = {name for name, field in self.fields.items() if not field.read_only}
            if set(data) - allowed or type(data.get("ads_mapping_id", 1)) not in {int, type(None)}:
                raise serializers.ValidationError("Ads job input contains unsupported subject or policy fields.")
        return super().to_internal_value(data)

    def get_store_id(self, obj):
        return obj.ads_mapping.store_id if obj.ads_mapping_id else (obj.store_authorization.store_id if obj.store_authorization_id else None)

    def get_subject_name(self, obj):
        if obj.ads_mapping_id:
            from .ads_subject import subject
            return subject(obj.ads_mapping)["subject_name"]
        return obj.store_authorization.store.name if obj.store_authorization_id else (
            obj.warehouse_authorization.warehouse.name if obj.warehouse_authorization_id else "")

    def get_subject_key(self, obj):
        store_id = self.get_store_id(obj)
        return f"store:{store_id}" if store_id else (f"warehouse:{obj.warehouse_authorization.warehouse_id}" if obj.warehouse_authorization_id else f"unbound:{obj.pk}")

    def create(self, validated_data):
        policy = {k: validated_data.pop(k) for k in ("execution_mode", "query_mode", "lookback_days", "range_start_at", "range_end_at", "execution_budget_seconds", "warehouse_order_limit", "warehouse_id", "wb_token_profile") if k in validated_data}
        if validated_data.get('resource_type') == 'warehouse_order_lookup':
            validated_data['sync_scope'] = {'execution_mode': 'live_readonly',
                'warehouse_order_limit': policy.get('warehouse_order_limit', 50),
                'schedule': {'interval_minutes': 1, 'execution_budget_seconds': 240, 'timezone': 'Asia/Shanghai', 'catch_up': 'skip'}}
            validated_data.setdefault('max_retry_count', 0)
        if validated_data.get("ads_mapping_id") and validated_data.get("resource_type") == "gmv_max_report":
            validated_data["sync_scope"] = {"execution_mode": "live_readonly",
                                            "gmv_max": {"actor_id": self.context["request"].user.pk}}
        elif validated_data.get("ads_mapping_id"):
            validated_data["sync_scope"] = {"execution_mode": "live_readonly", "query": {
                "mode": policy.get("query_mode", "incremental"), "lookback_days": policy.get("lookback_days", 7),
                **({"start_at": policy["range_start_at"]} if "range_start_at" in policy else {}),
                **({"end_at": policy["range_end_at"]} if "range_end_at" in policy else {})}}
        document_query = validated_data.pop("document_query", None)
        if document_query is not None:
            validated_data["sync_scope"] = {"execution_mode": "live_readonly", "documents": document_query}
            validated_data["max_retry_count"] = 0
        sku_codes = validated_data.pop("sku_codes", None)
        if sku_codes is not None:
            validated_data["sync_scope"] = {"execution_mode": "live_readonly", "query": {"sku_codes": sku_codes}}
        return super().create(validated_data)
    def validate_schedule_type(self, value):
        if value == "cron":
            raise serializers.ValidationError("Cron 尚未开放，请使用间隔、每日或每周计划。")
        return value
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    integration_config_id = serializers.IntegerField()
    store_authorization_id = serializers.IntegerField(required=False, allow_null=True)
    warehouse_authorization_id = serializers.IntegerField(required=False, allow_null=True)
    platform = serializers.CharField(source="integration_config.platform", read_only=True)
    config_alias = serializers.CharField(source="integration_config.account_alias", read_only=True)
    environment = serializers.CharField(source="integration_config.environment", read_only=True)
    regions = serializers.JSONField(source="integration_config.regions", read_only=True)

    sku_codes = serializers.ListField(child=serializers.CharField(max_length=64), min_length=1, max_length=10000, write_only=True, required=False)

    class Meta:
        model = SyncJob
        fields = (
            "id",
            "tenant_id",
            "integration_config_id",
            "store_authorization_id",
            "warehouse_authorization_id",
            "ads_mapping_id", "advertiser_id", "advertiser_timezone", "store_id", "subject_name", "subject_key",
            "execution_mode", "query_mode", "lookback_days", "range_start_at", "range_end_at",
            "execution_budget_seconds",
            "warehouse_order_limit",
            "warehouse_id",
            "wb_token_profile",
            "document_query", "document_query_scope",
            "platform",
            "config_alias",
            "environment",
            "sku_codes",
            "regions",
            "resource_type",
            "schedule_type",
            "local_time",
            "local_times",
            "interval_offset_seconds",
            "status",
            "is_enabled",
            "strategy_profile",
            "include_logistics",
            "incremental_anchor",
            "recommended_policy",
            "max_retry_count",
            "backoff_base_seconds",
            "last_run_at",
            "next_run_at",
            "lock_expires_at",
            "lock_heartbeat_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "tenant_id",
            "status",
            "last_run_at",
            "next_run_at",
            "lock_expires_at",
            "lock_heartbeat_at",
            "created_at",
            "updated_at",
        )

    def validate_integration_config_id(self, value):
        request = self.context["request"]
        if not PlatformIntegrationConfig.objects.filter(id=value, tenant=request.user.tenant).exists():
            raise serializers.ValidationError("Integration config does not belong to current tenant.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context["request"]
        config_id = attrs.get("integration_config_id") or getattr(self.instance, "integration_config_id", None)
        resource_type = attrs.get("resource_type") or getattr(self.instance, "resource_type", None)
        if not config_id or not resource_type:
            return attrs
        config = PlatformIntegrationConfig.objects.get(id=config_id, tenant=request.user.tenant)
        if self.instance and any(field in attrs for field in ("warehouse_id", "wb_token_profile")):
            raise serializers.ValidationError("WB 库位范围和 Token 策略创建后不可修改，请停用原任务并新建。")
        static_inventory_scope = config.platform in {"wildberries", "ozon"} and resource_type == "inventory_snapshot"
        if "warehouse_id" in attrs and not static_inventory_scope:
            raise serializers.ValidationError("warehouse_id 仅用于 WB/Ozon 库存任务。")
        if "wb_token_profile" in attrs and not (config.platform == "wildberries" and resource_type == "inventory_snapshot"):
            raise serializers.ValidationError("wb_token_profile 仅用于 Wildberries 库存任务。")
        if static_inventory_scope and self.instance is None:
            warehouse_id = attrs.get("warehouse_id")
            auth_id = attrs.get("store_authorization_id")
            if warehouse_id is None or auth_id is None:
                raise serializers.ValidationError({"warehouse_id": "WB/Ozon 库存任务必须指定该授权店铺所属的平台仓。"})
            authorization = MarketplaceStoreAuthorization.objects.filter(
                pk=auth_id, tenant=request.user.tenant, integration_config_id=config_id,
                platform=config.platform, status=MarketplaceStoreAuthorization.Status.ACTIVE,
            ).select_related("store").first()
            if authorization and authorization.store.fulfillment_modes and not (set(authorization.store.fulfillment_modes) & {"platform_fulfillment", "hybrid"}):
                raise serializers.ValidationError("当前店铺采用三方仓或卖家发货，不创建 FBO/FBW 平台仓库存任务。")
            warehouse = WarehouseMaster.objects.filter(
                pk=warehouse_id, tenant=request.user.tenant, warehouse_type=WarehouseMaster.WarehouseType.PLATFORM,
                owner_store_id=authorization.store_id if authorization else None, status="active",
            ).first()
            if authorization is None or warehouse is None or warehouse.country_code.upper() != authorization.store.country_code.upper():
                raise serializers.ValidationError({"warehouse_id": "平台仓必须属于当前租户内已授权 WB/Ozon 店铺，且国家一致。"})
            if attrs.get("schedule_type", "manual") != "manual" or attrs.get("is_enabled", False):
                raise serializers.ValidationError("新建 WB/Ozon 库存任务必须为手动且默认停用。")
            if config.platform == "wildberries":
                attrs.setdefault("wb_token_profile", "personal")
        from .hualei_document_contract import DOCUMENT_RESOURCES, document_scope
        if resource_type in DOCUMENT_RESOURCES:
            if config.platform != "hualei_wms" or config.environment != "production":
                raise serializers.ValidationError("单据只读接入仅支持华磊正式仓库。")
            if self.instance is None and (attrs.get("is_enabled") or attrs.get("schedule_type", "manual") != "manual"):
                raise serializers.ValidationError("新建单据任务须为停用的手动任务。")
            if attrs.get("max_retry_count", 0) != 0 or attrs.get("execution_mode", "live_readonly") != "live_readonly":
                raise serializers.ValidationError("单据任务仅支持无自动重试的只读模式。")
            if not attrs.get("warehouse_authorization_id", getattr(self.instance, "warehouse_authorization_id", None)) or attrs.get("store_authorization_id", getattr(self.instance, "store_authorization_id", None)):
                raise serializers.ValidationError("单据任务必须绑定具体仓库授权。")
            if self.instance and "document_query" in attrs:
                raise serializers.ValidationError("请通过单据查询范围入口修改已停用任务。")
            attrs["document_query"] = document_scope(resource_type, attrs.get("document_query", {}), allow_incomplete=not attrs.get("is_enabled", False))
        elif "document_query" in attrs:
            raise serializers.ValidationError("单据查询范围不适用于该任务。")
        if resource_type in {'warehouse_order_lookup', 'warehouse_order_history_lookup'} and (
                config.environment != 'production' or config.platform not in {'jifeng_wms', 'best_ecapi'}):
            raise serializers.ValidationError('订单仓库查询仅支持正式WMS配置。')
        if resource_type == "advertising_report" and config.platform != "tiktok" and (
            config.platform != "shopee" or (config.platform_config or {}).get("api_type") != "advertising"
        ):
            raise serializers.ValidationError("Shopee 广告任务须选择 Shopee 广告 API 配置。")
        if "sku_codes" in attrs and (config.platform != "best_ecapi" or resource_type != "inventory_snapshot"):
            raise serializers.ValidationError({"sku_codes": "此字段仅用于百世库存查询。"})
        if self.instance and "sku_codes" in attrs:
            raise serializers.ValidationError({"sku_codes": "SKU范围与任务游标绑定；请停用原任务并新建范围任务。"})
        if config.platform == "best_ecapi" and resource_type == "inventory_snapshot":
            codes = attrs.get("sku_codes", ((getattr(self.instance, "sync_scope", {}) or {}).get("query") or {}).get("sku_codes"))
            if not codes or len(codes) != len(set(codes)):
                raise serializers.ValidationError({"sku_codes": "须提供不重复的百世库存SKU范围。"})
        if self.instance and self.instance.ads_mapping_id and any(
                key in attrs and attrs[key] != getattr(self.instance, key) for key in (
                    "ads_mapping_id", "integration_config_id", "resource_type", "store_authorization_id", "warehouse_authorization_id")):
            raise serializers.ValidationError("Ads job subjects cannot be changed.")
        ads_mapping_id = attrs.get("ads_mapping_id", getattr(self.instance, "ads_mapping_id", None))
        if ads_mapping_id is not None or resource_type == "gmv_max_report" or (resource_type == "advertising_report" and config.platform == "tiktok"):
            from .models import TikTokAdsAdvertiserMapping
            from .ads_subject import mapping_allowed
            from .ads_sync import resolve_scope
            if attrs.get("execution_budget_seconds", 0) != 0:
                raise serializers.ValidationError("Ads reports require an atomic window; execution budget must be zero.")
            mapping = TikTokAdsAdvertiserMapping.objects.select_related("store", "integration_config").filter(
                pk=ads_mapping_id, tenant=request.user.tenant, integration_config_id=config_id).first()
            if (mapping is None or resource_type not in {"advertising_report", "gmv_max_report"}
                    or attrs.get("store_authorization_id", getattr(self.instance, "store_authorization_id", None))
                    or attrs.get("warehouse_authorization_id", getattr(self.instance, "warehouse_authorization_id", None))
                    or not mapping_allowed(request.user, mapping, "integrations.manage")):
                raise serializers.ValidationError("Ads mapping must match the authorized tenant/config/store and be the exclusive subject.")
            from django.core.exceptions import ValidationError as ModelValidationError
            try:
                mapping.clean()
            except ModelValidationError:
                raise serializers.ValidationError("Ads mapping requires a TikTok read-only advertising configuration.") from None
            if self.instance is None:
                if attrs.get("is_enabled") or attrs.get("schedule_type", "manual") != "manual":
                    raise serializers.ValidationError("New Ads jobs must be manual and disabled.")
                if SyncJob.objects.filter(tenant=request.user.tenant, ads_mapping=mapping, resource_type=resource_type).exists():
                    raise serializers.ValidationError("This advertiser already has an advertising report job.")
            if attrs.get("execution_mode", "live_readonly") != "live_readonly":
                raise serializers.ValidationError("Ads jobs only support live_readonly mode.")
            if resource_type == "gmv_max_report":
                from apps.permissions.services import user_has_integration_permission
                from .gmv_max_sync import shop_authorization
                if config.environment != "production" or not user_has_integration_permission(
                        request.user, "integrations.store.authorize") or not mapping_allowed(
                        request.user, mapping, "integrations.store.authorize"):
                    raise serializers.ValidationError("GMV Max requires a production Ads mapping and authorized Shop scope.")
                if any(key in attrs for key in ("query_mode", "lookback_days", "range_start_at", "range_end_at")):
                    raise serializers.ValidationError("GMV Max uses its completed-day plan, not basic Ads query bounds.")
                shop_authorization(mapping)
                if self.instance and not (self.instance.sync_scope.get("gmv_max") or {}).get("actor_id"):
                    raise serializers.ValidationError("GMV_MAX_ACTOR_REQUIRED")
                return attrs
            resolve_scope(mapping, {"query": {"mode": attrs.get("query_mode", "incremental"),
                "lookback_days": attrs.get("lookback_days", 7),
                "start_at": attrs.get("range_start_at"), "end_at": attrs.get("range_end_at")}})
            return attrs
        store_authorization_id = attrs.get(
            "store_authorization_id", getattr(self.instance, "store_authorization_id", None)
        )
        warehouse_authorization_id = attrs.get(
            "warehouse_authorization_id", getattr(self.instance, "warehouse_authorization_id", None)
        )
        if resource_type == 'warehouse_order_lookup' and (store_authorization_id is not None or warehouse_authorization_id is None):
            raise serializers.ValidationError('订单仓库查询必须绑定具体WMS仓库授权，不绑定平台店铺授权。')
        if store_authorization_id is not None and warehouse_authorization_id is not None:
            raise serializers.ValidationError("A sync job can bind either a store or warehouse authorization, not both.")
        if (
            config.environment
            in {
                PlatformIntegrationConfig.Environment.PILOT,
                PlatformIntegrationConfig.Environment.PRODUCTION,
            }
            and store_authorization_id is None
            and warehouse_authorization_id is None
        ):
            raise serializers.ValidationError(
                "Production readonly sync jobs must bind one concrete store or warehouse authorization."
            )
        if store_authorization_id is not None:
            authorization = MarketplaceStoreAuthorization.objects.filter(
                id=store_authorization_id,
                tenant=request.user.tenant,
                integration_config_id=config_id,
            ).first()
            if authorization is None:
                raise serializers.ValidationError(
                    {"store_authorization_id": "Store authorization must belong to the current tenant and configuration."}
                )
            if authorization.status != MarketplaceStoreAuthorization.Status.ACTIVE:
                raise serializers.ValidationError(
                    {"store_authorization_id": "Only an active store authorization can create a sync job."}
                )
            if self.instance is None and SyncJob.objects.filter(
                tenant=request.user.tenant,
                store_authorization_id=store_authorization_id,
                resource_type=resource_type,
            ).exists():
                raise serializers.ValidationError(
                    {"resource_type": "This store authorization already has a sync job for the selected resource."}
                )
        if warehouse_authorization_id is not None:
            warehouse_authorization = WarehouseAuthorization.objects.filter(
                id=warehouse_authorization_id,
                tenant=request.user.tenant,
                integration_config_id=config_id,
            ).first()
            if warehouse_authorization is None:
                raise serializers.ValidationError(
                    {"warehouse_authorization_id": "Warehouse authorization must belong to the current tenant and configuration."}
                )
            if warehouse_authorization.status != WarehouseAuthorization.Status.ACTIVE:
                raise serializers.ValidationError(
                    {"warehouse_authorization_id": "Only an active warehouse authorization can create a sync job."}
                )
            from .warehouse_credential_service import require_verified_warehouse
            require_verified_warehouse(warehouse_authorization)
            if resource_type == 'warehouse_order_lookup':
                other = SyncJob.objects.filter(tenant=request.user.tenant, resource_type=resource_type,
                    warehouse_authorization__warehouse__country_code__iexact=warehouse_authorization.warehouse.country_code)
                if self.instance:
                    other = other.exclude(pk=self.instance.pk)
                if other.exists():
                    raise serializers.ValidationError('该国家已有订单仓库查询任务，请编辑原任务，避免重复协调。')
        if config.environment not in {
            PlatformIntegrationConfig.Environment.PILOT,
            PlatformIntegrationConfig.Environment.PRODUCTION,
        }:
            return attrs
        if not supports_resource(config.platform, resource_type, "live_readonly"):
            raise serializers.ValidationError("Platform and readonly resource type are incompatible.")
        if config.sync_write_enabled:
            raise serializers.ValidationError("Readonly production jobs reject write-enabled integration configs.")
        return attrs

    def validate_max_retry_count(self, value):
        if value > 5:
            raise serializers.ValidationError("max_retry_count cannot exceed 5.")
        return value

    def validate_backoff_base_seconds(self, value):
        if not 1 <= value <= 5:
            raise serializers.ValidationError("backoff_base_seconds must be between 1 and 5.")
        return value


class SyncAlertIncidentSerializer(serializers.ModelSerializer):
    sync_job_id = serializers.IntegerField(read_only=True)
    platform = serializers.CharField(source="sync_job.integration_config.platform", read_only=True)
    resource_type = serializers.CharField(source="sync_job.resource_type", read_only=True)
    account_alias = serializers.CharField(source="sync_job.integration_config.account_alias", read_only=True)
    assignee_name = serializers.CharField(source="assignee.username", read_only=True, allow_null=True)
    acknowledged_by_name = serializers.CharField(source="acknowledged_by.username", read_only=True, allow_null=True)
    resolved_by_name = serializers.CharField(source="resolved_by.username", read_only=True, allow_null=True)
    last_sync_run_id = serializers.IntegerField(read_only=True)
    last_run_id = serializers.CharField(source="last_sync_run.run_id", read_only=True, allow_null=True)

    class Meta:
        model = SyncAlertIncident
        fields = (
            "id", "sync_job_id", "platform", "resource_type", "account_alias",
            "status", "assignee", "assignee_name", "acknowledged_by",
            "acknowledged_by_name", "acknowledged_at", "resolved_by",
            "resolved_by_name", "resolved_at", "occurrence_count",
            "last_sync_run_id", "last_run_id", "last_error_code", "masked_message",
            "resolution_note", "created_at", "updated_at",
        )
        read_only_fields = fields


class SyncRunSerializer(serializers.ModelSerializer):
    runtime_state = serializers.SerializerMethodField()

    def get_runtime_state(self, obj):
        from .sync_runtime import run_runtime_state
        return run_runtime_state(obj)

    tenant_id = serializers.IntegerField(read_only=True)
    sync_job_id = serializers.IntegerField(read_only=True)
    platform = serializers.CharField(source="sync_job.integration_config.platform", read_only=True)
    config_alias = serializers.CharField(source="sync_job.integration_config.account_alias", read_only=True)
    resource_type = serializers.CharField(source="sync_job.resource_type", read_only=True)

    class Meta:
        model = SyncRun
        fields = (
            "id",
            "tenant_id",
            "sync_job_id",
            "platform",
            "config_alias",
            "resource_type",
            "run_id",
            "idempotency_key",
            "status",
            "enqueued_at",
            "started_at",
            "finished_at",
            "fetched_count",
            "created_count",
            "updated_count",
            "skipped_count",
            "failed_count",
            "retry_count",
            "error_code",
            "masked_error_message",
            "masked_log",
            "runtime_state",
        )
        read_only_fields = fields
