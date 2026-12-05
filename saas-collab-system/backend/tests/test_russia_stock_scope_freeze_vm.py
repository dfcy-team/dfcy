from types import SimpleNamespace
import pytest
from rest_framework.exceptions import ValidationError
from apps.integrations.sync_services import _freeze_adapter_scope
from apps.integrations.sync_policy import resolve_job_scope


def job(platform="wildberries", **scope):
    return SimpleNamespace(resource_type="inventory_snapshot", integration_config=SimpleNamespace(platform=platform), sync_scope=scope)


def test_registered_platform_scope_survives_resolve_and_runtime_freeze():
    original = job(warehouse_id=42, wb_token_profile="service")
    resolved = resolve_job_scope(original)
    assert resolved == {"warehouse_id": 42, "wb_token_profile": "service"}
    assert _freeze_adapter_scope(resolved) == resolved
    original._frozen_sync_scope = {"warehouse_id": 43, "wb_token_profile": "personal"}
    assert resolve_job_scope(original)["warehouse_id"] == 43

@pytest.mark.parametrize("scope", [{}, {"warehouse_id": True}, {"warehouse_id": -1}, {"warehouse_id": 42, "wb_token_profile": "unknown"}])
def test_invalid_platform_scope_fails_closed(scope):
    with pytest.raises(ValidationError): resolve_job_scope(job(**scope))


def test_existing_tiktok_history_plan_keys_still_survive_freeze():
    scope = {"_tiktok_history_policy": "local_day_v1", "store_id": 7, "store_timezone": "Asia/Manila", "local_dates": ["2026-12-01"], "_frozen_adapter_plan": {"plan": "fixture"}}
    assert _freeze_adapter_scope(scope) == scope
