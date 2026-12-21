from collections import defaultdict
from uuid import uuid4

from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.commerce.models import SalesOrder
from .registration_models import OrderRegistration
from .registration_rules import expense_payload
from .registration_services import audit, digest, require
from .scopes import filter_sales_queryset


@transaction.atomic
def promotion_expenses(user, data):
    require(user, "promotion", "create")
    if not isinstance(data, dict):
        raise ValidationError("登记内容格式无效。")
    rows, preview = data.get("orders"), data.get("preview")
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
    result = []
    for number, item in zip(numbers, rows):
        if len(matches[number]) != 1:
            raise ValidationError(f"{number} 未匹配到唯一的授权订单，请核对订单号。")
        order = matches[number][0]
        if order.pk in registered:
            raise ValidationError(f"{number} 已登记，请勿重复登记。")
        if result and result[0]["currency"] != order.currency:
            raise ValidationError("同一批次只能使用一种货币，请按币种分批登记。")
        payload = expense_payload(order, item, data.get("exchange_rate"))
        result.append(dict(payload, number=number, order_id=order.pk, store=order.store.name,
                           country=order.store.country_code, platform=order.platform.platform_type))
        if not preview:
            if any(item.get(key) != result[-1][key] for key in ("order_id", "order_amount", "currency", "expense_date")):
                raise ValidationError(f"{number} 订单信息已变更，请重新匹配。")
            row = OrderRegistration.objects.create(tenant=user.tenant, store=order.store, order=order,
                requested_by=user, kind="promotion", status="registered", batch_key=batch,
                idempotency_key=f"{batch}-{order.pk}", request_hash=digest(payload), payload=payload, snapshot=payload)
            audit(row, user, "register")
    return {"items": result}
