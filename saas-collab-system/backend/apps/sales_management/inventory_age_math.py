"""Pure calculations for estimated inventory age and sell-through metrics."""

from datetime import date
from decimal import Decimal, InvalidOperation


def _business_date(value):
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ValueError("date must be a date or ISO date string")


def _number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def estimate_age(on_hand, receipts, as_of, warning_days=180):
    """Estimate ages by assigning stock to newest receipt batches first (FIFO)."""
    as_of = _business_date(as_of)
    if isinstance(warning_days, bool) or not isinstance(warning_days, int) or not 1 <= warning_days <= 36500:
        raise ValueError("warning_days must be an integer between 1 and 36500")
    issues = []
    if isinstance(on_hand, bool) or not isinstance(on_hand, int) or on_hand < 0:
        raise ValueError("on_hand must be a nonnegative integer")

    eligible = []
    for index, receipt in enumerate(receipts):
        batch = dict(receipt)
        units = batch.get("received_units")
        if isinstance(units, bool) or not isinstance(units, int) or units <= 0:
            issues.append({"inbound_id": batch.get("inbound_id"), "code": "invalid_received_units"})
            continue
        try:
            inbound_date = _business_date(batch.get("inbound_date"))
        except (TypeError, ValueError):
            issues.append({"inbound_id": batch.get("inbound_id"), "code": "invalid_inbound_date"})
            continue
        if inbound_date > as_of:
            issues.append({"inbound_id": batch.get("inbound_id"), "code": "future_inbound_date"})
            continue
        batch["age_days"] = (as_of - inbound_date).days
        eligible.append((inbound_date, index, batch))

    remaining_on_hand = on_hand
    matched = []
    # Newest receipts represent the most recently acquired units still on hand.
    for _, _, batch in sorted(eligible, key=lambda item: (item[0], item[1]), reverse=True):
        if remaining_on_hand <= 0:
            break
        if remaining_on_hand <= 0:
            break
        remaining = min(batch["received_units"], remaining_on_hand)
        batch["remaining_units"] = remaining
        matched.append(batch)
        remaining_on_hand -= remaining

    matched_units = on_hand - remaining_on_hand
    age_units = sum(batch["age_days"] * batch["remaining_units"] for batch in matched)
    average = round(age_units / matched_units, 2) if matched_units else None
    oldest = max((b["age_days"] for b in matched if b["remaining_units"]), default=None)
    over180 = sum(b["remaining_units"] for b in matched if b["age_days"] > warning_days)
    return {
        "status": "estimated" if remaining_on_hand == 0 else ("partial" if matched_units else "unknown"),
        "average_days": average,
        "oldest_days": oldest,
        "over180_units": over180,
        "unknown_units": remaining_on_hand,
        "matched_units": matched_units,
        "batches": matched,
        "issues": issues,
    }


def turnover_metrics(average_inventory, net_sales_units, days, covered_days, sales_complete=True):
    result = {
        "status": "insufficient_data", "days": None, "average_inventory": average_inventory,
        "net_sales_units": net_sales_units, "daily_sales": None,
        "covered_days": covered_days, "expected_days": days,
    }
    avg = _number(average_inventory)
    sales = _number(net_sales_units)
    period = _number(days)
    coverage = _number(covered_days)
    result["coverage_complete"] = bool(period is not None and coverage == period and period > 0)
    # Daily net sales are calculated from whatever mapped sales/refund data is
    # available. Inventory and coverage gates apply only to the turnover ratio.
    if sales is not None and period is not None and period > 0:
        result["daily_sales"] = round(float(sales / period), 2)
    if sales_complete and sales is not None and sales <= 0 and period is not None and period > 0:
        result['status']='no_sales'
        return result
    if (not sales_complete or avg is None or sales is None or period is None or coverage is None
            or period <= 0 or coverage <= 0 or avg < 0):
        return result
    if sales <= 0:
        result["status"] = "no_sales"
        return result
    daily = sales / period
    result.update(status="available" if result["coverage_complete"] else "partial", days=round(float(avg / daily), 2))
    return result


def forecast_metrics(available_inventory, windows, complete=True):
    normalized = dict(windows) if isinstance(windows, dict) else {}
    result = {
        "status": "insufficient_data", "days": None, "weighted_daily_sales": None,
        "available_inventory": available_inventory, "windows": normalized, "scope": "country",
    }
    if any(key not in normalized for key in ("7", "15", "30")):
        return result
    weights = {"7": Decimal("0.5"), "15": Decimal("0.3"), "30": Decimal("0.2")}
    units = {key: _number(normalized[key]) for key in weights}
    inventory = _number(available_inventory)
    if any(value is None for value in units.values()):
        return result
    weighted = sum((units[key] / Decimal(key)) * weights[key] for key in weights)
    result["weighted_daily_sales"] = round(float(weighted), 2)
    if not complete or inventory is None or inventory < 0:
        return result
    if weighted <= 0:
        result["status"] = "no_sales"
        return result
    result.update(status="available", days=round(float(inventory / weighted), 2))
    return result


def apply_warning_thresholds(row, age_warning_days=180, turnover_warning_days=90):
    """Project immutable cached batch evidence onto one request's configuration.

    Legacy over180_units stays the transport key; the threshold is explicit in
    warning_thresholds. Never mutate the shared report cache in-place.
    """
    from copy import deepcopy
    for value in (age_warning_days, turnover_warning_days):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 36500:
            raise ValueError("warning days must be an integer between 1 and 36500")
    result = deepcopy(row)
    age = result['age']
    age['over180_units'] = sum(
        b['remaining_units'] for b in age.get('batches', [])
        if b.get('age_days') is not None and b['age_days'] > age_warning_days
    )
    result['warning_thresholds'] = {'age_warning_days': age_warning_days,
                                    'turnover_warning_days': turnover_warning_days}
    return result
