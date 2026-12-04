from decimal import Decimal

from rest_framework import serializers

from apps.commerce.models import InventorySnapshot, RefundReturn, RefundReturnItem, SalesOrder, SalesOrderItem
from apps.integrations.models import APIDataQualityCheck, SyncJob, SyncRun
from apps.reports.models import ReportExportRequest


def _decimal_4(value):
    return f"{Decimal(value or 0):.4f}"


def _store_data(store):
    return {
        "id": store.id,
        "code": store.code,
        "name": store.name,
        "region": store.country_code,
        "timezone": store.timezone,
    }


class SalesOrderLineSerializer(serializers.ModelSerializer):
    original_unit_price = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    sale_unit_price = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    discount_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    tax_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    internal_spu = serializers.SerializerMethodField()
    internal_sku = serializers.SerializerMethodField()
    reported_paid_price = serializers.SerializerMethodField()
    platform_item_identity = serializers.SerializerMethodField()
    platform_image_url = serializers.CharField(read_only=True, allow_blank=True, default="")

    class Meta:
        model = SalesOrderItem
        fields = (
            "id",
            "external_line_id",
            "platform_product_id",
            "platform_variant_id",
            "platform_image_url",
            "seller_sku",
            "internal_spu",
            "internal_sku",
            "item_name_snapshot",
            "variation_snapshot",
            "quantity",
            "original_unit_price",
            "sale_unit_price",
            "discount_amount",
            "tax_amount",
            "line_total_amount",
            "currency",
            "raw_line_status",
            "reported_paid_price",
            "platform_item_identity",
        )

    def get_internal_spu(self, obj):
        return obj.internal_spu.spu_code if obj.internal_spu_id else None

    def get_internal_sku(self, obj):
        return obj.internal_sku.sku_code if obj.internal_sku_id else None

    def get_reported_paid_price(self, obj):
        return (obj.source_details or {}).get('reported_paid_price')

    def get_platform_item_identity(self, obj):
        details = obj.source_details or {}
        return {key: details.get(key) for key in (
            'platform_item_sku', 'platform_model_sku', 'platform_order_item_id')}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        from apps.integrations.order_field_mapping import LINE_AMOUNTS
        for field in LINE_AMOUNTS:
            if field not in (instance.source_details or {}):
                data[field] = None
        observed = instance.source_details or {}
        if observed.get('api_price_unverified_zero'):
            data['sale_unit_price'] = None
            data['line_total_amount'] = None
        elif observed.get('reported_line_amount') is not None:
            data['line_total_amount'] = _decimal_4(observed['reported_line_amount'])
        elif instance.quantity == 1 and observed.get('reported_paid_price') is not None:
            data['line_total_amount'] = _decimal_4(observed['reported_paid_price'])
        elif instance.line_total_amount == 0 and 'sale_unit_price' not in observed:
            data['line_total_amount'] = None
        return data


class RefundReturnItemSerializer(serializers.ModelSerializer):
    sales_order_item_id = serializers.IntegerField(read_only=True)
    internal_sku = serializers.SerializerMethodField()
    amount_observations = serializers.SerializerMethodField()

    def get_amount_observations(self, obj):
        return {key: (obj.source_details or {}).get(key) for key in (
            'refund_amount_basis', 'reported_refund_amount', 'reported_item_price',
            'reported_amount_refunded', 'reported_quantity') if key in (obj.source_details or {})}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if (instance.source_details or {}).get('refund_amount_basis') == 'unverified':
            data['refund_amount'] = None
        return data
    platform_image_url = serializers.CharField(read_only=True, allow_blank=True, default="")

    class Meta:
        model = RefundReturnItem
        fields = (
            "id",
            "sales_order_item_id",
            "internal_sku",
            "external_return_item_id",
            "external_order_item_id",
            "platform_product_id",
            "platform_variant_id",
            "platform_image_url",
            "seller_sku",
            "item_name_snapshot",
            "quantity",
            "currency",
            "refund_amount",
            "amount_observations",
        )

    def get_internal_sku(self, obj):
        return obj.internal_sku.sku_code if obj.internal_sku_id else None


class SalesReturnSerializer(serializers.ModelSerializer):
    platform = serializers.CharField(source="platform.platform_type")
    store = serializers.SerializerMethodField()
    sales_order_id = serializers.IntegerField(read_only=True)
    external_order_id = serializers.SerializerMethodField()
    items = RefundReturnItemSerializer(many=True, read_only=True)
    platform_logistics = serializers.SerializerMethodField()

    def get_platform_logistics(self, obj):
        if obj.platform.platform_type != 'shopee' or not obj.sales_order_id:
            return None
        from apps.integrations.shopee_logistics import safe_snapshot
        snapshot = ((obj.sales_order.source_details or {}).get('platform_return_logistics') or {}).get(obj.external_return_id)
        return safe_snapshot(snapshot) if isinstance(snapshot, dict) else None

    class Meta:
        model = RefundReturn
        fields = (
            "id",
            "external_return_id",
            "external_refund_id",
            "sales_order_id",
            "external_order_id",
            "platform",
            "store",
            "case_type",
            "raw_status",
            "normalized_status",
            "arbitration_status",
            "reason_code",
            "requested_at_utc",
            "updated_at_utc",
            "completed_at_utc",
            "currency",
            "refund_amount",
            "refund_subtotal",
            "refund_shipping_fee",
            "refund_tax",
            "requires_physical_return",
            "is_partial_quantity_return",
            "is_refund_amount_adjusted",
            "items",
            "platform_logistics",
        )

    def get_store(self, obj):
        return _store_data(obj.store)

    def get_external_order_id(self, obj):
        return obj.sales_order.external_order_id if obj.sales_order_id else None


class SalesOrderSerializer(serializers.ModelSerializer):
    raw_status = serializers.CharField(allow_null=True, read_only=True)
    platform = serializers.CharField(source="platform.platform_type")
    store = serializers.SerializerMethodField()
    source_alias = serializers.SerializerMethodField()
    item_count = serializers.IntegerField(read_only=True)
    line_count = serializers.IntegerField(read_only=True)
    refund_summary = serializers.SerializerMethodField()

    def get_source_alias(self, obj):
        if obj.internal_sync_batch_id:
            return '内部同步 · ' + obj.internal_sync_batch.source.code
        return obj.authorization.account_alias if obj.authorization_id else None

    class Meta:
        model = SalesOrder
        fields = (
            "id",
            "external_order_id",
            "platform",
            "store",
            "source_alias",
            "raw_status",
            "normalized_status",
            "created_at_utc",
            "updated_at_utc",
            "currency",
            "order_total_amount",
            "item_count",
            "line_count",
            "refund_summary",
        )

    def get_store(self, obj):
        return _store_data(obj.store)

    def get_refund_summary(self, obj):
        refunds = list(obj.refund_returns.all())
        latest = max(refunds, key=lambda row: (row.updated_at_utc, row.id), default=None)
        return {
            "has_refund_return": bool(refunds),
            "case_count": len(refunds),
            "refund_amount": _decimal_4(sum((row.refund_amount for row in refunds if row.normalized_status == 'completed'), Decimal("0"))),
            "accepted_amount": _decimal_4(sum((row.refund_amount for row in refunds if row.normalized_status == 'accepted'), Decimal("0"))),
            "cancelled_amount": _decimal_4(sum((row.refund_amount for row in refunds if row.normalized_status in {'cancelled', 'canceled'}), Decimal("0"))),
            "latest_status": latest.normalized_status if latest else None,
            "is_partial_quantity_return": any(row.is_partial_quantity_return is True for row in refunds),
            "is_refund_amount_adjusted": any(row.is_refund_amount_adjusted is True for row in refunds),
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        from apps.integrations.order_field_mapping import ORDER_AMOUNTS
        for field in ORDER_AMOUNTS:
            if field in data and field not in (instance.source_details or {}):
                data[field] = None
        if 'raw_status' not in (instance.source_details or {}):
            data['raw_status'] = None
        if hasattr(instance, 'order_state'):
            from .order_status import state_label
            data['source_normalized_status'] = data['normalized_status']
            data['normalized_status'] = instance.order_state
            data['order_state'] = instance.order_state
            data['order_state_label'] = state_label(instance)
        return data


class SalesOrderDetailSerializer(SalesOrderSerializer):
    subtotal_amount = serializers.DecimalField(max_digits=20, decimal_places=4, read_only=True)
    seller_discount_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    platform_discount_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    shipping_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    tax_amount = serializers.DecimalField(max_digits=20, decimal_places=4, allow_null=True, read_only=True)
    items = SalesOrderLineSerializer(many=True, read_only=True)
    refund_returns = SalesReturnSerializer(many=True, read_only=True)
    order_observations = serializers.SerializerMethodField()

    class Meta(SalesOrderSerializer.Meta):
        fields = SalesOrderSerializer.Meta.fields + (
            "subtotal_amount",
            "seller_discount_amount",
            "platform_discount_amount",
            "tax_amount",
            "shipping_amount",
            "status_mapping_version",
            "paid_at_utc",
            "cancelled_at_utc",
            "completed_at_utc",
            "order_observations",
            "items",
            "refund_returns",
        )

    def get_order_observations(self, obj):
        keys = ('payment_method', 'shipping_carrier', 'packages', 'cancel_reason', 'recipient_summary',
                'shipping_amount_basis', 'actual_shipping_fee_confirmed', 'platform_pickup_at_utc',
                'ship_by_at_utc', 'booking_sn', 'fulfillment_flag', 'cancel_by', 'split_up', 'platform_logistics',
                'platform_shipped_at_utc', 'platform_delivered_at_utc', 'is_buyer_request_cancel')
        details = obj.source_details or {}
        result = {key: details.get(key) for key in keys}
        from apps.integrations.shopee_logistics import safe_snapshot
        result['platform_logistics'] = safe_snapshot(result['platform_logistics']) if isinstance(result['platform_logistics'], dict) else None
        returns = details.get('platform_return_logistics') or {}
        result['return_logistics_snapshots'] = [safe_snapshot(snapshot) for return_id, snapshot in returns.items()
            if isinstance(snapshot, dict) and snapshot.get('return_sn') == return_id] if isinstance(returns, dict) else []
        return result


class SalesOrderWorkspaceSerializer(SalesOrderDetailSerializer):
    class Meta(SalesOrderDetailSerializer.Meta):
        fields = tuple(field for field in SalesOrderDetailSerializer.Meta.fields if field != 'refund_returns')


class InventorySnapshotSerializer(serializers.ModelSerializer):
    internal_sku_id = serializers.IntegerField(read_only=True)
    warehouse_id = serializers.IntegerField()
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True)
    internal_sku = serializers.SerializerMethodField()
    product_name = serializers.SerializerMethodField()
    color_code = serializers.SerializerMethodField()
    specification = serializers.SerializerMethodField()
    risk = serializers.SerializerMethodField()
    risk_label = serializers.SerializerMethodField()

    class Meta:
        model = InventorySnapshot
        fields = (
            "id",
            "site_code",
            "warehouse_id",
            "warehouse_code",
            "warehouse_name",
            "internal_sku",
            "internal_sku_id",
            "product_name",
            "color_code",
            "specification",
            "source_sku",
            "platform_product_id",
            "platform_variant_id",
            "seller_sku",
            "on_hand_qty",
            "available_qty",
            "reserved_qty",
            "in_transit_qty",
            "pending_putaway_qty",
            "defective_qty",
            "snapshot_at_utc",
            "risk",
            "risk_label",
        )

    def get_internal_sku(self, obj):
        return obj.internal_sku.sku_code if obj.internal_sku_id else None

    def get_product_name(self, obj):
        if not obj.internal_sku_id:
            return ""
        return obj.internal_sku.product_name or obj.internal_sku.spu.product_name or ""

    def get_color_code(self, obj):
        return obj.internal_sku.color_code or "" if obj.internal_sku_id else ""

    def get_specification(self, obj):
        return obj.internal_sku.specification or "" if obj.internal_sku_id else ""

    def get_risk(self, obj):
        if obj.available_qty <= 0:
            return "out"
        if obj.reserved_qty > obj.available_qty:
            return "locked"
        if obj.available_qty <= 5:
            return "low"
        return "healthy"

    def get_risk_label(self, obj):
        return {"out": "缺货", "low": "低库存", "locked": "锁定偏高", "healthy": "正常"}[self.get_risk(obj)]


class DataQualityIssueSerializer(serializers.ModelSerializer):
    issue_type = serializers.CharField(source="check_type")
    severity = serializers.SerializerMethodField()
    platform = serializers.CharField(source="sync_log.task.platform")
    region = serializers.SerializerMethodField()
    store_id = serializers.SerializerMethodField()
    store_name = serializers.SerializerMethodField()
    store_code = serializers.SerializerMethodField()
    detected_at = serializers.DateTimeField(source="sync_log.finished_at")

    class Meta:
        model = APIDataQualityCheck
        fields = ("id", "issue_type", "severity", "status", "platform", "region", "store_id", "store_name", "store_code", "message", "detected_at")

    def get_severity(self, obj):
        return "high" if obj.status == APIDataQualityCheck.Status.FAILED else "medium"

    def get_region(self, obj):
        return ""

    def get_store_id(self, obj):
        config = obj.sync_log.task.config if isinstance(obj.sync_log.task.config, dict) else {}
        return str(config.get("store_id") or config.get("store_code") or "")

    def _store_config(self, obj):
        config = obj.sync_log.task.config
        return config if isinstance(config, dict) else {}

    def _store_identity(self, obj):
        config = self._store_config(obj)
        identities = self.context.get("store_identity_by_ref", {})
        store_id = str(config.get("store_id") or "").strip()
        if store_id.isascii() and store_id.isdecimal() and 0 < len(store_id) <= 18 and int(store_id) > 0:
            identity = identities.get(f"id:{int(store_id)}")
            if identity:
                return identity
        store_code = str(config.get("store_code") or "").strip()
        if store_code:
            identity = identities.get(f"code:{store_code}")
            if identity:
                return identity
        return {}

    def get_store_name(self, obj):
        return self._store_identity(obj).get("name") or "未关联门店"

    def get_store_code(self, obj):
        config = self._store_config(obj)
        identity = self._store_identity(obj)
        return identity.get("code") or str(config.get("store_code") or "").strip()


class SyncSourceSerializer(serializers.ModelSerializer):
    platform = serializers.CharField(source="integration_config.platform")
    region = serializers.SerializerMethodField()
    store_id = serializers.SerializerMethodField()
    resource = serializers.CharField(source="resource_type")
    run_status = serializers.SerializerMethodField()
    last_success_at = serializers.SerializerMethodField()
    last_run_at = serializers.DateTimeField()
    fetched_count = serializers.SerializerMethodField()
    sync_cursor = serializers.SerializerMethodField()
    error_summary = serializers.SerializerMethodField()

    class Meta:
        model = SyncJob
        fields = (
            "id", "platform", "region", "store_id", "resource", "run_status",
            "last_success_at", "last_run_at", "fetched_count", "sync_cursor", "error_summary",
        )

    def _alias_parts(self, obj):
        alias = obj.integration_config.account_alias or ""
        parts = alias.split(":")
        return parts[-2:] if alias.startswith("sqlite-import:") and len(parts) >= 2 else []

    def get_region(self, obj):
        parts = self._alias_parts(obj)
        return parts[0] if parts else ""

    def get_store_id(self, obj):
        parts = self._alias_parts(obj)
        return ":".join(parts) if parts else obj.integration_config.account_alias

    def get_run_status(self, obj):
        if hasattr(obj, "quality_latest_run_status"):
            return obj.quality_latest_run_status or obj.status
        run = obj.runs.order_by("-started_at", "-id").first()
        return run.status if run else obj.status

    def get_last_success_at(self, obj):
        if hasattr(obj, "quality_latest_success_at"):
            return obj.quality_latest_success_at
        run = obj.runs.filter(status=SyncRun.Status.SUCCESS).order_by("-finished_at").first()
        return run.finished_at if run else None

    def get_fetched_count(self, obj):
        if hasattr(obj, "quality_latest_run_fetched_count"):
            return obj.quality_latest_run_fetched_count or 0
        run = obj.runs.order_by("-started_at", "-id").first()
        return run.fetched_count if run else 0

    def get_sync_cursor(self, obj):
        if hasattr(obj, "quality_first_cursor_value"):
            return obj.quality_first_cursor_value or ""
        cursor = obj.cursors.order_by("cursor_key").first()
        return cursor.cursor_value if cursor else ""

    def get_error_summary(self, obj):
        if hasattr(obj, "quality_latest_run_status"):
            return obj.quality_latest_run_error_code if obj.quality_latest_run_status == SyncRun.Status.FAILED else ""
        run = obj.runs.order_by("-started_at", "-id").first()
        return run.error_code if run and run.status == SyncRun.Status.FAILED else ""


class SalesExportRequestSerializer(serializers.ModelSerializer):
    export_type = serializers.CharField(source="report_type")
    created_by = serializers.CharField(source="requested_by.username")
    status = serializers.CharField()
    record_count = serializers.IntegerField(source="row_count")
    created_at = serializers.DateTimeField(source="requested_at")
    completed_at = serializers.DateTimeField(source="finished_at")

    class Meta:
        model = ReportExportRequest
        fields = (
            "id", "export_type", "filters", "data_scope", "file_format", "file_sha256", "expires_at",
            "created_by", "status", "record_count", "created_at", "completed_at",
        )
