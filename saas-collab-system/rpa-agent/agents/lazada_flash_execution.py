"""Single attempt for a prechecked slot."""
from decimal import Decimal


def contents(rows):
    result = {}
    for row in rows:
        key = str(row["item_id"]), str(row["sku_id"])
        if key in result:
            raise ValueError("duplicate SKU")
        result[key] = Decimal(str(row["price"])), Decimal(str(row["sku_quantity"]))
    if not result:
        raise ValueError("empty activity")
    return result


def execute(port, slot, rows, *, confirm_resume=False):
    expected = contents(rows)
    action = slot["action"]
    ids = slot["activity_ids"]
    if action not in ("ready", "check", "review") or len(ids) != int(action != "ready"):
        raise ValueError("ineligible slot")
    if action == "review" and not confirm_resume:
        raise ValueError("activation requires confirmation")
    if port.current_slot() != slot:
        raise ValueError("slot changed")
    target = ids[0] if ids else None
    rollback = action == "review"
    try:
        if rollback:
            port.activate(target)
            if port.detail(target)["status"] != "NOT_START":
                raise ValueError("activation unconfirmed")
        draft = port.prepare(target, slot, rows)
        if contents(draft) != expected:
            raise ValueError("draft mismatch")
        port.before_submit()
        rollback = target is not None
        try:
            port.submit()
        except TimeoutError:
            pass
        if target is None:
            target = port.identify_created()
            if not target:
                return "manual_required"
            rollback = False  # Never pause a newly inferred ID without an explicit receipt.
        actual = port.detail(target)
        if (str(actual["id"]) != str(target) or actual["status"] != "NOT_START"
                or actual["period_start_time"] != slot["start"] or actual["period_end_time"] != slot["end"]
                or contents(actual["sku_model_list"]) != expected):
            raise ValueError("submitted activity mismatch")
        return "verified"
    except Exception:
        if rollback:
            try:
                port.pause(target)
                state = port.detail(target)
                if (str(state["id"]) == str(target) and state["status"] == "SUSPEND"
                        and port.absent_from_active_lists(target)):
                    return "failed_suspended"
            except Exception:
                pass
        return "manual_required"
