"""Serve a single tenant's product snapshot to one explicitly enrolled mTLS leaf."""
import hashlib
import json
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from django.core.management.base import BaseCommand
from django.core.serializers.json import DjangoJSONEncoder
from django.db import close_old_connections, connections
from django.utils import timezone

from apps.integrations.internal_readonly_api import READY, _consume_limit
from apps.integrations.models import InternalAPIClient


def authorized(pin, tenant_id):
    client = InternalAPIClient.objects.filter(
        tenant_id=tenant_id, spu_certificate_sha256=pin, status="active",
        approval_status="approved", approved_by__isnull=False, approved_at__isnull=False,
        expires_at__gt=timezone.now(), allow_sso_login=False, tiktok_token_store__isnull=True,
    ).first()
    if (client and client.approved_by_id != client.created_by_id and not client.allowed_cidrs
            and set(client.resources) == {"products"}):
        return client
    return None


def snapshot(pin, tenant_id):
    client = authorized(pin, tenant_id)
    if not client or not _consume_limit(client):
        return None
    model, allowed = READY["products"]
    fields = ("id", "spu_code", "legacy_spu_code", "product_name", "brand", "category",
              "lifecycle_status", "sales_status", "updated_at")
    if not set(fields).issubset(allowed):
        return None
    rows = list(model.objects.filter(tenant_id=tenant_id).order_by("id").values(*fields)[:20001])
    if not 0 < len(rows) <= 20000:
        return None
    payload = json.dumps({"resource": "products", "items": rows, "at": int(timezone.now().timestamp())},
                         cls=DjangoJSONEncoder).encode()
    current = authorized(pin, tenant_id)
    if current and current.pk == client.pk and current.config_version == client.config_version:
        return payload
    return None


class SnapshotHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        super().setup()

    def do_GET(self):
        if self.path != "/v1/spu-snapshot":
            return self.send_error(404)
        pin = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
        if pin != self.server.pin:
            return self.send_error(403)
        close_old_connections()
        try:
            data = snapshot(pin, self.server.tenant_id)
        finally:
            connections.close_all()
        if not data:
            return self.send_error(403)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Command(BaseCommand):
    help = "Local-only SPU snapshot responder for a dedicated encrypted tunnel"

    def add_arguments(self, parser):
        for flag in ("server-cert", "server-key", "client-cert", "tenant-id"):
            parser.add_argument("--" + flag, required=True)

    def handle(self, **options):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(options["server_cert"], options["server_key"])
        leaf = Path(options["client_cert"]).read_text(encoding="ascii")
        context.load_verify_locations(cadata=leaf)
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        context.verify_mode = ssl.CERT_REQUIRED
        context.num_tickets = 0
        with HTTPServer(("127.0.0.1", 18447), SnapshotHandler) as server:
            server.context = context
            server.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()
            server.tenant_id = options["tenant_id"]
            server.serve_forever()
