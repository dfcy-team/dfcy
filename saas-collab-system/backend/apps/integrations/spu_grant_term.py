from datetime import datetime, timedelta, timezone

from rest_framework.exceptions import ValidationError


# Only the verified public Mac46 leaf gets its full ten-year certificate term.
MAC46_PIN = "3eef441ac34792794d281ffae51d19cd914914a5543c78a5db56e93a16071236"
MAC46_NOT_AFTER = datetime(2036, 12, 26, 4, 1, 40, tzinfo=timezone.utc)
VIDEO20_PIN = "c2e53a97d3ece3b6c7dc5b014578e77c85257618ba089402588b4fc282769803"
VIDEO20_NOT_AFTER = datetime(2036, 12, 29, 8, 8, 36, tzinfo=timezone.utc)
VIDEO20_TENANT = 1


def certificate_expiry(*, tenant_id, pin, video, now):
    if video and tenant_id == VIDEO20_TENANT and pin == VIDEO20_PIN:
        if now >= VIDEO20_NOT_AFTER:
            raise ValidationError("Video20 客户端证书已过期，请更换证书。")
        return VIDEO20_NOT_AFTER
    if video or tenant_id != 1 or pin != MAC46_PIN:
        return now + timedelta(days=180)
    if now >= MAC46_NOT_AFTER:
        raise ValidationError("Mac46 客户端证书已过期，请更换证书。")
    return MAC46_NOT_AFTER
