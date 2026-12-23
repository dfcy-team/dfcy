from collections import defaultdict
from uuid import uuid4

from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.commerce.models import SalesOrder
from .registration_models import OrderRegistration, RegistrationImportBatch
from .registration_rules import expense_payload, expense_record
from .registration_services import audit, digest, require
from .scopes import filter_sales_queryset


@transaction.atomic
def promotion_expenses(user, data, *, operation=""):
    require(user, "promotion", "create")
    if not isinstance(data, dict):
        raise ValidationError("登记内容格式无效。")
    rows, preview = data.get("orders"), data.get("preview")
    if operation:
        require(user, "promotion", "import")
        preview = operation == "import-preview"
        if data.get("country") not in ("PH", "TH"):
            raise ValidationError("请先选择导入国家。")
    if type(preview) is not bool or not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValidationError("请提供预览标识及 1 至 500 个订单。")
    if not preview:
        require(user, "promotion", "edit")
    numbers = []
    for item in rows:
        number = item.get("number") if isinstance(item, dict) else None
        if not isinstance(number, str) or not number.strip() or len(number) > 191:
            raise ValidationError("订单号无效。")
        numbers.append(number.strip())
    if len(set(numbers)) != len(numbers):
        raise ValidationError("本批次存在重复订单号。")
    fields = {"store_ids": "store_id", "platforms": "platform__platform_type", "regions": "store__country_code"}
    orders = SalesOrder.objects.filter(tenant=user.tenant, external_order_id__in=numbers)
    orders = filter_sales_queryset(user, "sales_management.promotion.create", orders, fields)
    if operation:
        orders = filter_sales_queryset(user, "sales_management.promotion.import", orders, fields)
    if not preview:
        orders = filter_sales_queryset(user, "sales_management.promotion.edit", orders, fields).select_for_update()
    orders = orders.select_related("store", "platform").order_by("pk")
    matches = defaultdict(list)
    ids = []
    for order in orders:
        matches[order.external_order_id].append(order)
        ids.append(order.pk)
    existing = OrderRegistration.objects.filter(tenant=user.tenant, kind="promotion", order_id__in=ids,
                                                 status="registered", deleted_at__isnull=True)
    if not preview:
        existing = existing.select_for_update()
    registered = set(existing.values_list("order_id", flat=True))
    batch = uuid4().hex
    result, entries = [], []
    for number, item in zip(numbers, rows):
        line = item.get("line")
        if operation and (type(line) is not int or line < 1 or line > 1048576):
            raise ValidationError("Excel 行号无效。")
        order = matches[number][0] if len(matches[number]) == 1 else None
        problem = ""
        if not order:
            problem = "未匹配到唯一的授权订单，请核对订单号。"
        elif order.pk in registered:
            problem = "已登记，请勿重复登记。"
        elif operation and order.store.country_code != data["country"]:
            problem = "订单与所选国家不一致。"
        if problem:
            if operation and preview:
                result.append({"number": number, "line": line, "error": problem})
                continue
            raise ValidationError(f"{number} {problem}")
        if not operation and result and result[0]["currency"] != order.currency:
            raise ValidationError("同一批次只能使用一种货币，请按币种分批登记。")
        rate = item.get("exchange_rate") if operation else data.get("exchange_rate")
        try:
            payload = expense_payload(order, item, rate, rate_source="Excel 逐行登记" if operation else "批次手填")
        except ValidationError as exc:
            if not (operation and preview):
                raise
            detail = exc.detail
            message = next(iter(detail.values())) if isinstance(detail, dict) else detail
            result.append({"number": number, "line": line, "error": str(message[0] if isinstance(message, list) else message)})
            continue
        result.append(dict(payload, number=number, line=line, order_id=order.pk, store=order.store.name,
                           country=order.store.country_code, platform=order.platform.platform_type))
        if not preview:
            if any(item.get(key) != result[-1][key] for key in ("order_id", "source_order_amount", "currency", "expense_date")):
                raise ValidationError(f"{number} 订单信息已变更，请重新匹配。")
            payload = expense_record(payload)
            row = OrderRegistration.objects.create(tenant=user.tenant, store=order.store, order=order,
                requested_by=user, kind="promotion", status="registered", batch_key=batch,
                idempotency_key=f"{batch}-{order.pk}", request_hash=digest(payload), payload=payload, snapshot=payload)
            audit(row, user, "register")
            if operation:
                entries.append({"id": row.pk, "store_id": order.store_id, "store_code": order.store.code,
                                "order_number": number, "rows": [line], "valid": True, "status": "created", "direct": True})
    if entries:
        file_name = data.get("file_name")
        if not isinstance(file_name, str) or not file_name.lower().endswith(".xlsx") or len(file_name) > 255:
            raise ValidationError("请提供有效的导入文件名。")
        RegistrationImportBatch.objects.create(tenant=user.tenant, imported_by=user, kind="promotion",
                                               file_name=file_name, file_hash=batch, results=entries)
    return {"preview": preview, "items": result}
