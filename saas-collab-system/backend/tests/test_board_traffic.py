import sys
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from django.db import OperationalError
from apps.sales_management.board_declines import _product_traffic

@pytest.mark.parametrize("status",["available","unavailable","not_collected","error"])
def test_product_traffic(monkeypatch,status):
    user=object()
    fetch=Mock(return_value={"status":status,"metrics":[{"label":"点击人数","value":0},{"label":"点击下单率","value":"0.1234"},{"label":"曝光人数","value":None},{"label":"其他","value":12}]})
    if status=="error":
        fetch.side_effect=OperationalError()
    monkeypatch.setitem(sys.modules,"apps.sales_management.tiktok_product_evidence",SimpleNamespace(product_traffic_section=fetch))
    result=_product_traffic(user,{"date_from":"2026-12-11","date_to":"2026-12-11"},{"store_id":3,"product_id":"123"})
    fetch.assert_called_once_with(user,store_id=3,product_id="123",date_from="2026-12-11",date_to="2026-12-11")
    assert result==({"clicks":0,"rate":"0.1234"} if status=="available" else None)
pytestmark=pytest.mark.django_db


def test_product_traffic_exact_window_and_access():
    from datetime import date
    from tests.test_sales_realtime_board import _fixture, _grant
    from apps.influencers.models import TikTokProductPerformanceSnapshot
    from apps.sales_management.tiktok_product_evidence import READ_CODES

    user, tenant, _, store, _, _ = _fixture("tk-exact")
    TikTokProductPerformanceSnapshot.objects.create(
        tenant=tenant, store=store, product_id="123", window_start=date(2026, 12, 11),
        window_end=date(2026, 12, 12), metrics={"unique_clicks": 0, "unique_product_impressions": 20},
    )
    period = {"date_from": "2026-12-11", "date_to": "2026-12-11"}
    row = {"store_id": store.pk, "product_id": "123"}
    assert _product_traffic(user, period, row) is None
    for code in READ_CODES:
        _grant(user, code)
    user.refresh_from_db()
    assert _product_traffic(user, period, row) == {"reach": 20, "clicks": 0}
    assert _product_traffic(user, dict(period, date_to="2026-12-12"), row) is None
    assert _product_traffic(user, period, dict(row, product_id="456")) is None
