"""Allowlisted marketplace discount APIs; no HTTP/business write retries."""
import json
import hashlib
import re
import time
from collections import Counter
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.integrations.capability import require_live_mode
from apps.integrations.credential_access import CredentialAccessError, retrieve_marketplace_credentials, require_token_validity
from apps.integrations.developer_transport import gateway_transport
from apps.integrations.live_providers import _hmac_sha256, _lazada_sign, _tiktok_sign
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.production_settings import get_runtime_platform_config
from .domain import digest, matches, text
from .models import AppPacer

MAX_ITEMS = 10000
MAX_PAGES = 1000
TK_BASE = "/promotion/202309/activities"
SP_READS = {"get_discount_list", "get_discount"}
SP_WRITES = {"add_discount", "update_discount", "add_discount_item", "update_discount_item",
             "delete_discount_item", "end_discount", "delete_discount"}
HOSTS = {
    "shopee": {"https://partner.shopeemobile.com", "https://openplatform.shopee.cn"},
    "tiktok": {"https://open-api.tiktokglobalshop.com"},
}
LZ_HOSTS = {"PH": "https://api.lazada.com.ph/rest", "MY": "https://api.lazada.com.my/rest",
            "TH": "https://api.lazada.co.th/rest", "SG": "https://api.lazada.sg/rest",
            "VN": "https://api.lazada.vn/rest", "ID": "https://api.lazada.co.id/rest"}


_LZ_REASONS = {
    "ApiCallLimit": "接口限流", "IllegalAccessToken": "授权凭据无效",
    "IncompleteSignature": "签名不完整", "InvalidSignature": "签名无效",
    "MissingParameter": "缺少参数", "InvalidParameter": "参数无效",
    "InsufficientPermission": "接口权限不足", "ServiceUnavailable": "平台服务不可用",
    "BIZ_CHECK_NO_EDIT_ITEM_LOCK": "商品编辑受限",
}


def _platform_hint(row):
    # Free text can contain credentials or customer data. Only return fixed labels.
    fields = ("message", "msg", "fail_message", "error_msg", "fail_msg", "error_message",
              "error_description", "reason", "fail_reason", "error_reason", "description")
    text = "\n".join(row[k][:512].lower() for k in fields if isinstance(row.get(k), str))
    for marker, label in (
        ("below the minimum price", "低于平台最低价"), ("lower than the minimum price", "低于平台最低价"),
        ("exceeds the maximum price", "高于平台最高价"), ("discount exceeds the maximum", "折扣超过平台上限"),
        ("promotion conflict", "促销活动冲突"), ("already participating in another promotion", "促销活动冲突"),
        ("insufficient stock", "可用库存不足"), ("out of stock", "可用库存不足"),
        ("product has been deleted", "商品已删除"), ("sku does not exist", "规格不存在"),
        ("product does not exist", "商品不存在"), ("promotion has ended", "活动已结束"),
        ("price is locked", "平台提示价格锁定"), ("price has been locked", "平台提示价格锁定"),
        ("seller_not_permitted", "卖家权限受限"), ("invalid signature", "签名无效"),
        ("specialprice must be lower than price", "促销价须低于原价"),
        ("invalid price", "价格无效"), ("invalid model_id", "规格标识无效 model_id"),
        ("invalid item_id", "商品标识无效 item_id"), ("too many requests", "接口限流"),
        ("permission denied", "接口权限不足"), ("access token expired", "授权已过期"),
        ("discount has ended", "活动已结束"), ("products is required", "缺少商品列表 products"),
    ):
        if marker in text and not any(neg + marker in text for neg in ("not ", "no ", "never ")):
            return label
    return ""


_SP_BUSINESS_WORDS = frozenset("""
    a an the this these your and or at in on of to for from with by is are has have been be
    can cannot not could must should only already another other currently due please try again later
    item items product products model models sku variation variations seller shop price prices
    discount discounts promotion promotions campaign campaigns activity flash sale deal voucher
    min max minimum maximum original current promotional discounted special base lowest highest
    range limit limited purchase quantity stock amount percentage rate ratio value required
    lower higher less more greater than too low high exceeds exceed below above between
    invalid valid unavailable eligible ineligible locked restricted active ongoing upcoming
    ended expired deleted disabled participating joined under review conflict failed error
    update updated change changed add added edit edited allow allowed support supported
""".split())


def _shopee_business_message(row):
    # Whole-message allowlist: never forward arbitrary response text or identifiers.
    for key in ("fail_message", "fail_msg", "fail_error", "message", "error_msg", "reason"):
        value = row.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z ,.!-]{1,96}", value):
            continue
        words = re.findall("[a-z]+", value.lower())
        if len(words) >= 3 and set(words) <= _SP_BUSINESS_WORDS:
            return "Shopee: " + value.strip()
    return ""


def _shopee_reason(row):
    reasons = {"error_auth": "授权校验失败", "error_sign": "签名无效", "error_param": "参数无效",
               "error_permission": "接口权限不足", "error_server": "平台服务异常",
               "error_limit": "接口限流", "error_token": "授权凭据无效"}
    # A generic envelope error must not hide a model-specific code.
    fields = ("fail_error_code", "error_code", "fail_error", "code", "error")
    reason = _platform_hint(row) or _platform_hint({"message": row.get("fail_error"), "msg": row.get("error")})
    reason = reason or _shopee_business_message(row)
    for field in fields:
        value = row.get(field)
        if type(value) not in (str, int) or not value:
            continue
        code = str(value).strip()
        if code in reasons:
            return f"code={code} {reason or reasons[code]}"
        # Accept structured business identifiers only, never raw response text.
        if len(code) > 96 or re.search(
            r"token|secret|password|cookie|sign(?:ature)?(?:[._-]|$)|credential|authorization|api[_-]?key|[a-z0-9]{24,}",
            code, re.I,
        ):
            continue
        if not re.fullmatch(
            r"-?[0-9]{1,12}|[A-Za-z]{1,10}-?[0-9]{1,10}|"
            r"[A-Za-z][A-Za-z0-9_]{0,20}(?:[.][A-Za-z0-9_-]+)+|"
            r"(?i:discount|error|item|model|product|promotion|price|shop|sku)_[A-Za-z0-9_-]+",
            code,
        ):
            continue
        hint = _platform_hint({"message": code.lower().replace("_", " ").replace("model id", "model_id").replace("item id", "item_id")})
        return f"code={code} {reason or hint}".rstrip()
    if reason:
        return reason
    if any(row.get(k) for k in fields):
        return "未识别平台错误码"
    return "未识别逐项原因" if any(row.get(k) for k in ("message", "msg", "fail_message", "reason", "error_msg")) else "未取得具体错误信息"


def _lazada_diagnostic(response, payload):
    # Only emit known labels and bounded platform codes.
    parts = []
    status = getattr(response, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        parts.append(f"HTTP {status}")
    if not isinstance(payload, dict):
        return " ".join(parts)
    data = payload.get("data")
    detail = payload.get("detail") or (data.get("detail") if isinstance(data, dict) else None)
    entries = detail[:8] if isinstance(detail, list) else [detail]
    for row in [payload, *entries]:
        if not isinstance(row, dict):
            continue
        code = row.get("code") or row.get("error_code")
        if type(code) in (str, int) and code:
            key = str(code)
            if key in _LZ_REASONS:
                label = f"code={key} {_LZ_REASONS[key]}"
            elif re.fullmatch("(?:E)?[0-9]{1,8}", key):
                label = "code=" + key
            else:
                label = "未识别平台错误码"
            if label not in parts:
                parts.append(label)
        reason = _platform_hint(row)
        if reason and reason not in parts:
            parts.append(reason)
        message = row.get("message") or row.get("msg")
        if isinstance(message, str):
            hint = message[:512].lower()
            if "sku_price" in hint and "SKU_PRICE" not in parts:
                parts.append("SKU_PRICE")
        field = row.get("field")
        if field in ("SKU_PRICE", "SellerSku", "SkuId", "SpecialPrice", "SpecialFromDate", "SpecialToDate"):
            if field not in parts:
                parts.append(field)
    return " ".join(parts)[:156]


class PlatformFailure(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class TikTokReadThrottled(PlatformFailure):
    pass


class CatalogueShapeMismatch(ValidationError):
    """Historical item-level data cannot be mapped onto today's SKU structure."""


def check_sync_binding(target, platform, auth):
    key = "sp_binding_v1" if platform == "shopee" else "sync_binding_v1"
    if target.get(key) != sp_binding(auth):
        raise ValidationError("同步期间店铺授权已变化，请重新同步。")


def sp_binding(auth):
    # Never include rotating credentials or their refresh timestamps.
    identity = [auth.pk, auth.tenant_id, auth.store_id, auth.platform, auth.region,
                auth.platform_store_id, auth.platform_identity_key, auth.active_platform_identity_key,
                auth.active_store_binding_key, auth.merchant_subject_id, auth.integration_config_id,
                auth.authorized_at, auth.status, auth.revoked_at, auth.scopes]
    return hashlib.sha256(json.dumps(identity, default=str, sort_keys=True).encode()).hexdigest()


def authorization(store, platform):
    rows = list(MarketplaceStoreAuthorization.objects.filter(
        tenant_id=store.tenant_id, store=store, platform=platform, status="active",
    ).select_related("integration_config")[:10])
    rows = [a for a in rows if (a.integration_config.platform_config or {}).get("api_type", "marketplace") == "marketplace"]
    if store.status != "active" or len(rows) != 1:
        raise ValidationError("未找到唯一有效的商城店铺授权，请从店铺API接入完成授权。")
    try:
        require_token_validity(rows[0], minimum_validity_seconds=60)
    except CredentialAccessError as exc:
        raise ValidationError(str(exc)) from None
    return rows[0]


def capability(store, platform, auths):
    rows = [a for a in auths if a.store_id == store.pk and a.platform == platform
            and (a.integration_config.platform_config or {}).get("api_type", "marketplace") == "marketplace"
            and a.status == "active"]
    if len(rows) != 1:
        return {"state": "unauthorized", "label": "未授权", "read": False, "write": False}
    auth = rows[0]
    try:
        require_token_validity(auth, minimum_validity_seconds=60)
    except Exception:
        return {"state": "expired", "label": "授权待恢复", "read": False, "write": False}
    scopes = set(auth.scopes or [])
    read = platform != "tiktok" or "seller.promotion.info" in scopes
    write = read and (platform != "tiktok" or "seller.promotion.write" in scopes)
    return {"state": "authorized" if read else "scope_missing", "label": "已授权，尚未验证" if read else "缺少促销读取权限",
            "read": read, "write": write, "validated": False}


def numeric(value):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise InvalidOperation
        return str(number)
    except InvalidOperation:
        raise ValidationError("平台返回无效金额；未保存不完整活动。") from None


def _tiktok_original_price(price):
    return numeric(price.get("sale_price", price.get("amount")))


def normalize_status(value):
    return {"NOT_START": "upcoming", "ONGOING": "ongoing", "EXPIRED": "expired",
            "DEACTIVATED": "deactivated", "DRAFT": "draft"}.get(str(value), str(value).lower())


def normalized_activity(raw, platform):
    return {"external_id": str(raw.get("discount_id") if platform == "shopee" else raw.get("id") or raw.get("activity_id") or ""),
            "name": str(raw.get("discount_name") or raw.get("title") or ""),
            "kind": "FIXED_PRICE" if platform == "shopee" else raw.get("activity_type", ""),
            "product_level": raw.get("product_level", "VARIATION"),
            "status": normalize_status(raw.get("status")),
            "start": raw.get("start_time", raw.get("begin_time")), "end": raw.get("end_time")}


def normalized_items(raw_items, platform):
    result = []
    for product in raw_items:
        pid = str(product.get("item_id") if platform == "shopee" else product.get("id") or product.get("item_id") or "")
        models = product.get("model_list") if platform == "shopee" else product.get("skus")
        has_variants = bool(models)
        models = models or [product]
        for sku in models:
            spec = sku.get("sales_attributes") or []
            values = [str(v.get("value_name") or v.get("value") or "") for v in spec if isinstance(v, dict)]
            if not values and sku.get("model_name"):
                values = [x.strip() for x in str(sku["model_name"]).split(",", 1)]
            current = sku.get("model_promotion_price", sku.get("item_promotion_price", product.get("item_promotion_price")))
            original = sku.get("model_original_price", sku.get("original_price", product.get("item_original_price")))
            if platform == "tiktok":
                current = (sku.get("activity_price") or {}).get("amount", sku.get("activity_price_amount"))
                original = (sku.get("original_price") or {}).get("amount") if isinstance(sku.get("original_price"), dict) else sku.get("original_price")
            result.append({"product_id": pid, "sku_id": str(sku.get("model_id", 0) if platform == "shopee" else sku.get("id") or "0"),
                           "seller_sku": str(sku.get("model_sku") or sku.get("seller_sku") or (product.get("item_sku") if not has_variants else "") or ""),
                           "spu": str(product.get("item_sku") or product.get("seller_sku") or ""),
                           "spec1": values[0] if values else "", "spec2": values[1] if len(values) > 1 else "",
                           "original_price": numeric(original), "price": numeric(current), "discount": numeric(sku.get("discount", product.get("discount"))),
                           "purchase_limit": sku.get("quantity_per_user", product.get("purchase_limit")), "start": "", "end": ""})
            if len(result) > MAX_ITEMS:
                raise ValidationError("单活动超过10000个SKU，请拆分活动；未返回部分数据。")
    return result


class DiscountAdapter:
    def __init__(self, store, platform):
        self.store, self.platform = store, platform
        self.guard = None
        self.read_observer = None
        self.metrics = Counter()
        self.enrichment_cache = None
        self.detail_checkpoint = None
        self.save_checkpoint = None
        self.sync_checkpoint = None
        self.read_rules = None
        self.read_products = None
        self.strict_current_targets = False
        self.read_targets = None

    def detail_for_rules(self, external_id, rules):
        self.rule_index = {}
        for rule in rules:
            self.rule_index.setdefault(text(rule.get("spu")).partition("-")[0], []).append(rule)
        self.read_rules = rules
        try:
            metadata, items = self.detail(external_id)
            evidence = getattr(self, "match_evidence", None)
            if isinstance(evidence, dict):
                from .domain import observe
                if metadata.get("items_available") is False:
                    evidence["gap"] = True
                for item in items:
                    prefix = text(item.get("seller_sku")).partition("-")[0]
                    observe(evidence, self.rule_index.get(prefix, ()), item, self.platform)
            return metadata, [i for i in items if self._matches_rule(i)]
        finally:
            self.read_rules = None
            self.rule_index = None

    def _sp_product_index(self, cutoff):
        from apps.integrations.models import SyncRun, SyncRawEnvelope
        from apps.integrations.raw_services import load_raw_payload

        auth = authorization(self.store, "shopee")
        run = SyncRun.objects.filter(
            tenant_id=self.store.tenant_id, sync_job__tenant_id=self.store.tenant_id, sync_job__store_authorization=auth,
            sync_job__integration_config_id=auth.integration_config_id,
            sync_job__resource_type="platform_product", status="success",
            started_at__gte=cutoff).order_by("-started_at", "-pk").first()
        empty = (None, {}, {})
        if not run or not auth.authorized_at or run.started_at <= auth.authorized_at:
            return empty
        # Bound the index to one adapter and one successful run, never retain prices.
        key = (sp_binding(auth), run.pk)
        if getattr(self, "_sp_index_key", None) != key:
            pages = SyncRawEnvelope.objects.filter(tenant_id=self.store.tenant_id, store=self.store,
                platform="shopee", sync_run=run).order_by("sequence")
            ids = list(pages.values_list("pk", flat=True)[:17])
            if not ids or len(ids) > 16:
                return empty
            labels, stamps, invalid = {}, {}, set()
            incomplete = set()
            count = 0
            for page_id in ids:
                if self.guard:
                    self.guard()
                try:
                    page = pages.get(pk=page_id)
                    if not page.payload_object_key:
                        return empty
                    records = load_raw_payload(page).get("records")
                    del page
                except (ValidationError, SyncRawEnvelope.DoesNotExist):
                    return empty
                if not isinstance(records, list) or len(records) > 10000:
                    return empty
                count += len(records)
                if count > 20000:
                    return empty
                page_keys = set()
                for row in records:
                    if not isinstance(row, dict):
                        return empty
                    pid = str(row.get("platform_product_id") or "")
                    sid = str(row.get("platform_variant_id") or "")
                    sku, stamp = row.get("platform_sku"), row.get("platform_updated_at")
                    if (not pid.isdigit() or pid == "0" or not sid.isdigit() or sid == "0"
                            or type(stamp) is not int or stamps.setdefault(pid, stamp) != stamp
                            or (pid, sid) in page_keys):
                        invalid.add(pid)
                        continue
                    # Adjacent sync pages can overlap. Only identical labels at the
                    # same product version may be collapsed across pages.
                    page_keys.add((pid, sid))
                    if not isinstance(sku, str) or not sku.strip() or len(sku) > 160:
                        incomplete.add((pid, sid))
                    elif labels.get(pid, {}).get(sid, sku) != sku:
                        invalid.add(pid)
                    else:
                        labels.setdefault(pid, {})[sid] = sku
                del records
            for pid, sid in incomplete:
                labels.get(pid, {}).pop(sid, None)
            for pid in invalid:
                labels.pop(pid, None)
            self._sp_index_key = key
            self._sp_index = labels, stamps
        return run.started_at, *self._sp_index

    def _sp_unrelated(self, external_id, items):
        # Only narrow the initial rule scan. Never supply saved prices or write identities.
        from .models import Activity, Attempt

        links = {}
        for row in items:
            links.setdefault(row["product_id"], []).append(row)
        if not 3 <= len(links) <= 500 or not self.store or not self.read_rules:
            return set()
        cutoff = timezone.now() - timedelta(hours=24)
        activity = Activity.objects.filter(store=self.store, tenant_id=self.store.tenant_id, platform="shopee",
            external_id=external_id, status="ongoing", items_available=True, synced_at__gte=cutoff).first()
        versions = {}
        if activity:
            snapshot = Attempt.objects.filter(store=self.store, batch__tenant_id=self.store.tenant_id,
                batch__platform="shopee", batch__source="sync", status="succeeded", created_at__gte=cutoff,
                target__scope="full", target__sync_generation=str(activity.generation)).values_list(
                    "created_at", "target__sp_binding_v1").first()
            if not snapshot:
                return set()
            start, binding = snapshot
            auth = authorization(self.store, "shopee")
            if (binding and binding != sp_binding(auth)) or (not binding and auth.updated_at >= start):
                return set()
            saved = {}
            for pid, sid, sku in activity.items.values_list("product_id", "sku_id", "seller_sku").iterator(chunk_size=200):
                saved.setdefault(pid, {})[sid] = sku
        else:
            start, saved, versions = self._sp_product_index(cutoff)
            if not saved:
                return set()
        candidates = []
        matched = False
        for pid, rows in links.items():
            labels = saved.get(pid, {})
            current_ids = {i["sku_id"] for i in rows}
            if (not labels or "0" in current_ids or len(current_ids) != len(rows)
                    or (not versions and set(labels) != current_ids)):
                continue
            if any(not labels.get(i["sku_id"], "").strip() or (i.get("seller_sku") and
                    i["seller_sku"] != labels[i["sku_id"]]) for i in rows):
                continue
            if any(self._matches_rule({"seller_sku": labels[sid]}) for sid in current_ids):
                matched = True
            elif any(not i.get("seller_sku") for i in rows):
                candidates.append(pid)
        # A partial product sync may omit the target itself. Read unknown links
        # live first. detail() expands the rest whenever any rule is unresolved.
        if len(candidates) < 2 or (not matched and (not versions or len(candidates) == len(links))):
            return set()
        unrelated = set()
        for offset in range(0, len(candidates), 50):
            group = candidates[offset:offset + 50]
            if len(group) < 2:
                break
            data = self.call("/api/v2/product/get_item_base_info", query={"item_id_list": ",".join(group)})
            products = data.get("item_list")
            if not isinstance(products, list) or len(products) > len(group):
                continue
            seen = set()
            for product in products:
                pid = str(product.get("item_id"))
                if pid in seen:
                    unrelated.discard(pid)
                    continue
                seen.add(pid)
                stamp = product.get("update_time")
                if (pid in group and product.get("has_model") is True and product.get("item_status") == "NORMAL"
                        and type(stamp) is int and 0 < stamp < start.timestamp() - 60
                        and (not versions or stamp == versions.get(pid))):
                    unrelated.add(pid)
        return unrelated

    def _matches_rule(self, item):
        rules = self.rule_index.get(text(item.get("seller_sku")).partition("-")[0])
        return bool(rules) and any(matches(r, item, self.platform) for r in rules)

    def detail_for_targets(self, external_id, targets):
        keys = {(t["product_id"], t["sku_id"]) for t in targets}
        self.read_products = {p for p, _ in keys}
        self.read_targets = keys
        if self.platform == "tiktok" and all(t.get("auth_id") and t.get("source_scope") == "quick" for t in targets):
            self._quick_sellers = {(t["product_id"], t["sku_id"]): t.get("seller_sku") for t in targets}
        try:
            metadata, items = self.detail(external_id)
            return metadata, [i for i in items if (i["product_id"], i["sku_id"]) in keys]
        finally:
            self.read_products = None
            self.read_targets = None
            self._quick_sellers = None

    def _pace(self, app_id):
        # Reuse the flash app-wide key, so discount requests cannot bypass its shared Shopee budget.
        key = digest(f"{self.platform}:pace:{app_id}") if self.platform != "shopee" else hashlib.sha256(f"shopee:pace:{app_id}".encode()).hexdigest()
        from apps.flash_sales.models import AppPacer as FlashPacer
        Model = FlashPacer if self.platform == "shopee" else AppPacer
        field = "next_request_at" if self.platform == "shopee" else "next_at"
        now = timezone.now()
        interval = 4
        if self.platform == "shopee":
            cooldown_key = hashlib.sha256(f"shopee:cooldown:{app_id}:app".encode()).hexdigest()
            cooldown = FlashPacer.objects.filter(pk=cooldown_key).first()
            if cooldown and cooldown.next_request_at > now:
                raise PlatformFailure("应用处于共享限流冷却期，未调用平台；请稍后手动重试。")
            if cooldown and cooldown.next_request_at > now - timedelta(seconds=120):
                interval = 8
        shared = self.platform in ("shopee", "tiktok")
        if not shared:
            Model.objects.get_or_create(pk=key, defaults={field: now})
        with transaction.atomic():
            locked = Model.objects.select_for_update()
            if shared:
                row, _ = locked.get_or_create(pk=key, defaults={field: now})
                now = timezone.now()
            else:
                row = locked.get(pk=key)
            scheduled = max(now, getattr(row, field))
            if (scheduled - now).total_seconds() > 30:
                raise PlatformFailure("应用请求繁忙，请稍后手动重试。")
            setattr(row, field, scheduled + timedelta(seconds=interval))
            row.save(update_fields=[field])
        time.sleep(max(0, (scheduled - timezone.now()).total_seconds()))

    def check_sync_binding(self, auth=None):
        if auth is None:
            auth = authorization(self.store, self.platform)
        check_sync_binding(self.sync_checkpoint.attempt.target, self.platform, auth)

    def call(self, path, method="GET", *, query=None, body=None, write=False):
        # Quick reads save completed pages, enrichment progress and the slice boundary.
        if self.sync_checkpoint is not None and not write:
            target = self.sync_checkpoint.attempt.target
            metrics = target.setdefault("perf4", {})
            metrics["reads"] = metrics.get("reads", 0) + 1
        if self.save_checkpoint and self.sync_checkpoint is None and not write and self.read_rules is None:
            self.save_checkpoint()
        if self.guard:
            self.guard()
        if not self.allowed(path, method, write):
            raise ValidationError("折扣接口不在允许范围。")
        auth = authorization(self.store, self.platform)
        if self.sync_checkpoint is not None:
            self.check_sync_binding(auth)
        if not getattr(settings, "DISCOUNTS_LIVE_ENABLED", False):
            raise ValidationError("折扣真实接口尚未启用；未调用平台。")
        require_live_mode("discount operations")
        config = auth.integration_config
        if not config.network_enabled or config.status not in {"verified", "active"}:
            raise ValidationError("店铺连接未启用。")
        if not config.sync_read_enabled:
            raise ValidationError("店铺读取能力未批准。")
        runtime = get_runtime_platform_config(self.platform)
        approved = getattr(settings, "DISCOUNTS_APPROVED_PLATFORMS", ())
        if self.platform not in approved or (write and not getattr(settings, "DISCOUNTS_WRITE_ENABLED", False)):
            raise ValidationError("该平台折扣接口合同或写入能力未批准。")
        if self.platform == "tiktok" and ("seller.promotion.write" if write else "seller.promotion.info") not in auth.scopes:
            raise ValidationError("商城授权缺少所需促销权限。")
        if self.store.business_model in {"full_managed", "semi_managed"}:
            raise ValidationError("托管店铺不在本期改价范围。")
        host = (LZ_HOSTS.get(auth.region) if self.platform == "lazada" else str(runtime.get("api_host") or "").rstrip("/"))
        if not host or (self.platform != "lazada" and host not in HOSTS[self.platform]):
            raise ValidationError("平台API主机不匹配。")
        app_id = str((config.platform_config or {}).get("partner_id" if self.platform == "shopee" else "app_key") or runtime.get("app_id") or "")
        if not app_id:
            raise ValidationError("应用标识尚未配置。")
        if self.platform == "shopee" and self.read_rules is not None:
            binding = sp_binding(auth)
            if getattr(self, "_sp_pass_binding", None) != binding:
                self._sp_pass_binding = binding
                self._sp_pass_labels = {}
        elif self.platform == "tiktok" and self.strict_current_targets:
            binding = sp_binding(auth)
            if getattr(self, "_tk_pass_binding", None) != binding:
                self._tk_pass_binding = binding
                self._tk_labels.clear()
        pace_start = time.monotonic()
        self._pace(app_id)
        self.metrics["pace_ms"] += round((time.monotonic() - pace_start) * 1000)
        secret, token = retrieve_marketplace_credentials(config, auth, minimum_validity_seconds=30)
        params = dict(query or {})
        if set(params) & {"access_token", "sign", "app_key", "partner_id", "timestamp", "shop_id", "shop_cipher"}:
            raise ValidationError("业务字段不能覆盖鉴权参数。")
        headers = {}
        raw = None
        if self.platform == "shopee":
            stamp = int(time.time())
            params.update(partner_id=app_id, timestamp=stamp, shop_id=auth.platform_store_id, access_token=token)
            params["sign"] = _hmac_sha256(secret, f"{app_id}{path}{stamp}{token}{auth.platform_store_id}")
        elif self.platform == "tiktok":
            secret = secret.strip()
            if not secret:
                raise ValidationError("平台应用签名配置不完整。")
            if not auth.shop_cipher:
                raise ValidationError("缺少店铺shop_cipher。")
            params.update(app_key=app_id, timestamp=int(time.time()), shop_cipher=auth.shop_cipher)
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")) if body is not None else ""
            params["sign"] = _tiktok_sign(path, params, secret, encoded)
            raw = encoded.encode() if body is not None else None
            headers = {"x-tts-access-token": token, "content-type": "application/json"}
        else:
            if body is not None:
                params["payload"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            params.update(app_key=app_id, timestamp=str(int(time.time() * 1000)), access_token=token, sign_method="sha256")
            params["sign"] = _lazada_sign(path, params, secret)
        if self.guard:
            self.guard()
        wire_diagnostic = {}
        def tiktok_transport(*args, **kwargs):
            if method == "PUT" and path.endswith("/products"):
                data = kwargs.get("data") or b""
                try:
                    sent_body = json.loads(data)
                    sent_products = sent_body.get("products") if isinstance(sent_body, dict) else None
                except (ValueError, TypeError):
                    sent_products = None
                wire_diagnostic["body_bytes"] = len(data)
                wire_diagnostic["wire_products"] = len(sent_products) if isinstance(sent_products, list) else 0
                wire_diagnostic["wire_skus"] = sum(len(p.get("skus") or []) for p in (sent_products or []) if isinstance(p, dict))
                wire_diagnostic["json_content_type"] = int(any(k.lower() == "content-type" and v == "application/json" for k, v in (kwargs.get("headers") or {}).items()))
            response = gateway_transport(*args, **kwargs)
            if response.status_code >= 400:
                try:
                    payload = response.json()
                    if isinstance(payload, dict):
                        wire_diagnostic["reason"] = _platform_hint(payload)
                    message = str(payload.get("message") or "").lower()
                    request_id = payload.get("request_id")
                    if isinstance(request_id, str) and re.fullmatch(r"[0-9]{14}[A-Fa-f0-9]{8,50}", request_id):
                        wire_diagnostic["request_id"] = request_id
                except (ValueError, TypeError, AttributeError):
                    message = ""
                # Fixed labels only; response messages and credential values never leave this scope.
                wire_diagnostic["fields"] = [field for field in ("activity_id", "activity_price_amount", "quantity_limit", "quantity_per_user", "products", "sku", "app_key", "shop_cipher", "access_token", "signature", "timestamp", "version") if field in message]
                wire_diagnostic["hints"] = [hint for hint in ("required", "missing", "invalid", "empty", "integer", "string", "json", "type", "format", "body") if hint in message]
            return response
        transport = gateway_transport
        lz_http = ""
        if self.platform in ("lazada", "shopee"):
            def transport(*args, **kwargs):
                nonlocal lz_http
                result = gateway_transport(*args, **kwargs)
                if result.status_code >= 300:
                    try:
                        error = result.json()
                    except (TypeError, ValueError):
                        error = None
                    if self.platform == "lazada":
                        lz_http = _lazada_diagnostic(result, error)
                    elif isinstance(error, dict):
                        wire_diagnostic["reason"] = _shopee_reason(error)
                return result
        request_start = time.monotonic()
        try:
            kwargs = {"headers": headers, "retry": False, "connect_timeout": 3, "read_timeout": 20}
            if self.platform == "lazada" and method == "POST":
                response = PlatformHttpClient(transport=transport, max_retries=0).request(method, host + path, form_body=params, **kwargs)
            else:
                if self.platform == "tiktok":
                    kwargs["raw_body"] = raw
                    kwargs["diagnostic_platform"] = self.platform
                else:
                    kwargs["json_body"] = body
                response = PlatformHttpClient(transport=tiktok_transport if self.platform == "tiktok" else transport, max_retries=0).request(method, host + path + "?" + urlencode(params), **kwargs)
            payload = response.json()
        except Exception as exc:
            if not write and self.read_observer:
                self.read_observer(False, "平台读取失败，请稍后重试。")
            diagnostic = ""
            if self.platform == "lazada":
                category = getattr(exc, "category", "")
                reason = {"timeout_uncertain": "请求超时", "network_uncertain": "网络异常",
                          "tls_failure": "TLS校验失败"}.get(category, "响应异常")
                diagnostic = " Lazada " + (lz_http or reason)
            if self.platform == "shopee":
                status = getattr(exc, "http_status", None)
                if type(status) is int and 100 <= status <= 599:
                    diagnostic = f" HTTP {status}"
                diagnostic += {"timeout_uncertain": " 请求超时", "network_uncertain": " 网络异常",
                               "tls_failure": " TLS校验失败"}.get(getattr(exc, "category", ""), "")
            if self.platform == "tiktok":
                # Closed values only: never copy provider messages, URLs or exception text.
                status = getattr(exc, "http_status", None)
                category = getattr(exc, "category", "")
                if type(status) is int and 100 <= status <= 599:
                    diagnostic = f" HTTP {status}。"
                if category in {"timeout_uncertain", "network_uncertain", "tls_failure", "service_uncertain", "authentication_rejected"}:
                    diagnostic += " " + category
                code = getattr(exc, "platform_error_code", "")
                if code in {"106001", "106013", "36004001", "36004004", "36009004"}:
                    diagnostic += " code=" + code
                for key in ("fields", "hints"):
                    if wire_diagnostic.get(key):
                        diagnostic += " " + key + "=" + "/".join(wire_diagnostic[key])
                for key in ("wire_products", "wire_skus", "body_bytes", "json_content_type", "request_id"):
                    if key in wire_diagnostic:
                        diagnostic += " " + key + "=" + str(wire_diagnostic[key])
            if wire_diagnostic.get("reason"):
                diagnostic = " " + wire_diagnostic["reason"] + diagnostic
            if not write and self.platform == "tiktok" and getattr(exc, "http_status", None) == 429:
                raise TikTokReadThrottled("TikTok 读取触发接口限流（HTTP 429），请稍后再试，避免连续同步。") from None
            message = "平台提交结果待核对，请勿直接重复提交。" if write else "平台读取失败，请稍后手动重试。"
            raise PlatformFailure(message + diagnostic, uncertain=write) from None
        finally:
            if self.platform == "shopee":
                operation = path.rsplit("/", 1)[-1]
                self.metrics[operation] += 1
                self.metrics[operation + "_ms"] += round((time.monotonic() - request_start) * 1000)
        if not isinstance(payload, dict):
            raise PlatformFailure("平台响应格式无效。", uncertain=write)
        code = payload.get("error") if self.platform == "shopee" else payload.get("code")
        if code not in (None, "", 0, "0"):
            if not write and self.read_observer:
                self.read_observer(False, "平台拒绝读取，请核对授权和接口权限。")
            action = "写入" if write else "读取"
            if self.platform == "shopee":
                raise PlatformFailure(f"Shopee {action}被拒绝。 " + _shopee_reason(payload))
            if self.platform == "lazada":
                raise PlatformFailure(f"Lazada {action}被拒绝。 " + _lazada_diagnostic(response, payload))
            # Do not persist arbitrary provider messages (may contain credentials or raw requests).
            diagnostic = ""
            if self.platform == "tiktok":
                if type(code) in (str, int) and re.fullmatch(r"[0-9]{3,9}", str(code)):
                    diagnostic = f" code={code}"
                message = str(payload.get("message") or "").lower()
                fields = [field for field in ("activity_id", "quantity_limit", "quantity_per_user", "activity_price_amount", "product_level", "sku", "stock", "discount", "scope", "price", "increase", "decrease") if field in message]
                if fields:
                    diagnostic += " fields=" + "/".join(fields)
            hint = _platform_hint(payload)
            if str(code) in {"106001", "106013", "36004001", "36004004", "36009004"} and "code=" not in diagnostic:
                diagnostic += " code=" + str(code)
            if not write:
                stage = ("活动目录" if path == TK_BASE + "/search" else
                         "活动详情" if path.startswith(TK_BASE + "/") else "商品信息")
                if not diagnostic and re.fullmatch(r"[0-9]{3,9}", str(code)):
                    diagnostic = " code=" + str(code)
                raise PlatformFailure((f"TikTok {stage}读取被拒绝。{hint}" + diagnostic)[:240])
            raise PlatformFailure((f"TikTok {action}被拒绝。{hint}" + diagnostic)[:240])
        data = payload.get("response" if self.platform == "shopee" else "data")
        if not isinstance(data, dict):
            raise PlatformFailure("平台响应缺少业务结果。", uncertain=write)
        if not write and self.read_observer:
            self.read_observer(True, "已通过实际读取接口验证；不代表写入验证。")
        return data

    def allowed(self, path, method, write):
        if self.platform == "shopee":
            names = SP_WRITES if write else SP_READS | {"get_item_base_info", "get_model_list"}
            return method == ("POST" if write else "GET") and any(path == "/api/v2/discount/" + n for n in names) or (
                not write and method == "GET" and path in {"/api/v2/product/get_item_base_info", "/api/v2/product/get_model_list"})
        if self.platform == "lazada":
            return (write and method == "POST" and path == "/product/price_quantity/update") or (
                not write and method == "GET" and path in {"/products/get", "/product/item/get"})
        if not write and method == "GET" and path.startswith("/product/202309/products/"):
            return path.removeprefix("/product/202309/products/").isdigit()
        if not write and method == "POST" and path == "/product/202309/products/search":
            return True
        if path == TK_BASE + "/search":
            return not write and method == "POST"
        if not path.startswith(TK_BASE + "/"):
            return write and path == TK_BASE and method == "POST"
        suffix = path.removeprefix(TK_BASE + "/")
        parts = suffix.split("/")
        if not parts[0].isdigit():
            return write and path == TK_BASE and method == "POST"
        return ((not write and method == "GET" and len(parts) == 1)
                or (write and method == "PUT" and len(parts) == 1)
                or (write and method in {"PUT", "DELETE"} and parts[1:] == ["products"])
                or (write and method == "POST" and parts[1:] == ["deactivate"]))

    def _tiktok_preserve_limits(self, external_id, products):
        # The update contract requires both quota fields even for price-only edits.
        # Reuse observed values; never infer unlimited from an omitted field.
        data = self.call(TK_BASE + "/" + external_id)
        if str(data.get("id", data.get("activity_id", ""))) != external_id or not isinstance(data.get("products"), list):
            raise ValidationError("活动数量限制来源不完整；未提交改价。")
        current = {str(p.get("id")): p for p in data["products"]}
        if len(current) != len(data["products"]):
            raise ValidationError("活动商品标识重复；未提交改价。")
        def preserve(row, original):
            for field in ("quantity_limit", "quantity_per_user"):
                value = original.get(field)
                if type(value) is not int or (value != -1 and not 1 <= value <= 99):
                    raise ValidationError("活动数量限制缺失或无效；未提交改价。")
                row.setdefault(field, value)
        for product in products:
            original = current.get(product["id"])
            if original is None:
                raise ValidationError("商品已不在活动内；未提交改价。")
            preserve(product, original)
            skus = {str(s.get("id")): s for s in original.get("skus", [])}
            if len(skus) != len(original.get("skus", [])):
                raise ValidationError("活动规格标识重复；未提交改价。")
            for sku in product.get("skus", []):
                if sku["id"] not in skus:
                    raise ValidationError("规格已不在活动内；未提交改价。")
                preserve(sku, skus[sku["id"]])

    def write_prices(self, targets):
        """One bounded request per activity chunk, not one full activity read per SKU."""
        if not 1 <= len(targets) <= 20 or len({t.get("external_id") for t in targets}) != 1:
            raise ValidationError("改价批次范围无效。")
        first = targets[0]
        if self.platform == "lazada":
            rows = []
            for t in targets:
                after = t["after"]
                row = {"ItemId": t["product_id"], "SkuId": t["sku_id"], "SellerSku": t["seller_sku"], "SalePrice": after["price"]}
                for field, key in (("SaleStartDate", "start"), ("SaleEndDate", "end")):
                    if t["before"].get(key) and not after.get(key):
                        raise ValidationError("LZ不支持清空已有日期。")
                    if after.get(key):
                        row[field] = after[key]
                rows.append(row)
            self.call("/product/price_quantity/update", "POST", body={"Request": {"Product": {"Skus": {"Sku": rows}}}}, write=True)
            return set()
        products = {}
        for t in targets:
            if self.platform == "shopee":
                row = products.setdefault(t["product_id"], {"item_id": int(t["product_id"])})
                if t["after"].get("purchase_limit") is not None:
                    previous = row.get("purchase_limit")
                    if previous is not None and previous != t["after"]["purchase_limit"]:
                        raise ValidationError("Shopee同商品规格的商品级限购必须一致。")
                    row["purchase_limit"] = t["after"]["purchase_limit"]
                if t["sku_id"] == "0":
                    row["item_promotion_price"] = float(t["after"]["price"])
                else:
                    row.setdefault("model_list", []).append({"model_id": int(t["sku_id"]), "model_promotion_price": float(t["after"]["price"])})
            else:
                field = "discount" if first.get("kind") == "DIRECT_DISCOUNT" else "activity_price_amount"
                value = t["after"].get("discount") if field == "discount" else t["after"]["price"]
                sku = {field: value}
                if t["after"].get("purchase_limit") is not None:
                    sku["quantity_per_user"] = t["after"]["purchase_limit"]
                row = products.setdefault(t["product_id"], {"id": t["product_id"]})
                if first.get("product_level") == "VARIATION":
                    row.setdefault("skus", []).append({"id": t["sku_id"], **sku})
                else:
                    row.update(sku)
        if self.platform == "shopee":
            data = self.call("/api/v2/discount/update_discount_item", "POST", body={"discount_id": int(first["external_id"]), "item_list": list(products.values())}, write=True)
            errors = data.get("error_list", [])
            if not isinstance(errors, list):
                raise PlatformFailure("平台逐项结果格式无效。", uncertain=True)
            self.price_errors = {(str(e.get("item_id")), str(e.get("model_id"))): _shopee_reason(e)
                                 for e in errors}
            return set(self.price_errors)
        self._tiktok_preserve_limits(first["external_id"], list(products.values()))
        self.call(TK_BASE + "/" + first["external_id"] + "/products", "PUT", body={"activity_id": first["external_id"], "products": list(products.values())}, write=True)
        return set()

    def activities(self):
        if self.sync_checkpoint is not None:
            self.check_sync_binding()
            yield from self.sync_checkpoint.activities(self)
            self.check_sync_binding()
            return
        seen = set()
        cursor = ""
        for page in range(1, MAX_PAGES + 1):
            if self.platform == "shopee":
                data = self.call("/api/v2/discount/get_discount_list", query={"discount_status": "all", "page_no": page, "page_size": 100})
                rows, more = data.get("discount_list"), data.get("more")
            elif self.platform == "tiktok":
                data = self.call(TK_BASE + "/search", "POST", body={"page_size": 100, **({"page_token": cursor} if cursor else {})})
                rows = data.get("activities")
                next_cursor = str(data.get("next_page_token") or "")
                more = bool(next_cursor)
                if more and next_cursor == cursor:
                    raise ValidationError("平台分页游标重复；同步不完整。")
                cursor = next_cursor
            else:
                data = self.call("/products/get", query={"filter": "all", "limit": 20, "offset": (page - 1) * 20})
                rows = data.get("products")
                if "total_products" in data:
                    try:
                        total = int(data["total_products"])
                    except (ValueError, TypeError):
                        raise ValidationError("商品总数无效；同步不完整。") from None
                    if total < (page - 1) * 20 + len(rows or []):
                        raise ValidationError("商品总数与分页不一致。")
                more = page * 20 < int(data.get("total_products", -1)) if "total_products" in data else len(rows or []) == 20
            if not isinstance(rows, list) or type(more) is not bool or (more and not rows):
                raise ValidationError("平台列表分页不完整。")
            for row in rows:
                key = str(row.get("item_id")) if self.platform == "lazada" else normalized_activity(row, self.platform)["external_id"]
                if not key or key == "None" or key in seen:
                    raise ValidationError("平台返回重复或无效活动；同步不完整。")
                seen.add(key)
                if self.platform == "tiktok" and row.get("activity_type") not in (None, "FIXED_PRICE", "DIRECT_DISCOUNT"):
                    continue
                if self.platform == "lazada":
                    detail = self.lazada_detail(row)
                    if detail[1]:
                        yield detail
                else:
                    detail = self.detail(key)
                    if self.platform != "tiktok" or detail[0]["kind"] in {"FIXED_PRICE", "DIRECT_DISCOUNT"}:
                        yield detail
            if not more:
                if self.platform == "tiktok" and type(data.get("total_count")) is int and data["total_count"] > len(seen):
                    raise ValidationError("活动总数与分页不一致；未标记同步完成。")
                return
        raise ValidationError("分页超过安全上限；未标记为同步完成。")

    def lazada_detail(self, raw):
        items = []
        for sku in raw.get("skus", []):
            if sku.get("special_price") in (None, ""):
                continue
            attrs = sku.get("saleProp") or {}
            specs = list(attrs.values()) if isinstance(attrs, dict) else []
            items.append({"product_id": str(raw["item_id"]), "sku_id": str(sku["SkuId"]),
                          "seller_sku": str(sku.get("SellerSku") or ""), "spu": str((raw.get("attributes") or {}).get("name") or raw["item_id"]),
                          "spec1": str(specs[0]) if specs else "", "spec2": str(specs[1]) if len(specs) > 1 else "",
                          "original_price": numeric(sku.get("price")), "price": numeric(sku.get("special_price")),
                          "discount": None, "purchase_limit": None,
                          "start": str(sku.get("special_from_date") or ""), "end": str(sku.get("special_to_date") or "")})
        name = str((raw.get("attributes") or {}).get("name") or raw["item_id"])
        return {"external_id": str(raw["item_id"]), "name": name[:200], "status": "configured", "kind": "FIXED_PRICE", "product_level": "VARIATION", "start": None, "end": None}, items

    def detail(self, external_id):
        if not str(external_id).isdigit():
            raise ValidationError("平台活动标识无效。")
        if self.platform == "lazada":
            return self.lazada_detail(self.call("/product/item/get", query={"item_id": external_id}))
        if self.platform == "tiktok":
            cp = self.detail_checkpoint if self.sync_checkpoint is not None else None
            if cp is not None and "items" in cp:
                if cp["external_id"] != external_id:
                    raise ValidationError("活动断点与当前活动不一致。")
                self.enrich(cp["items"])
                for item in cp["items"]:
                    item.pop("_catalogue_verified", None)
                return cp["meta"], cp["items"]
            data = self.call(TK_BASE + "/" + external_id)
            if str(data.get("id", data.get("activity_id", external_id))) != external_id:
                raise ValidationError("平台返回了其他活动的数据。")
            raw = data.get("products")
            if not isinstance(raw, list):
                if data.get("status") == "EXPIRED" and type(data.get("end_time")) is int and data["end_time"] < int(time.time()) - 180 * 86400:
                    return {**normalized_activity({**data, "id": external_id}, self.platform), "items_available": False}, []
                raise ValidationError("活动商品不可读取；可能超出平台历史保留范围。")
            # Never silently accept a truncated activity product collection.
            if data.get("next_page_token") or int(data.get("total_count", len(raw))) > len(raw):
                raise ValidationError("活动商品响应不完整；未保存部分商品。")
            if self.read_targets is not None:
                raw = [product for product in raw if str(product.get("id")) in self.read_products]
            items = normalized_items(raw, self.platform)
            if data.get("product_level") == "PRODUCT":
                items = normalized_items([{**p, "skus": [], "id": p["id"]} for p in raw], self.platform)
                for item in items:
                    item["sku_id"] = "0"
            if self.read_targets is not None:
                items = [item for item in items if (item["product_id"], item["sku_id"]) in self.read_targets]
            if cp is not None:
                self.sync_checkpoint.catalogue(self, external_id, items)
                cp.update(items=items, meta=normalized_activity({**data, "id": external_id}, self.platform), checked=0)
                self.save_checkpoint()
            self.enrich(items)
            if cp is not None or getattr(self, "strict_current_targets", False):
                for item in items:
                    item.pop("_catalogue_verified", None)
            if self.read_targets is not None:
                items = [item for item in items if not item.pop("_missing_current_sku", False)]
            return normalized_activity({**data, "id": external_id}, self.platform), items
        checkpoint = self.detail_checkpoint
        if checkpoint is not None and checkpoint["external_id"] != external_id:
            raise ValidationError("同步检查点活动不匹配。")
        all_items = checkpoint["items"] if checkpoint is not None else []
        seen = {(i["product_id"], i["sku_id"]) for i in all_items}
        first = checkpoint.get("first") if checkpoint is not None else None
        start_page = checkpoint["page"] if checkpoint is not None else 1
        for page in range(start_page, MAX_PAGES + 1):
            if checkpoint is not None and checkpoint["complete"]:
                break
            data = self.call("/api/v2/discount/get_discount", query={"discount_id": external_id, "page_no": page, "page_size": 100})
            if str(data.get("discount_id", external_id)) != external_id:
                raise ValidationError("平台返回了其他活动的数据。")
            first = first or {k: v for k, v in data.items() if k != "item_list"}
            raw = data.get("item_list")
            if not isinstance(raw, list):
                # Shopee can return only metadata for ended historical activities.
                # A missing collection is unavailable, never an empty collection.
                if (page == 1 and "item_list" not in data and data.get("more") is False
                        and normalize_status(data.get("status")) == "expired"
                        and type(data.get("end_time")) is int and 0 < data["end_time"] < int(time.time())):
                    return {**normalized_activity({**data, "discount_id": external_id}, self.platform), "items_available": False}, []
                raise ValidationError("活动商品响应不完整。")
            selected = raw
            if self.read_products is not None:
                # Verify every page identity, but only materialize prices for relevant links.
                selected = []
                for product in raw:
                    pid = str(product.get("item_id"))
                    if pid in self.read_products:
                        selected.append(product)
                        continue
                    for model in product.get("model_list") or [product]:
                        key = (pid, str(model.get("model_id", 0)))
                        if key in seen:
                            raise ValidationError("活动商品跨页重复；未保存部分商品。")
                        seen.add(key)
                        if len(seen) > MAX_ITEMS:
                            raise ValidationError("单活动SKU超过安全上限。")
            for item in normalized_items(selected, self.platform):
                key = (item["product_id"], item["sku_id"])
                if key in seen:
                    raise ValidationError("活动商品跨页重复；未保存部分商品。")
                seen.add(key)
                if self.read_targets is None or key in self.read_targets:
                    all_items.append(item)
            if len(seen) > MAX_ITEMS:
                raise ValidationError("单活动SKU超过安全上限。")
            more = data.get("more")
            complete = more is False or (more is None and len(raw) < 100)
            if not complete and (more is not True or not raw):
                raise ValidationError("活动商品分页不完整。")
            if checkpoint is not None:
                checkpoint.update(first=first, page=page + 1, complete=complete)
                self.save_checkpoint()
            if complete:
                break
        else:
            raise ValidationError("活动商品分页超过安全上限。")
        metadata = normalized_activity({**first, "discount_id": external_id}, self.platform)
        self.metrics["activity_rows"] += len(seen)
        self.metrics["materialized_rows"] += len(all_items)
        skipped = []
        if self.read_rules is not None:
            if metadata["status"] == "ongoing":
                # Same adapter and authorization only. Never carry prices or
                # use pass labels in the final pre-write identity check.
                labels = getattr(self, "_sp_pass_labels", {})
                now = time.monotonic()
                for pos, item in enumerate(all_items):
                    key = (item["product_id"], item["sku_id"])
                    if key in labels:
                        expiry, label = labels[key]
                        if expiry <= now or (item.get("seller_sku") and item["seller_sku"] != label):
                            del labels[key]
                        elif item["original_price"] is not None and self._matches_rule({"seller_sku": label}):
                            if checkpoint is not None and all_items is checkpoint["items"]:
                                all_items = list(all_items)
                            all_items[pos] = dict(item, seller_sku=label)
                unrelated = self._sp_unrelated(external_id, all_items)
                if unrelated:
                    skipped = [i for i in all_items if i["product_id"] in unrelated]
                    all_items = [i for i in all_items if i["product_id"] not in unrelated]
            # Seller SKU is authoritative; item_sku/product-link names are not
            # proof that a variation cannot match the user's SPU.
            all_items = [i for i in all_items if not i.get("seller_sku") or self._matches_rule(i)]
        if (self.sync_checkpoint is not None and metadata["status"] == "expired"
                and type(metadata["end"]) is int and 0 < metadata["end"] < int(time.time())):
            self.sync_checkpoint.catalogue(self, external_id, all_items)
        try:
            self.enrich(all_items)
            if skipped and not all(any(matches(rule, i, "shopee") for i in all_items) for rule in self.read_rules):
                self.enrich(skipped)
                all_items.extend(skipped)
        except CatalogueShapeMismatch:
            if metadata["status"] != "expired" or type(metadata["end"]) is not int or not 0 < metadata["end"] < int(time.time()):
                raise
            return {**metadata, "items_available": False}, []
        return metadata, [{k: v for k, v in item.items() if not k.startswith("_")} for item in all_items]

    def enrich(self, items):
        # Sync-only cache: exact store/SKU catalogue fields, never promotion prices.
        cache = self.enrichment_cache
        if cache is None:
            return self._enrich(items)
        fields = ("spu", "seller_sku", "spec1", "spec2")
        for item in items:
            cached = cache.get((item["product_id"], item["sku_id"]))
            if cached and getattr(self, "strict_current_targets", False):
                label = item.get("seller_sku")
                if (time.monotonic() >= self._tk_until or not cached.get("seller_sku")
                        or (label and cached["seller_sku"] != label)
                        or (not label and not cached.get("live_verified"))):
                    cached = None
                elif cached.get("live_verified"):
                    item["_tk_live_label"] = True
            if cached:
                item["_catalogue_verified"] = True
                for field in fields:
                    if not item.get(field):
                        item[field] = cached[field]
        # The normal reader still refreshes any missing price; no price enters the cache.
        self._enrich(items)
        for item in items:
            key = (item["product_id"], item["sku_id"])
            cache.pop(key, None)
            cache[key] = {field: item.get(field) for field in fields}
            if item.pop("_tk_live_label", False):
                cache[key]["live_verified"] = True
            if len(cache) > 2000:
                del cache[next(iter(cache))]

    def _quick_catalogue(self, ids, groups):
        # Only live price checks. Never cache across a write or use catalogue promotion prices.
        if (len(ids) < 4 or not getattr(self, "_quick_sellers", None)
                or getattr(self, "strict_current_targets", False)):
            return {}
        page = self.call("/product/202309/products/search", "POST", query={"page_size": 100}, body={"status": "ALL"})
        products = page.get("products")
        if not isinstance(products, list) or len(products) > 100:
            raise ValidationError("商品索引分页不完整。")
        selected = {}
        seen = set()
        for product in products:
            pid = str(product.get("id") or "")
            if pid not in groups:
                continue
            if pid in seen:
                raise ValidationError("商品索引返回重复商品。")
            seen.add(pid)
            skus = product.get("skus")
            if not isinstance(skus, list):
                continue
            by_id = {str(s.get("id")): s for s in skus}
            if len(by_id) != len(skus):
                raise ValidationError("商品索引返回重复规格。")
            for item in groups[pid]:
                sid = item["sku_id"]
                model = by_id.get(sid)
                if (sid == "0" or not model or not model.get("seller_sku")
                        or model["seller_sku"] != self._quick_sellers.get((pid, sid))
                        or _tiktok_original_price(model.get("price") or {}) is None):
                    break
            else:
                selected[pid] = {"id": pid, "skus": [by_id[row["sku_id"]] for row in groups[pid]]}
        return selected

    def _enrich(self, items):
        """Hydrate only selected activity products; never enumerate a whole shop catalogue."""
        scoped = self.platform == "shopee" and (self.read_rules is not None or self.read_products is not None)
        if scoped:
            # Quick matching uses Seller SKU codes, not optional product-link/display labels.
            ids = list(dict.fromkeys(i["product_id"] for i in items if i.get("original_price") is None or not i.get("seller_sku")))
        else:
            ids = list(dict.fromkeys(i["product_id"] for i in items if i.get("original_price") is None or (not i.get("_catalogue_verified") and (not i.get("spu") or (i["sku_id"] != "0" and not i.get("spec1"))))))
        if self.platform == "shopee":
            grouped = {pid: [] for pid in ids}
            for item in items:
                if item["product_id"] in grouped:
                    grouped[item["product_id"]].append(item)
            for offset in range(0, len(ids), 50):
                group = ids[offset:offset + 50]
                # A priced variation needs only its live model, never a parent SKU fallback.
                requested = [pid for pid in group if not scoped or any(
                    i["sku_id"] == "0" or i["original_price"] is None for i in grouped[pid])]
                bases = {}
                if requested:
                    data = self.call("/api/v2/product/get_item_base_info", query={"item_id_list": ",".join(requested)})
                    products = data.get("item_list")
                    if not isinstance(products, list) or {str(p.get("item_id")) for p in products} != set(requested):
                        raise ValidationError("活动商品基础信息不完整；未保存部分来源。")
                    bases = {str(p["item_id"]): p for p in products}
                for product_pos, pid in enumerate(group, 1):
                    product = bases.get(pid, {})
                    selected = grouped[pid]
                    models, tiers = {}, []
                    if any(i["sku_id"] != "0" for i in selected):
                        model_data = self.call("/api/v2/product/get_model_list", query={"item_id": pid})
                        if not isinstance(model_data.get("model"), list):
                            raise ValidationError("商品规格基础信息不完整。")
                        models = {str(m["model_id"]): m for m in model_data["model"]}
                        if scoped and (str(model_data.get("item_id", pid)) != pid or len(models) != len(model_data["model"])):
                            raise ValidationError("商品规格身份不一致或重复。")
                        tiers = model_data.get("tier_variation") or []
                    for item in selected:
                        model = models.get(item["sku_id"], {})
                        if item["sku_id"] != "0" and not model:
                            raise ValidationError("指定规格不属于该店铺商品。")
                        if item["sku_id"] == "0" and product.get("has_model"):
                            raise CatalogueShapeMismatch("多规格商品必须指定平台规格ID。")
                        item["spu"] = str(product.get("item_sku") or item["spu"])
                        item["seller_sku"] = str(model.get("model_sku") or item["seller_sku"] or (product.get("item_sku") if item["sku_id"] == "0" else "") or "")
                        if self.read_rules is not None and hasattr(self, "_sp_pass_labels"):
                            key = (pid, item["sku_id"])
                            self._sp_pass_labels.pop(key, None)
                            label = model.get("model_sku")
                            if isinstance(label, str) and label.strip() and len(label) <= 160 and len(self._sp_pass_labels) < 2000:
                                self._sp_pass_labels[key] = (time.monotonic() + 30, label)
                        prices = model.get("price_info") or product.get("price_info") or []
                        if item["original_price"] is None and prices:
                            item["original_price"] = numeric(prices[0].get("original_price"))
                        tier_index = model.get("tier_index") or []
                        item["_catalogue_verified"] = True
                        for n in range(min(2, len(tier_index), len(tiers))):
                            options = tiers[n].get("option_list") or []
                            tier_pos = tier_index[n]
                            if type(tier_pos) is int and 0 <= tier_pos < len(options):
                                option = options[tier_pos]
                                item[f"spec{n+1}"] = str(option.get("option") or "") if isinstance(option, dict) else str(option)
                    if (self.read_rules is not None or self.sync_checkpoint is not None) and self.save_checkpoint and (product_pos % 10 == 0 or product_pos == len(group)):
                        self.save_checkpoint()
        elif self.platform == "tiktok":
            if self.sync_checkpoint is not None and self.detail_checkpoint is not None:
                completed = set(self.detail_checkpoint.get("completed", []))
                ids = [pid for pid in ids if pid not in completed]
            groups = {pid: [] for pid in ids}
            for item in items:
                if item["product_id"] in groups:
                    groups[item["product_id"]].append(item)
            cp = self.detail_checkpoint if self.sync_checkpoint is not None else None
            if cp is not None and cp["meta"]["status"] in {"expired", "deactivated"}:
                # Check links with known catalogue changes first, but always verify live.
                changed = set(self.sync_checkpoint.state.get("changed_products", []))
                ids.sort(key=lambda pid: pid not in changed)
            indexed = self._quick_catalogue(ids, groups)
            for pid in ids:
                product = indexed.get(pid) or self.call("/product/202309/products/" + pid)
                if getattr(self, "strict_current_targets", False) and str(product.get("id") or "") != pid:
                    raise ValidationError("商品身份已变化。")
                models = {str(m.get("id")): m for m in product.get("skus", [])}
                for item in groups[pid]:
                    if item["sku_id"] == "0":
                        skus = list(models.values())
                        item["seller_sku"] = str(product.get("seller_sku") or (skus[0].get("seller_sku") if skus else "") or "")
                        prices = [_tiktok_original_price(m.get("price") or {}) for m in skus]
                        prices = [Decimal(price) for price in prices if price is not None]
                        if item["original_price"] is None and prices:
                            item["original_price"] = str(min(prices))
                        continue
                    model = models.get(item["sku_id"])
                    if model is None:
                        if self.read_targets is not None and not getattr(self, "strict_current_targets", False):
                            item["_missing_current_sku"] = True
                            continue
                        if (cp is not None and cp["meta"]["status"] in {"expired", "deactivated"}
                                and str(product.get("id")) == pid and isinstance(product.get("skus"), list)
                                and models and all(key.isdigit() for key in models)
                                and len(models) == len(product["skus"]) and not product.get("next_page_token")):
                            changed = self.sync_checkpoint.state.setdefault("changed_products", [])
                            if pid not in changed:
                                changed.append(pid)
                            raise CatalogueShapeMismatch("历史活动SKU已不在当前商品中。")
                        raise ValidationError("活动SKU未在店铺商品中找到。")
                    if self.strict_current_targets:
                        item["_tk_live_label"] = bool(str(model.get("seller_sku") or "").strip())
                    item["seller_sku"] = str(model.get("seller_sku") or item["seller_sku"])
                    attrs = model.get("sales_attributes") or []
                    for n, attribute in enumerate(attrs[:2]):
                        item[f"spec{n+1}"] = str(attribute.get("value_name") or attribute.get("value") or "")
                    if item["original_price"] is None:
                        item["original_price"] = _tiktok_original_price(model.get("price") or {})

                if cp is not None:
                    cp.setdefault("completed", []).append(pid)
                    cp["checked"] += 1
                    if cp["checked"] % 10 == 0:
                        self.save_checkpoint()

    def write(self, target):
        external = target.get("external_id", "")
        op, after = target["op"], target.get("after", {})
        if self.platform == "lazada":
            if op != "price" or (not after.get("start") and target["before"].get("start")) or (not after.get("end") and target["before"].get("end")):
                raise ValidationError("LZ不支持清空已有日期或活动级操作。")
            sku = {"ItemId": target["product_id"], "SkuId": target["sku_id"], "SellerSku": target["seller_sku"], "SalePrice": after["price"]}
            for field, key in (("SaleStartDate", "start"), ("SaleEndDate", "end")):
                if after.get(key):
                    sku[field] = after[key]
            return self.call("/product/price_quantity/update", "POST", body={"Request": {"Product": {"Skus": {"Sku": [sku]}}}}, write=True)
        if self.platform == "shopee":
            path = "/api/v2/discount/"
            if op in {"price", "add"}:
                item = {"item_id": int(target["product_id"])}
                if str(target["sku_id"]) != "0":
                    item["model_list"] = [{"model_id": int(target["sku_id"]), "model_promotion_price": float(after["price"])}]
                else:
                    item["item_promotion_price"] = float(after["price"])
                if after.get("purchase_limit") is not None:
                    item["purchase_limit"] = after["purchase_limit"]
                data = self.call(path + ("add_discount_item" if op == "add" else "update_discount_item"), "POST", body={"discount_id": int(external), "item_list": [item]}, write=True)
                if data.get("error_list"):
                    raise PlatformFailure("平台拒绝该商品或规格修改。")
                return data
            if op == "remove":
                return self.call(path + "delete_discount_item", "POST", body={"discount_id": int(external), "item_id": int(target["product_id"]), "model_id": int(target["sku_id"])}, write=True)
            if op == "create":
                return self.call(path + "add_discount", "POST", body={"discount_name": after["name"], "start_time": after["start"], "end_time": after["end"]}, write=True)
            if op == "metadata":
                return self.call(path + "update_discount", "POST", body={"discount_id": int(external), **{"discount_name" if k == "name" else k + "_time": v for k, v in after.items() if k in {"name", "start", "end"}}}, write=True)
            return self.call(path + ("end_discount" if op == "end" else "delete_discount"), "POST", body={"discount_id": int(external)}, write=True)
        base = TK_BASE + "/" + external
        if op in {"price", "add"}:
            field = "discount" if target.get("kind") == "DIRECT_DISCOUNT" else "activity_price_amount"
            value = after.get("discount") if field == "discount" else after["price"]
            sku = {"id": target["sku_id"], field: value}
            if after.get("purchase_limit") is not None:
                sku["quantity_per_user"] = after["purchase_limit"]
            product = {"id": target["product_id"], "skus": [sku]} if target.get("product_level") == "VARIATION" else {"id": target["product_id"], **{k: v for k, v in sku.items() if k != "id"}}
            if op == "price":
                self._tiktok_preserve_limits(external, [product])
            return self.call(base + "/products", "PUT", body={"activity_id": external, "products": [product]}, write=True)
        if op == "remove":
            body = {"sku_ids": [target["sku_id"]]} if target.get("product_level") == "VARIATION" else {"product_ids": [target["product_id"]]}
            return self.call(base + "/products", "DELETE", body=body, write=True)
        if op == "create":
            return self.call(TK_BASE, "POST", body={"title": after["name"], "begin_time": after["start"], "end_time": after["end"], "activity_type": "FIXED_PRICE", "product_level": "VARIATION"}, write=True)
        if op == "metadata":
            return self.call(base, "PUT", body={"title" if k == "name" else "begin_time" if k == "start" else "end_time": v for k, v in after.items() if k in {"name", "start", "end"}}, write=True)
        return self.call(base + "/deactivate", "POST", body={}, write=True)
