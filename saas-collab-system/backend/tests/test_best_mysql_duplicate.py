import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connection
from apps.integrations import best_access
from apps.integrations.warehouse_authorization_service import revoke_warehouse_authorization
from tests import test_best_ecapi_integration as fixtures


@pytest.mark.django_db
def test_original_reconnect_path_hits_mysql_1062_unique_constraint():
    if connection.vendor != "mysql":
        pytest.skip("MySQL-specific original-path reproduction")
    path = Path(__file__).with_name("best_access_original.py")
    spec = importlib.util.spec_from_file_location("apps.integrations.best_access_original", path)
    original = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(original)
    fixture = fixtures.BestConfigurationTests()
    fixture.setUp()
    with patch.object(best_access,"check_user_permission",return_value=True), patch.object(best_access,"integration_values_allowed",return_value=True), patch("apps.integrations.credential_service.get_custody_backend", return_value=fixture.custody):
        old = best_access.save_access(actor=fixture.actor, warehouse=fixture.warehouse, data=fixture.payload)
        revoke_warehouse_authorization(actor=fixture.actor, authorization=old)
        with pytest.raises(IntegrityError) as caught:
            original.save_access(actor=fixture.actor, warehouse=fixture.warehouse, data=fixture.payload)
    assert caught.value.args[0] == 1062
