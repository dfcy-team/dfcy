"""Read warehouse observations; count each order on its first actual dispatch day."""
from collections import Counter, OrderedDict
from datetime import date
from hashlib import sha256
import json
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from django.apps import apps
from django.db import connections
from django.db.models import Func, TextField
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
        except (ValueError, TypeError, KeyError, OSError):
            continue
        stamps = []
        snapshot = row.get("snapshot")
        packages = snapshot.get("packages") if isinstance(snapshot, dict) else None
        for package in packages if isinstance(packages, list) else ():
            if not isinstance(package, dict):
                continue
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
        try:
            day = min(stamps).astimezone(zone).date()
        except (OverflowError, ValueError):
            continue
        if start <= day <= end:
            counts[(row["order__currency"], day.isoformat())] += 1
    return counts


def attach_shipped_trend(authorized_orders, groups, start, end, empty_group):
    try:
        model = apps.get_model("sales_management", "OrderWarehouseLookup")
    except LookupError:
        return  # older installations have no warehouse collector yet
    counts = _shipment_totals(model, authorized_orders, start, end)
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


# Only cache immutable aggregates, never QuerySets, package data or user grants.
# Workers are short-lived. Eviction and process restart only affect hit rate.
_HISTORY = OrderedDict()
_LOCK = Lock()
_TTL = 600
_LIMIT = 512
_BATCH = 1000


class _Packages(Func):
    # The singleton path keeps line items, addresses and other payload out
    # of the Python process. Never zip wildcard paths: keys can be missing.
    template = (
        "CASE WHEN JSON_LENGTH(%(expressions)s, '$.packages') = 1 "
        "THEN JSON_OBJECT('status', JSON_EXTRACT(%(expressions)s, '$.packages[0].status'), "
        "'shipped_at_utc', JSON_EXTRACT(%(expressions)s, '$.packages[0].shipped_at_utc')) "
        "ELSE JSON_EXTRACT(%(expressions)s, '$.packages') END"
    )
    output_field = TextField()


def _page(query):
    fields = ("pk", "order_id", "order__currency", "order__store__timezone")
    if connections[query.db].vendor == "mysql" and not connections[query.db].mysql_is_mariadb:
        return list(query.values(*fields, dispatch=_Packages("snapshot"))[:_BATCH])
    return list(query.values(*fields, "snapshot")[:_BATCH])


def _decode(rows):
    for row in rows:
        if "dispatch" not in row:
            yield row
            continue
        packages = json.loads(row["dispatch"] or "[]")
        if isinstance(packages, dict):
            packages = [packages]
        yield {**row, "snapshot": {"packages": packages}}


def _page_counts(rows, scope):
    # Read current authorized membership and dispatch evidence on EVERY pass.
    # A late update, changed package status, reassignment or timezone edit
    # changes the digest, even if revision and snapshot_at were left untouched.
    fingerprint = sha256(scope)
    for row in rows:
        identity = (row["pk"], row["order_id"], row["order__currency"], row["order__store__timezone"])
        fingerprint.update(repr(identity).encode())
        evidence = row.get("dispatch")
        fingerprint.update((evidence if isinstance(evidence, str) else repr(row.get("snapshot"))).encode())
        fingerprint.update(b"\x00")
    key = fingerprint.digest()
    now = monotonic()
    with _LOCK:
        hit = _HISTORY.get(key)
        if hit and hit[0] > now:
            _HISTORY.move_to_end(key)
            return hit[1]
    counts = shipment_counts(_decode(rows), date.min, date.max, unique_orders=True)
    items = tuple(counts.items())
    if len(items) <= 64:
        with _LOCK:
            _HISTORY[key] = (now + _TTL, items)
            _HISTORY.move_to_end(key)
            while len(_HISTORY) > _LIMIT:
                _HISTORY.popitem(last=False)
    return items


def _shipment_totals(model, authorized_orders, start, end):
    from django.core.exceptions import EmptyResultSet
    try:
        scope = sha256(repr((authorized_orders.db, authorized_orders.query.sql_with_params())).encode()).digest()
    except EmptyResultSet:
        return Counter()
    counts = Counter()
    first, last = start.isoformat(), end.isoformat()
    for batch in _pages(model, authorized_orders):
        for key, count in _page_counts(batch, scope):
            if first <= key[1] <= last:
                counts[key] += count
        del batch
    return counts


def _bounded_shipments(model, authorized_orders):
    for page in _pages(model, authorized_orders):
        yield from _decode(page)
        del page


def _pages(model, authorized_orders):
    from django.db.models import Case, Exists, OuterRef, Value, When

    # Small authorized scopes use the unique order index. Probe one extra
    # key so the cap can never silently truncate the result.
    ids = list(authorized_orders.order_by().values_list("pk", flat=True)[:32769])
    if len(ids) <= 32768:
        ids = sorted(set(ids))
        for offset in range(0, len(ids), _BATCH):
            batch = _page(model.objects.filter(
                order_id__in=ids[offset:offset + _BATCH], snapshot__packages__0__isnull=False,
            ).order_by())
            if batch:
                batch.sort(key=lambda row: row["order_id"])
                yield batch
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
        # Seek to the next existing key; never OFFSET over 8192 rows or
        # iterate every integer across a sparse auto-increment gap.
        first = keys.filter(pk__gt=last, pk__lte=upper).first()
        if first is None:
            break
        last = first - 1
        stop = min(last + 8192, upper)
        while last < stop:
            batch = _page(source.filter(pk__gt=last, pk__lte=stop).order_by("pk"))
            if not batch:
                break
            last = batch[-1]["pk"]
            full = len(batch) == _BATCH
            yield batch
            del batch
            if not full:
                break
        last = stop
