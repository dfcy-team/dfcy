from datetime import datetime, timedelta, timezone

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations.spu_grant_term import MAC46_PIN, certificate_expiry


NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
END = datetime(2036, 12, 26, 4, 1, 40, tzinfo=timezone.utc)


def test_mac46_ends_with_certificate():
    assert certificate_expiry(tenant_id=1, pin=MAC46_PIN, video=False, now=NOW) == END
    with pytest.raises(ValidationError):
        certificate_expiry(tenant_id=1, pin=MAC46_PIN, video=False, now=END)


@pytest.mark.parametrize("tenant,pin,video", [
    (2, MAC46_PIN, False), (1, "a" * 64, False), (1, MAC46_PIN, True),
])
def test_no_other_grant_extended(tenant, pin, video):
    assert certificate_expiry(tenant_id=tenant, pin=pin, video=video, now=NOW) == NOW + timedelta(days=180)
