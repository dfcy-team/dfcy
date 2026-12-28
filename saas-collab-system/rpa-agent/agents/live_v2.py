"""Create one empty PH slot. No activation, editing or automatic resubmission."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from time import sleep

from lazada_bindings import read_seller
from lazada_flash_browser import Seller, inspect_copy, read_rows, verify_slot
from lazada_flash_execution import contents


def check_rows(rows, actual, *, draft=False):
    wanted = {(r["item_id"], r["seller_sku"]): r for r in rows}
    if (not rows or len(wanted) != len(rows) or len(actual) != len(rows)
            or {tuple(r[:2]) for r in actual} != set(wanted)):
        raise ValueError("PAGE_CHANGED")
    for item, sku, promo, available, _, price, quantity in actual:
        r = wanted[item, sku]
        if (Decimal(promo) != Decimal(r["promotion"]) or int(available) != r["available"]
                or not 0 < r["sku_quantity"] <= int(available)
                or not 0 < Decimal(r["price"]) <= Decimal(promo)):
            raise ValueError("STALE_SNAPSHOT")
        if draft and (Decimal(price) != Decimal(r["price"]) or int(quantity) != r["sku_quantity"]):
            raise ValueError("PAGE_CHANGED")
    return wanted


def fill_draft(page, seller, rows, wanted):
    seller.select(wanted)
    table = page.locator("tr").filter(has_text="Seller SKU:")
    current = read_rows(page.locator("body"))
    check_rows(rows, current)
    for i, row in enumerate(current):
        expected = wanted[tuple(row[:2])]
        boxes = table.nth(i).locator("input")
        for index, key in ((1, "price"), (3, "sku_quantity")):
            field = boxes.nth(index)
            if Decimal(field.input_value().replace(",", "") or "0") != Decimal(expected[key]):
                field.fill(str(expected[key]))
                field.press("Tab")


def verify_created(query, start, end, rows):
    for delay in (0, 2, 3):
        if delay:
            sleep(delay)
        hits = query("lookup")["hits"]
        if hits == []:
            continue
        hit, = hits
        key = str(hit["id"])
        if hit["status"] != "NOT_START" or not key.isascii() or not key.isdigit():
            break
        detail = query("detail", key)
        if (str(detail["id"]) == key and detail["status"] == "NOT_START"
                and detail["period_start_time"] == str(start) and detail["period_end_time"] == str(end)
                and contents(detail["sku_model_list"]) == contents(rows)):
            return key
        break
    raise ValueError("RESULT_UNKNOWN")


def create_activity(page, job, step, query):
    snap = job["request"]["snapshot"]
    rows = snap["rows"]
    slot = snap["slot"]
    if slot["action"] != "ready" or slot["activity_ids"] != []:
        raise ValueError("STALE_SNAPSHOT")
    start = datetime.fromisoformat(slot["start"]).astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    end = start + timedelta(hours=6)
    actual = inspect_copy(page, snap, step)
    wanted = check_rows(rows, actual)
    step("CHECK_ITEMS")
    step("CHECK_STOCK")
    if query("lookup")["hits"] != []:
        raise ValueError("STALE_SNAPSHOT")
    seller = Seller(page, snap, None)
    fill_draft(page, seller, rows, wanted)
    identity = page.context.new_page()
    try:
        if read_seller(identity) != job["seller_ref"]:
            raise ValueError("SCOPE_CHANGED")
    finally:
        identity.close()
    page.bring_to_front()
    verify_slot(page, start, end)
    check_rows(rows, read_rows(page.locator("body")), draft=True)
    if query("lookup")["hits"] != []:
        raise ValueError("STALE_SNAPSHOT")
    step("BEFORE_SUBMIT")
    try:
        seller.submit()
    except TimeoutError:
        pass  # Only reconcile. The browser may already have sent the request.
    return verify_created(query, start, end, rows)
