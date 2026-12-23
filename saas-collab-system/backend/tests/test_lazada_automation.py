from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.lazada_flash.automation import Policy, reserve_due
from apps.lazada_flash.lazada_execution import edit_rows
from apps.lazada_flash.models import LazadaAutomation


def test_no_duplicate_times():
    row = dict(day=None, time="08:00", enabled=True)
    fields = Policy(data=dict(schedules=[row, row], mode="disabled", recipients=[], fallback=[], version=0))
    assert not fields.is_valid() and "schedules" in fields.errors


@pytest.mark.django_db
def test_one_preview_per_shop_and_minute():
    config = LazadaAutomation.objects.create(
        store_id=2, tenant_id=1, operator_id=3, enabled=True,
        schedules=[dict(day=None, time="08:00", enabled=True)])
    with patch("apps.lazada_flash.automation.minute", return_value="2030-01-01 08:00"):
        assert reserve_due(2, 2) is None
        assert reserve_due(1, 2).pk == config.pk
        assert reserve_due(1, 2) is None
    with patch("apps.lazada_flash.automation.minute", return_value="2030-01-02 08:01"):
        assert reserve_due(1, 2) is None


def test_edit_rows_checks_identity_price_and_stock():
    row = dict(item_id="1", sku_id="2", available=6, promotion="10")
    change = dict(item_id="1", sku_id="2", price="9.50", quantity=5, limit=1)
    assert edit_rows([row], [change])[0]["sku_quantity"] == 5
    for invalid in [dict(price="10"), dict(price="NaN"), dict(quantity=7), dict(limit=6), dict(sku_id="3")]:
        with pytest.raises(ValidationError):
            edit_rows([row], [dict(change, **invalid)])

