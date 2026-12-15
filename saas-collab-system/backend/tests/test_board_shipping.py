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
            return range(pk__gt + 1, pk__lte + 1)

    class Rows:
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
        def filter(self, **kwargs):
            self.ids = kwargs["order_id__in"]
            assert len(self.ids) <= 1000
            return self

        def order_by(self):
            return self

        def values(self, *args):
            return self.ids

    ids = list(range(32768))
    orders = SimpleNamespace(order_by=lambda: SimpleNamespace(values_list=lambda *a, **kw: ids))
    model = SimpleNamespace(objects=Lookups())
    assert list(_bounded_shipments(model, orders)) == list(range(32768))
    ids[:] = [1, 3, 1]
    assert list(_bounded_shipments(model, orders)) == [1, 3]
    ids.clear()
    assert not list(_bounded_shipments(model, orders))
