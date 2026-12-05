from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.common.exceptions import DataScopeDenied, StateConflict, get_scoped_object_or_404
from apps.common.responses import success_response
from apps.masterdata.models import StoreMaster
from apps.permissions.api_permissions import IsMarketplaceStoreAuthorizer
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import filter_store_authorizations, integration_values_allowed

from .models import MarketplaceStoreAuthorization, PlatformIntegrationConfig, authorization_service_write
from .store_authorization_service import create_store_authorization, transition_store_authorization
from .wildberries_stock import WildberriesStockClient


class BindInput(serializers.Serializer):
    config_id = serializers.IntegerField(min_value=1)
    store_id = serializers.IntegerField(min_value=1)
    platform_store_id = serializers.CharField(max_length=120, trim_whitespace=True)
    region = serializers.CharField(max_length=8, required=False, allow_blank=True)


@api_view(["POST"])
@permission_classes([IsMarketplaceStoreAuthorizer])
def bind(request):
    serializer = BindInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if set(request.data) - set(serializer.fields):
        raise ValidationError("只接受接入配置、店铺档案、平台店铺 ID 和地区；凭据由接入配置托管。")
    with transaction.atomic():
        config = get_scoped_object_or_404(PlatformIntegrationConfig.objects.select_for_update().filter(tenant=request.user.tenant), pk=data["config_id"])
        store = get_scoped_object_or_404(StoreMaster.objects.filter(tenant=request.user.tenant), pk=data["store_id"])
        return _bind_locked(request, data, config, store)


def _bind_locked(request, data, config, store):
    if config.platform not in {"wildberries", "ozon"}:
        raise ValidationError("仅支持 Wildberries 和 Ozon 静态凭据绑定。")
    region = str(data.get("region") or (config.regions or ["RU"])[0]).upper()
    store_region = str(store.country_code or "").strip().upper()
    config_regions = {str(item).strip().upper() for item in (config.regions or []) if str(item).strip()}
    if not store_region or region != store_region or region not in config_regions:
        raise ValidationError("绑定地区必须与店铺国家一致，且包含在接入配置允许地区中。")
    if not integration_values_allowed(request.user, "integrations.store.authorize", platform=config.platform,
            environment=config.environment, regions=[region], config_id=config.id, store_id=store.id):
        raise DataScopeDenied("店铺 API 绑定超出当前角色的数据范围。")
    platform_store_id = str(data.get("platform_store_id") or "").strip()
    if not platform_store_id:
        raise ValidationError({"platform_store_id": "此字段必填。"})
    if config.platform == "ozon":
        expected_client_id = str((config.platform_config or {}).get("client_id") or "").strip()
        canonical_id = str(store.external_store_id or "").strip()
        if not expected_client_id or platform_store_id != expected_client_id or canonical_id != expected_client_id:
            raise ValidationError("Ozon 店铺身份必须匹配接入配置中的公开 Seller Client-Id。")
    if config.platform == "wildberries":
        canonical_id = str(store.external_store_id or "").strip()
        if not canonical_id or platform_store_id != canonical_id:
            raise ValidationError("Wildberries 店铺必须有 canonical external_store_id，且平台店铺 ID 必须完全匹配。")
    if not config.credential_id or not config.token_id:
        raise ValidationError("请先在接入配置中托管并保存平台凭据。")
    identity = MarketplaceStoreAuthorization.objects.filter(tenant=request.user.tenant, platform=config.platform,
        region=region, platform_store_id=platform_store_id).first()
    if identity:
        if identity.integration_config_id == config.id and identity.store_id == store.id and identity.status == "pending":
            if (identity.credential_id, identity.token_id, identity.credential_reference_version) != (
                config.credential_id, config.token_id, config.credential_reference_version
            ):
                identity.credential_id = config.credential_id
                identity.token_id = config.token_id
                identity.credential_mask = config.credential_mask
                identity.credential_reference_version = config.credential_reference_version
                identity.updated_by = request.user
                with authorization_service_write():
                    identity.save(update_fields=["credential_id", "token_id", "credential_mask", "credential_reference_version", "updated_by", "updated_at"])
            return success_response({"id": identity.id, "status": identity.status, "idempotent": True})
        if identity.status == "active":
            raise StateConflict("该平台店铺已存在有效绑定。")
        raise StateConflict("该平台店铺已有不同配置或档案的绑定记录。")
    try:
        record = create_store_authorization(tenant=request.user.tenant, integration_config=config, store=store,
            platform=config.platform, region=region, platform_store_id=platform_store_id,
            merchant_subject_id=platform_store_id, shop_cipher="", credential_id=config.credential_id,
            token_id=config.token_id, credential_mask=config.credential_mask, scopes=config.scopes,
            actor=request.user, allow_live_references=True)
        if record.credential_reference_version != config.credential_reference_version:
            record.credential_reference_version = config.credential_reference_version
            with authorization_service_write():
                record.save(update_fields=["credential_reference_version", "updated_at"])
    except (DjangoValidationError, StateConflict) as exc:
        raise ValidationError(str(exc)) from None
    return success_response({"id": record.id, "status": record.status, "idempotent": False}, status=201)


@api_view(["POST"])
@permission_classes([IsMarketplaceStoreAuthorizer])
def verify(request, pk):
    record = get_scoped_object_or_404(filter_store_authorizations(request.user,
        MarketplaceStoreAuthorization.objects.filter(platform__in=("wildberries", "ozon")), "integrations.store.authorize"), pk=pk)
    if record.status != MarketplaceStoreAuthorization.Status.PENDING:
        raise ValidationError("只允许显式验证待验证绑定。")
    if not check_user_permission(request.user, "integrations.run_live_readonly"):
        raise PermissionDenied("当前账号无权执行实时只读验证。")
    config = record.integration_config
    store = record.store
    canonical_id = str(store.external_store_id or "").strip()
    if not canonical_id or canonical_id != record.platform_store_id:
        raise ValidationError("店铺档案 canonical external_store_id 与授权身份不一致，拒绝验证。")
    if record.platform == "ozon":
        expected_client_id = str((config.platform_config or {}).get("client_id") or "").strip()
        if canonical_id != expected_client_id:
            raise ValidationError("Ozon Seller Client-Id 与店铺 canonical external_store_id 不一致。")
    expected_country = str(store.country_code or "").strip().upper()
    if record.platform == "wildberries" and expected_country != record.region:
        raise ValidationError("授权地区与店铺国家不一致，拒绝验证。")
    if not integration_values_allowed(request.user, "integrations.run_live_readonly", platform=config.platform,
            environment=config.environment, regions=[record.region], config_id=config.id, store_id=record.store_id):
        raise PermissionDenied("当前权限或数据范围不允许只读验证。")
    config_version, reference_version, config_status = config.config_version, record.credential_reference_version, config.status
    expected_refs = (config.credential_id, config.token_id)
    expected_identity = (record.integration_config_id, record.store_id, record.platform_store_id, record.region)
    if record.platform == "wildberries":
        result = WildberriesStockClient(config, record).verify_credentials()
        # seller-info.country is the seller registration country. A cross-border
        # seller registered in HK may operate the RU business archive.
        identity_matches = result.get("seller_id") == canonical_id
    else:
        from .ozon_stock import OzonStockClient
        result = OzonStockClient(config, record).verify_credentials()
        identity_matches = result.get("client_id") == canonical_id
    if result.get("credential_valid") is not True or not identity_matches:
        raise ValidationError("平台凭据验证结果与店铺 canonical 身份不匹配。")
    with transaction.atomic():
        config = PlatformIntegrationConfig.objects.select_for_update().get(pk=config.pk)
        record = MarketplaceStoreAuthorization.objects.select_for_update().get(pk=record.pk)
        locked_store = StoreMaster.objects.select_for_update().get(pk=store.pk, tenant=request.user.tenant)
        if (str(locked_store.external_store_id or "").strip() != canonical_id
                or locked_store.country_code.strip().upper() != expected_country
                or (record.integration_config_id, record.store_id, record.platform_store_id, record.region) != expected_identity):
            raise ValidationError("验证期间店铺身份已改变，请重新验证。")
        if (record.status != MarketplaceStoreAuthorization.Status.PENDING or config.status != config_status
                or record.credential_reference_version != reference_version or config.config_version != config_version
                or (config.credential_id, config.token_id) != expected_refs
                or (record.credential_id, record.token_id) != expected_refs):
            raise ValidationError("验证期间凭据或配置已轮换，请重新验证。")
        record = transition_store_authorization(record, target_status=MarketplaceStoreAuthorization.Status.ACTIVE, actor=request.user)
        config.status = PlatformIntegrationConfig.Status.VERIFIED
        config.sync_read_enabled = True
        config.config_version += 1
        config.last_verified_at = timezone.now()
        with authorization_service_write():
            config.save(update_fields=["status", "sync_read_enabled", "config_version", "last_verified_at", "updated_at"])
    return success_response({"id": record.id, "status": record.status})
