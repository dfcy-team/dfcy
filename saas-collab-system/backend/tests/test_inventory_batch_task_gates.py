from unittest.mock import patch
from django.test import override_settings
from apps.commerce import inventory_batch_tasks as tasks

@override_settings(INVENTORY_PUBLIC_BATCH_BUILD_ENABLED=False)
def test_disabled_build_never_creates_attempt_or_reads_run():
    with patch.object(tasks, "Attempt") as attempt, patch.object(tasks, "publish_complete_run") as publish:
        assert tasks.publish_verified_inventory_batch(1, 2, 3) == {"status": "disabled"}
        attempt.objects.create.assert_not_called()
        publish.assert_not_called()
        assert tasks.enqueue_after_complete_run(None) is False

@override_settings(INVENTORY_PUBLIC_BATCH_REPAIR_ENABLED=False)
def test_disabled_repair_does_not_enqueue():
    with patch.object(tasks.publish_verified_inventory_batch, "delay") as enqueue:
        assert tasks.repair_verified_inventory_batches() == {"status": "disabled"}
        enqueue.assert_not_called()

@override_settings(INVENTORY_PUBLIC_BATCH_REPAIR_ENABLED=True, INVENTORY_PUBLIC_BATCH_REPAIR_TENANT_IDS=[])
def test_repair_requires_explicit_tenant_scope():
    assert tasks.repair_verified_inventory_batches() == {"status": "tenant_scope_required"}
