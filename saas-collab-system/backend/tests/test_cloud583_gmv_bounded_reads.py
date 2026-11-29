from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations import gmv_max_sync as gmv
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_PROVIDER_ERROR


def failure(status, retry_after=None):
    error = OAuthFlowError(OAUTH_PROVIDER_ERROR, 'synthetic-private-provider-text')
    error.http_status = status
    if retry_after is not None:
        error.retry_after = retry_after
    return error


def response(payload=None, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)


@pytest.mark.parametrize('status', [502, 503, 504, 429])
def test_retries_only_bounded_official_reads_with_fresh_guards(status):
    guard, waits = Mock(), []
    request = Mock(side_effect=[failure(status, 1), failure(status, 1), response({'code': 0, 'data': {'ok': True}})])
    assert gmv.bounded_official_get(request, guard, 'report', waits.append) == {'ok': True}
    assert request.call_count == guard.call_count == 3
    assert waits == ([1, 1] if status == 429 else [1, 2])
    assert sum(waits) <= 3


@pytest.mark.parametrize('status', [502, 503, 504, 429])
def test_exhaustion_does_not_expose_provider_message_or_retry_fourth_time(status):
    request, guard, waits = Mock(side_effect=failure(status, 1)), Mock(), []
    with pytest.raises(ValidationError) as caught:
        gmv.bounded_official_get(request, guard, 'untrusted-endpoint', waits.append)
    assert request.call_count == guard.call_count == 3 and len(waits) == 2
    assert 'synthetic-private-provider-text' not in str(caught.value)
    assert 'untrusted-endpoint' not in str(caught.value)
    assert 'GMV_MAX_OFFICIAL:relationship:' in str(caught.value)


@pytest.mark.parametrize('delay', [4, -1, float('nan'), float('inf'), True, '1', None])
def test_rate_delay_outside_remaining_budget_never_sleeps_or_retries(delay):
    request, waits = Mock(side_effect=failure(429, delay)), []
    with pytest.raises(ValidationError):
        gmv.bounded_official_get(request, Mock(), 'account', waits.append)
    assert request.call_count == 1 and waits == []


@pytest.mark.parametrize('status', [401, 403, 500, 501, None, '503', 503.0, True])
def test_nontransient_or_invalid_status_does_not_retry(status):
    request, waits = Mock(side_effect=failure(status)), []
    with pytest.raises(ValidationError):
        gmv.bounded_official_get(request, Mock(), 'account', waits.append)
    assert request.call_count == 1 and waits == []


def test_guard_revocation_during_backoff_prevents_another_request():
    request = Mock(side_effect=failure(503))
    guard = Mock(side_effect=[None, PermissionDenied('scope changed')])
    waits = []
    with pytest.raises(PermissionDenied):
        gmv.bounded_official_get(request, guard, 'report', waits.append)
    assert request.call_count == 1 and guard.call_count == 2 and waits == [1]


@pytest.mark.parametrize('code', [False, True, 0.0, None, [], {}, 'synthetic-private-provider-text'])
def test_official_codes_reject_bool_float_and_untrusted_text(code):
    with pytest.raises(ValidationError) as caught:
        gmv.official_response(response({'code': code, 'data': {}}), 'report')
    assert 'synthetic-private-provider-text' not in str(caught.value)
    assert 'platform_rejected' in str(caught.value)


@pytest.mark.parametrize('payload,kind', [([], 'invalid_json'), (None, 'invalid_json'),
    ({'code': 0, 'data': []}, 'invalid_data'), ({'code': 0}, 'invalid_data')])
def test_official_json_and_data_are_validated_without_provider_body(payload, kind):
    with pytest.raises(ValidationError) as caught:
        gmv.official_response(response(payload), 'report')
    assert kind in str(caught.value)


def test_bad_json_is_sanitized_and_zero_code_types_are_explicit():
    bad = SimpleNamespace(status_code=200, json=Mock(side_effect=ValueError('synthetic-private-provider-text')))
    with pytest.raises(ValidationError) as caught:
        gmv.official_response(bad, 'report')
    assert 'invalid_json' in str(caught.value) and 'synthetic-private-provider-text' not in str(caught.value)
    for code in (0, '0'):
        assert gmv.official_response(response({'code': code, 'data': {'ok': 1}}), 'report') == {'ok': 1}


def test_run_day_uses_bounded_reader_without_replacing_gmv_adapter_or_committing(monkeypatch):
    actor = SimpleNamespace(tenant_id=1, refresh_from_db=Mock())
    mapping = SimpleNamespace(pk=7, tenant_id=1, timezone='UTC', token_id='test-token-reference',
        advertiser_id='123', currency='USD', integration_config_id=2)
    query = Mock()
    query.select_related.return_value = query
    query.get.return_value = mapping
    monkeypatch.setattr(gmv.TikTokAdsAdvertiserMapping, 'objects', query)
    monkeypatch.setattr(gmv, 'user_has_integration_permission', lambda *args: True)
    monkeypatch.setattr(gmv, 'mapping_allowed', lambda *args: True)
    monkeypatch.setattr(gmv, '_mapping_snapshot', lambda *args, **kwargs: {'approved': 1})
    auth = SimpleNamespace(pk=9, platform_store_id='shop-test', updated_at=timezone.now())
    monkeypatch.setattr(gmv, 'shop_authorization', lambda *args, **kwargs: auth)
    monkeypatch.setattr(gmv, 'account_timezone', lambda account: 'UTC')
    monkeypatch.setattr(gmv.pilot, '_claim_lease', Mock(return_value=('owner', 1)))
    renew, release = Mock(), Mock()
    monkeypatch.setattr(gmv.pilot, '_renew_lease', renew)
    monkeypatch.setattr(gmv.pilot, '_release_lease', release)
    monkeypatch.setattr(gmv.pilot, 'get_custody_backend', lambda: SimpleNamespace(retrieve_access_token=lambda ref: 'synthetic-access'))
    empty = {'page_info': {'page': 1, 'page_size': 100, 'total_page': 0, 'total_number': 0}, 'list': []}
    http = Mock()
    http.request.side_effect = [failure(502), response({'code': 0, 'data': {'list': [
        {'advertiser_id': '123', 'currency': 'USD', 'timezone': 'UTC'}]}}),
        response({'code': 0, 'data': {}}), response({'code': 0, 'data': empty})]
    monkeypatch.setattr(gmv.pilot, 'PlatformHttpClient', lambda: http)
    from apps.integrations import gmv_max_relationship
    def relationship(get, advertiser, shop):
        get(gmv.STORE_PATH, {'advertiser_id': advertiser})
        return {'relationship_status': 'current_verified', 'store_evidence': []}
    monkeypatch.setattr(gmv_max_relationship, 'verify_pair', relationship)
    original = gmv.bounded_official_get
    endpoints, waits = [], []
    def bounded(request, guard, endpoint, sleeper):
        endpoints.append(endpoint)
        return original(request, guard, endpoint, waits.append)
    monkeypatch.setattr(gmv, 'bounded_official_get', bounded)
    result = gmv.run_day(actor=actor, mapping_id=7, day=timezone.now().date()-timedelta(days=1))
    assert endpoints == ['account', 'relationship', 'report'] and waits == [1]
    assert http.request.call_count == renew.call_count == 4
    assert all(c.args[0] == 'GET' and c.kwargs['retry'] is False for c in http.request.call_args_list)
    assert all(c.kwargs == {'pk': 7, 'tenant_id': 1} for c in query.get.call_args_list)
    assert result['committed'] is False and result['report_refreshed'] is False
    assert result['collection_status'] == 'no_data'
    release.assert_called_once_with(1, 'owner', 1)
