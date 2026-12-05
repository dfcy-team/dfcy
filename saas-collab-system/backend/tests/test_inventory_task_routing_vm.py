import pytest
from config.celery import app


@pytest.mark.parametrize('task,queue', [
    ('commerce.publish_verified_inventory_batch', 'public-inventory-batches'),
    ('commerce.repair_verified_inventory_batches', 'public-inventory-batches'),
    ('sales_management.build_inventory_dashboard_core', 'public-inventory-batches'),
    ('inventory_notifications.dispatch', 'inventory-notifications'),
])
def test_inventory_tasks_resolve_to_their_declared_worker_queues(task, queue):
    resolved = app.amqp.router.route({}, task, args=(), kwargs={})
    assert resolved['queue'].name == queue
