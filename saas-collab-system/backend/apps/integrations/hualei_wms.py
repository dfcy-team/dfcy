"""Read-only client for the Hualei WMS v2.4 protocol."""
import hashlib
import http.client
import json
import ssl
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from .custody import get_custody_backend
from .net_guard import MAX_RESPONSE_BYTES, HttpResponse, get_allowed_hosts

API_URL = "http://wms.xxl-express.net/wms-main/api"
API_HOST = "wms.xxl-express.net"
CONTRACT_VERSION = "hualei.v2.4"
DOCUMENT_READ_METHODS = {"searchInStorageOrder", "searchInStorageOrderNew", "searchFbaOrder"}
READ_METHODS = {"getWarehouse", "getShipway", "searchInventory"} | DOCUMENT_READ_METHODS


def _warehouse_code(value):
    return (isinstance(value, str) and 1 <= len(value) <= 64 and value.isascii()
            and all(char.isalnum() or char in "-_" for char in value))


def contract_approved():
    """Use the separately approved policy before the legacy deployment fallback.

    The separate boolean key leaves older workers' shared runtime schema intact.
    Deployment approval remains valid until the first policy version takes over.
    """
    from .hualei_production_settings import get_contract_override
    decision = get_contract_override()
    if decision is not None:
        return decision
    from .production_settings import get_effective_runtime_version, get_runtime_platform_config
    version = get_effective_runtime_version()
    value = getattr(version, "value", None)
    runtime = get_runtime_platform_config("hualei_wms")
    if isinstance(value, dict) and "hualei_wms" in (value.get("platforms") or {}):
        return runtime.get("contract_approved") is True
    return runtime.get("contract_approved") is True or getattr(settings, "HUALEI_WMS_CONTRACT_APPROVED", False) is True


class _HualeiTransport:
    """One fixed endpoint transport; HTTP is gated and HTTPS keeps normal TLS checks."""
    def request(self, method, url, *, form_body, connect_timeout, read_timeout, retry=False):
        if method != "POST" or url != API_URL or retry is not False:
            raise PermissionDenied("华磊接口仅允许固定地址 POST 且禁止重试。")
        parsed = urllib.parse.urlsplit(url)
        allow_http = bool(getattr(settings, "HUALEI_WMS_ALLOW_HTTP", False))
        if parsed.hostname != API_HOST or parsed.path != "/wms-main/api" or parsed.query or parsed.fragment:
            raise PermissionDenied("华磊接口地址不匹配。")
        if parsed.hostname.lower() not in get_allowed_hosts():
            raise PermissionDenied("华磊目标主机未获准。")
        from .production_settings import get_runtime_setting
        if not get_runtime_setting("network", "readonly_sync_enabled", default=False):
            raise PermissionDenied("只读同步网络审批未开启。")
        if not (0.1 <= float(connect_timeout) <= 10 and 0.1 <= float(read_timeout) <= 30):
            raise PermissionDenied("华磊请求超时配置超出允许范围。")
        if parsed.scheme == "http":
            if not allow_http:
                raise PermissionDenied("华磊 HTTP 尚未获准。")
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=connect_timeout)
        elif parsed.scheme == "https":
            connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443,
                timeout=connect_timeout, context=ssl.create_default_context())
        else:
            raise PermissionDenied("华磊仅支持获准的 HTTP 或 HTTPS 传输。")
        body = urllib.parse.urlencode(form_body).encode("utf-8")
        try:
            connection.request("POST", parsed.path, body=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            if connection.sock is not None:
                connection.sock.settimeout(read_timeout)
            response = connection.getresponse()
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValidationError("华磊响应超过1MB限制。")
            return HttpResponse(response.status, {k.lower(): v for k, v in response.getheaders()}, payload.decode("utf-8"))
        finally:
            connection.close()


class HualeiWmsClient:
    def __init__(self, config, authorization, http_client=None, custody=None, *, verification_only=False):
        self.config, self.authorization = config, authorization
        self.http = http_client or _HualeiTransport()
        self.custody = custody or get_custody_backend()
        self.verification_only = verification_only

    def preflight(self):
        from .capability import live_network_mode_enabled, live_platform_security_approved, approved_custody_configured
        from apps.common.module_gate import is_module_enabled
        from .production_settings import get_runtime_platform_config, get_runtime_setting
        cfg, auth = self.config, self.authorization
        pconfig = cfg.platform_config if isinstance(cfg.platform_config, dict) else {}
        if (not getattr(settings, "HUALEI_WMS_ENABLED", False) or settings.DEBUG
                or not is_module_enabled("api_integrations") or not live_network_mode_enabled()
                or not live_platform_security_approved() or not approved_custody_configured()
                or not get_runtime_platform_config("hualei_wms").get("contract_approved", False)
                or not get_runtime_setting("network", "readonly_sync_enabled", default=False)
                or API_HOST not in get_allowed_hosts()
                or (API_URL.startswith("http://") and not getattr(settings, "HUALEI_WMS_ALLOW_HTTP", False))):
            raise PermissionDenied("华磊实时接口功能、网络或托管审批尚未就绪。")
        if (cfg.environment != "production" or cfg.platform != "hualei_wms" or cfg.contract_version != CONTRACT_VERSION
                or cfg.pk != auth.integration_config_id or cfg.tenant_id != auth.tenant_id
                or cfg.tenant_id != auth.warehouse.tenant_id or auth.provider != "hualei_wms"
                or auth.status != "active" or auth.warehouse.status != "active"
                or pconfig.get("api_host") != API_URL
                or not isinstance(pconfig.get("partner_code"), str)
                or not pconfig["partner_code"].isascii() or not pconfig["partner_code"].isalnum()
                or len(pconfig["partner_code"]) > 64
                or pconfig.get("site_code") != "RU" or not cfg.credential_id
                or cfg.credential_status != "configured" or cfg.sync_write_enabled
                or cfg.status not in ({"configured", "verified", "active"} if self.verification_only else {"verified", "active"})):
            raise PermissionDenied("华磊授权、租户或协议尚未就绪。")
        if not self.verification_only and (not cfg.network_enabled or not cfg.sync_read_enabled
                or auth.validation_status != "verified" or not auth.external_warehouse_code):
            raise PermissionDenied("华磊仓库尚未验证或未开启读取。")

    @staticmethod
    def sign(req_time, method, partner_code, api_key, req_body=None):
        parts = [req_time, method, partner_code, api_key]
        if req_body:
            parts.append(req_body)
        return hashlib.md5("&".join(parts).encode("utf-8")).hexdigest().upper()

    def _request(self, method, req_body=""):
        if method not in READ_METHODS:
            raise PermissionDenied("华磊只读客户端拒绝执行非查询方法。")
        if method in DOCUMENT_READ_METHODS and not getattr(settings, "HUALEI_WMS_DOCUMENTS_ENABLED", False):
            raise PermissionDenied("华磊单据只读接入尚未开启。")
        self.preflight()
        req_time = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        partner = self.config.platform_config["partner_code"]
        try:
            key = self.custody.retrieve_secret(self.config.credential_id)
            response = self.http.request("POST", API_URL, form_body={
                "reqTime": req_time, "method": method, "partnerCode": partner,
                "sign": self.sign(req_time, method, partner, key, req_body), "reqBody": req_body,
            }, retry=False, connect_timeout=self.config.connect_timeout_seconds,
                read_timeout=self.config.read_timeout_seconds)
            if response.status_code != 200:
                raise ValueError()
            result = json.loads(response.text)
            if not isinstance(result, dict) or str(result.get("code")) != "200" or not isinstance(result.get("data"), list):
                raise ValueError()
            return result["data"]
        except (PermissionDenied, ValidationError):
            raise
        except Exception:
            raise ValidationError("华磊查询失败；未自动重试。") from None

    def discover_warehouses(self):
        rows = self._request("getWarehouse")
        seen, result = set(), []
        for row in rows:
            if not isinstance(row, dict) or not _warehouse_code(row.get("code")) or row["code"] in seen:
                raise ValidationError("华磊仓库列表缺少有效且唯一的仓库编码。")
            name = row.get("warehouseName") or row.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValidationError("华磊仓库列表缺少仓库名称。")
            seen.add(row["code"])
            result.append({"code": row["code"], "name": name.strip()})
        return result

    def fetch_inventory(self, skus=None):
        warehouse = self.authorization.external_warehouse_code
        values = [] if skus is None else skus
        if not _warehouse_code(warehouse):
            raise PermissionDenied("华磊授权仓库编码无效。")
        if not isinstance(values, (list, tuple)) or len(values) > 100 or any(not isinstance(s, str) or not s.isascii() or not s.strip() or "," in s for s in values):
            raise ValidationError("华磊 SKU 查询范围无效，最多100个。")
        if len(set(values)) != len(values):
            raise ValidationError("华磊 SKU 查询范围不能重复。")
        body = {"warehouseCode": warehouse}
        if values:
            body["sku"] = ",".join(values)
        rows = self._request("searchInventory", json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        seen = set()
        requested = set(values)
        for row in rows:
            if not isinstance(row, dict) or row.get("warehouseCode") != warehouse:
                raise ValidationError("华磊库存响应超出当前仓库授权。")
            sku = row.get("sku")
            if not isinstance(sku, str) or not sku or sku in seen:
                raise ValidationError("华磊库存响应 SKU 缺失或重复。")
            if requested and sku not in requested:
                raise ValidationError("华磊库存响应包含未请求的 SKU。")
            seen.add(sku)
            for field in ("onloadQty", "onShelfQty", "frozenQty", "availableQty", "checkFrozenQty"):
                if field == "checkFrozenQty" and field not in row:
                    continue
                value = row.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValidationError("华磊库存响应数量非法。")
        return rows

    def discover_shipways(self):
        return self._request("getShipway")
