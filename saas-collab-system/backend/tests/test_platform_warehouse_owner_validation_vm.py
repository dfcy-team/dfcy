from types import SimpleNamespace
from unittest.mock import patch
import pytest
from rest_framework.exceptions import ValidationError
from apps.masterdata.serializers import WarehouseMasterSerializer, TenantOwnedSerializer

@pytest.mark.parametrize("kind,owner", [
    ("platform", None),
    ("platform", SimpleNamespace(tenant_id=2, country_code="RU")),
    ("platform", SimpleNamespace(tenant_id=1, country_code="PH")),
    ("third_party", SimpleNamespace(tenant_id=1, country_code="RU")),
])
def test_rejects_invalid_platform_owner_before_any_save(kind, owner):
    serializer = WarehouseMasterSerializer(context={"request": SimpleNamespace(user=SimpleNamespace(tenant_id=1))})
    with patch.object(TenantOwnedSerializer, "validate", side_effect=lambda attrs: attrs):
        with pytest.raises(ValidationError) as error:
            serializer.validate({"warehouse_type": kind, "country_code": "RU", "owner_store": owner})
    assert "owner_store_id" in error.value.detail


def test_owner_field_queryset_is_tenant_and_active_scoped():
    serializer = WarehouseMasterSerializer(context={"request": SimpleNamespace(user=SimpleNamespace(tenant_id=17))})
    query = str(serializer.fields["owner_store_id"].queryset.query)
    assert "tenant_id" in query and "17" in query and "status" in query
    assert serializer.fields["owner_store_name"].read_only
