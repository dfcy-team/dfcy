from types import SimpleNamespace
import pytest
from rest_framework.exceptions import ValidationError
from apps.integrations.gmv_max_errors import failure_metadata
from apps.integrations.gmv_max_sync import official_response, bounded_official_get
from apps.integrations.gmv_max_schedule import safe_error_code
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_PROVIDER_ERROR


@pytest.mark.parametrize('status,payload,category', [
    (401, {}, 'authentication_rejected'), (403, {}, 'authentication_rejected'),
    (429, {}, 'rate_limited'), (503, {}, 'service_uncertain'),
    (400, {}, 'http_rejected'), (200, {'code': 40001}, 'business_rejected'),
    (200, [], 'invalid_response'), (200, {'code': 0}, 'invalid_response')])
def test_existing_official_reader_has_precise_safe_metadata(status, payload, category):
    with pytest.raises(ValidationError) as caught:
        official_response(SimpleNamespace(status_code=status, json=lambda: payload), 'report')
    metadata = failure_metadata(caught.value)
    assert metadata['category'] == category and metadata['stage'] == 'report'
    assert metadata['http_status'] == status
    assert safe_error_code(caught.value) == 'gmv_max_' + category
    if payload == {'code': 40001}:
        assert metadata['platform_error_code'] == '40001'


def test_bounded_retry_keeps_diagnostic_on_exhaustion():
    calls, waits = [], []
    def request():
        calls.append(True)
        error = OAuthFlowError(OAUTH_PROVIDER_ERROR, 'SYNTHETIC_PRIVATE')
        error.http_status = 503
        raise error
    with pytest.raises(ValidationError) as caught:
        bounded_official_get(request, lambda: None, 'report', waits.append)
    assert len(calls) == 3 and waits == [1, 2]
    assert failure_metadata(caught.value)['category'] == 'service_uncertain'
    assert 'SYNTHETIC_PRIVATE' not in str(caught.value)


def test_malformed_json_is_distinct_from_valid_non_object_json():
    def malformed():
        raise ValueError('SYNTHETIC_PRIVATE')
    with pytest.raises(ValidationError) as caught:
        official_response(SimpleNamespace(status_code=200, json=malformed), 'report')
    assert failure_metadata(caught.value)['category'] == 'invalid_json'
    assert 'SYNTHETIC_PRIVATE' not in str(caught.value)


def test_approval_guard_failure_never_requests_or_retries():
    calls, waits = [], []
    def guard():
        raise ValidationError('approval changed')
    with pytest.raises(ValidationError, match='approval changed'):
        bounded_official_get(lambda: calls.append(True), guard, 'report', waits.append)
    assert not calls and not waits


def test_retry_rechecks_guard_and_stops_after_success():
    calls, guards, waits = [], [], []
    def request():
        calls.append(True)
        return SimpleNamespace(status_code=503 if len(calls) == 1 else 200,
                               json=lambda: {'code': 0, 'data': {'ok': True}})
    assert bounded_official_get(request, lambda: guards.append(True), 'report', waits.append) == {'ok': True}
    assert len(calls) == len(guards) == 2 and waits == [1]


@pytest.mark.parametrize('status,retry_after,attempts,expected_waits', [
    (429, '300', 1, []), (429, '1', 3, [1, 1]),
    (429, '-1', 1, []), (429, 'NaN', 1, []), (429, None, 1, []),
    (500, None, 1, []), (504, None, 3, [1, 2]),
])
def test_real_transport_classification_preserves_retry_budget(monkeypatch, status, retry_after, attempts, expected_waits):
    from apps.integrations import net_guard
    monkeypatch.setattr(net_guard, 'assert_host_allowed', lambda url: None)
    calls, guards, waits = [], [], []
    def transport(*args, **kwargs):
        calls.append(True)
        return SimpleNamespace(status_code=status,
                               headers={'Retry-After': retry_after} if retry_after else {},
                               json=lambda: {'code': 0, 'data': {}})
    http = net_guard.PlatformHttpClient(transport=transport, max_retries=0)
    with pytest.raises(ValidationError):
        bounded_official_get(lambda: http.request('GET', 'https://synthetic.invalid/report', retry=False),
                             lambda: guards.append(True), 'report', waits.append)
    assert len(calls) == len(guards) == attempts and waits == expected_waits


def test_exclusive_authorization_has_its_own_diagnostic_stage():
    from apps.integrations.gmv_max_relationship import EXCLUSIVE_PATH, STORE_PATH
    from apps.integrations.gmv_max_sync import official_stage
    assert official_stage(EXCLUSIVE_PATH) == 'exclusive_authorization'
    assert official_stage(STORE_PATH) == 'store_list'


@pytest.mark.parametrize('message', ['SYNTHETIC_PRIVATE',
    'GMV_MAX_OFFICIAL:untrusted:platform_rejected:http=200:code=40001',
    'GMV_MAX_OFFICIAL:report:platform_rejected:http=200:code=SYNTHETIC_PRIVATE'])
def test_unknown_messages_never_become_diagnostics(message):
    assert failure_metadata(ValidationError(message)) is None
