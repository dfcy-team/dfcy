"""Warehouse-scoped Hualei inventory observations; no derived physical totals."""
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .adapters import JifengInventoryAdapter
from .inventory_snapshot_contract import normalize_inventory_snapshot_record


class HualeiInventoryAdapter(JifengInventoryAdapter):
    def fetch_page(self, sync_job, cursor_value=None):
        if cursor_value:
            raise ValidationError("华磊库存接口不接受分页游标，请重新开始快照。")
        if not self.warehouse_authorization:
            raise ValidationError("华磊库存任务必须绑定具体仓库。")
        records = self._client().fetch_inventory()
        observed_at = timezone.now().isoformat()
        return {"records": [{**row, "_snapshot_at_utc": observed_at} for row in records],
                "next_cursor": "", "raw_responses": []}

    def normalize_record(self, record):
        auth = self.warehouse_authorization
        if not auth or record.get("warehouseCode") != auth.external_warehouse_code:
            raise ValidationError("库存记录不属于当前授权仓库。")
        fields = {"available_qty": "availableQty", "reserved_qty": "frozenQty",
                  "in_transit_qty": "onloadQty", "pending_putaway_qty": "onShelfQty"}
        payload = {"contract_version": "inventory_snapshot.v1", "site_code": auth.warehouse.country_code,
                   "warehouse_id": str(auth.warehouse_id), "source_sku": record["sku"],
                   "seller_sku": record.get("custSku") or record.get("originSku") or record["sku"],
                   "snapshot_at_utc": record["_snapshot_at_utc"], "provided_quantity_fields": list(fields)}
        for field, upstream in fields.items():
            value = record.get(upstream)
            if type(value) is not int or value < 0:
                raise ValidationError("华磊库存缺少有效的非负整数数量。")
            payload[field] = value
        # The contract carries placeholders but presence markers prevent an
        # unreported on-hand or defective count from becoming an observed zero.
        return normalize_inventory_snapshot_record(payload)
