import copy
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from apps.discounts.models import Attempt, Batch, Preview
from apps.discounts.preview_read import enqueue, preview_id
from apps.discounts.provider import DiscountAdapter
from apps.discounts.services import run_batch
from tests.test_discounts import shop, authorize, activity, item, request_for

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def fake_runtime():
    with patch('apps.discounts.preview_reuse.get_runtime_platform_config', return_value={'app_id': 'FAKE_APP'}):
        yield


@pytest.fixture
def completed(shop):
    user, store, _ = shop
    auth = authorize(user, store)
    config = auth.integration_config
    config.network_enabled = config.sync_read_enabled = True
    config.save(update_fields=['network_enabled', 'sync_read_enabled'])
    selected = activity(store)
    request = request_for(store, selected)
    with patch('apps.discounts.services.queue'):
        batch = enqueue(user, 'shopee', request, uuid.uuid4())
    metadata = {'external_id': selected.external_id, 'name': selected.name, 'kind': selected.kind,
                'status': selected.status, 'start': selected.start, 'end': selected.end,
                'product_level': selected.product_level}
    with patch.object(DiscountAdapter, 'detail_for_rules', return_value=(metadata, [item()])):
        run_batch(batch.pk)
    return user, store, selected, request, Preview.objects.get(pk=preview_id(batch.pk)), batch, config


def changed(request, **fields):
    result = copy.deepcopy(request)
    result['configs'][0].update(price='11', **fields)
    return result


def test_price_only_reuses_original_source_and_deadline_without_queue_or_platform(completed):
    user, _, _, request, old, _, _ = completed
    with patch('apps.discounts.services.queue') as queue, patch.object(DiscountAdapter, 'call') as platform:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    new = Preview.objects.get(pk=preview_id(batch.pk))
    assert batch.status == 'succeeded'
    assert new.targets[0]['after']['price'] == '11'
    assert new.targets[0]['before']['price'] == '20'
    assert new.expires_at == old.expires_at
    queue.assert_not_called()
    platform.assert_not_called()


def test_reuse_chain_does_not_extend_original_expiry(completed):
    user, _, _, request, old, _, _ = completed
    with patch('apps.discounts.services.queue'):
        first = enqueue(user, 'shopee', changed(request), uuid.uuid4())
        second = enqueue(user, 'shopee', changed(request, spec1=''), uuid.uuid4())
    assert Preview.objects.get(pk=preview_id(first.pk)).expires_at == old.expires_at
    assert Preview.objects.get(pk=preview_id(second.pk)).expires_at == old.expires_at


@pytest.mark.parametrize('fields', [{'spu': 'OTHER'}, {'spec1': 'black'}, {'spec2': 'L'}, {'activity_ids': []}])
def test_changed_scope_queues_a_new_read(completed, fields):
    user, _, _, request, _, _, _ = completed
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request, **fields), uuid.uuid4())
    assert batch.status == 'queued'
    assert not Preview.objects.filter(pk=preview_id(batch.pk)).exists()
    queue.assert_called_once()


def test_expired_source_queues_a_new_read(completed):
    user, _, _, request, old, _, _ = completed
    Preview.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


@pytest.mark.parametrize('status', ['queued', 'running', 'uncertain', 'succeeded', 'failed'])
def test_related_price_record_forces_a_new_read(completed, status):
    user, store, _, request, _, _, _ = completed
    writer = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='quick', request_id=uuid.uuid4(), status=status)
    Attempt.objects.create(batch=writer, store=store, status=status, target={'op': 'price'})
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_changed_authorization_identity_does_not_reuse(completed):
    user, _, _, request, _, _, config = completed
    config.platform_config = {**config.platform_config, 'partner_id': 'FAKE_NEW_APPLICATION'}
    config.save(update_fields=['platform_config'])
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_old_write_that_finishes_after_source_read_invalidates(completed):
    user, store, _, request, _, source, _ = completed
    writer = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='manage', request_id=uuid.uuid4(), status='succeeded')
    Batch.objects.filter(pk=writer.pk).update(created_at=source.created_at - timedelta(days=1))
    Attempt.objects.create(batch=writer, store=store, status='succeeded', target={'op': 'price'}, finished_at=timezone.now())
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_write_before_source_read_does_not_invalidate(completed):
    user, store, _, request, _, source, _ = completed
    past = source.created_at - timedelta(days=1)
    writer = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='quick', request_id=uuid.uuid4(), status='succeeded')
    Batch.objects.filter(pk=writer.pk).update(created_at=past)
    Attempt.objects.create(batch=writer, store=store, status='succeeded', target={'op': 'price'}, finished_at=past)
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'succeeded'
    queue.assert_not_called()


def test_expired_reuse_chain_never_resets_deadline(completed):
    user, _, _, request, old, _, _ = completed
    with patch('apps.discounts.services.queue'):
        reuse = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    Preview.objects.filter(pk__in=[old.pk, preview_id(reuse.pk)]).update(expires_at=timezone.now()-timedelta(seconds=1))
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_missing_source_identity_cannot_reuse_legacy_snapshot(completed):
    user, _, _, request, _, source, _ = completed
    row = source.attempts.get()
    row.target.pop('source_identity')
    row.save(update_fields=['target'])
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_activity_revision_change_invalidates_source(completed):
    user, _, selected, request, _, _, _ = completed
    selected.revision = 'changed'
    selected.save(update_fields=['revision'])
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_new_runtime_application_invalidates_source(completed):
    user, _, _, request, _, _, _ = completed
    with patch('apps.discounts.preview_reuse.get_runtime_platform_config', return_value={'app_id': 'FAKE_OTHER'}), patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_same_request_id_replays_one_read_only_result(completed):
    user, _, _, request, _, _, _ = completed
    request_id = uuid.uuid4()
    with patch('apps.discounts.services.queue') as queue:
        first = enqueue(user, 'shopee', changed(request), request_id)
        second = enqueue(user, 'shopee', changed(request), request_id)
    assert first.pk == second.pk and first.attempts.count() == 1
    queue.assert_not_called()


def test_tampered_source_fingerprint_cannot_reuse(completed):
    user, _, _, request, old, _, _ = completed
    old.targets[0]['before']['price'] = '99'
    old.save(update_fields=['targets'])
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_incoming_write_during_recalculation_prevents_reuse(completed):
    from apps.discounts.domain import quick_targets
    user, store, _, request, _, _, _ = completed
    def interrupted(*args, **kwargs):
        writer = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='quick', request_id=uuid.uuid4())
        Attempt.objects.create(batch=writer, store=store, target={'op': 'price'})
        return quick_targets(*args, **kwargs)
    with patch('apps.discounts.preview_reuse.quick_targets', side_effect=interrupted), patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_another_actor_cannot_reuse_private_source(completed):
    from apps.accounts.models import CustomUser
    user, _, _, request, _, _, _ = completed
    other = CustomUser.objects.create_user(username='other-reuse-actor', tenant=user.tenant, user_type='internal', is_superuser=True)
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(other, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'queued'
    queue.assert_called_once()


def test_recalculation_keeps_price_validation_and_does_not_write(completed):
    user, _, _, request, old, _, _ = completed
    invalid = changed(request)
    invalid['configs'][0]['price'] = '1000'
    with patch('apps.discounts.services.queue') as queue, patch.object(DiscountAdapter, 'write_prices') as write:
        batch = enqueue(user, 'shopee', invalid, uuid.uuid4())
    result = Preview.objects.get(pk=preview_id(batch.pk))
    assert result.targets[0]['status'] == 'blocked'
    assert result.expires_at == old.expires_at
    queue.assert_not_called()
    write.assert_not_called()


def test_recent_read_records_do_not_invalidate_a_price_only_recalculation(completed):
    user, store, _, request, _, _, _ = completed
    read = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='sync', request_id=uuid.uuid4(), status='succeeded')
    Attempt.objects.create(batch=read, store=store, status='succeeded', target={'op': 'sync'})
    with patch('apps.discounts.services.queue') as queue:
        batch = enqueue(user, 'shopee', changed(request), uuid.uuid4())
    assert batch.status == 'succeeded'
    queue.assert_not_called()
