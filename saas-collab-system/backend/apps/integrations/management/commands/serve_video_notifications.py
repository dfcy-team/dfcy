"""Loopback mTLS transport for the video station. No public URL or proxy auth headers."""
import hashlib
import io
import re
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID

from django.core.handlers.wsgi import WSGIRequest
from django.core.management.base import BaseCommand
from django.db import close_old_connections, connections
from rest_framework.permissions import BasePermission
from rest_framework.renderers import JSONRenderer

from apps.integrations.internal_readonly_api import _consume_limit
from apps.integrations.models import InternalAPIClient
from apps.integrations.video_notifications import NoticeError, VideoReceipt, VideoSubmit, authorized

ROOT = "/api/internal/integrations/feishu/video-notifications/"
RECEIPT = re.compile(re.escape(ROOT) + r"([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})/")
MAX_BODY = 65536


class CertificatePermission(BasePermission):
    def has_permission(self, request, view):
        tenant_id, pin, allow_send = request.video_peer
        client = InternalAPIClient.objects.select_related("tenant").filter(
            tenant_id=tenant_id, spu_certificate_sha256=pin,
        ).first()
        if not authorized(client):
            raise NoticeError("FORBIDDEN", "Certificate not authorized.", 403)
        if not _consume_limit(client):
            raise NoticeError("RATE_LIMITED", "Rate limited.", 429, retryable=True)
        if request.method == "POST" and not allow_send:
            if not isinstance(request.data, dict) or request.data.get("dry_run") is not True:
                raise NoticeError("PREVIEW_ONLY", "Only dry_run=true is enabled.", 403)
        request.video_client = client
        return True


def dispatch(method, path, body, peer):
    match = RECEIPT.fullmatch(path)
    if method == "GET" and match:
        cls, kwargs = VideoReceipt, {"event_id": UUID(match[1])}
    elif method == "POST" and path == ROOT:
        cls, kwargs = VideoSubmit, {}
    else:
        return 404, b'{"error":{"code":"NOT_FOUND"}}'
    request = WSGIRequest({
        "REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body), "wsgi.url_scheme": "https",
    })
    request.video_peer = peer
    view = cls.as_view(permission_classes=(CertificatePermission,), renderer_classes=(JSONRenderer,))
    response = view(request, **kwargs)
    return response.status_code, response.render().content


class VideoServer(HTTPServer):
    def finish_request(self, request, client_address):
        try:
            super().finish_request(request, client_address)
        except (ssl.SSLError, ConnectionError, TimeoutError):
            # Reject an invalid handshake or a disconnected peer before processing another request.
            request.close()


class VideoHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        super().setup()

    def log_message(self, *args):
        pass  # Do not log event URLs or untrusted request lines.

    def handle_notice(self):
        self.close_connection = True
        pin = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
        if pin != self.server.pin:
            return self.send_error(403)
        sizes = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(sizes) > 1
                or (sizes and not re.fullmatch(r"[0-9]{1,6}", sizes[0]))):
            return self.send_error(400)
        size = int(sizes[0]) if sizes else 0
        if size > MAX_BODY:
            return self.send_error(413)
        if self.command == "POST" and self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        body = self.rfile.read(size)
        if len(body) != size or (self.command == "GET" and size):
            return self.send_error(400)
        close_old_connections()
        try:
            peer = (self.server.tenant_id, pin, self.server.allow_send)
            status, data = dispatch(self.command, self.path, body, peer)
        except Exception:
            status, data = 500, b'{"error":{"code":"INTERNAL_ERROR"}}'
        finally:
            connections.close_all()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if status == 429:
            self.send_header("Retry-After", "60")
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = handle_notice


def create_server(server_cert, server_key, client_cert, tenant_id, allow_send=False, port=18448):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(server_cert, server_key)
    leaf = Path(client_cert).read_text(encoding="ascii")
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()
    context.load_verify_locations(cadata=leaf)
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.verify_mode = ssl.CERT_REQUIRED
    context.num_tickets = 0
    server = VideoServer(("127.0.0.1", port), VideoHandler)
    server.context, server.pin = context, pin
    server.tenant_id, server.allow_send = tenant_id, allow_send
    return server


class Command(BaseCommand):
    help = "Serve Video20 over a dedicated tunnel; preview and receipts only by default."

    def add_arguments(self, parser):
        for flag in ("server-cert", "server-key", "client-cert"):
            parser.add_argument("--" + flag, required=True)
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--allow-send", action="store_true")

    def handle(self, server_cert, server_key, client_cert, tenant_id, allow_send, **options):
        with create_server(server_cert, server_key, client_cert, tenant_id, allow_send) as server:
            server.serve_forever()
