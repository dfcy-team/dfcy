"""Pure Decimal projections for receipt decisions and shipment balances."""
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0")
BASIS = "shipment_invoice_v1"


def _decimal(value, name, *, nonnegative=False):
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name} must be a finite decimal") from None
    if not result.is_finite() or (nonnegative and result < ZERO):
        raise ValueError(f"{name} must be a finite{ ' nonnegative' if nonnegative else ''} decimal")
    return result


def effective_delta(decision):
    snapshot = decision.source_snapshot or {}
    stored = _decimal(decision.payable_delta, "payable_delta")
    if snapshot.get("settlement_basis") == BASIS:
        return stored
    if snapshot.get("type") != "short" or (
        decision.option != "wrong_item_net_settlement"
        and not (decision.reverses_id and decision.reverses.option == "wrong_item_net_settlement")
    ):
        return stored
    amount = _decimal(snapshot.get("amount") or 0, "snapshot amount", nonnegative=True)
    return stored + (amount if decision.reverses_id else -amount)


def new_delta(row, option):
    """Preserve the legacy calculation unless a wrapper supplied a plan."""
    if option != "wrong_item_net_settlement":
        return ZERO
    if "planned_payable_delta" in row:
        return _decimal(row["planned_payable_delta"], "planned_payable_delta")
    if row["type"] == "short":
        return -_decimal(row["amount"], "amount", nonnegative=True)
    return _decimal(row.get("payable_increment", row.get("amount")), "payable increment", nonnegative=True)


def allocate_payable_plan(selected_rows, option, unselected_active):
    """Allocate bounded short/over receipt adjustments in stable numeric-key order."""
    rows = list(selected_rows)
    if option == "pending_review":
        return {row["key"]: ZERO for row in rows}
    if option != "wrong_item_net_settlement":
        return {row["key"]: ZERO for row in rows}

    active_short, active_over = {}, {}
    for active in unselected_active:
        line = active["shipment_line_id"]
        delta = _decimal(active["delta"], "active delta")
        bucket = active_short if delta < ZERO else active_over
        bucket[line] = bucket.get(line, ZERO) + abs(delta)

    grouped = {}
    result = {row["key"]: ZERO for row in rows}
    for row in rows:
        amount = _decimal(row["amount"], "amount", nonnegative=True)
        line = row.get("shipment_line_id")
        kind = row.get("type")
        if not line:
            if kind != "over" or not str(row["key"]).startswith("extra:"):
                raise ValueError("receipt row requires shipment_line_id")
            result[row["key"]] = min(amount, _decimal(row.get("payable_increment", row["amount"]), "payable increment", nonnegative=True))
            continue
        if kind not in ("short", "over"):
            continue
        short_cap = _decimal(row["line_short_capacity"], "line_short_capacity", nonnegative=True)
        over_cap = _decimal(row["line_over_capacity"], "line_over_capacity", nonnegative=True)
        state = grouped.setdefault(line, {"short": short_cap, "over": over_cap, "rows": []})
        if state["short"] != short_cap or state["over"] != over_cap:
            raise ValueError("shipment line capacities disagree")
        state["rows"].append((row, amount, kind))

    for line, state in grouped.items():
        short_left = state["short"] - active_short.get(line, ZERO)
        over_left = state["over"] - active_over.get(line, ZERO)
        if short_left < ZERO or over_left < ZERO:
            raise ValueError("select original decisions before replacing active adjustments")
        for row, amount, kind in sorted(state["rows"], key=lambda item: int(str(item[0]["key"]).split(":")[-1])):
            if kind == "short":
                value = min(amount, short_left)
                short_left -= value
                result[row["key"]] = -value
            else:
                value = min(amount, over_left)
                over_left -= value
                result[row["key"]] = value
    return result


def project_shipment_balance(invoice_base, previous_delta_total, adjustment_delta,
                             paid_amount, applied_amount, history_restore=0,
                             history_deduction=0):
    """Project each shipment independently, flooring due and remaining at zero."""
    if invoice_base is None:
        raise ValueError("invoice_base is required")
    base = _decimal(invoice_base, "invoice_base")
    previous = _decimal(previous_delta_total, "previous_delta_total")
    adjustment = _decimal(adjustment_delta, "adjustment_delta")
    paid = _decimal(paid_amount, "paid_amount")
    applied = _decimal(applied_amount, "applied_amount")
    restored = _decimal(history_restore, "history_restore")
    deduction = _decimal(history_deduction, "history_deduction")
    due_before = max(base + previous, ZERO)
    due_after = max(base + previous + adjustment, ZERO)
    paid_after = paid + restored - deduction
    remaining = max(due_after - paid_after - applied, ZERO)
    prepaid = max(paid_after + applied - due_after, ZERO)
    return {
        "due_before": due_before,
        "due_after": due_after,
        "paid_after": paid_after,
        "remaining": remaining,
        "prepaid": prepaid,
        "incremental_adjustment": due_after - due_before,
    }
