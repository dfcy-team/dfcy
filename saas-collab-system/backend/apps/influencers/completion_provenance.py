"""Writer-owned completion marker; legacy free-text reasons are never authority."""
import json
import re
from datetime import date
from django.conf import settings
from django.utils.crypto import constant_time_compare, salted_hmac

PREFIX = 'api_video_verified_v2:'
SALT = 'influencers.sample_completion_provenance.v2'
REPORT_PREFIX = 'api_video_report_v1:'

def _payload(tenant_id, sample_id, actor_id, raw_id, external_id):
    ids = (tenant_id, sample_id, actor_id, raw_id)
    if any(type(value) is not int or not 0 < value <= 9223372036854775807 for value in ids):
        raise ValueError('Invalid provenance identity.')
    if not isinstance(external_id, str) or not 1 <= len(external_id) <= 160:
        raise ValueError('Invalid external video identity.')
    return json.dumps([*ids, external_id], ensure_ascii=False, separators=(',', ':'))

def _signature(payload, secret):
    return salted_hmac(SALT, payload, secret=secret, algorithm='sha256').hexdigest()[:32]

def completion_reason(*, tenant_id, sample_id, actor_id, raw_id, external_id):
    payload = _payload(tenant_id, sample_id, actor_id, raw_id, external_id)
    reason = f'{PREFIX}{raw_id}:{external_id}:{_signature(payload, settings.SECRET_KEY)}'
    assert len(reason) <= 240
    return reason


def report_completion_reason(*, tenant_id, sample_id, actor_id, raw_id, report_date):
    day = report_date.isoformat()
    payload = _payload(tenant_id, sample_id, actor_id, raw_id, REPORT_PREFIX + day)
    return f'{REPORT_PREFIX}{raw_id}:{day}:{_signature(payload, settings.SECRET_KEY)}'


def parse_report_completion_reason(reason, *, tenant_id, sample_id, actor_id):
    if not isinstance(reason, str) or not reason.startswith(REPORT_PREFIX):
        return None
    match = re.fullmatch(r'([1-9][0-9]{0,18}):([0-9]{4}-[0-9]{2}-[0-9]{2}):([0-9a-f]{32})',
                         reason[len(REPORT_PREFIX):])
    if not match:
        return None
    raw, day, signature = match.groups()
    try:
        report_date = date.fromisoformat(day)
        payload = _payload(tenant_id, sample_id, actor_id, int(raw), REPORT_PREFIX + day)
    except ValueError:
        return None
    if any(constant_time_compare(signature, _signature(payload, secret))
           for secret in [settings.SECRET_KEY, *getattr(settings, 'SECRET_KEY_FALLBACKS', [])]):
        return int(raw), report_date
    return None

def parse_completion_reason(reason, *, tenant_id, sample_id, actor_id):
    """Return raw identity and writer verification; malformed markers fail closed."""
    if not isinstance(reason, str):
        return None
    if reason.startswith(PREFIX):
        try:
            raw, rest = reason[len(PREFIX):].split(':', 1)
            external_id, signature = rest.rsplit(':', 1)
        except ValueError:
            return None
        version = 2
    elif reason.startswith('api_video_verified:'):
        try:
            raw, external_id = reason[len('api_video_verified:'):].split(':', 1)
        except ValueError:
            return None
        version = 1
    else:
        return None
    if not re.fullmatch(r'[1-9][0-9]{0,18}', raw) or int(raw) > 9223372036854775807:
        return None
    try:
        payload = _payload(tenant_id, sample_id, actor_id, int(raw), external_id)
    except ValueError:
        return None
    verified = False
    if version == 2 and re.fullmatch(r'[0-9a-f]{32}', signature):
        verified = any(constant_time_compare(signature, _signature(payload, secret))
            for secret in [settings.SECRET_KEY, *getattr(settings, 'SECRET_KEY_FALLBACKS', [])])
    return int(raw), external_id, verified
