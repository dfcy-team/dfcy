from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from apps.commerce.models import PlatformRegionalStock

from apps.common.responses import paginated_data, success_response
from apps.commerce.models import PlatformStockBatch
from apps.commerce.platform_stock import QUANTITY_FIELDS
from apps.permissions.api_permissions import DeclaredApplicationPermission
from .platform_stock_scopes import scoped_platform_stock
from .models import WarehouseMaster
from .views import positive_int


class RegionalStockSerializer(serializers.ModelSerializer):
    region_name = serializers.CharField(source="location.name")
    region_type = serializers.CharField(source="location.provider_location_type")

    class Meta:
        model = PlatformRegionalStock
        fields = ("id", "location_id", "region_name", "region_type", "source_sku", "internal_sku_id", *QUANTITY_FIELDS)


class PlatformWarehouseStockView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request, pk):
        warehouses = scoped_platform_stock(request.user, WarehouseMaster.objects.filter(tenant=request.user.tenant), warehouses=True)
        warehouse = get_object_or_404(warehouses, pk=pk, warehouse_type="platform")
        batch = PlatformStockBatch.objects.filter(tenant=request.user.tenant, warehouse=warehouse, is_published=True).order_by("-snapshot_at_utc", "-id").first()
        if batch is None:
            return success_response({"count": 0, "results": [], "totals": {}, "snapshot_at_utc": None})
        rows = scoped_platform_stock(request.user, batch.rows.select_related("location")).order_by("source_sku", "location_id")
        source_sku = request.query_params.get("source_sku", "").strip()
        if source_sku:
            rows = rows.filter(source_sku=source_sku)
        status = request.query_params.get("status", "").strip()
        if status:
            if status not in {"active", "inactive"}:
                raise ValidationError({"status": "Unsupported region status."})
            rows = rows.filter(location__status=status)
        coverage = rows.aggregate(row_count=Count("pk"), **{
            f"{field}_known": Count(field) for field in QUANTITY_FIELDS})
        totals = rows.aggregate(**{field: Sum(field, default=0) for field in QUANTITY_FIELDS})
        for field in QUANTITY_FIELDS:
            if coverage[f"{field}_known"] != coverage["row_count"]:
                totals[field] = None
        page = positive_int(request.query_params.get("page", 1), 1, maximum=100000)
        size = positive_int(request.query_params.get("page_size", 20), 20)
        # Use the existing paginated envelope while keeping totals independent of the page.
        data = paginated_data(request, rows, RegionalStockSerializer, page=page, page_size=size)
        data.update(totals=totals, quantity_coverage=coverage, snapshot_at_utc=batch.snapshot_at_utc, source_run_id=batch.source_run_id)
        return success_response(data)


class PlatformWarehouseStockOptionsView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        warehouses = WarehouseMaster.objects.filter(tenant=request.user.tenant,
            warehouse_type="platform", owner_store__isnull=False, status="active").select_related("owner_store").order_by("code", "id")
        warehouses = scoped_platform_stock(request.user, warehouses, warehouses=True)
        class WarehouseSerializer(serializers.ModelSerializer):
            owner_store_name = serializers.CharField(source="owner_store.name")
            class Meta:
                model = WarehouseMaster
                fields = ("id", "name", "code", "country_code", "owner_store_id", "owner_store_name", "warehouse_type")
        return success_response(paginated_data(request, warehouses, WarehouseSerializer,
            page=positive_int(request.query_params.get("page", 1), 1, maximum=100000),
            page_size=positive_int(request.query_params.get("page_size", 100), 100)))
