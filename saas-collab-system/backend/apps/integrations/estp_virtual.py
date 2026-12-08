from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes

from apps.common.exceptions import get_scoped_object_or_404
from apps.common.responses import success_response
from apps.masterdata.models import WarehouseMaster
from apps.permissions.api_permissions import IsWarehouseAuthorizationViewer
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.permissions.ui_p6_scopes import integration_values_allowed
from .platform_schema_service import integration_platform_key


ESTP_TEST_CREATE_ORDER = "https://testoms2.szestp.com:8086/api/OpenApi/CreateOrder"


class EstpOrderItem(serializers.Serializer):
    ProductId = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    SKU = serializers.CharField(required=False, max_length=160)
    Quantity = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    SkuId = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)

    def validate(self, attrs):
        if "ProductId" not in attrs and "SKU" not in attrs:
            raise serializers.ValidationError("请填写商品 SKU 或 ProductId。")
        return attrs


class EstpVirtualOrder(serializers.Serializer):
    warehouse_id = serializers.IntegerField(min_value=1, write_only=True)
    empty_package = serializers.BooleanField(default=False, write_only=True)
    CsrefNo = serializers.CharField(max_length=160)
    TrackingNo = serializers.CharField(max_length=160)
    PlatformStyle = serializers.IntegerField(min_value=0)
    StockId = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    CountryId = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    LabelType = serializers.CharField(required=False, max_length=160)
    ShippingProviderId = serializers.CharField(required=False, max_length=160)
    Packagenum = serializers.CharField(required=False, max_length=160)
    ConsigneeName = serializers.CharField(max_length=160)
    State = serializers.CharField(max_length=160)
    City = serializers.CharField(max_length=160)
    Address = serializers.CharField(max_length=512)
    Address2 = serializers.CharField(required=False, max_length=512)
    Email = serializers.EmailField()
    ShipperName = serializers.CharField(max_length=160)
    ShipperAddress = serializers.CharField(max_length=512)
    Zipcode = serializers.CharField(max_length=32)
    Phone = serializers.CharField(required=False, max_length=40)
    LabelUrl = serializers.URLField(max_length=2048)
    OrderItems = EstpOrderItem(many=True, required=False, allow_empty=False)

    def validate(self, attrs):
        if attrs.pop("empty_package"):
            attrs["OrderItems"] = [{"SKU": "A1", "ProductId": 99999999999999, "Quantity": 1}]
        elif "OrderItems" not in attrs:
            raise serializers.ValidationError({"OrderItems": "普通订单需要填写商品明细。"})
        return attrs


def _is_estp_warehouse(warehouse):
    platform = warehouse.service_platform
    resolved = integration_platform_key(
        platform_type=platform.platform_type,
        warehouse_connector_state=platform.warehouse_connector_state,
        warehouse_connector_key=platform.warehouse_connector_key,
        code=platform.code,
        name=platform.name,
    )
    # The shared resolver intentionally supports only established adapters;
    # ESTP is accepted here solely when explicitly selected in the platform row.
    return resolved == "estp_wms" or (
        platform.warehouse_connector_state == "selected"
        and str(platform.warehouse_connector_key or "").strip().lower() == "estp_wms"
    )


def estp_warehouses(user, permission_code="integrations.warehouse.view"):
    warehouses = WarehouseMaster.objects.filter(
        tenant_id=user.tenant_id, status="active", warehouse_type="third_party",
        service_platform__tenant_id=user.tenant_id, service_platform__status="active",
        service_platform__platform_type="warehouse_third_party",
        service_platform__warehouse_connector_state="selected",
        service_platform__warehouse_connector_key="estp_wms",
    ).select_related("service_platform")
    warehouse_ids = [
        warehouse.pk for warehouse in warehouses
        if _is_estp_warehouse(warehouse)
        and check_user_permission(user, permission_code)
        and bool(get_permission_data_scopes(user, permission_code))
        and integration_values_allowed(
            user, permission_code, platform="estp_wms", environment="production",
            regions=[warehouse.country_code] if getattr(warehouse, "country_code", None) else [],
            config_id=None, warehouse_id=warehouse.pk,
        )
    ]
    return warehouses.filter(pk__in=warehouse_ids)


@api_view(["GET"])
@permission_classes([IsWarehouseAuthorizationViewer])
def status(request):
    from django.conf import settings
    from rest_framework.exceptions import PermissionDenied
    from .estp_production import BASE_URL, approved_mapping, config_lifecycle_usable, production_config_usable
    from .estp_settings import _shared_config_scope_allowed, settings_queryset

    warehouses = list(estp_warehouses(request.user))
    config = settings_queryset(warehouses[0]).first() if warehouses else None
    if config and not _shared_config_scope_allowed(request.user, "integrations.config.view", config):
        config = None
    from .production_settings_extensions import effective_estp_contract
    contract_approved = effective_estp_contract()
    config_usable = production_config_usable(config)
    address_configured = bool(config and config.platform_config.get("base_url", "").lower() == BASE_URL.lower())
    token_configured = bool(config and config.credential_id)
    approved = 0
    if config_usable:
        for warehouse in warehouses:
            try:
                approved_mapping(warehouse, config)
            except PermissionDenied:
                continue
            approved += 1
    enabled = all(getattr(settings, name, False) is True for name in (
        "ESTP_PRODUCTION_ORDER_ENABLED", "WAREHOUSE_BUSINESS_API_ENABLED",
        "WAREHOUSE_BUSINESS_WRITE_ENABLED",
    ))
    return success_response({
        "provider": "estp_wms",
        "mode": "virtual",
        "admitted": bool(warehouses),
        "test_order_url": ESTP_TEST_CREATE_ORDER,
        "formal_base_url": BASE_URL,
        "formal_address_configured": address_configured,
        "token_configured": token_configured,
        "credential_usable": bool(config_lifecycle_usable(config)),
        "effective_estp_contract": bool(contract_approved),
        "bound_warehouse_count": len(warehouses),
        "approved_warehouse_count": approved,
        "production_order_enabled": bool(enabled and config_usable and contract_approved and approved),
        "external_requests_enabled": bool(enabled and config_usable and contract_approved and approved),
        "task_sync_enabled": False,
    })


@api_view(["POST"])
@permission_classes([IsWarehouseAuthorizationViewer])
def virtual_push(request):
    from .estp_settings import _shared_config_scope_allowed, settings_payload, settings_queryset

    serializer = EstpVirtualOrder(data=request.data)
    serializer.is_valid(raise_exception=True)
    payload = dict(serializer.validated_data)
    warehouse = get_scoped_object_or_404(estp_warehouses(request.user), pk=payload.pop("warehouse_id"))
    config = settings_queryset(warehouse).first()
    if config and not _shared_config_scope_allowed(request.user, "integrations.config.view", config):
        config = None
    return success_response({
        "mode": "virtual",
        "status": "simulated",
        "warehouse_code": warehouse.code,
        "external_request_sent": False,
        "method": "POST",
        "url": settings_payload(config)["base_url"] + "CreateOrder",
        "payload": payload,
    })
