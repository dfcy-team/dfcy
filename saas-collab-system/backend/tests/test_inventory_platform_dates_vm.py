import pytest
from rest_framework.exceptions import ValidationError

from apps.commerce.models import InventorySnapshot
from apps.sales_management.inventory_dashboard_dimensions import platform_operations
from tests.test_sales_management import create_scope, user_for


@pytest.mark.django_db
def test_end_date_only_defaults_start_after_parsing_date():
    tenant, _, _, _ = create_scope("platform-end-date")
    actor = user_for(tenant, "platform-end-date")
    result = platform_operations(tenant.pk, InventorySnapshot.objects.none(),
                                 end="2026-12-04", actor=actor)
    assert result["start"] == "2026-11-05"
    assert result["end"] == "2026-12-04"


@pytest.mark.parametrize("end", ["invalid", "2026-13-04"])
def test_invalid_end_date_returns_validation_error(end):
    from types import SimpleNamespace
    with pytest.raises(ValidationError):
        platform_operations(1, None, end=end, actor=SimpleNamespace(tenant_id=1))
