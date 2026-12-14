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
