"""Ozon Seller FBO stock reads. Secrets are resolved from approved custody only.

Contract evidence: /v3/product/list, /v1/analytics/stocks and the redacted
2026-12-03 live response schema. Unknown stock categories stay unknown; no
sum of provider status counters is presented as physical on-hand inventory.
"""
import json
import hashlib

from rest_framework.exceptions import ValidationError

from .oauth_errors import OAuthFlowError, OAUTH_RATE_LIMITED
from .production_settings import get_runtime_platform_config
from .readonly_clients import ReadonlyClientBase, ReadonlyConfigurationError


def _positive_id(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
        return str(int(value))
    raise ValidationError("Ozon returned an invalid positive identifier.")


def normalize_ozon_stocks(payload, requested_skus):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValidationError("Ozon stock response must include an items array.")
    requested = {_positive_id(value) for value in requested_skus}
    records, identities = [], set()
    for item in payload["items"]:
        if not isinstance(item, dict):
            raise ValidationError("Ozon returned a malformed stock row.")
        sku = _positive_id(item.get("sku"))
        identifier = item.get("warehouse_id")
        # Ozon returns signed IDs for sorting locations (placement_zone=SORT).
        # Treat the provider's ID as opaque and retain its sign.
        if type(identifier) is not int or identifier == 0:
            raise ValidationError("Ozon returned an invalid warehouse identifier.")
        warehouse_id = str(identifier)
        name = item.get("warehouse_name")
        if sku not in requested or not isinstance(name, str) or not name.strip():
            raise ValidationError("Ozon stock row is outside the requested SKU or warehouse scope.")
        location_type = item.get("placement_zone", "")
        if not isinstance(location_type, str) or len(location_type) > 40:
            raise ValidationError("Ozon warehouse placement zone is invalid.")
        identity = (sku, warehouse_id)
        if identity in identities:
            # placement_zone/cluster counters must never be summed speculatively.
            raise ValidationError("Ozon repeats a SKU/warehouse identity; the batch remains unpublished.")
        identities.add(identity)
        metrics = {}
        for key, value in item.items():
            if key.endswith("_stock_count") or key.startswith("outbound_") or key in {"inbound_replenishment", "stock_not_being_sold"}:
                if type(value) is not int or value < 0:
                    raise ValidationError("Ozon stock counters must be non-negative integers.")
                metrics[key] = value
        if "available_stock_count" not in metrics:
            raise ValidationError("Ozon did not provide its available stock counter.")
        records.append({
            "source_sku": sku, "platform_variant_id": sku,
            "seller_sku": str(item.get("offer_id") or ""),
            "external_warehouse_id": warehouse_id, "warehouse_name": name.strip(),
            "provider_location_type": location_type,
            "available_qty": metrics["available_stock_count"],
            "defective_qty": metrics.get("stock_defect_stock_count"),
            "provider_metrics": metrics,
        })
    return records


class OzonStockClient(ReadonlyClientBase):
    HOST = "https://api-seller.ozon.ru"
    PAGE_SIZE = 100

    def preflight(self, *, for_verification=False):
        super().preflight(allow_unverified_config=for_verification)
        if not (get_runtime_platform_config("ozon") or {}).get("inventory_contract_approved"):
            raise ReadonlyConfigurationError("Ozon inventory contract has not been approved.")
        allowed = {"pending", "active"} if for_verification else {"active"}
        if self.authorization is None or self.authorization.status not in allowed:
            raise ReadonlyConfigurationError("A matching Ozon store authorization is required.")
        client_id = _positive_id(self.platform_config.get("client_id"))
        if self.authorization.platform_store_id != client_id:
            raise ReadonlyConfigurationError("Ozon Client-Id differs from the bound store identity.")

    def _post(self, path, body):
        if path not in {"/v3/product/list", "/v3/product/info/list", "/v1/analytics/stocks"}:
            raise ReadonlyConfigurationError("Unsupported Ozon read-only endpoint.")
        key = self.custody.retrieve_access_token(self.authorization.token_id)
        if not isinstance(key, str) or not key:
            raise ReadonlyConfigurationError("Ozon API key is unavailable in custody.")
        response = self.http.request("POST", self.HOST + path, json_body=body,
            headers={"Client-Id": _positive_id(self.platform_config.get("client_id")), "Api-Key": key},
            diagnostic_platform="ozon", retry=False,
            read_timeout=30 if path == "/v1/analytics/stocks" else 8)
        if response.status_code != 200:
            raise ValidationError("Ozon did not return a complete read-only response.")
        try:
            result = response.json()
        except (TypeError, ValueError):
            raise ValidationError("Ozon returned invalid JSON.") from None
        if not isinstance(result, dict):
            raise ValidationError("Ozon returned an invalid response object.")
        return result

    @staticmethod
    def _products(payload):
        result = payload.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise ValidationError("Ozon product response must include result.items.")
        return result

    def verify_credentials(self):
        self.preflight(for_verification=True)
        products = self._products(self._post("/v3/product/list", {
            "filter": {"visibility": "ALL"}, "last_id": "", "limit": 1}))
        skus = self._skus(products["items"])
        if skus:
            normalize_ozon_stocks(self._post("/v1/analytics/stocks", {"skus": [int(sku) for sku in skus]}), skus)
        else:
            # A product-list permission alone does not prove stock permission.
            raise ReadonlyConfigurationError("Ozon inventory verification requires a catalog SKU.")
        return {"credential_valid": True, "client_id": _positive_id(self.platform_config.get("client_id"))}

    def _skus(self, items):
        products, resolved_skus, missing = [], {}, []
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("Ozon returned an invalid product row.")
            product_id = _positive_id(item.get("product_id"))
            if product_id in products:
                raise ValidationError("Ozon repeats a product within a catalog page.")
            products.append(product_id)
            if item.get("sku"):
                resolved_skus[product_id] = _positive_id(item["sku"])
            else:
                missing.append(product_id)
        if missing:
            details = self._post("/v3/product/info/list", {"product_id": [int(value) for value in missing]}).get("items")
            if not isinstance(details, list):
                raise ValidationError("Ozon product detail response must include items.")
            resolved = set()
            for item in details:
                if not isinstance(item, dict):
                    raise ValidationError("Ozon returned a malformed product detail.")
                product_id = _positive_id(item.get("id"))
                if product_id not in missing or product_id in resolved:
                    raise ValidationError("Ozon product detail scope differs from the requested page.")
                resolved.add(product_id)
                resolved_skus[product_id] = _positive_id(item.get("sku"))
            if resolved != set(missing):
                raise ValidationError("Ozon omitted product SKU details; the batch remains unpublished.")
        skus = [resolved_skus[product] for product in products]
        if len(skus) != len(set(skus)):
            raise ValidationError("Ozon repeats a SKU within a product page.")
        return skus

    def fetch_inventory(self, cursor, scope):
        try:
            return self._fetch_inventory(cursor)
        except OAuthFlowError as exc:
            if exc.controlled_code != OAUTH_RATE_LIMITED:
                raise
            delay = max(1, int(getattr(exc, "retry_after", 300)))
            if delay > 3600:
                raise ReadonlyConfigurationError("Ozon rate wait exceeds the approved continuation bound.") from None
            return {"records": [], "next_cursor": cursor or '{"last_id":"","seen":0}', "defer_seconds": delay}

    def _fetch_inventory(self, cursor):
        try:
            state = json.loads(cursor) if cursor else {"last_id": "", "seen": 0}
            if not isinstance(state, dict) or not isinstance(state.get("last_id"), str) or type(state.get("seen")) is not int or state["seen"] < 0:
                raise ValueError()
        except (ValueError, TypeError):
            raise ReadonlyConfigurationError("Ozon product cursor is invalid.") from None
        result = self._products(self._post("/v3/product/list", {
            "filter": {"visibility": "ALL"}, "last_id": state["last_id"], "limit": self.PAGE_SIZE}))
        items = result["items"]
        if len(items) > self.PAGE_SIZE:
            raise ValidationError("Ozon exceeded the requested product page size.")
        total = result.get("total_items", result.get("total"))
        if type(total) is not int or total < 0:
            raise ValidationError("Ozon total_items must be a non-negative integer.")
        expected = state.get("expected", total)
        if expected is not None and (type(expected) is not int or expected < 0):
            raise ReadonlyConfigurationError("Ozon expected catalog count is invalid.")
        if expected is not None and total is not None and expected != total:
            raise ValidationError("Ozon catalog changed during collection; restart a fresh snapshot.")
        seen = state["seen"] + len(items)
        if expected is not None and (seen > expected or not items and seen != expected):
            raise ValidationError("Ozon catalog page count is incomplete or inconsistent.")
        if not items:
            return {"records": [], "next_cursor": None, "catalog_products": [], "catalog_seen": seen,
                    "catalog_total": expected, "catalog_page_key": hashlib.sha256((cursor or "").encode()).hexdigest()}
        skus = self._skus(items)
        payload = self._post("/v1/analytics/stocks", {"skus": [int(sku) for sku in skus]})
        records = normalize_ozon_stocks(payload, skus)
        if expected is not None and seen == expected:
            next_cursor = None
        else:
            last_id = result.get("last_id")
            if not isinstance(last_id, str) or not last_id or last_id == state["last_id"]:
                raise ValidationError("Ozon catalog did not advance its pagination cursor.")
            next_state = {"last_id": last_id, "seen": seen}
            if expected is not None:
                next_state["expected"] = expected
            next_cursor = json.dumps(next_state, separators=(",", ":"))
            if len(next_cursor) > 255:
                raise ValidationError("Ozon cursor exceeds the durable cursor limit.")
        return {"records": records, "next_cursor": next_cursor,
                "catalog_products": [{"source_product_id": _positive_id(item["product_id"]), "source_sku": sku}
                                     for item, sku in zip(items, skus)],
                "catalog_seen": seen, "catalog_total": expected,
                "catalog_page_key": hashlib.sha256((cursor or "").encode()).hexdigest()}
