"""Read warehouse observations; count each order on its first actual dispatch day."""
from collections import Counter
from zoneinfo import ZoneInfo
from django.apps import apps
from django.utils.dateparse import parse_datetime


def shipment_counts(rows, start, end, *, unique_orders=False):
    counts = Counter()
    seen = set()
    for row in rows:
        if not unique_orders and row["order_id"] in seen:
            continue
        if not unique_orders:
            seen.add(row["order_id"])
        try:
            zone = ZoneInfo(row["order__store__timezone"])
        except (ValueError, TypeError, KeyError):
            continue
        stamps = []
        for package in (row.get("snapshot") or {}).get("packages", []):
            if str(package.get("status")) == "9":  # cancelled warehouse package
                continue
            try:
                stamp = parse_datetime(package.get("shipped_at_utc") or "")
            except (ValueError, TypeError):
                continue
            if stamp and stamp.utcoffset() is not None:
                stamps.append(stamp)
        if not stamps:
            continue
        day = min(stamps).astimezone(zone).date()
        if start <= day <= end:
            counts[(row["order__currency"], day.isoformat())] += 1
    return counts


def attach_shipped_trend(authorized_orders, groups, start, end, empty_group):
    try:
        model = apps.get_model("sales_management", "OrderWarehouseLookup")
    except LookupError:
        return  # older installations have no warehouse collector yet
    counts = shipment_counts(_bounded_shipments(model, authorized_orders), start, end, unique_orders=True)
    for (currency, day), count in counts.items():
        group = groups.setdefault(currency, empty_group(currency))
        group["trend_granularity"] = "hour"
        trend = group.setdefault("recent_trend", [])
        row = next((row for row in trend if row["date"] == day), None)
        if row is None:
            row = {"date": day, "sales_amount": None, "order_count": None}
            trend.append(row)
        row["shipped_order_count"] = count
    for group in groups.values():
        rows = group.setdefault("recent_trend", [])
        for row in rows:
            row.setdefault("shipped_order_count", None)
        rows.sort(key=lambda row: row["date"])
        group["shipping_note"] = "已发货按仓库实际发货时间及店铺当地日期归集，同一订单按首次发货去重；仅统计已汇入记录，缺失不代表零发货。"

def _bounded_shipments(model, authorized_orders):
    from django.db.models import Case, Exists, OuterRef, Value, When

    # Small authorized scopes use the unique order index. Probe one extra
    # key so the cap can never silently truncate the result.
    ids = list(authorized_orders.order_by().values_list("pk", flat=True)[:32769])
    if len(ids) <= 32768:
        ids = list(dict.fromkeys(ids))
        for offset in range(0, len(ids), 1000):
            batch = list(model.objects.filter(
                order_id__in=ids[offset:offset + 1000], snapshot__packages__0__isnull=False,
            ).order_by().values(
                "pk", "order_id", "order__currency", "order__store__timezone", "snapshot"
            )[:1000])
            yield from batch
            del batch
        return
    del ids
    keys = model.objects.order_by("pk").values_list("pk", flat=True)
    upper = keys.reverse().first() or 0
    # CASE keeps MySQL from rewriting a correlated check as an order-first
    # semijoin and sorting the full authorized history on every page.
    allowed = Exists(authorized_orders.filter(pk=OuterRef("order_id")))
    source = model.objects.filter(
        Case(When(allowed, then=Value(True)), default=Value(False)),
        snapshot__packages__0__isnull=False,
    )
    last = 0
    while last < upper:
        # Select a boundary using only the primary index. Gaps and empty
        # authorized windows must never terminate the scan prematurely.
        edge = list(keys.filter(pk__gt=last, pk__lte=upper)[8191:8192])
        stop = edge[0] if edge else upper
        while last < stop:
            batch = list(source.filter(pk__gt=last, pk__lte=stop).order_by("pk").values(
                "pk", "order_id", "order__currency", "order__store__timezone", "snapshot"
            )[:1000])
            if not batch:
                break
            last = batch[-1]["pk"]
            full = len(batch) == 1000
            yield from batch
            del batch
            if not full:
                break
        last = stop
