"""Allowlisted Hualei document projection; source times have no asserted timezone."""
import hashlib
import json
from datetime import datetime, timedelta

from rest_framework.exceptions import ValidationError

INBOUND_RESOURCE = "warehouse_inbound_documents"
SHIPMENT_RESOURCE = "warehouse_platform_shipments"
DOCUMENT_RESOURCES = {INBOUND_RESOURCE, SHIPMENT_RESOURCE}
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def text(value, field, *, required=False, limit=160):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValidationError(f"华磊单据 {field} 格式无效。")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"华磊单据缺少 {field}。")
    return value


def quantity(value, field):
    if value is None:
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    if type(value) is not int or not 0 <= value <= 9223372036854775807:
        raise ValidationError(f"华磊单据 {field} 必须是非负整数或未提供。")
    return value


def document_scope(resource, scope, *, allow_incomplete=False):
    if resource not in DOCUMENT_RESOURCES or not isinstance(scope, dict):
        raise ValidationError("华磊单据查询范围无效。")
    allowed = {"order_numbers", "start_update_time", "end_update_time", "inbound_api_version"}
    if set(scope) - allowed:
        raise ValidationError("华磊单据查询包含不支持的参数。")
    numbers = scope.get("order_numbers", [])
    if (not isinstance(numbers, list) or len(numbers) > 50
            or any(not isinstance(n, str) for n in numbers)):
        raise ValidationError("单号须为最多50项的列表。")
    numbers = [text(n, "查询单号", required=True) for n in numbers]
    if len(numbers) != len(set(numbers)):
        raise ValidationError("查询单号不能重复。")
    result = {"order_numbers": numbers}
    if resource == SHIPMENT_RESOURCE:
        if set(scope) - {"order_numbers"}:
            raise ValidationError("平台发货仅支持按仓库单号或客户参考单号查询。")
        if not numbers and not allow_incomplete:
            raise ValidationError("待平台接口提供发货/补货单号，不能进行无单号查询。")
        return result
    version = scope.get("inbound_api_version", "new")
    if not isinstance(version, str) or version not in {"new", "legacy"}:
        raise ValidationError("入库查询版本只能为new或legacy。")
    result["inbound_api_version"] = version
    start, end = scope.get("start_update_time"), scope.get("end_update_time")
    if numbers:
        if start is not None or end is not None:
            raise ValidationError("按单号和按时间范围查询不能混用。")
        return result
    if start is None and end is None and allow_incomplete:
        return result
    try:
        begin = datetime.strptime(start, TIME_FORMAT)
        finish = datetime.strptime(end, TIME_FORMAT)
    except (TypeError, ValueError):
        raise ValidationError("请填写WMS服务器原始时间，格式YYYY-MM-DD HH:mm:ss；时区尚未确认。") from None
    if begin.strftime(TIME_FORMAT) != start or finish.strftime(TIME_FORMAT) != end:
        raise ValidationError("请使用完整的 YYYY-MM-DD HH:mm:ss 时间格式。")
    if not timedelta(0) < finish - begin <= timedelta(days=60):
        raise ValidationError("入库查询范围须大于0且不超过60天。")
    result.update(start_update_time=start, end_update_time=end)
    return result


def query_pages(resource, scope):
    scope = document_scope(resource, scope)
    if scope["order_numbers"]:
        # One reference per query makes the returned warehouse ID traceable to
        # a future platform reference without guessing batch-result alignment.
        return [{"lstOrderNo": [number]} for number in scope["order_numbers"]]
    start = datetime.strptime(scope["start_update_time"], TIME_FORMAT)
    end = datetime.strptime(scope["end_update_time"], TIME_FORMAT)
    result = []
    while start < end:
        finish = min(start + timedelta(days=1), end)
        result.append({"startUpdateTime": start.strftime(TIME_FORMAT), "endUpdateTime": finish.strftime(TIME_FORMAT)})
        start = finish
    return result


def cursor_index(cursor, resource, scope, warehouse_code, page_count):
    fingerprint = hashlib.sha256(json.dumps([resource, scope, warehouse_code], sort_keys=True).encode()).hexdigest()[:16]
    if not cursor:
        return 0, fingerprint
    parts = str(cursor).split(":")
    if len(parts) != 3 or parts[0] != "hualei-doc-v1" or parts[1] != fingerprint or not parts[2].isdigit():
        raise ValidationError("单据游标与当前查询范围不一致，请重新开始。")
    index = int(parts[2])
    if not 0 <= index < page_count:
        raise ValidationError("单据查询游标越界。")
    return index, fingerprint


def _line(item, box):
    if not isinstance(item, dict) or not isinstance(box, dict):
        raise ValidationError("华磊单据箱/SKU明细格式无效。")
    return {
        "source_sku": text(item.get("sku"), "SKU", required=True),
        "wms_sku": text(item.get("wmsSku"), "WMS SKU"),
        "customer_sku": text(item.get("custSku"), "自定义SKU"),
        "box_no": text(item.get("boxNo") or box.get("boxNo"), "箱号"),
        "customer_box_no": text(box.get("custBoxNo"), "客户箱号"),
        "quantity": quantity(item.get("qty"), "qty"),
        "received_quantity": quantity(item.get("receivedQty"), "receivedQty"),
    }


def parse_document(entry, resource, *, warehouse_code, partner_code, observed_at, query_reference_no=""):
    if not isinstance(entry, dict) or entry.get("success") is not True:
        raise ValidationError("华磊单据未查询成功；请核对单号和平台返回状态。")
    inbound = resource == INBOUND_RESOURCE
    order = entry.get("order") if inbound else entry
    if not isinstance(order, dict):
        raise ValidationError("华磊入库响应缺少订单对象。")
    if inbound and text(order.get("customerCode"), "客户代码", required=True, limit=64) != partner_code:
        raise ValidationError("华磊入库响应超出当前客户范围。")
    actual_warehouse = text(order.get("warehouseCode"), "仓库代码", required=True, limit=64)
    if actual_warehouse != warehouse_code:
        if inbound:
            return None  # This API has no warehouse filter; retain only authorized facts.
        raise ValidationError("平台发货单不属于当前授权仓库。")
    external_id = text(order.get("orderNo"), "仓库单号", required=True)
    # The documented FBA query may return only the canonical warehouse orderNo.
    # In that case association relies on the provider's one-reference lookup.
    # If a customer reference is echoed, reject an explicitly mismatching pair.
    if query_reference_no and order.get("referenceNo"):
        echoed = text(order["referenceNo"], "客户参考号")
        if query_reference_no not in {external_id, echoed}:
            raise ValidationError("返回单号与本次查询参考号不匹配。")
    lines = []
    boxes = entry.get("boxs", order.get("boxs")) if inbound else entry.get("boxes")
    flat = entry.get("items") if inbound else None
    if isinstance(boxes, list) and any(isinstance(box, dict) and "items" in box for box in boxes):
        for box in boxes:
            if not isinstance(box, dict) or not isinstance(box.get("items"), list):
                raise ValidationError("华磊箱内SKU明细缺失。")
            lines.extend(_line(item, box) for item in box["items"])
    elif isinstance(flat, list):
        lines = [_line(item, {}) for item in flat]
    elif boxes == [] or flat == []:
        lines = []
    else:
        raise ValidationError("华磊单据SKU明细格式不符合查询合同。")
    if len(lines) > 5000:
        raise ValidationError("华磊单据明细超出单据处理上限。")
    subtype = str(order.get("inStorageType", "")) if inbound else ""
    if inbound and subtype not in {"1", "2"}:
        raise ValidationError("华磊入库类型未知，不能猜测中转关系。")
    shipped = order.get("shipped") if not inbound else None
    if shipped is not None and type(shipped) is not bool:
        raise ValidationError("平台发货标记必须为布尔值。")
    status = order.get("statusCode", "")
    if type(status) is int:
        status = str(status)
    tracking = text(order.get("trackingNo"), "运单参考", limit=160)
    return {
        "provider": "hualei_wms", "partner_code": partner_code,
        "kind": "inbound" if inbound else "platform_shipment", "external_id": external_id,
        "reference_no": text(order.get("referenceNo"), "客户参考号"),
        "warehouse_code": actual_warehouse, "status_code": text(status, "状态代码", limit=40),
        "status_name": text(order.get("statusName"), "状态名称", limit=80),
        "inbound_type": subtype,
        "transfer_warehouse_code": text(order.get("transferWarehouseCode"), "中转仓代码", limit=64),
        "transfer_shipway_code": text(order.get("transferShipwayCode"), "中转运输方式", limit=80),
        "fba_warehouse_code": text(order.get("fbaWarehouseCode"), "平台仓代码", limit=80),
        "shipway_code": text(order.get("shipwayCode"), "运输方式", limit=80),
        "tracking_reference_masked": ("***" + tracking[-4:] if len(tracking) > 4 else "***") if tracking else "",
        "shipped": shipped, "created_time_raw": text(order.get("createTime"), "创建时间", limit=50),
        "updated_time_raw": text(order.get("updateTime"), "更新时间", limit=50),
        "finished_time_raw": text(order.get("onshelfFinishTime") if inbound else order.get("shipmentTime"), "完成/发货时间", limit=50),
        "query_reference_no": query_reference_no, "observed_at": observed_at,
        "coverage": "transfer_inbound_only" if subtype == "2" else "provider_document",
        "lines": lines,
    }
