from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, patch

import pytest
from django.db import close_old_connections, connection

from apps.common.exceptions import StateConflict
from apps.integrations import best_access
from apps.integrations.models import PlatformIntegrationConfig, WarehouseAuthorization
from apps.integrations.warehouse_authorization_service import revoke_warehouse_authorization
from tests import test_best_ecapi_integration as fixtures


@pytest.mark.django_db(transaction=True)
def test_concurrent_reconnect_creates_one_pending_binding_and_rejects_stale_save():
    if connection.vendor != "mysql":
        pytest.skip("MySQL locking and generated uniqueness column regression")
    fixture = fixtures.BestConfigurationTests()
    fixture.setUp()
    with patch.object(best_access, "check_user_permission", return_value=True), patch.object(best_access, "integration_values_allowed", return_value=True), patch("apps.integrations.credential_service.get_custody_backend", return_value=fixture.custody):
        old = best_access.save_access(actor=fixture.actor, warehouse=fixture.warehouse, data=fixture.payload)
        revoke_warehouse_authorization(actor=fixture.actor, authorization=old)
        payload = {**fixture.payload, "partner_key": "", "version": old.integration_config.config_version, "reconnect": True}
        barrier = Barrier(2)

        def save():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    best_access.save_access(actor=fixture.actor, warehouse=fixture.warehouse, data=payload)
                    return 200
                except StateConflict:
                    return 409
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: save(), range(2)))
    assert sorted(results) == [200, 409]
    assert WarehouseAuthorization.objects.filter(status="active", validation_status="pending").count() == 1
    assert WarehouseAuthorization.objects.filter(pk=old.pk, status="revoked").exists()
    assert PlatformIntegrationConfig.objects.count() == 1
    fixture.custody.rotate_secrets.assert_not_called()
