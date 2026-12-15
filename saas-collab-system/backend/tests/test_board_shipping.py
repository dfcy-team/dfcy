from datetime import date
from apps.sales_management.board_shipping import shipment_counts
from apps.sales_management.display_currency import _merge_rows


def item(order=1, stamps=None):
    return {"order_id": order, "order__currency": "PHP", "order__store__timezone": "Asia/Manila", "snapshot": {"packages": stamps or []}}


def test_first_dispatch_local_day_and_duplicate_order():
    row = item(stamps=[{"status":7,"shipped_at_utc":"2026-11-15T17:00:00Z"},{"status":7,"shipped_at_utc":"2026-11-16T18:00:00Z"}])
    assert dict(shipment_counts([row,row],date(2026,11,16),date(2026,11,16))) == {("PHP","2026-11-16"):1}


def test_cancelled_missing_naive_invalid_dates_not_counted():
    rows=[item(stamps=[{"status":9,"shipped_at_utc":"2026-11-16T00:00:00Z"}]),item(2,[{"shipped_at_utc":"invalid"}]),item(3,[{"shipped_at_utc":"2026-11-16T00:00:00"}]),item(4)]
    assert not shipment_counts(rows,date(2026,11,10),date(2026,11,16))


def test_old_order_not_recounted_for_later_package():
    row=item(stamps=[{"shipped_at_utc":"2026-10-01T00:00:00Z"},{"shipped_at_utc":"2026-11-16T00:00:00Z"}])
    assert not shipment_counts([row],date(2026,11,10),date(2026,11,16))


def test_currency_merge_sums_observed_counts():
    rows=_merge_rows([[{"date":"2026-11-16","shipped_order_count":2}],[{"date":"2026-11-16","shipped_order_count":3}],[{"date":"2026-11-16","shipped_order_count":None}]],lambda row:row["date"])
    assert rows[0]["shipped_order_count"]==5


def test_bounded_shipments_skips_empty_window_and_keeps_partial_tail(monkeypatch):
    from types import SimpleNamespace
    from apps.sales_management.board_shipping import _bounded_shipments
    from django.db.models import Value

    monkeypatch.setattr("django.db.models.Exists", lambda query: Value(True))
    pages = []

    class Keys:
        def reverse(self):
            return self

        def first(self):
            return 20000

        def filter(self, pk__gt, pk__lte):
            return SimpleNamespace(first=lambda: pk__gt + 1 if pk__gt < pk__lte else None)

    class Rows:
        db = "default"
        def order_by(self, *args):
            return self

        def values_list(self, *args, **kwargs):
            return Keys()

        def filter(self, *args, **kwargs):
            self.bounds = kwargs
            return self

        def values(self, *args):
            lo, hi = self.bounds["pk__gt"], self.bounds["pk__lte"]
            pages.append((lo, hi))
            return [{"pk": n} for n in range(lo + 1, hi + 1) if 9000 <= n <= 10000 or n == 20000]

    orders = SimpleNamespace(filter=lambda **kwargs: None, order_by=lambda: SimpleNamespace(values_list=lambda *a, **kw: range(32769)))
    rows = _bounded_shipments(SimpleNamespace(objects=Rows()), orders)
    assert [row["pk"] for row in rows] == [*range(9000, 10001), 20000]
    assert pages == [(0, 8192), (8192, 16384), (9999, 16384), (16384, 20000)]

def test_small_shipment_scope_uses_only_unique_authorized_ids():
    from types import SimpleNamespace
    from apps.sales_management.board_shipping import _bounded_shipments

    class Lookups:
        db = "default"
        def filter(self, **kwargs):
            self.ids = kwargs["order_id__in"]
            assert len(self.ids) <= 1000
            return self

        def order_by(self):
            return self

        def values(self, *args):
            return [{"order_id": k} for k in self.ids]

    ids = list(range(32768))
    orders = SimpleNamespace(order_by=lambda: SimpleNamespace(values_list=lambda *a, **kw: ids))
    model = SimpleNamespace(objects=Lookups())
    assert [r["order_id"] for r in _bounded_shipments(model, orders)] == list(range(32768))
    ids[:] = [1, 3, 1]
    assert [r["order_id"] for r in _bounded_shipments(model, orders)] == [1, 3]
    ids.clear()
    assert not [r["order_id"] for r in _bounded_shipments(model, orders)]


def test_history_reuses_only_unchanged_authorized_pages(monkeypatch):
    from types import SimpleNamespace
    from apps.sales_management import board_shipping as ship
    from collections import OrderedDict

    monkeypatch.setattr(ship, "_HISTORY", OrderedDict())
    changes = []
    original = ship.shipment_counts

    def count(*args, **kwargs):
        changes.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(ship, "shipment_counts", count)
    order = SimpleNamespace(db="default", query=SimpleNamespace(sql_with_params=lambda: ("allowed", (1,))))
    row = dict(item(), pk=100, dispatch='{"status":7,"shipped_at_utc":"2026-11-15T17:00:00Z"}')
    other = dict(item(2), pk=101, dispatch='{"status":9,"shipped_at_utc":"2026-11-15T17:00:00Z"}')
    monkeypatch.setattr(ship, "_pages", lambda *args: iter([[row], [other]]))

    def totals(day=16):
        return ship._shipment_totals(None, order, date(2026, 11, day), date(2026, 11, day))

    assert sum(totals().values()) == 1
    assert not totals(15) and len(changes) == 2
    other["dispatch"] = row["dispatch"]
    assert sum(totals().values()) == 2 and len(changes) == 3
    row["dispatch"] = '[{"status":9,"shipped_at_utc":"2026-11-15T17:00:00Z"},{"status":7,"shipped_at_utc":"2026-11-16T18:00:00Z"}]'
    assert sum(totals().values()) == 1 and sum(totals(17).values()) == 1
    other["order__store__timezone"] = "UTC"
    assert not totals() and sum(totals(15).values()) == 1
    other["order__currency"] = "USD"
    assert totals(15) == {("USD", "2026-11-15"): 1}
    before = len(changes)
    order.query.sql_with_params = lambda: ("allowed", (2,))
    assert totals(15) and len(changes) == before + 2
    monkeypatch.setattr(ship, "_pages", lambda *args: iter([]))
    assert not totals(15)


def test_page_history_expiry_and_memory_bound(monkeypatch):
    from collections import OrderedDict
    from apps.sales_management import board_shipping as ship
    cache = OrderedDict()
    monkeypatch.setattr(ship, "_HISTORY", cache)
    monkeypatch.setattr(ship, "_LIMIT", 2)
    monkeypatch.setattr(ship, "monotonic", lambda: 0)
    row = dict(item(), pk=1, dispatch='{"status":7,"shipped_at_utc":"2026-11-15T17:00:00Z"}')
    for scope in (b"a", b"b", b"c"):
        assert ship._page_counts([row], scope)
    assert len(cache) == 2
    monkeypatch.setattr(ship, "monotonic", lambda: ship._TTL + 1)
    ship._page_counts([row], b"c")
    assert max(entry[0] for entry in cache.values()) == 2 * ship._TTL + 1


def test_empty_and_invalid_dispatch_evidence_is_not_a_zero_day():
    from apps.sales_management.board_shipping import _decode
    rows = [dict(item(i), pk=i, dispatch=value) for i, value in enumerate([
        '[]', 'null', '{"status":9,"shipped_at_utc":"2026-11-15T17:00:00Z"}',
        '[null,{"status":7,"shipped_at_utc":"bad"}]',
    ])]
    assert not shipment_counts(_decode(rows), date.min, date.max)
