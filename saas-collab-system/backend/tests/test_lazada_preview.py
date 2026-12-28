from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.lazada_flash.lazada_preview import preview


def run(ids, products):
    client = Mock()
    client._request.side_effect = [
        {"success": True, "data": {"id": 9, "sku_model_list": [
            {"item_id": 1, "sku_id": i} for i in ids]}},
        {"data": {"total_products": len(products), "products": products}},
    ]
    return preview(client, "9", SimpleNamespace(stock=5, discount_percent=5, version=1),
                   datetime(2026, 12, 18, tzinfo=timezone.utc))


def test_batch_preview():
    skus = [dict(SkuId=i, SellerSku=str(i), Available=5 if i < 292 else 4,
                 Status="active", special_price="10.10") for i in range(302)]
    result = run(range(302), [dict(item_id=1, status="Active", skus=skus)])
    assert result["eligible"] == 292
    assert result["rows"][0]["price"] == "9.60"
    assert sum(row["reason"] == "库存不足" for row in result["rows"]) == 10


def test_expired_missing_and_wrong_item():
    sku = dict(SkuId=1, SellerSku="A", Available=6, Status="active",
               special_price=20, special_to_time="2026-12-17")
    result = run([1, 2], [dict(item_id=1, status="Active", skus=[sku]),
                          dict(item_id=2, status="Active", skus=[dict(sku, SkuId=2)])])
    assert result["eligible"] == 0
    assert [r["reason"] for r in result["rows"]] == ["促销已结束", "未找到对应规格"]


def test_duplicate_or_empty_page():
    with pytest.raises(ValueError):
        run([1, 1], [])
    with pytest.raises(ValueError):
        run([1], [])


def test_preview_stock_drift_invalidates_draft():
    from unittest.mock import patch
    from rest_framework.exceptions import ValidationError
    from apps.lazada_flash import lazada_execution as bridge
    from apps.lazada_flash.lazada_preview import snapshot

    store = SimpleNamespace(code="PH", timezone="Asia/Manila")
    rule = SimpleNamespace(hours=[12], stock=5, discount_percent=5, version=1)
    result = {"rows": [dict(item_id="1", sku_id="11", seller_sku="A", promotion="10",
                            price="9.50", quantity=5, available=12, reason="")]}
    data = dict(source="9", start="2099-01-01 12:00:00", snapshot=snapshot(result))
    with patch.object(bridge, "rule_for", return_value=rule), patch.object(
            bridge, "scheduled_activities", return_value=[]), patch.object(bridge, "preview", return_value=result):
        assert bridge.plan(None, store, data, draft=True)["rows"][0]["available"] == 12
        result["rows"][0]["available"] = 11
        with pytest.raises(ValidationError):
            bridge.plan(None, store, data, draft=True)


def test_overview_preserves_paused_slots_and_removes_past_rows():
    from apps.lazada_flash.lazada_views import overview

    client = Mock()
    client._request.return_value = {"success": True, "data": {"data_list": [
        {"status": "FINISH", "id": 8, "period_end_time": "2026-12-20 12:00:00"},
        {"status": "FINISH", "id": 9, "period_end_time": "2026-12-21 12:00:00"}]}}
    rule = SimpleNamespace(stock=5, discount_percent=5, hours=[12], version=1)
    now = datetime(2026, 12, 23, 9)
    data = overview(client, rule, now, [
        (datetime(2026, 12, 22), now, "SUSPEND", "1"),
        (datetime(2026, 12, 23, 12), datetime(2026, 12, 23, 18), "SUSPEND", "2")])
    assert data["source"] == "9"
    assert [x["id"] for x in data["scheduled"]] == ["2"]


@pytest.mark.parametrize("state", ["NOT_START", "SUSPEND", "ONGOING", None])
def test_draft_requires_finished_source(state):
    client = Mock()
    client._request.return_value = {"success": True, "data": {"id": 9, "status": state}}
    with pytest.raises(ValueError):
        preview(client, "9", None, None, require_finished=True)
    client._request.assert_called_once_with("/rest/promotion/storeflashsale/get", {"id": "9"})


@pytest.mark.parametrize("code", ["ApiCallLimit", "1002"])
def test_retry_only_rejected_read_page(monkeypatch, code):
    from rest_framework.exceptions import ValidationError
    from apps.lazada_flash.lazada_preview import catalog

    monkeypatch.setattr("time.sleep", Mock())
    client = Mock()
    error = ValidationError("Lazada rejected the readonly request.")
    error.controlled_code = code
    first = dict(item_id=1, status="Active", skus=[])
    last = dict(item_id=2, status="Active", skus=[dict(SkuId=3)])
    client._request.side_effect = [
        {"data": {"total_products": 2, "products": [first]}}, error,
        {"data": {"total_products": 2, "products": [last]}},
    ]
    assert ("2", "3") in catalog(client, {("2", "3")})
    assert [c.args[1]["offset"] for c in client._request.call_args_list] == [0, 1, 1]


def test_stock_1002_stops_after_one_retry(monkeypatch):
    from rest_framework.exceptions import ValidationError
    from apps.lazada_flash.lazada_preview import catalog
    from apps.lazada_flash.lazada_views import FlashReadRejected

    sleep = Mock()
    monkeypatch.setattr("time.sleep", sleep)
    client = Mock()
    error = ValidationError("provider detail")
    error.controlled_code = "1002"
    client._request.side_effect = error
    with pytest.raises(FlashReadRejected, match="商品库存.*1002") as caught:
        catalog(client, {("2", "3")})
    assert client._request.call_count == 2
    sleep.assert_called_once_with(2)
    assert "provider detail" not in str(caught.value)


@pytest.mark.parametrize("code,count", [("InvalidAccessToken", 1), ("ApiCallLimit", 2), ("1002", 1), ("unknown", 1)])
def test_rejected_read_stops_before_task_creation(monkeypatch, code, count):
    from rest_framework.exceptions import ValidationError
    from apps.lazada_flash.lazada_views import scheduled_activities

    monkeypatch.setattr("time.sleep", Mock())
    client = Mock()
    error = ValidationError("Lazada rejected the readonly request.")
    error.controlled_code = code
    client._request.side_effect = error
    with pytest.raises(ValidationError, match="活动列表") as caught:
        list(scheduled_activities(client))
    assert client._request.call_count == count
    assert caught.value.status_code == 502
    assert caught.value.error_code == "LAZADA_FLASH_READ_REJECTED"
    assert "unknown" not in str(caught.value)


def test_stock_shared_interval_and_cooldown(monkeypatch):
    from rest_framework.exceptions import ValidationError
    from apps.lazada_flash.lazada_views import flash_read

    client = Mock()
    client.config.environment = "production"
    client.config.tenant_id = 1
    gate = Mock()
    gate.set.side_effect = [False, True, True, True]
    gate.pttl.return_value = 500
    monkeypatch.setattr("redis.Redis.from_url", Mock(return_value=gate))
    sleep = Mock()
    monkeypatch.setattr("time.sleep", sleep)
    error = ValidationError("limit")
    error.controlled_code = "ApiCallLimit"
    client._request.side_effect = [error, {}]
    assert flash_read(client, "/rest/products/get", {}) == {}
    assert [c.kwargs["px"] for c in gate.set.call_args_list] == [1100, 1100, 2000, 1100]
    assert [c.args[0] for c in sleep.call_args_list] == [0.5, 2]
    assert len({c.args[0] for c in gate.set.call_args_list}) == 1


def test_stock_page_size_fallback():
    from apps.lazada_flash.lazada_preview import catalog

    client = Mock()
    client._request.side_effect = [
        OSError("platform response exceeded the approved size limit"),
        {"data": {"total_products": 1, "products": [dict(item_id=2, status="Active", skus=[dict(SkuId=3)])]}},
    ]
    assert ("2", "3") in catalog(client, {("2", "3")})
    assert [(c.args[1]["limit"], c.args[1]["offset"]) for c in client._request.call_args_list] == [(20, 0), (10, 0)]


def test_catalog_preview_requires_opt_in_and_preserves_exclusions():
    rule = SimpleNamespace(stock=5, discount_percent=5, version=1)
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    client = Mock()
    history = {"success": True, "data": {"id": "123", "status": "FINISH"}}
    client._request.return_value = history
    with pytest.raises(ValueError):
        preview(client, "123", rule, now, require_finished=True)
    def product(i, qty):
        return dict(item_id=i, status="Active", skus=[dict(SkuId=i, SellerSku=str(i),
                    Available=qty, Status="active", special_price="219")])
    client._request.side_effect = [history, {"data": {"total_products": 2, "products": [product(2, 4)]}},
                                   {"data": {"total_products": 2, "products": [product(1, 5)]}}]
    result = preview(client, "123", rule, now, allow_catalog=True)
    assert result["source"] == "catalog" and result["eligible"] == 1
    assert result["rows"][0]["price"] == "208.05" and result["rows"][0]["quantity"] == 5
    assert result["rows"][1]["reason"]
    assert [c.args[1]["offset"] for c in client._request.call_args_list[-2:]] == [0, 1]
    assert client._request.call_args.args[1]["filter"] == "live"


def test_catalog_never_masks_a_rejected_history_read():
    client = Mock()
    client._request.return_value = {"success": False, "data": {}}
    with pytest.raises(ValueError):
        preview(client, "123", Mock(), datetime.now(timezone.utc), allow_catalog=True)
    client._request.assert_called_once()
    with pytest.raises(ValueError):
        preview(client, "catalog", Mock(), datetime.now(timezone.utc))
    client._request.assert_called_once()


def test_catalog_only_allows_single_preview():
    from apps.lazada_flash.batches import Hint
    data = dict(store_id=49, source="catalog", snapshot="a"*64, start="2026-12-28 18:00:00", run_count=1)
    assert Hint(data=data).is_valid()
    assert not Hint(data=dict(data, run_count=2)).is_valid()
