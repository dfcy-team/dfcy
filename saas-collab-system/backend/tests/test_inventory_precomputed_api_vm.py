from unittest.mock import patch
import pytest
from django.test import override_settings
from rest_framework.exceptions import ValidationError
from apps.sales_management.inventory_dashboard_precomputed_api import validate_query, resolve_scope
from apps.sales_management.inventory_dashboard_precompute_tasks import build_inventory_dashboard_core

@pytest.mark.parametrize("params", [{"include_virtual": "maybe"}, {"warehouse_id": "-1"}, {"start_date": "2026-01-01", "end_date": "2026-03-01"}, {"site_code": "PH", "country": "TH"}, {"result_id": "old", "force_refresh": "true"}])
def test_invalid_query_rejected(params):
    with pytest.raises(ValidationError): validate_query(params)


def test_resolve_only_uses_pre_authorized_metadata():
    spec = resolve_scope(1, {"site_code": "PH"}, [{"id": 10, "country_code": "PH"}, {"id": 20, "country_code": "TH"}])
    assert spec["warehouse_ids"] == [10]
    assert spec["site_code"] == "PH"

@override_settings(INVENTORY_DASHBOARD_PRECOMPUTE_ENABLED=False)
def test_disabled_task_does_not_build_or_read_source():
    with patch("apps.sales_management.inventory_dashboard_precompute_tasks.build_core") as build:
        assert build_inventory_dashboard_core(1, "jifeng_wms", [10], "a" * 64, actor_id=4) == {"status": "disabled"}
        build.assert_not_called()
