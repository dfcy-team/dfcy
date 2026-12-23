from collections import defaultdict
from uuid import uuid4

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from rest_framework.exceptions import ValidationError

from apps.commerce.models import SalesOrder
from apps.masterdata.models import StoreMaster
from .registration_models import OrderRegistration, RegistrationImportBatch
from .registration_rules import expense_payload, expense_record, unlinked_expense
from .registration_services import audit, digest, require, store_for
from .scopes import filter_sales_queryset


def pending_key(tenant_id, store_id, number):
    return digest(["promotion", tenant_id, store_id, number.casefold()])


def pending_expenses():
    return OrderRegistration.objects.filter(kind="promotion", order=None, status="registered",
                                            deleted_at=None, transaction_key__isnull=False)


@transaction.atomic
def bind_expense(order):
    key = pending_key(order.tenant_id, order.store_id, order.external_order_id)
    row = pending_expenses().select_for_update().filter(
        tenant_id=order.tenant_id, store_id=order.store_id, transaction_key=key).first()
    if not row or row.payload.get("unlinked_number") != order.external_order_id:
        return False
    if order.normalized_status == "cancelled" or order.currency != row.payload["order_currency"]:
        return False
    if OrderRegistration.objects.filter(order=order, kind="promotion", status="registered", deleted_at=None).exists():
        return False
    row.order = order
    row.transaction_key = None
    row.version += 1
    row.save(update_fields=["order", "transaction_key", "version", "updated_at"])
    audit(row, row.requested_by, "auto_bind_order", reason="系统按同店铺原始订单号关联")
    return True


@receiver(post_save, sender=SalesOrder)
def link_expense(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        bind_expense(instance)


def reconcile_expenses():
    groups = defaultdict(set)
    for tenant, store, payload in pending_expenses().values_list("tenant_id", "store_id", "payload").iterator():
        if payload.get("unlinked_number"):
            groups[tenant, store].add(payload["unlinked_number"])
    count = 0
    for (tenant, store), numbers in groups.items():
        orders = SalesOrder.objects.filter(tenant_id=tenant, store_id=store, external_order_id__in=numbers)
        for order in orders.iterator():
            count += int(bind_expense(order))
    return count


def unmatched_store(user, item, number, operation, preview, checked_stores):
    code = item.get("store_code") or item.get("store_hint")
    if not isinstance(code, str) or not code.strip():
        raise ValidationError("未匹配订单，请填写店铺编码、登记日期和实付。")
    code = code.strip()
    if code not in checked_stores:
        stores = StoreMaster.objects.filter(tenant=user.tenant, code=code).select_related("platform")
        if not preview:
            stores = stores.select_for_update()
        store = stores.first()
        if not store:
            raise ValidationError("店铺编码无效。")
        actions = ["create"]
        if operation:
            actions.append("import")
        if not preview:
            actions.append("edit")
        for action in actions:
            store_for(user, "promotion", action, store.pk)
        checked_stores[code] = store
    store = checked_stores[code]
    key = pending_key(user.tenant_id, store.pk, number)
    if OrderRegistration.objects.filter(transaction_key=key).exists():
        raise ValidationError("已登记，请勿重复登记。")
    return store, key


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
    if len({n.casefold() for n in numbers}) != len(numbers):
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
    missing = [n for n in numbers if len(matches[n]) != 1]
    conflicts = {n.casefold() for n in SalesOrder.objects.filter(
        tenant=user.tenant, external_order_id__in=missing).values_list("external_order_id", flat=True)}
    pending = set(OrderRegistration.objects.filter(transaction_key__in=[
        pending_key(user.tenant_id, order.store_id, order.external_order_id) for order in orders
    ]).values_list("transaction_key", flat=True))
    batch = uuid4().hex
    checked_stores = {}
    result, entries = [], []
    for number, item in zip(numbers, rows):
        line = item.get("line")
        if operation and (type(line) is not int or line < 1 or line > 1048576):
            raise ValidationError("Excel 行号无效。")
        order = matches[number][0] if len(matches[number]) == 1 else None
        key = None
        rate = item.get("exchange_rate") if operation else data.get("exchange_rate")
        try:
            if not order:
                if number.casefold() in conflicts:
                    raise ValidationError("订单匹配存在冲突，请重新核对。")
                store, key = unmatched_store(user, item, number, operation, preview, checked_stores)
                if operation and store.country_code != data["country"]:
                    raise ValidationError("店铺与所选国家不一致。")
                payload = unlinked_expense(store, item, rate, number)
            else:
                store = order.store
                if order.pk in registered or pending_key(user.tenant_id, store.pk, number) in pending:
                    raise ValidationError("已登记，请勿重复登记。")
                if operation and store.country_code != data["country"]:
                    raise ValidationError("订单与所选国家不一致。")
                if item.get("store_code") and item["store_code"] != store.code:
                    raise ValidationError("店铺编码与订单不一致。")
                payload = expense_payload(order, item, rate, rate_source="Excel 逐行登记" if operation else "批次手填")
            if not operation and result and result[0]["currency"] != payload["currency"]:
                raise ValidationError("同一批次只能使用一种货币，请按币种分批登记。")
        except ValidationError as exc:
            if not (operation and preview):
                raise
            detail = exc.detail
            message = next(iter(detail.values())) if isinstance(detail, dict) else detail
            result.append({"number": number, "line": line, "error": str(message[0] if isinstance(message, list) else message)})
            continue
        result.append(dict(payload, number=number, line=line, order_id=order.pk if order else None, store=store.name, store_code=store.code,
                           country=store.country_code, platform=store.platform.platform_type))
        if not preview:
            if any(item.get(key) != result[-1][key] for key in ("order_id", "source_order_amount", "currency", "expense_date")):
                raise ValidationError(f"{number} 订单信息已变更，请重新匹配。")
            payload = expense_record(payload)
            row = OrderRegistration.objects.create(tenant=user.tenant, store=store, order=order, transaction_key=key,
                requested_by=user, kind="promotion", status="registered", batch_key=batch,
                idempotency_key=f"{batch}-{len(result)}", request_hash=digest(payload), payload=payload, snapshot=payload)
            audit(row, user, "register")
            if operation:
                entries.append({"id": row.pk, "store_id": store.pk, "store_code": store.code,
                                "order_number": number, "rows": [line], "valid": True, "status": "created", "direct": True})
    if entries:
        file_name = data.get("file_name")
        if not isinstance(file_name, str) or not file_name.lower().endswith(".xlsx") or len(file_name) > 255:
            raise ValidationError("请提供有效的导入文件名。")
        RegistrationImportBatch.objects.create(tenant=user.tenant, imported_by=user, kind="promotion",
                                               file_name=file_name, file_hash=batch, results=entries)
    return {"preview": preview, "items": result}
