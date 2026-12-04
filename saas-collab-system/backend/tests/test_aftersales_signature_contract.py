import hashlib,hmac
from apps.integrations.marketplace_order_push import verify_signature

def test_custody_whitespace_matches_canonical_tiktok_api_credentials():
 body=b'{"type":12}'
 expected=hmac.new(b'unit-test-secret',b'unit-test-key'+body,hashlib.sha256).hexdigest()
 assert verify_signature('unit-test-key',body,'unit-test-secret\n',expected)
 assert not verify_signature('unit-test-key',body,'unit-test-secret\n','invalid')


def test_blank_canonical_credentials_cannot_validate_a_known_empty_key_hmac():
 body=b'{}'
 forged=hmac.new(b'',b'unit-test-key'+body,hashlib.sha256).hexdigest()
 assert not verify_signature('unit-test-key',body,'\n',forged)
 assert not verify_signature(' ',body,'unit-test-secret',forged)
 assert not verify_signature('unit-test-key',body,None,forged)
