"""WB FBW inventory report client and strict warehouse-row normalization.

Contract: https://dev.wildberries.ru/en/docs/openapi/reports
"""
import json
import urllib.parse
from datetime import timedelta
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .readonly_clients import ReadonlyClientBase, ReadonlyConfigurationError
from .production_settings import get_runtime_platform_config
from .oauth_errors import OAuthFlowError, OAUTH_RATE_LIMITED

# Report is requested in English so names have one stable language.
SUMMARY_ROWS = {"Total in warehouses", "To the client", "From the client"}


def normalize_wb_report(payload):
    if not isinstance(payload, list):
        raise ValidationError("WB inventory report must be an array.")
    records = []
    identities = set()
    for product in payload:
        if not isinstance(product, dict) or not product.get("barcode") or not isinstance(product.get("warehouses"), list):
            raise ValidationError("WB report must include SKU barcodes and warehouse rows.")
        for warehouse in product["warehouses"]:
            if not isinstance(warehouse, dict):
                raise ValidationError("WB returned an invalid warehouse row.")
            name = str(warehouse.get("warehouseName") or "").strip()
            quantity = warehouse.get("quantity")
            if not name or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
                raise ValidationError("WB warehouse name and non-negative quantity are required.")
            if name in SUMMARY_ROWS:
                continue
            identity = (str(product["barcode"]), name)
            if identity in identities:
                raise ValidationError("WB report repeats a SKU and warehouse identity.")
            identities.add(identity)
            records.append({
                "source_sku": str(product["barcode"]), "seller_sku": str(product.get("vendorCode") or ""),
                "platform_product_id": str(product.get("nmId") or ""),
                "platform_variant_id": str(product["barcode"]), "warehouse_name": name,
                "external_warehouse_code": name, "on_hand_qty": quantity,
            })
    return records


class WildberriesStockClient(ReadonlyClientBase):
    HOST = "https://seller-analytics-api.wildberries.ru"
    COMMON_HOST = "https://common-api.wildberries.ru"
    MARKETPLACE_HOST = "https://marketplace-api.wildberries.ru"
    PATH = "/api/v1/warehouse_remains"

    def preflight(self, *, for_verification=False):
        super().preflight(allow_unverified_config=for_verification)
        runtime = get_runtime_platform_config("wildberries") or {}
        modes = self._fulfillment_modes()
        platform_stock = not modes or bool(set(modes) & {"platform_fulfillment", "hybrid"})
        if not for_verification and not platform_stock:
            raise ReadonlyConfigurationError("FBS store inventory comes from its shared third-party warehouse.")
        if (not for_verification or platform_stock) and not runtime.get("inventory_contract_approved"):
            raise ReadonlyConfigurationError("WB inventory contract has not been approved.")
        if self.authorization is None or self.authorization.status not in ({"pending", "active"} if for_verification else {"active"}):
            raise ReadonlyConfigurationError("An active store authorization is required.")

    def _fulfillment_modes(self):
        return getattr(getattr(self.authorization, "store", None), "fulfillment_modes", None) or []

    def verify_credentials(self):
        self.preflight(for_verification=True)
        payload = self._get("/api/v1/seller-info", host=self.COMMON_HOST)
        seller_id = payload.get("sid") if isinstance(payload, dict) else None
        country = payload.get("country") if isinstance(payload, dict) else None
        if not isinstance(seller_id, str) or not seller_id.strip() or not isinstance(country, str) or not country.strip():
            raise ValidationError("WB seller-info response did not confirm seller identity and country.")
        modes = self._fulfillment_modes()
        if "third_party_warehouse" in modes or "hybrid" in modes:
            warehouses = self._get("/api/v3/warehouses", host=self.MARKETPLACE_HOST)
            if not isinstance(warehouses, list) or any(not isinstance(item, dict) or type(item.get("id")) is not int for item in warehouses):
                raise ValidationError("WB FBS warehouse read permission was not confirmed.")
        if not modes or set(modes) & {"platform_fulfillment", "hybrid"}:
            report = self._get(self.PATH, {"locale": "en", "groupByBarcode": "true"})
            task_id = (report.get("data") or {}).get("taskId") if isinstance(report, dict) else None
            if not isinstance(task_id, str) or not task_id:
                raise ValidationError("WB Analytics permission was not confirmed.")
        return {"credential_valid": True, "seller_id": seller_id.strip(), "country": country.strip()}

    def _get(self, path, query=None, *, host=None):
        token = self.custody.retrieve_access_token(self.authorization.token_id)
        if not isinstance(token, str) or not token:
            raise ReadonlyConfigurationError("The WB API token is unavailable in custody.")
        host = host or self.HOST
        if host not in {self.HOST, self.COMMON_HOST, self.MARKETPLACE_HOST}:
            raise ReadonlyConfigurationError("WB API host is not in the approved host set.")
        url = host + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        response = self.http.request("GET", url, headers={"Authorization": token}, diagnostic_platform="wildberries", retry=False)
        if response.status_code == 204:
            raise ValidationError("WB returned no report payload; the snapshot remains unpublished.")
        try:
            return response.json()
        except (ValueError, TypeError) as exc:
            raise ValidationError("WB returned an invalid JSON report.") from exc

    def fetch_inventory(self, cursor, scope):
        try:
            return self._fetch_inventory(cursor, scope)
        except OAuthFlowError as exc:
            if exc.controlled_code != OAUTH_RATE_LIMITED:
                raise
            delay = max(1, int(getattr(exc, "retry_after", 900)))
            if delay > 3600:
                raise ReadonlyConfigurationError("WB rate delay exceeds the approved continuation bound.") from None
            return {"records": [], "next_cursor": cursor or json.dumps({"phase": "create"}), "defer_seconds": delay}

    def _fetch_inventory(self, cursor, scope):
        if cursor == json.dumps({"phase": "create"}):
            cursor = None
        profile = scope.get("wb_token_profile", "personal")
        if profile not in {"personal", "service", "base_with_secret", "base"}:
            raise ReadonlyConfigurationError("Unsupported WB token rate profile.")
        status_delay = 900 if profile == "base" else 5
        if not cursor:
            payload = self._get(self.PATH, {"locale": "en", "groupByBarcode": "true", "groupBySa": "true", "groupByNm": "true", "groupBySize": "true"})
            task_id = (payload.get("data") or {}).get("taskId") if isinstance(payload, dict) else None
            if not isinstance(task_id, str) or not task_id:
                raise ValidationError("WB did not return a report task ID.")
            state = {"task_id": task_id, "phase": "status", "created_at": self.now().isoformat()}
            return {"records": [], "next_cursor": json.dumps(state), "defer_seconds": status_delay}
        try:
            state = json.loads(cursor)
            task_id = state["task_id"]
            created_at = timezone.datetime.fromisoformat(state["created_at"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ReadonlyConfigurationError("The WB report cursor is invalid.") from exc
        try:
            completed_at = timezone.datetime.fromisoformat(state.get("completed_at", state["created_at"]))
        except (ValueError, TypeError):
            raise ReadonlyConfigurationError("The WB completion timestamp is invalid.") from None
        if timezone.is_naive(created_at) or timezone.is_naive(completed_at):
            raise ReadonlyConfigurationError("WB report timestamps must include a timezone.")
        if ((state.get("phase") == "download" and self.now() - completed_at >= timedelta(hours=2))
                or self.now() - created_at >= timedelta(hours=24)):
            raise ReadonlyConfigurationError("WB report expired; start a fresh synchronization run.")
        if not isinstance(task_id, str) or not task_id:
            raise ReadonlyConfigurationError("The WB report task ID is missing.")
        task_path = self.PATH + "/tasks/" + urllib.parse.quote(task_id, safe="")
        if state.get("phase") == "status":
            payload = self._get(task_path + "/status")
            status = (payload.get("data") or {}).get("status") if isinstance(payload, dict) else None
            if status == "done":
                state["phase"] = "download"
                state["completed_at"] = self.now().isoformat()
                return {"records": [], "next_cursor": json.dumps(state)}
            if status in {"new", "processing"}:
                return {"records": [], "next_cursor": json.dumps(state), "defer_seconds": status_delay}
            raise ReadonlyConfigurationError("WB report failed or returned an unknown report status.")
        if state.get("phase") != "download":
            raise ReadonlyConfigurationError("The WB report cursor phase is invalid.")
        return {"records": normalize_wb_report(self._get(task_path + "/download")), "next_cursor": None}
