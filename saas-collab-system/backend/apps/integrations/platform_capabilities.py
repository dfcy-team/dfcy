from dataclasses import dataclass

from django.core.exceptions import ValidationError


@dataclass(frozen=True)
class PlatformCapability:
    api_types: tuple[str, ...]
    authorization: str
    resources: dict[str, tuple[str, ...]]


CAPABILITY_REGISTRY = {
    'wildberries': PlatformCapability(api_types=("marketplace",), authorization="store_token",
        resources={"inventory_snapshot": ("live_readonly",)}),
    'ozon': PlatformCapability(api_types=("marketplace",), authorization="store_token", resources={"inventory_snapshot": ("live_readonly",)}),
    "hualei_wms": PlatformCapability(api_types=("inventory",), authorization="warehouse_signature", resources={
        "inventory_snapshot": ("live_readonly",),
        "warehouse_inbound_documents": ("live_readonly",),
        "warehouse_platform_shipments": ("live_readonly",),
    }),
    "best_ecapi": PlatformCapability(
        api_types=("inventory",), authorization="warehouse_signature",
        resources={"inventory_snapshot": ("live_readonly",), "inbound": ("live_readonly",),
                   "warehouse_order_lookup": ("live_readonly",)},
    ),
    "lazada": PlatformCapability(
        api_types=("marketplace",),
        authorization="oauth_store",
        resources={
            "platform_product": ("live_readonly",),
            "sales_order": ("live_readonly",),
            "refund_return": ("live_readonly",),
            "settlement_bill": ("live_readonly",),
        },
    ),
    "shopee": PlatformCapability(
        api_types=("marketplace", "advertising"),
        authorization="oauth_store",
        resources={
            "platform_product": ("live_readonly",),
            "sales_order": ("live_readonly",),
            "refund_return": ("live_readonly",),
            "settlement_bill": ("live_readonly",),
            "advertising_report": ("live_readonly",),
        },
    ),
    "tiktok": PlatformCapability(
        api_types=("marketplace", "advertising"),
        authorization="oauth_store",
        resources={
            "advertising_report": ("live_readonly",),
            "gmv_max_report": ("live_readonly",),
            "platform_product": ("live_readonly",),
            "sales_order": ("live_readonly",),
            "affiliate_order": ("live_readonly",),
            "creator_profile": ("live_readonly",),
            "video_metrics": ("live_readonly",),
            "refund_return": ("live_readonly",),
            "settlement_bill": ("live_readonly",),
        },
    ),
    "jifeng_wms": PlatformCapability(
        api_types=("inventory",),
        authorization="warehouse_token",
        resources={"inventory_snapshot": ("live_readonly",), "warehouse_order_lookup": ("live_readonly",), "inbound": ("live_readonly",)},
    ),
    "mock": PlatformCapability(
        api_types=("marketplace",),
        authorization="none",
        resources={"mock_record": ("mock",)},
    ),
}


def get_platform_capability(platform):
    key = str(platform or "").strip().lower()
    capability = CAPABILITY_REGISTRY.get(key)
    if capability is None:
        raise ValidationError("Unsupported platform capability.")
    return capability


def supports_resource(platform, resource_type, execution_mode):
    capability = CAPABILITY_REGISTRY.get(str(platform or "").strip().lower())
    if capability is None:
        return False
    return execution_mode in capability.resources.get(str(resource_type or ""), ())


def capability_payload(platform):
    capability = get_platform_capability(platform)
    return {
        "authorization": capability.authorization,
        "api_types": list(capability.api_types),
        "resources": {key: list(value) for key, value in capability.resources.items()},
    }
