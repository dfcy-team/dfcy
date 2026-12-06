from types import SimpleNamespace
import pytest
from apps.integrations.gmv_max_errors import GmvMaxUpstreamError, read_response, failure_metadata
from apps.integrations.gmv_max_schedule import safe_error_code
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_AUTH_REJECTED, OAUTH_RATE_LIMITED, OAUTH_PROVIDER_UNAVAILABLE


def response(status=200, payload=None):
    return SimpleNamespace(status_code=status, json=lambda: payload)


@pytest.mark.parametrize('status,category', [(401, 'authentication_rejected'), (403, 'authentication_rejected'),
    (429, 'rate_limited'), (503, 'service_uncertain'), (400, 'http_rejected')])
def test_http_status_keeps_safe_classification(status, category):
    with pytest.raises(GmvMaxUpstreamError) as caught:
        read_response(response(status, {'code': 123, 'message': 'SYNTHETIC_SECRET'}), 'report')
    assert failure_metadata(caught.value)['category'] == category
    assert failure_metadata(caught.value)['http_status'] == status
    assert safe_error_code(caught.value) == 'gmv_max_' + category
    assert 'SYNTHETIC_SECRET' not in str(caught.value)


def test_http_200_business_rejection_preserves_numeric_code_without_wire_text():
    with pytest.raises(GmvMaxUpstreamError) as caught:
        read_response(response(200, {'code': 40001, 'message': 'SYNTHETIC_SECRET', 'request_id': 'private'}), 'report')
    assert failure_metadata(caught.value) == {'category': 'business_rejected', 'stage': 'report',
                                             'http_status': 200, 'platform_error_code': '40001'}
    assert 'SYNTHETIC_SECRET' not in str(caught.value)
    assert 'private' not in str(failure_metadata(caught.value))


@pytest.mark.parametrize('payload', [[], None, {'code': 0}, {'code': False, 'data': {}}, {'code': 0, 'data': []}])
def test_invalid_success_envelope_never_becomes_empty_success(payload):
    with pytest.raises(GmvMaxUpstreamError):
        read_response(response(200, payload), 'report')


def test_invalid_json_and_unknown_code_are_safe():
    def invalid():
        raise ValueError('SYNTHETIC_SECRET')
    with pytest.raises(GmvMaxUpstreamError) as caught:
        read_response(SimpleNamespace(status_code=200, json=invalid), 'report')
    assert failure_metadata(caught.value)['category'] == 'invalid_json'
    with pytest.raises(GmvMaxUpstreamError) as caught:
        read_response(response(200, {'code': 'SYNTHETIC_SECRET'}), 'untrusted-stage')
    assert failure_metadata(caught.value)['platform_error_code'] == 'UNCLASSIFIED'
    assert failure_metadata(caught.value)['stage'] == 'upstream_read'


@pytest.mark.parametrize('controlled,category', [(OAUTH_AUTH_REJECTED, 'authentication_rejected'),
    (OAUTH_RATE_LIMITED, 'rate_limited'), (OAUTH_PROVIDER_UNAVAILABLE, 'timeout_uncertain')])
def test_transport_error_classification_does_not_collapse_to_oauth_flow_failed(controlled, category):
    exc = OAuthFlowError(controlled, 'SYNTHETIC_SECRET')
    if controlled == OAUTH_PROVIDER_UNAVAILABLE:
        exc.category = 'timeout_uncertain'
    assert failure_metadata(exc)['category'] == category
    assert safe_error_code(exc) == 'gmv_max_' + category
    assert 'SYNTHETIC_SECRET' not in str(failure_metadata(exc))


def test_success_data_is_unchanged_and_unknown_exceptions_are_not_classified():
    data = {'list': [], 'page_info': {'total_number': 0}}
    assert read_response(response(200, {'code': '0', 'data': data}), 'report') is data
    assert failure_metadata(ValueError('SYNTHETIC_SECRET')) is None
