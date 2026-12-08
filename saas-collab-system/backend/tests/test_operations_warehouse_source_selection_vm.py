from datetime import datetime, timezone
from apps.commerce.operations_public_inventory import _warehouse_source_selection


def pointer(pk, source, warehouse, day):
    return dict(pk=pk, platform=source, warehouse_id=warehouse,
                completed_at=datetime(2026, 12, day, tzinfo=timezone.utc))


def test_newest_authorized_source_supersedes_older_source_without_double_stock():
    rows = [pointer(1, "jifeng_wms", 10, 1), pointer(2, "best_ecapi", 10, 2)]
    selected, captured = _warehouse_source_selection(rows, {"jifeng_wms": [10], "best_ecapi": [10]})
    assert selected == {"best_ecapi": [10]}
    assert [r["pk"] for r in captured] == [2]


def test_invisible_newer_source_cannot_hide_authorized_older_warehouse():
    rows = [pointer(1, "jifeng_wms", 10, 1), pointer(2, "best_ecapi", 10, 2)]
    selected, captured = _warehouse_source_selection(rows, {"jifeng_wms": [10]})
    assert selected == {"jifeng_wms": [10]}
    assert [r["pk"] for r in captured] == [1]


def test_selected_best_source_retains_its_partition_batches_only():
    rows = [pointer(1, "best_ecapi", 10, 1), pointer(2, "best_ecapi", 10, 2),
            pointer(3, "jifeng_wms", 10, 1), pointer(4, "jifeng_wms", 11, 3)]
    selected, captured = _warehouse_source_selection(rows, {"jifeng_wms": [10, 11], "best_ecapi": [10]})
    assert selected == {"jifeng_wms": [11], "best_ecapi": [10]}
    assert [r["pk"] for r in captured] == [1, 2, 4]


def test_no_observation_does_not_invent_an_empty_successful_batch():
    selected, captured = _warehouse_source_selection([], {"jifeng_wms": [10]})
    assert selected == {"jifeng_wms": [10]}
    assert captured == []
