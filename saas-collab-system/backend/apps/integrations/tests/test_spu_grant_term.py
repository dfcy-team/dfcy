from datetime import datetime, timedelta, timezone

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations.spu_grant_term import MAC46_PIN, VIDEO20_PIN, certificate_expiry


NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
END = datetime(2036, 12, 26, 4, 1, 40, tzinfo=timezone.utc)


def test_mac46_ends_with_certificate():
    assert certificate_expiry(tenant_id=1, pin=MAC46_PIN, video=False, now=NOW) == END
    with pytest.raises(ValidationError):
        certificate_expiry(tenant_id=1, pin=MAC46_PIN, video=False, now=END)


@pytest.mark.parametrize("tenant,pin,video", [
    (2, MAC46_PIN, False), (1, "a" * 64, False), (1, MAC46_PIN, True),
    (2, VIDEO20_PIN, True), (1, VIDEO20_PIN, False), (1, "b" * 64, True),
])
def test_no_other_grant_extended(tenant, pin, video):
    assert certificate_expiry(tenant_id=tenant, pin=pin, video=video, now=NOW) == NOW + timedelta(days=180)


def test_video20_ends_with_certificate():
    end = datetime(2036, 12, 29, 8, 8, 36, tzinfo=timezone.utc)
    assert certificate_expiry(tenant_id=1, pin=VIDEO20_PIN, video=True, now=NOW) == end
    with pytest.raises(ValidationError):
        certificate_expiry(tenant_id=1, pin=VIDEO20_PIN, video=True, now=end)
