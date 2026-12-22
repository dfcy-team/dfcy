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
