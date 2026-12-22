from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.sales_management import aftersales as a, aftersales_api as api, tasks
from tests.test_order_aftersales import case_data, receipt

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('lookup', ['matched', 'not_found', 'incomplete'])
def test_due_requires_review(case_data, lookup):
    _, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=15)
    case.due_at = a.calendar_deadline(case.pending_since)
    case.lookup_state = lookup
    case.last_checked_at = case.due_at
    case.save()
    a.refresh_case(case, now=case.due_at)
    assert case.return_status == 'review'
    assert case.timed_out_at is not None
    a.record_lookup(case.pk, 'matched')
    case.refresh_from_db()
    assert case.return_status == 'review'


def test_dispatch_and_detail(case_data):
    _, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=15)
    case.due_at = a.calendar_deadline(case.pending_since)
    case.lookup_state = 'matched'
    case.last_checked_at = timezone.now()
    case.save()
    assert api.case_data(case)['return_status'] == 'review'
    tasks.dispatch_aftersales_sync.run()
    a.record_lookup(case.pk, 'not_found')
    case.refresh_from_db()
    assert case.return_status == 'review'


@pytest.mark.parametrize('decision', ['lost', 'waived'])
def test_partial_receipt_preserves_decision(case_data, decision):
    user, warehouse, order, case = case_data
    case.resolution = decision
    case.save()
    with patch.dict('sys.modules', {'apps.finance.warehouse_cost_posting': Mock()}):
        a.ingest_receipt(user, warehouse, receipt(order, warehouse))
    case.refresh_from_db()
    assert case.resolution == decision
    assert case.return_status == 'review'


def test_legacy_rebase(case_data):
    _, _, _, case = case_data
    case.pending_since = timezone.datetime.fromisoformat('2026-01-31T00:00:00+00:00')
    case.due_at = case.pending_since + timedelta(days=59)
    case.save()
    assert a.reconcile_legacy_case(case.pk, case.tenant_id)
    case.refresh_from_db()
    assert case.due_at == a.calendar_deadline(case.pending_since)
    assert case.return_status == 'review'


@pytest.mark.parametrize('decision, expected', [('lost', 'failed'), ('waived', 'waived'), ('extend', 'pending')])
def test_timeout_review_action(case_data, decision, expected):
    user, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=15)
    case.due_at = a.calendar_deadline(case.pending_since)
    case.lookup_state = 'matched'
    case.last_checked_at = timezone.now()
    case.save()
    a.refresh_case(case)
    request = Mock(user=user, data={'expected_version': case.version, 'decision': decision,
                                    'reason': 'checked evidence', 'days': 7})
    api.TimeoutReview().post(request, case.source_key)
    case.refresh_from_db()
    deadline = case.due_at
    a.record_lookup(case.pk, 'not_found')
    case.refresh_from_db()
    assert case.return_status == expected
    assert case.due_at == deadline
    assert case.resolution == ('' if decision == 'extend' else decision)
    with pytest.raises(ValidationError):
        api.TimeoutReview().post(request, case.source_key)


@pytest.mark.parametrize('lookup', ['unverified', 'conflict', 'incomplete', 'matched'])
def test_missing_or_stale_evidence(case_data, lookup):
    user, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=15)
    case.due_at = a.calendar_deadline(case.pending_since)
    case.lookup_state = lookup
    case.last_checked_at = case.due_at - timedelta(seconds=1)
    case.save()
    request = Mock(user=user, data={'expected_version': case.version, 'decision': 'lost', 'reason': 'test'})
    with pytest.raises(ValidationError):
        api.TimeoutReview().post(request, case.source_key)


def test_manual_extension_matching_calendar_is_not_rebased(case_data):
    user, _, _, case = case_data
    case.pending_since = timezone.datetime.fromisoformat('2026-01-31T00:00:00+00:00')
    case.due_at = case.pending_since + timedelta(days=59)
    case.save()
    a.audit(user, case, 'return_timeout_reviewed', after={'decision': 'extend'})
    assert not a.reconcile_legacy_case(case.pk, case.tenant_id)
    a.refresh_case(case, now=case.pending_since + timedelta(days=16))
    assert case.return_status == 'pending'


def test_list_and_detail_overdue_partial(case_data):
    from django.db.models import Value
    _, _, order, case = case_data
    case.return_status = 'partial'
    case.due_at = timezone.now() - timedelta(seconds=1)
    case.save()
    orders = a.SalesOrder.objects.filter(pk=order.pk).annotate(source_key=Value(case.source_key))
    rows = api.list_fields(orders, 'cancelled', a.AftersalesCase.objects.all(), timezone.now())
    assert rows.get().stock_state == api.case_data(case)['return_status'] == 'review'


def test_unmatched_positive_sku(case_data):
    user, warehouse, order, case = case_data
    data = receipt(order, warehouse)
    data['lines'][0]['sku'] = 'unrecognized'
    with patch.object(a, 'resolve_inventory_sku', return_value=(None, None)):
        a.ingest_receipt(user, warehouse, data)
    a.record_lookup(case.pk, 'matched')
    case.refresh_from_db()
    assert case.lookup_state == 'conflict'
    assert case.return_status == 'review'
    assert not case.allocations.exists()


def test_extension_expires_in_review(case_data):
    user, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=16)
    case.due_at = a.calendar_deadline(case.pending_since)
    case.lookup_state = 'not_found'
    case.last_checked_at = timezone.now()
    case.save()
    request = Mock(user=user, data={'expected_version': case.version, 'decision': 'extend',
                                    'reason': 'warehouse follow-up', 'days': 7})
    api.TimeoutReview().post(request, case.source_key)
    case.refresh_from_db()
    first_timeout = case.timed_out_at
    a.refresh_case(case, now=case.due_at)
    assert case.return_status == 'review'
    assert case.timed_out_at == first_timeout
    request.data.update(expected_version=case.version, decision='lost')
    with patch.object(a.timezone, 'now', return_value=case.due_at), pytest.raises(ValidationError):
        api.TimeoutReview().post(request, case.source_key)


def test_nonstandard_deadline_is_untouched(case_data):
    _, _, _, case = case_data
    case.pending_since = timezone.now() - timedelta(days=15)
    deadline = case.pending_since + timedelta(days=30)
    case.due_at = deadline
    case.save()
    a.refresh_case(case)
    assert case.due_at == deadline
    assert case.return_status == 'pending'


def test_declared_loss_late_full_receipt_requires_review(case_data):
    user, warehouse, order, case = case_data
    case.resolution = 'lost'
    case.save()
    with patch.dict('sys.modules', {'apps.finance.warehouse_cost_posting': Mock()}):
        a.ingest_receipt(user, warehouse, receipt(order, warehouse, quantity=2))
    a.record_lookup(case.pk, 'matched')
    case.refresh_from_db()
    assert case.resolution == 'lost'
    assert case.return_status == 'review'
    assert a.quantities(case) == case.expected_skus
