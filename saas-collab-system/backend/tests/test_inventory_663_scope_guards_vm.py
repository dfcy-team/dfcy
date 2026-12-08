from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from apps.sales_management import inventory_sailed_transit as transit
from apps.sales_management import inventory_spu_business as business


def test_mixed_cost_source_dates_are_normalized_without_relabeling_missing_dates():
    stamps = [transit._source_stamp(value) for value in [
        datetime(2026, 12, 1, tzinfo=timezone.utc), "2026-12-02T08:00:00+08:00",
        date(2026, 12, 3), "2026-12-04", datetime(2026, 12, 5),
    ]]
    assert max(stamps).isoformat() == "2026-12-05T00:00:00+00:00"
    assert transit._source_stamp(None) is None
    assert transit._source_stamp("invalid") is None


def test_partial_inventory_scope_cannot_read_whole_transit_allocations(monkeypatch):
    monkeypatch.setattr(transit, "_inventory_scope_is_all", lambda actor: False)
    result = transit.build_sailed_transit(SimpleNamespace(), {})
    assert result["status"] == "unavailable"
    assert result["reason"] == "transit_inventory_scope_allocation_unverified"
    assert result["by_currency"] == []


def test_partial_inventory_scope_keeps_visible_warning_count_without_whole_spu_requery(monkeypatch):
    monkeypatch.setattr(transit, "_inventory_scope_is_all", lambda actor: False)
    count = Mock(side_effect=AssertionError("unscoped warning query"))
    monkeypatch.setattr(business, "_attach_warning_counts", count)
    row = {"spu_id": 4, "shortage_sku_count": 1}
    items = [{"country_id": 1, "results": [row]}]
    business.attach_spu_business(SimpleNamespace(), items, [])
    assert row["shortage_sku_count"] == 1
    assert row["business_summary"]["status"] == "unknown"
    assert row["business_summary"]["reason"] == "whole_spu_inventory_scope_unverified"
    count.assert_not_called()
