import json
import ssl
from datetime import timedelta
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.integrations.management.commands.serve_spu_snapshot import authorized as spu_authorized
from apps.integrations.management.commands.serve_video_notifications import create_server, dispatch
from apps.integrations.models import FeishuDelivery, InternalAPIClient, VideoNotification
from apps.integrations.tests.test_video_notifications import Fixture, ROOT, SEND, sample


def certificate(folder, name):
    key = ec.generate_private_key(ec.SECP256R1())
    dn = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = timezone.now()
    cert = (x509.CertificateBuilder().subject_name(dn).issuer_name(dn)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .sign(key, hashes.SHA256()))
    path = Path(folder) / name
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = path.with_suffix(".key")
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return path, private, cert.fingerprint(hashes.SHA256()).hex()


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class VideoCertificateTests(Fixture, TransactionTestCase):
    def make_client(self, tenant):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.leaf, self.key, self.pin = certificate(self.folder.name, "video20")
        self.url = ROOT + "internal-api-clients/"
        self.payload = {"video_certificate_sha256": self.pin}
        response = self.web.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["data"]
        self.assertNotIn("client_secret", data)
        self.assertEqual(data["video_certificate_sha256"], self.pin)
        self.assertIsNone(data["spu_certificate_sha256"])
        self.target = self.url + str(data["id"]) + "/"
        return InternalAPIClient.objects.get(pk=data["id"])

    def activate(self):
        review = self.target + "review/"
        self.assertEqual(self.web.post(review, {"decision": "approve"}, format="json").status_code, 400)
        self.web.force_authenticate(self.person("reviewer", True))
        self.assertEqual(self.web.post(review, {"decision": "approve"}, format="json").status_code, 200)
        self.assertEqual(self.web.post(self.target + "status/", {"status": "active"}, format="json").status_code, 200)

    def test_pending_term_requires_owner_and_preserves_review(self):
        from unittest.mock import patch
        from apps.integrations import spu_grant_term as terms
        body = {"align_video_certificate": terms.VIDEO20_PIN}
        def align():
            return self.web.patch(self.target, body, format="json").status_code
        self.assertEqual(align(), 400)
        self.program.spu_certificate_sha256 = terms.VIDEO20_PIN
        self.program.save()
        with patch.object(terms, "VIDEO20_TENANT", self.tenant.pk):
            self.web.force_authenticate(self.person("other_admin", True))
            self.assertEqual(align(), 400)
            self.web.force_authenticate(self.admin)
            version = self.program.config_version
            self.assertEqual(align(), 200)
            self.assertEqual(align(), 200)
            self.program.refresh_from_db()
            self.assertEqual(self.program.config_version, version + 1)
            self.assertEqual(self.program.expires_at, terms.VIDEO20_NOT_AFTER)
            self.assertEqual(self.program.status, "disabled")
            self.assertEqual(self.program.approval_status, "pending")
            self.activate()
            self.web.force_authenticate(self.admin)
            self.assertEqual(align(), 400)

    def test_isolation_and_receipt(self):
        for data in [self.payload, {"spu_certificate_sha256": self.pin},
                     {**self.payload, "resources": ["products"]}, {"video_certificate_sha256": "ab" * 32}]:
            self.assertEqual(self.web.post(self.url, data, format="json").status_code, 400)
        peer = (self.tenant.pk, self.pin, True)
        body = sample()
        raw = json.dumps(body).encode()
        self.assertEqual(dispatch("POST", SEND, raw, peer)[0], 403)
        self.assertEqual(self.web.post(self.target + "status/", {"status": "active"}, format="json").status_code, 400)
        self.activate()
        self.assertIsNone(spu_authorized(self.pin, self.tenant.pk))
        self.assertEqual(dispatch("POST", SEND, raw, (self.other.pk, self.pin, True))[0], 403)
        self.assertEqual(dispatch("POST", SEND, raw, (self.tenant.pk, "ab" * 32, True))[0], 403)
        self.assertEqual(dispatch("GET", "/v1/spu-snapshot", b"", peer)[0], 404)
        self.assertEqual(dispatch("POST", ROOT + "feishu/video-bindings/", raw, peer)[0], 404)
        self.assertEqual(self.api.post(SEND, body, format="json", HTTP_X_CLIENT_CERT=self.pin).status_code, 401)
        self.assertEqual(dispatch("POST", SEND, raw, peer)[0], 202)
        self.assertTrue(json.loads(dispatch("POST", SEND, raw, peer)[1])["data"]["deduplicated"])
        self.assertEqual(FeishuDelivery.objects.count(), 1)
        receipt = SEND + body["event_id"] + "/"
        self.assertEqual(json.loads(dispatch("GET", receipt, b"", peer)[1])["data"]["status"], "queued")
        self.web.post(self.target + "status/", {"status": "disabled"}, format="json")
        self.assertEqual(dispatch("GET", receipt, b"", peer)[0], 403)
        InternalAPIClient.objects.filter(pk=self.program.pk).update(
            status="active", expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(dispatch("GET", receipt, b"", peer)[0], 403)

    def test_real_tls_preview_only(self):
        self.activate()
        cert, key, _ = certificate(self.folder.name, "localhost")
        with create_server(cert, key, self.leaf, self.tenant.pk, port=0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def post(context, preview):
                    conn = HTTPSConnection("localhost", server.server_port, context=context, timeout=5)
                    try:
                        conn.request("POST", SEND, json.dumps(sample(dry_run=preview)),
                                     {"Content-Type": "application/json"})
                        r = conn.getresponse()
                        return r.status, json.loads(r.read())
                    finally:
                        conn.close()

                ctx = ssl.create_default_context(cafile=str(cert))
                with self.assertRaises((ssl.SSLError, ConnectionError)):
                    post(ctx, True)
                wrong, wrong_key, _ = certificate(self.folder.name, "other")
                ctx.load_cert_chain(wrong, wrong_key)
                with self.assertRaises((ssl.SSLError, ConnectionError)):
                    post(ctx, True)
                ctx.load_cert_chain(self.leaf, self.key)
                self.assertEqual(post(ctx, False)[0], 403)
                status, result = post(ctx, True)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["data"]["status"], "ready")
                self.assertFalse(VideoNotification.objects.exists())
                self.assertFalse(FeishuDelivery.objects.exists())
            finally:
                server.shutdown()
                thread.join()
