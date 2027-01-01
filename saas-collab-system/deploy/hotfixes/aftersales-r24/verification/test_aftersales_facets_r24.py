from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from tests.test_aftersales_actions import BASE, client_for, example
from tests.test_order_aftersales import case_data

pytestmark = pytest.mark.django_db


def facets(api):
    response = api.get(BASE, {'facets': 1})
    assert response.status_code == 200
    groups = response.json()['data']['facets']
    assert len(groups) == 1
    return next(iter(groups.values()))


def test_facets_do_not_recompute_state_for_each_route(case_data):
    user, _, _, _ = case_data
    api = client_for(user)
    with CaptureQueriesContext(connection) as logs:
        data = facets(api)
    queries = [q['sql'] for q in logs if 'COUNT(DISTINCT' in q['sql'] and 'GROUP BY' in q['sql']]
    assert queries
    assert all(sql.count('platform_approved_at') <= 1 for sql in queries)
    assert all(sum(values.values()) == 1 for values in data.values())


@pytest.mark.parametrize('state,expected', [
    ('not_required', 'none'), ('waived', 'none'), ('cancelled', 'closed'),
    ('received', 'returned'), ('arrived', 'returned'), ('partial', 'partial'),
    ('pending', 'waiting'), ('review', 'unknown'), ('failed', 'unknown'),
])
def test_route_and_filter_agree(case_data, state, expected):
    user, _, _, case = case_data
    case.return_status = state
    case.due_at = timezone.now() + timedelta(days=1)
    case.save()
    api = client_for(user)
    data = facets(api)
    assert data['route'] == {expected: 1}
    assert data['stock_state'] == {state: 1}
    assert api.get(BASE, {'route': expected}).json()['data']['count'] == 1


def test_expired_pending_is_review(case_data):
    user, _, _, case = case_data
    case.return_status = 'pending'
    case.due_at = timezone.now() - timedelta(days=1)
    case.save()
    data = facets(client_for(user))
    assert data['stock_state'] == {'review': 1}
    assert data['route'] == {'unknown': 1}


def test_validation_takes_precedence(example):
    user, _, refund, _ = example
    refund.case_type = 'platform_validation'
    refund.save(update_fields=['case_type'])
    data = facets(client_for(user))
    assert data['route'] == {'validation': 1}
