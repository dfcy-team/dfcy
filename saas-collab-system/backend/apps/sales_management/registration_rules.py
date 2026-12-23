"""Local registration calculations; no inventory, payment or platform effects."""
from datetime import date, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.utils.dateparse import parse_datetime

from rest_framework.exceptions import ValidationError


CURRENCY_DIGITS = {code: 2 for code in ("PHP", "CNY", "USD", "MYR", "THB", "SGD", "BRL", "HKD", "EUR", "TWD", "IDR")}
CURRENCY_DIGITS.update(JPY=0, VND=0, KRW=0)


def gcash_remark(reason, note):
    reason, note = str(reason or "").strip(), str(note or "").strip()
    if reason and note and reason != note:
        return f"原因：{reason}；用途：{note}"
    return reason or note


def gcash_payment_date(value):
    try:
        if isinstance(value, str) and len(value) == 10:
            result = date.fromisoformat(value).isoformat()
            if result == value:
                return result
        # Preserve compatibility with existing timezone-aware registration records.
        legacy = parse_datetime(value) if isinstance(value, str) else None
        if legacy and legacy.utcoffset() is not None:
            return legacy.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValidationError({"paid_at": "付款日期必须为有效的 YYYY-MM-DD 日期。"})


def decimal_value(value, field, *, positive=False):
    try:
        if isinstance(value, (bool, float)):
            raise ValueError()
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or (positive and result == 0) or result >= Decimal("1e16"):
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError({field: "请输入有效的非负十进制金额／汇率；汇率必须大于零。"}) from None


def money(value, currency, field):
    if currency not in CURRENCY_DIGITS:
        raise ValidationError({field: "该币种尚未登记金额精度，请先确认币种。"})
    amount = decimal_value(value, field)
    quantum = Decimal(1).scaleb(-CURRENCY_DIGITS[currency])
    if amount != amount.quantize(quantum):
        raise ValidationError({field: f"金额最多允许 {CURRENCY_DIGITS[currency]} 位小数。"})
    return amount.quantize(quantum)


def promotion_cost(data, currency):
    amount = money(data.get("order_amount"), currency, "order_amount")
    fee_currency = data.get("fee_currency", "")
    fee = money(data.get("fee_amount"), fee_currency, "fee_amount")
    if fee_currency == currency:
        rate = Decimal(1)
        if data.get("exchange_rate") not in (None, "", "1", 1):
            raise ValidationError({"exchange_rate": "同币种汇率必须为 1。"})
    else:
        rate = decimal_value(data.get("exchange_rate"), "exchange_rate", positive=True)
        if rate.as_tuple().exponent < -10:
            raise ValidationError({"exchange_rate": "汇率最多允许 10 位小数。"})
        if not data.get("rate_date") or not str(data.get("rate_source", "")).strip():
            raise ValidationError("跨币种必须填写汇率日期和来源。")
    cost = (amount + fee * rate).quantize(Decimal(1).scaleb(-CURRENCY_DIGITS[currency]), rounding=ROUND_HALF_UP)
    return {"currency": currency, "order_amount": str(amount), "fee_amount": str(fee),
            "fee_currency": fee_currency, "exchange_rate": str(rate), "cost": str(cost),
            "rate_date": data.get("rate_date", ""), "rate_source": data.get("rate_source", "")}


def expense_payload(order, item, rate, *, rate_source="批次手填"):
    defaults = {"PH": ("PHP", "7"), "TH": ("THB", "8")}
    currency, price = defaults.get(order.store.country_code, (None, None))
    if not currency or currency != order.currency or currency != order.store.currency:
        raise ValidationError(f"{order.external_order_id} 仅支持菲律宾 PHP 和泰国 THB，请核对店铺币种。")
    unit = money(item.get("unit_price", price), "CNY", "unit_price")
    empty = money(item.get("empty_fee", "1"), "CNY", "empty_fee")
    day = order.created_at_utc.astimezone(ZoneInfo(order.store.timezone)).date().isoformat()
    source = "buyer_paid_amount" if (order.source_details or {}).get("buyer_paid_amount") is not None else "order_total_amount"
    if source == "order_total_amount" and order.platform.platform_type not in ("shopee", "tiktok"):
        raise ValidationError(f"{order.external_order_id} 暂无可核实的买家实付金额。")
    paid = order.order_total_amount if source == "order_total_amount" else order.source_details[source]
    original = money(paid, currency, "order_amount")
    amount = money(item.get("order_amount", original), currency, "order_amount")
    if not amount:
        raise ValidationError({"order_amount": "登记实付须大于零。"})
    if not original or order.normalized_status == "cancelled":
        raise ValidationError(f"{order.external_order_id} 已取消或缺少有效实付金额。")
    return _expense_amounts(currency, amount, unit, empty, rate, day, rate_source, source, str(original))


def unlinked_expense(store, item, rate, number):
    currency, price = {"PH": ("PHP", "7"), "TH": ("THB", "8")}.get(store.country_code, (None, None))
    if not currency or store.currency != currency:
        raise ValidationError("请核对店铺国家及币种。")
    try:
        day = date.fromisoformat(item.get("expense_date") or "")
    except (ValueError, TypeError):
        raise ValidationError("未匹配订单须填写登记日期 YYYY-MM-DD。") from None
    amount = money(item.get("order_amount"), currency, "order_amount")
    unit = money(item.get("unit_price", price), "CNY", "unit_price")
    empty = money(item.get("empty_fee", "1"), "CNY", "empty_fee")
    if not (amount or unit or empty):
        raise ValidationError("登记支出须大于零。")
    data = _expense_amounts(currency, amount, unit, empty, rate, day.isoformat(), "登记汇率", "manual", None)
    return {**data, "unlinked_number": number}


def _expense_amounts(currency, amount, unit, empty, rate, day, rate_source, source, original):
    data = promotion_cost({"order_amount": amount, "fee_currency": "CNY", "fee_amount": unit + empty,
                           "exchange_rate": rate, "rate_date": day, "rate_source": rate_source}, currency)
    cny = (amount / Decimal(data["exchange_rate"]) + unit + empty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {**data, "expense_date": day, "unit_price": str(unit), "empty_fee": str(empty),
            "cost_cny": str(cny), "source_amount_field": source, "source_order_amount": original}


def expense_record(data):
    # Finance reads cost/currency directly. Keep local values for order screens.
    return {**data, "order_currency": data["currency"], "local_cost": data["cost"],
            "currency": "CNY", "cost": data["cost_cny"], "paid_at": data["expense_date"]}


def expense_display(data):
    if data.get("expense_date") and data.get("order_currency"):
        return {**data, "currency": data["order_currency"], "cost": data["local_cost"]}
    return data


def adjusted_lines(before, changes):
    """Apply only changed SKU quantities; keep the rest of the internal order."""
    quantities = {row["sku_id"]: row["quantity"] for row in before}
    if not isinstance(changes, list) or not changes or len(changes) > 200:
        raise ValidationError("请填写 1 至 200 条商品变化。")
    reductions, additions = {}, {}
    for row in changes:
        if not isinstance(row, dict) or row.get("action") not in {"replace", "add", "reduce"}:
            raise ValidationError("商品变化类型必须为替换、增加或减少。")
        if set(row) - {"action", "old_sku_id", "new_sku_id", "reduce_quantity", "add_quantity"}:
            raise ValidationError("商品变化包含未支持字段。")
        for field, qty_field, total in (("old_sku_id", "reduce_quantity", reductions), ("new_sku_id", "add_quantity", additions)):
            needed = row["action"] == "replace" or (row["action"] == "reduce" and field == "old_sku_id") or (row["action"] == "add" and field == "new_sku_id")
            if not needed:
                if row.get(field) or row.get(qty_field):
                    raise ValidationError("变化类型与商品字段不一致。")
                continue
            sku, quantity = row.get(field), row.get(qty_field)
            if type(sku) is not int or sku <= 0 or type(quantity) is not int or not 0 < quantity <= 1000000:
                raise ValidationError("商品和数量必须为正整数。")
            total[sku] = total.get(sku, 0) + quantity
    for sku, quantity in reductions.items():
        if quantity > quantities.get(sku, 0):
            raise ValidationError("减少数量超过当前待发货数量。")
        quantities[sku] -= quantity
    for sku, quantity in additions.items():
        quantities[sku] = quantities.get(sku, 0) + quantity
    if not any(quantities.values()):
        raise ValidationError("调整后必须至少保留一件商品。")
    if any(quantity > 1000000 for quantity in quantities.values()):
        raise ValidationError("单个商品数量超出登记上限。")
    return [{"sku_id": sku, "quantity": quantity} for sku, quantity in sorted(quantities.items()) if quantity]
