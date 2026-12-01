"""GMV Max read failures: bounded diagnostic fields, never provider messages."""
import re
from rest_framework.exceptions import ValidationError
from .oauth_errors import OAuthFlowError, OAUTH_AUTH_REJECTED, OAUTH_RATE_LIMITED, OAUTH_PROVIDER_ERROR

STAGES = {'advertiser_info', 'store_list', 'exclusive_authorization', 'report'}
CATEGORIES = {'authentication_rejected', 'rate_limited', 'service_uncertain', 'http_rejected',
              'business_rejected', 'invalid_json', 'invalid_response', 'timeout_uncertain',
              'network_uncertain', 'tls_failure'}


class GmvMaxUpstreamError(ValidationError):
    def __init__(self, category, stage, http_status, platform_code=None):
        self.category = category if category in CATEGORIES else 'invalid_response'
        self.stage = stage if stage in STAGES else 'upstream_read'
        self.http_status = http_status
        self.platform_error_code = (str(platform_code) if type(platform_code) in (str, int)
            and re.fullmatch(r'[0-9]{1,10}', str(platform_code)) else 'UNCLASSIFIED')
        super().__init__('GMV Max upstream read failed: ' + self.category,
                         code='gmv_max_' + self.category)


def failure_metadata(exc):
    if isinstance(exc, ValidationError) and not isinstance(exc, GmvMaxUpstreamError):
        details = exc.detail if isinstance(exc.detail, list) else [exc.detail]
        if len(details) != 1:
            return None
        match = re.fullmatch(r'GMV_MAX_OFFICIAL:(account|report|relationship):(rate_limited|transient|http_rejected|invalid_json|platform_rejected|invalid_data):http=([0-9]{1,3}):code=(-?[0-9]{1,12}|unknown)', str(details[0]))
        if not match:
            return None
        endpoint, kind, status, code = match.groups()
        status = int(status)
        category = {'rate_limited': 'rate_limited', 'transient': 'service_uncertain',
                    'http_rejected': 'http_rejected', 'invalid_json': 'invalid_json',
                    'platform_rejected': 'business_rejected', 'invalid_data': 'invalid_response'}[kind]
        if status in (401, 403):
            category = 'authentication_rejected'
        result = {'category': category, 'stage': {'account': 'advertiser_info', 'report': 'report', 'relationship': 'upstream_read'}[endpoint]}
        if 100 <= status <= 599:
            result['http_status'] = status
        result['platform_error_code'] = code if code != 'unknown' else 'UNCLASSIFIED'
        return result
    if not isinstance(exc, (GmvMaxUpstreamError, OAuthFlowError)):
        return None
    category = getattr(exc, 'category', None)
    if category not in CATEGORIES:
        category = {OAUTH_AUTH_REJECTED: 'authentication_rejected', OAUTH_RATE_LIMITED: 'rate_limited',
                    OAUTH_PROVIDER_ERROR: 'http_rejected'}.get(getattr(exc, 'controlled_code', None))
    if category is None:
        return None
    result = {'category': category, 'stage': getattr(exc, 'stage', '')
              if getattr(exc, 'stage', '') in STAGES else 'upstream_read'}
    status = getattr(exc, 'http_status', None)
    if type(status) is int and 100 <= status <= 599:
        result['http_status'] = status
    if isinstance(exc, GmvMaxUpstreamError):
        result['platform_error_code'] = exc.platform_error_code
    return result


def read_response(response, stage):
    status = response.status_code
    if status != 200:
        category = ('authentication_rejected' if status in (401, 403) else 'rate_limited' if status == 429
                    else 'service_uncertain' if 500 <= status <= 599 else 'http_rejected')
        raise GmvMaxUpstreamError(category, stage, status)
    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise GmvMaxUpstreamError('invalid_json', stage, status) from None
    if not isinstance(payload, dict):
        raise GmvMaxUpstreamError('invalid_response', stage, status)
    code = payload.get('code')
    if type(code) not in (str, int) or code not in (0, '0'):
        raise GmvMaxUpstreamError('business_rejected', stage, status, code)
    if not isinstance(payload.get('data'), dict):
        raise GmvMaxUpstreamError('invalid_response', stage, status, code)
    return payload['data']
