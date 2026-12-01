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
    (200, [], 'invalid_json'), (200, {'code': 0}, 'invalid_response')])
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


@pytest.mark.parametrize('message', ['SYNTHETIC_PRIVATE',
    'GMV_MAX_OFFICIAL:untrusted:platform_rejected:http=200:code=40001',
    'GMV_MAX_OFFICIAL:report:platform_rejected:http=200:code=SYNTHETIC_PRIVATE'])
def test_unknown_messages_never_become_diagnostics(message):
    assert failure_metadata(ValidationError(message)) is None
