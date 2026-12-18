import copy
import re
import hashlib
import io
import json
from datetime import date
from decimal import Decimal

from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.commerce.models import SalesOrder, ShipmentRecord, RefundReturn
from apps.common.exceptions import StateConflict
from apps.integrations.models import MarketplaceProductMapping
from apps.masterdata.models import StoreMaster
from apps.permissions.services import check_user_permission
from apps.products.models import ProductSKU
from apps.workflows.models import ApprovalRequest, WorkflowAuditEvent
from apps.workflows.services import write_workflow_audit

from .registration_models import OrderRegistration, PendingOrderDetail, RegistrationEvidence
from .registration_rules import adjusted_lines, gcash_payment_date, gcash_remark, money, promotion_cost
from .scopes import _custom_scope_configs, filter_sales_queryset


PREFIX = {"exchange": "sales_management.exchange", "promotion": "sales_management.promotion", "gcash": "finance.gcash"}
EDITABLE = {"draft", "rejected", "withdrawn"}
FIELDS = {
    "exchange": {"changes", "reason", "note"},
    "promotion": {"order_amount", "fee_amount", "fee_currency", "exchange_rate", "rate_date", "rate_source", "note"},
    "gcash": {"type", "amount", "currency", "paid_at", "reason", "note", "recipient", "phone", "payment_account", "transaction_reference", "bank_name", "bank_account", "payment_method"},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def require(user, kind, action, *, cache=None):
    if getattr(user, "user_type", None) != "internal" or kind not in PREFIX or not check_user_permission(user, f"{PREFIX[kind]}.{action}", cache=cache):
        raise PermissionDenied("没有当前登记操作权限。")


def scoped(user, kind, action="view", *, include_deleted=False, permission_cache=None):
    require(user, kind, action, cache=permission_cache)
    rows = OrderRegistration.objects.filter(tenant=user.tenant, kind=kind)
    if not include_deleted:
        rows = rows.filter(deleted_at__isnull=True)
    visible = filter_sales_queryset(user, f"{PREFIX[kind]}.{action}", rows,
                                 {"store_ids": "store_id", "platforms": "store__platform__platform_type", "regions": "store__country_code"},
                                 permission_cache=permission_cache, resource_code="finance.gcash" if kind == "gcash" else "sales_management.sales")

    if kind == "gcash":
        private = rows.filter(store__isnull=True, snapshot__has_key="incomplete")
        return visible.exclude(pk__in=private) | private.filter(requested_by=user)
    return visible


def store_for(user, kind, action, store_id, *, permission_cache=None):
    require(user, kind, action, cache=permission_cache)
    qs = filter_sales_queryset(user, f"{PREFIX[kind]}.{action}", StoreMaster.objects.filter(tenant=user.tenant),
                               {"store_ids": "id", "platforms": "platform__platform_type", "regions": "country_code"},
                               permission_cache=permission_cache, resource_code="finance.gcash" if kind == "gcash" else "sales_management.sales")
    try:
        return qs.get(pk=store_id)
    except (StoreMaster.DoesNotExist, ValueError, TypeError):
        raise PermissionDenied("店铺不在当前授权范围。") from None


BRAND_PREFIX = "品牌公共费用/"


def gcash_brands(user):
    from apps.products.models import ProductSPU
    brand_access(user, "create")
    products = ProductSPU.objects.filter(tenant=user.tenant).exclude(brand="").values_list("brand", flat=True).distinct()
    previous = OrderRegistration.objects.filter(tenant=user.tenant, kind="gcash", deleted_at__isnull=True,
                                                snapshot__has_key="brand").values_list("snapshot__brand", flat=True).distinct()
    return sorted({name.strip() for name in [*products, *previous] if isinstance(name, str) and name.strip()})


def brand_access(user, action, cache=None):
    require(user, "gcash", action, cache=cache)
    if _custom_scope_configs(user, f"finance.gcash.{action}", cache, "finance.gcash") is not None:
        raise PermissionDenied("品牌公共费用需要全部店铺权限。")


def registration_store(row):
    return row.store.code if row.store_id else (BRAND_PREFIX + row.snapshot["brand"] if row.snapshot.get("brand") else "待补店铺")


def registration_number(row):
    return row.order.external_order_id if row.order_id else row.snapshot.get("pending_order_number", row.snapshot.get("draft_number", ""))


def masked(payload):
    value = copy.deepcopy(payload)
    for field in ("phone", "recipient", "payment_account", "transaction_reference", "bank_name", "bank_account", "payment_method"):
        if value.get(field):
            value[field] = "***" + str(value[field])[-4:]
    return value


def audit(row, user, action, before=None, reason=""):
    write_workflow_audit(row, resource_type="order_registration", actor=user, action=action, to_status=row.status,
                         detail={"before": masked(before or {}), "after": masked(row.payload), "version": row.version, "reason": reason})


def pending_detail(order):
    lines = {}
    for item in order.items.all():
        if not item.internal_sku_id:
            raise ValidationError("原订单存在未关联内部SKU的商品，请先完成映射。")
        lines[item.internal_sku_id] = lines.get(item.internal_sku_id, 0) + item.quantity
    if not lines:
        raise ValidationError("原订单没有可用商品明细。")
    original = [{"sku_id": sku, "quantity": qty} for sku, qty in sorted(lines.items())]
    source_hash = digest(original)
    detail, _ = PendingOrderDetail.objects.get_or_create(order=order, defaults={"lines": original, "original_lines": original, "source_hash": source_hash})
    if not detail.adjusted and detail.source_hash != source_hash:
        detail.lines = original
        detail.original_lines = original
        detail.source_hash = source_hash
        detail.version += 1
        detail.save()
    return detail


def exchange_ready(order, detail):
    if order.normalized_status not in {"pending", "confirmed"} or order.cancelled_at_utc:
        raise StateConflict("订单已取消、失效或不再待发货。")
    if detail.outbound_reference or ShipmentRecord.objects.filter(tenant=order.tenant, store=order.store).filter(
        sales_order=order).exists():
        raise StateConflict("订单已关联出库／发运，不能进行发货前换货。")


def validated_payload(kind, data, store, order, *, backfill=False):
    if not isinstance(data, dict) or set(data) - FIELDS[kind]:
        raise ValidationError("登记包含未支持字段；计算结果、凭据及状态不可直接填写。")
    data = copy.deepcopy(data)
    for field, value in data.items():
        if field != "changes" and (isinstance(value, (dict, list)) or len(str(value)) > 500):
            raise ValidationError({field: "字段格式无效或超过500字符。"})
    if kind == "promotion":
        if order.currency != store.currency:
            raise ValidationError("来源订单币种与店铺站点币种不一致，请先核对。")
        if data.get("rate_date"):
            try:
                date.fromisoformat(data["rate_date"])
            except (ValueError, TypeError):
                raise ValidationError({"rate_date": "请输入有效日期。"}) from None
        data = {**promotion_cost(data, store.currency), "note": data.get("note", ""),
                "source_order_amount": str(order.order_total_amount), "source_amount_field": "order_total_amount"}
    elif kind == "gcash":
        if data.get("type") not in {"refund", "commission", "other"}:
            raise ValidationError("请选择退款或达人佣金。")
        if data["type"] == "refund" and not order and not backfill:
            raise ValidationError("退款必须关联当前店铺订单。")
        data["note"] = gcash_remark(data.pop("reason", ""), data.get("note", ""))
        if data["type"] == "commission" and order:
            raise ValidationError("达人佣金不关联订单。")
        if (data["type"] == "other" and not data["note"]) or len(data["note"]) > 500:
            raise ValidationError({"note": "请填写备注（退款原因或其他支出用途），最多500字符。"})
        data["amount"] = str(money(data.get("amount"), data.get("currency"), "amount"))
        if Decimal(data["amount"]) <= 0:
            raise ValidationError("付款金额必须大于零。")
        data["paid_at"] = gcash_payment_date(data.get("paid_at", ""))
        if isinstance(data.get("phone"), str):
            data["phone"] = re.sub(r"[\s\-\u2068\u2069]", "", data["phone"])
        if data.get("phone") and (not isinstance(data["phone"], str) or not data["phone"].removeprefix("+").isdigit()):
            raise ValidationError("手机号必须为文本数字，可包含开头的加号。")
    elif not str(data.get("reason", "")).strip():
        raise ValidationError("请填写换货原因。")
    return data


@transaction.atomic
def create_registration(user, kind, store_id, order_id, data, key, batch_key="", permission_action="create", *, historical=False, preview=False, source_data=None, permission_cache=None, evidence_hashes=None, backfill=False, entry=None):
    if type(historical) is not bool or (historical and kind != "exchange"):
        raise ValidationError("历史补录仅适用于换货登记，模式必须为布尔值。")
    daily = {}
    if entry is not None:
        if kind != "gcash" or permission_action != "create" or order_id is not None or not isinstance(entry, dict) or not isinstance(data, dict):
            raise ValidationError("登记归属无效。")
        if set(entry) == {"brand", "purpose"} and store_id is None and data.get("type") == "commission":
            if entry["brand"] not in gcash_brands(user) or entry["purpose"] not in ("达人合作", "社媒推广", "样品费用", "品牌营销", "其他费用"):
                raise ValidationError("请选择有效品牌和费用用途。")
            daily = dict(entry)
        elif set(entry) == {"order_number"} and store_id and data.get("type") == "refund":
            number = entry["order_number"]
            if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,191}", number):
                raise ValidationError("请核实订单号格式。")
            daily["daily_refund"] = True
            if number:
                daily["pending_order_number"] = number
        else:
            raise ValidationError("请核对费用项目和归属。")
    if "brand" in daily:
        store = None
    elif kind == "gcash" and backfill and permission_action == "import" and store_id is None and data.get("type") == "commission" and not order_id:
        brand_access(user, "import", permission_cache)
        store = None
    else:
        store = store_for(user, kind, permission_action, store_id, permission_cache=permission_cache)
    if store and (not preview or kind == "exchange"):
        StoreMaster.objects.select_for_update().get(pk=store.pk)
    if not isinstance(key, str) or not 1 <= len(key) <= 100:
        raise ValidationError("登记标识必须为1至100字符。")
    request_hash = digest([kind, store.id if store else None, order_id, data if source_data is None else source_data])
    if daily:
        request_hash = digest([request_hash, daily])
    if evidence_hashes is not None:
        if (kind != "gcash" or not isinstance(evidence_hashes, list) or not 1 <= len(evidence_hashes) <= 10
                or not all(isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h) for h in evidence_hashes)
                or len(set(evidence_hashes)) != len(evidence_hashes)):
            raise ValidationError("请提供 1 至 10 张不同的付款截图。")
        request_hash = digest([request_hash, evidence_hashes])
    if historical:
        request_hash = digest(["historical_exchange", request_hash])
    existing = OrderRegistration.objects.filter(tenant=user.tenant, idempotency_key=key).first()
    if existing:
        if evidence_hashes and existing.requested_by_id != user.pk:
            raise StateConflict("登记标识已被使用。")
        if existing.deleted_at:
            raise StateConflict("原登记已删除，请到已删除记录中核对并恢复，不能重复创建。")
        if (kind == "gcash" and backfill and existing.snapshot.get("pending_order_number") and order_id
                and existing.request_hash == digest([kind, store_id, None, source_data])):
            return existing, False
        if existing.request_hash != request_hash:
            raise StateConflict("登记标识已被不同内容使用。")
        return existing, False
    order = None
    if order_id:
        try:
            orders = SalesOrder.objects
            if not preview or kind == "exchange":
                orders = orders.select_for_update()
            order = orders.get(pk=order_id, tenant=user.tenant, store=store)
        except (SalesOrder.DoesNotExist, ValueError, TypeError):
            raise ValidationError("订单不属于当前店铺。") from None
    if kind != "gcash" and not order:
        raise ValidationError("必须关联订单。")
    if daily.get("pending_order_number") and SalesOrder.objects.filter(
            tenant=user.tenant, store=store, external_order_id=daily["pending_order_number"]).exists():
        raise ValidationError("订单已存在，请重新匹配后登记。")
    payload = validated_payload(kind, data, store, order, backfill=bool(daily.get("daily_refund")) or (backfill and permission_action == "import"))
    active_order, snapshot = None, daily
    if kind == "exchange" and historical:
        lines = {}
        facts = []
        for item in order.items.all():
            if not item.internal_sku_id:
                raise ValidationError("原订单存在未关联内部SKU的商品，请先核对历史商品。")
            lines[item.internal_sku_id] = lines.get(item.internal_sku_id, 0) + item.quantity
            facts.append({"item_id": item.pk, "seller_sku": item.seller_sku,
                          "sku_id": item.internal_sku_id, "quantity": item.quantity})
        if not lines:
            raise ValidationError("原订单没有可核对的商品明细。")
        original = [{"sku_id": sku, "quantity": qty} for sku, qty in sorted(lines.items())]
        after = adjusted_lines(original, payload.get("changes"))
        ids = set(lines) | {line["sku_id"] for line in after}
        if ProductSKU.objects.filter(tenant=order.tenant, pk__in=ids, is_active=True).count() != len(ids):
            raise ValidationError("SKU失效或不属于当前租户。")
        snapshot = {"historical": True, "order_status": order.normalized_status, "order_items": facts,
                    "original": original, "before": original, "after": after, "detail_applied": False}
    elif kind == "exchange":
        detail = pending_detail(order)
        exchange_ready(order, detail)
        if OrderRegistration.objects.filter(active_exchange_order=order).exists():
            raise StateConflict("同一订单已有未结束换货申请。")
        after = validate_adjustment(order, detail, payload)
        active_order = order
        snapshot = {"original": detail.original_lines, "before": detail.lines, "after": after, "detail_version": detail.version}
    if evidence_hashes:
        check_registered_images(user, evidence_hashes)
        snapshot["expected_images"] = evidence_hashes
    if preview and kind != "exchange":
        return OrderRegistration(tenant=user.tenant, store=store, order=order, kind=kind, payload=payload, snapshot=snapshot), True
    row = OrderRegistration.objects.create(tenant=user.tenant, store=store, order=order, kind=kind, payload=payload,
                                          snapshot=snapshot, requested_by=user, idempotency_key=key, request_hash=request_hash,
                                          active_exchange_order=active_order, batch_key=batch_key)
    if historical:
        row.status = "historical_recorded"
        row.save(update_fields=["status"])
    audit(row, user, "historical_record" if historical else "create")
    return row, True


def validate_adjustment(order, detail, payload):
    after = adjusted_lines(detail.lines, payload.get("changes"))
    ids = {row["sku_id"] for row in after} | {row["sku_id"] for row in detail.lines}
    if ProductSKU.objects.filter(tenant=order.tenant, id__in=ids, is_active=True).count() != len(ids):
        raise ValidationError("SKU失效或不属于当前租户。")
    added = {row["new_sku_id"] for row in payload["changes"] if row["action"] in {"add", "replace"}}
    mapped = set(MarketplaceProductMapping.objects.filter(tenant=order.tenant, store_mapping__store=order.store,
                                                         sku_id__in=added, status="mapped").values_list("sku_id", flat=True))
    # Existing order facts with a bound internal SKU are also authoritative mappings.
    mapped.update(order.items.filter(internal_sku_id__in=added).values_list("internal_sku_id", flat=True))
    if added - mapped:
        raise ValidationError("新增SKU尚未完成当前店铺商品映射。")
    return after


def locked_registration(user, kind, pk, action, *, include_deleted=False, permission_cache=None):
    row = scoped(user, kind, action, include_deleted=include_deleted, permission_cache=permission_cache).filter(pk=pk).first()
    if not row:
        raise PermissionDenied("登记不在当前授权范围。")
    if row.store_id:
        StoreMaster.objects.select_for_update().get(pk=row.store_id)
    if row.order_id:
        SalesOrder.objects.select_for_update().get(pk=row.order_id)
    row = OrderRegistration.objects.select_for_update().select_related("order", "store", "approval").get(pk=row.pk)
    if kind == "gcash" and not scoped(user, kind, action, include_deleted=include_deleted, permission_cache=permission_cache).filter(pk=pk).exists():
        raise PermissionDenied("登记范围已变化，请刷新。")
    if row.deleted_at and not include_deleted:
        raise PermissionDenied("登记已删除，请到已删除记录恢复后再操作。")
    return row


@transaction.atomic
def set_registration_deleted(user, kind, pk, version, reason="", *, restore=False):
    row = locked_registration(user, kind, pk, "edit", include_deleted=True)
    if type(version) is not int or version <= 0 or not isinstance(reason, str) or len(reason) > 500:
        raise ValidationError("请提供当前版本号及不超过500字符的原因。")
    if row.version != version:
        raise StateConflict("登记版本已变化，请刷新后重试。")
    if row.status not in EDITABLE:
        raise StateConflict("仅草稿、已驳回或已撤回记录可删除／恢复；审批中须先撤回，正式登记须作废，已完成换货保留历史。")
    if restore:
        if not row.deleted_at:
            raise StateConflict("该登记未删除，无需恢复。")
        if kind == "exchange":
            if OrderRegistration.objects.filter(active_exchange_order=row.order).exclude(pk=row.pk).exists():
                raise StateConflict("该订单已有另一张处理中换货登记，不能恢复占用。")
            detail = pending_detail(row.order)
            exchange_ready(row.order, detail)
            row.snapshot = {"original": detail.original_lines, "before": detail.lines,
                            "after": validate_adjustment(row.order, detail, row.payload), "detail_version": detail.version}
            row.active_exchange_order = row.order
        row.deleted_at, row.deleted_by, row.delete_reason = None, None, ""
    else:
        if row.deleted_at:
            raise StateConflict("该登记已删除，请勿重复操作。")
        if not reason.strip():
            raise ValidationError("请填写删除原因。")
        row.deleted_at, row.deleted_by, row.delete_reason = timezone.now(), user, reason.strip()
        row.active_exchange_order = None
    row.version += 1
    row.save()
    audit(row, user, "restore" if restore else "delete", reason=reason.strip())
    return row


@transaction.atomic
def edit_registration(user, kind, pk, payload, version, reason=""):
    row = locked_registration(user, kind, pk, "edit")
    if not isinstance(payload, dict) or type(version) is not int or not isinstance(reason, str) or len(reason) > 500:
        raise ValidationError("登记内容、版本号或更正原因格式无效。")
    if row.version != version:
        raise StateConflict("登记版本已变化，请刷新后重试。")
    if row.status not in EDITABLE and not (kind in {"gcash", "promotion"} and row.status == "registered" and str(reason).strip()):
        raise StateConflict("待审批内容已锁定；已登记更正必须提供原因。")
    if row.snapshot.get("incomplete"):
        raise StateConflict("请从草稿列表补齐登记信息。")
    before = copy.deepcopy(row.payload)
    # Accept only user fields; calculated/source fields never round-trip as inputs.
    current = {k: v for k, v in row.payload.items() if k in FIELDS[kind]}
    if kind == "gcash":
        current["note"] = gcash_remark(current.pop("reason", ""), current.get("note", ""))
    if kind == "gcash" and (row.snapshot.get("brand") or row.snapshot.get("pending_order_number") or row.snapshot.get("daily_refund")) and payload.get("type", current["type"]) != current["type"]:
        raise ValidationError("待关联退款及品牌费用不能更改付款类型。")
    data = validated_payload(kind, {**current, **payload}, row.store, row.order,
                             backfill=kind == "gcash" and bool(row.snapshot.get("historical_backfill") or row.snapshot.get("daily_refund")))
    if kind == "exchange":
        detail = pending_detail(row.order)
        exchange_ready(row.order, detail)
        row.snapshot = {"original": detail.original_lines, "before": detail.lines,
                        "after": validate_adjustment(row.order, detail, data), "detail_version": detail.version}
    row.payload = data
    if kind == "gcash" and row.status == "registered":
        row.transaction_key = gcash_key(row)
        prevent_duplicate_transaction(row)
    if kind == "promotion" and row.status == "registered":
        row.snapshot.update(copy.deepcopy(data))
    row.version += 1
    row.save()
    audit(row, user, "correct" if row.status == "registered" else "edit", before, reason)
    return row


def check_registered_images(user, hashes):
    matches = RegistrationEvidence.objects.filter(registration__tenant=user.tenant, registration__kind="gcash",
                                                  registration__status="registered", sha256__in=hashes)
    if any(pk not in snap.get("removed_media", []) and pk not in snap.get("note_media", [])
           for pk, snap in matches.values_list("pk", "registration__snapshot")):
        raise StateConflict("付款截图已登记，请核对，勿重复付款登记。")


@transaction.atomic
def bind_gcash_order(user, pk, number, version):
    row = locked_registration(user, "gcash", pk, "edit")
    if (row.order_id or row.payload.get("type") != "refund" or row.version != version
            or row.status not in {"registered", "draft"}):
        raise StateConflict("仅可为缺少订单的退款补充订单，请刷新核对。")
    if not isinstance(number, str) or not number.strip():
        raise ValidationError("请输入完整订单号。")
    if row.snapshot.get("pending_order_number") and row.snapshot["pending_order_number"] != number.strip():
        raise ValidationError("请核对原始订单号，不能改绑其他订单。")
    order = SalesOrder.objects.filter(tenant=user.tenant, store=row.store, external_order_id=number.strip()).first()
    if not order:
        raise ValidationError("当前店铺不存在此订单。")
    row.order = order
    row.version += 1
    row.save(update_fields=["order", "version", "updated_at"])
    audit(row, user, "bind_order", reason=f"补充关联订单 #{order.pk}")
    return row


@transaction.atomic
def allocate_brand(user, pk, store_id, version):
    brand_access(user, "edit")
    store = store_for(user, "gcash", "edit", store_id)
    row = locked_registration(user, "gcash", pk, "edit")
    if type(version) is not int or row.store_id or not row.snapshot.get("brand") or row.version != version or row.status not in {"draft", "registered"}:
        raise StateConflict("仅可分配未归属的品牌费用，请刷新后核对。")
    if row.payload["currency"] != store.currency:
        raise ValidationError("分配店铺币种必须与付款币种一致。")
    row.store = store
    row.version += 1
    row.save(update_fields=["store", "version", "updated_at"])
    audit(row, user, "allocate_brand", reason=f"品牌费用整笔归属 {store.code}")
    return row


def gcash_key(row):
    account = row.payload.get("payment_account") or ""
    reference = row.payload.get("transaction_reference") or ""
    if not isinstance(account, str) or not isinstance(reference, str):
        raise ValidationError("付款账户标识和交易参考号如有填写，必须为文本。")
    if not account.strip() or not reference.strip():
        return None
    return digest([row.tenant_id, account.strip(), reference.strip()])


def prevent_duplicate_transaction(row):
    if row.transaction_key and OrderRegistration.objects.exclude(pk=row.pk).filter(transaction_key=row.transaction_key).exists():
        raise StateConflict("此付款账户的交易参考号已登记，包括作废记录。")


def registration_action(user, kind, pk, action, note="", *, expected_version=None, expected_approval_id=None):
    row = _registration_decision(user, kind, pk, action, note, expected_version=expected_version, expected_approval_id=expected_approval_id)
    if kind == "exchange" and action in {"approve", "apply"}:
        try:
            return apply_exchange_detail(user, row.pk)
        except (APIException, DatabaseError, RuntimeError) as exc:
            # The approved snapshot is retained. A failed detail update is never
            # represented as completed, and retry cannot change approved contents.
            with transaction.atomic():
                current = locked_registration(user, kind, row.pk, "approve")
                if current.status == "completed":
                    return current
                if current.status not in {"pending_update", "update_failed"}:
                    raise
                current.status = "update_failed"
                current.snapshot["update_error"] = "state_conflict" if isinstance(exc, StateConflict) else "detail_update_failed"
                current.version += 1
                current.save()
                audit(current, user, "update_failed")
                return current
    return row


@transaction.atomic
def _registration_decision(user, kind, pk, action, note="", *, expected_version=None, expected_approval_id=None):
    if not isinstance(note, str) or len(note) > 500:
        raise ValidationError("操作说明必须为不超过500字符的文本。")
    permission = {"submit": "submit", "approve": "approve", "reject": "approve", "withdraw": "submit", "register": "edit", "void": "edit", "cancel": "edit", "apply": "approve"}.get(action)
    allowed = {"exchange": {"submit", "approve", "reject", "withdraw", "cancel", "apply"},
               "promotion": {"register", "void", "cancel", "withdraw"}, "gcash": {"register", "void"}}
    if not permission or action not in allowed.get(kind, set()):
        raise ValidationError("不支持当前登记操作。")
    if kind == "promotion" and action == "withdraw":
        permission = "edit"
    row = locked_registration(user, kind, pk, permission)
    if row.status == "historical_recorded" or row.snapshot.get("historical"):
        raise StateConflict("历史补录仅供留档，不能提交审批或执行商品调整。")
    if expected_version is not None and row.version != expected_version:
        raise StateConflict("登记内容／审批版本已变更，请重新查看后操作。")
    if expected_approval_id is not None and row.approval_id != expected_approval_id:
        raise StateConflict("该审批不是当前提交版本，不能处理新申请。")
    if action in {"submit", "withdraw"} and row.requested_by_id != user.id:
        raise PermissionDenied("只有申请人可以提交或撤回。")
    before = copy.deepcopy(row.payload)
    if action == "apply":
        if kind != "exchange" or row.status not in {"pending_update", "update_failed"} or not row.approval_id or row.approval.status != "approved":
            raise StateConflict("只有已审批通过但明细尚未更新的申请可重试更新。")
        return row
    if action == "cancel":
        if row.status == "update_failed" and kind == "exchange":
            require(user, kind, "approve")
            if not str(note).strip():
                raise ValidationError("取消更新异常申请必须说明原因；审批记录仍保留。")
        elif row.status not in EDITABLE:
            raise StateConflict("只能取消草稿、驳回或撤回登记。")
        row.status = "cancelled"
        row.active_exchange_order = None
    elif action == "register":
        if kind == "gcash":
            if row.status != "draft":
                raise StateConflict("只能登记草稿。")
            if row.snapshot.get("incomplete"):
                raise ValidationError("请先补齐草稿信息。")
            hashes = {item.sha256 for item in active_media(row)}
            if not hashes:
                raise ValidationError("请至少上传一张付款截图。")
            if row.snapshot.get("expected_images") and hashes != set(row.snapshot["expected_images"]):
                raise StateConflict("截图尚未传齐，请补齐原截图后再登记。")
            if hashes:
                # Serialize final duplicate checks across stores within one tenant.
                type(user.tenant).objects.select_for_update().get(pk=row.tenant_id)
                check_registered_images(user, hashes)
            row.transaction_key = gcash_key(row)
            prevent_duplicate_transaction(row)
        else:
            if row.status not in EDITABLE | {"approved"}:
                raise StateConflict("只能确认草稿、驳回、撤回或旧审批已通过的推广登记；旧待审批记录需先撤回。")
            row.payload = validated_payload(kind, {k: v for k, v in row.payload.items() if k in FIELDS[kind]}, row.store, row.order)
            row.snapshot.update(copy.deepcopy(row.payload))
        row.status = "registered"
    elif action == "void":
        if row.status != "registered" or not str(note).strip():
            raise StateConflict("仅可作废已登记记录，且必须说明原因；不会撤销实际交易。")
        row.status = "void"
    elif action == "submit":
        if row.status not in EDITABLE:
            raise StateConflict("只能提交草稿、驳回或撤回申请。")
        if kind == "exchange":
            detail = pending_detail(row.order)
            exchange_ready(row.order, detail)
            after = validate_adjustment(row.order, detail, row.payload)
            row.snapshot = {"original": detail.original_lines, "before": detail.lines, "after": after, "detail_version": detail.version}
        approval = ApprovalRequest.objects.create(tenant=row.tenant, approval_type="purchase",
                                                  title=f"{row.get_kind_display()} #{row.pk}", business_type="order_registration", business_id=str(row.pk),
                                                  requested_by=user, reason=row.payload.get("reason", ""), idempotency_key=f"registration:{row.pk}:{row.version}")
        row.approval = approval
        row.status = "pending"
    else:
        if row.status != "pending" or not row.approval_id or row.approval.status != "pending":
            raise StateConflict("只能处理当前待审批申请，重复审批不会再次执行。")
        if action in {"approve", "reject"} and row.requested_by_id == user.id:
            raise PermissionDenied("申请人不能审批自己提交的登记。")
        if action == "approve" and kind == "exchange":
            detail = pending_detail(row.order)
            exchange_ready(row.order, detail)
            if detail.version != row.snapshot["detail_version"] or detail.lines != row.snapshot["before"]:
                raise StateConflict("待发货明细已变更，审批停止，请撤回后重新提交。")
            after = validate_adjustment(row.order, detail, row.payload)
            if after != row.snapshot["after"]:
                raise StateConflict("商品映射或申请快照已变化。")
        row.status = {"approve": "pending_update" if kind == "exchange" else "approved", "reject": "rejected", "withdraw": "withdrawn"}[action]
        row.approval.status = {"approve": "approved", "reject": "rejected", "withdraw": "withdrawn"}[action]
        row.approval.reviewed_by = user if action != "withdraw" else None
        row.approval.decision_note = note
        from django.utils import timezone
        row.approval.decided_at = timezone.now()
        row.approval.save()
    if row.status == "completed":
        row.active_exchange_order = None
    row.version += 1
    try:
        row.save()
    except IntegrityError:
        raise StateConflict("登记与其他并发操作冲突，请刷新核对。") from None
    audit(row, user, action, before, note)
    return row


@transaction.atomic
def apply_exchange_detail(user, pk):
    row = locked_registration(user, "exchange", pk, "approve")
    if row.status == "historical_recorded" or row.snapshot.get("historical"):
        raise StateConflict("历史补录不能更新待发货明细。")
    if row.status == "completed":
        return row
    if row.status not in {"pending_update", "update_failed"} or row.approval.status != "approved":
        raise StateConflict("申请尚未审批通过或已取消。")
    detail = pending_detail(row.order)
    exchange_ready(row.order, detail)
    if detail.version != row.snapshot["detail_version"] or detail.lines != row.snapshot["before"]:
        raise StateConflict("待发货明细已变化，请取消本次异常申请后重新申请审批。")
    after = validate_adjustment(row.order, detail, row.payload)
    if after != row.snapshot["after"]:
        raise StateConflict("批准的商品快照已变化。")
    detail.lines = after
    detail.adjusted = True
    detail.version += 1
    detail.save()
    row.snapshot.pop("update_error", None)
    row.status = "completed"
    row.active_exchange_order = None
    row.version += 1
    row.save()
    audit(row, user, "detail_updated")
    return row


def validate_evidence(content):
    if len(content) > 5 * 1024 * 1024:
        raise ValidationError("每张截图不超过5MB。")
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 20000000:
                raise ValueError()
            media = Image.MIME[image.format]
            image.verify()
    except (ValueError, UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValidationError("只允许完整的PNG／JPEG／WebP截图。") from None
    return media


@transaction.atomic
def upload_evidence(user, kind, pk, uploaded, permission_action="edit", *, permission_cache=None):
    row = locked_registration(user, kind, pk, permission_action, permission_cache=permission_cache)
    if row.status not in EDITABLE:
        raise StateConflict("仅草稿／驳回／撤回状态可上传凭证。")
    if not uploaded or uploaded.size > 5 * 1024 * 1024:
        raise ValidationError("最多10张截图，每张不超过5MB。")
    content = uploaded.read()
    media = validate_evidence(content)
    checksum = hashlib.sha256(content).hexdigest()
    existing = row.evidence.filter(sha256=checksum).first()
    if existing:
        if existing not in active_media(row):
            raise StateConflict("请在图片管理中恢复或更换图片。")
        return existing
    if len(active_media(row)) >= 10:
        raise ValidationError("最多10张截图。")
    if row.snapshot.get("expected_images") and checksum not in row.snapshot["expected_images"]:
        raise StateConflict("请上传本次登记原选的截图。")
    evidence, _ = RegistrationEvidence.objects.get_or_create(registration=row, sha256=checksum,
                                                             defaults={"name": uploaded.name[:180], "media_type": media, "content": content, "uploaded_by": user})
    audit(row, user, "evidence_upload")
    return evidence


def active_media(row, notes=False):
    removed = row.snapshot.get("removed_media", [])
    group = row.snapshot.get("note_media", [])
    return [e for e in row.evidence.defer("content") if e.pk not in removed and (e.pk in group) == notes]


@transaction.atomic
def change_media(user, pk, data, uploaded=None):
    row = locked_registration(user, "gcash", pk, "edit")
    if row.status not in {"draft", "registered"} or str(row.version) != str(data.get("version")):
        raise StateConflict("状态或版本已变化，请刷新后重试。")
    action = data["media_action"]
    notes = data.get("group") == "note"
    if action not in ("add", "remove", "replace") or data.get("group") not in ("note", "payment"):
        raise ValidationError("图片操作无效。")
    if action != "add" or row.status == "registered" or row.requested_by_id != user.pk:
        if not scoped(user, "gcash", "sensitive").filter(pk=pk).exists():
            raise PermissionDenied("没有该登记的图片管理权限。")
    items = active_media(row, notes)
    removed = row.snapshot.setdefault("removed_media", [])
    group = row.snapshot.setdefault("note_media", [])
    old = None
    if action != "add":
        old = next((e for e in items if str(e.pk) == str(data.get("image_id"))), None)
        if not old:
            raise StateConflict("图片已变化，请刷新。")
        if action == "remove" and not notes and row.status == "registered" and len(items) <= 1:
            raise ValidationError("已付款须保留至少一张付款截图，请使用替换。")
        removed.append(old.pk)
    elif len(items) >= 10:
        raise ValidationError("每组最多10张图片。")
    new = None
    if action != "remove":
        if not uploaded or uploaded.size > 5242880:
            raise ValidationError("请选择5MB以内的图片。")
        content = uploaded.read()
        media = validate_evidence(content)
        checksum = hashlib.sha256(content).hexdigest()
        existing = row.evidence.filter(sha256=checksum).first()
        if existing and (existing.pk not in removed or existing == old or (existing.pk in group) != notes):
            raise StateConflict("该图片已使用，请核对图片分组。")
        if not notes:
            type(user.tenant).objects.select_for_update().get(pk=row.tenant_id)
            check_registered_images(user, [checksum])
        if existing:
            removed.remove(existing.pk)
            new = existing
        else:
            new = RegistrationEvidence.objects.create(registration=row, sha256=checksum, name=uploaded.name[:180],
                                                      media_type=media, content=content, uploaded_by=user)
            if notes:
                group.append(new.pk)
    if not notes and row.snapshot.get("expected_images"):
        expected = set(row.snapshot["expected_images"])
        if old:
            expected.discard(old.sha256)
        if new:
            expected.add(new.sha256)
        row.snapshot["expected_images"] = sorted(expected)
    row.version += 1
    row.save()
    label = {"add": "添加", "remove": "删除", "replace": "替换"}[action] + ("备注图片" if notes else "付款截图")
    audit(row, user, "evidence_upload", reason=f"{label} {old.pk if old else '-'} → {new.pk if new else '-'}")
    return row


@transaction.atomic
def partial_draft(user, data):
    require(user, "gcash", "create")
    key, payload = data.get("idempotency_key"), data.get("payload")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,100}", key):
        raise ValidationError("登记标识无效。")
    if not isinstance(payload, dict) or set(payload) - FIELDS["gcash"] or payload.get("type") not in ("refund", "commission", "other"):
        raise ValidationError("草稿内容无效。")
    if any(not isinstance(v, str) or len(v) > 500 for v in payload.values()):
        raise ValidationError("草稿字段格式无效。")
    row = None
    if data.get("resume"):
        row = locked_registration(user, "gcash", data["resume"], "edit")
        if not row.snapshot.get("incomplete") or row.status != "draft" or row.version != data.get("version"):
            raise StateConflict("草稿已变更，请刷新。")
    store_id, order_id = data.get("store_id"), data.get("order_id")
    store = store_for(user, "gcash", "create", store_id) if store_id else None
    if row and not store and row.requested_by_id != user.pk:
        raise PermissionDenied("不可移除他人草稿的店铺。")
    number = data.get("number", "")
    if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,191}", number):
        raise ValidationError("请核实订单号。")
    snapshot = {"incomplete": True, "draft_number": number}
    order = None
    if data.get("finish") is True:
        if not row or (data.get("entry") is not None and (not isinstance(data["entry"], dict) or "brand" in data["entry"])):
            raise ValidationError("请核对草稿。")
        valid, _ = create_registration(user, "gcash", store_id, order_id, payload, key, preview=True, entry=data.get("entry"))
        if valid.pk or not valid.store_id:
            raise StateConflict("请重新打开草稿。")
        snapshot, payload, order = valid.snapshot, valid.payload, valid.order
    else:
        if payload.get("amount"):
            payload["amount"] = str(money(payload["amount"], payload.get("currency"), "amount"))
            if Decimal(payload["amount"]) <= 0:
                raise ValidationError("金额须为正数。")
        if payload.get("paid_at"):
            payload["paid_at"] = gcash_payment_date(payload["paid_at"])
        if not (number or store or any(v.strip() for k,v in payload.items() if k not in ("type","currency","paid_at")) or data.get("has_images") or row and row.evidence.exists()):
            raise ValidationError("请先填写资料或选择图片。")
    if row:
        for field in ("note_media", "removed_media"):
            if field in row.snapshot:
                snapshot[field] = row.snapshot[field]
        row.store, row.order, row.payload, row.snapshot = store, order, payload, snapshot
        row.version += 1
        row.save()
        audit(row, user, "edit", reason="补充草稿")
        return row
    fingerprint = digest([store_id, payload, snapshot])
    row, created = OrderRegistration.objects.get_or_create(tenant=user.tenant, idempotency_key=key,
        defaults=dict(kind="gcash", requested_by=user, request_hash=fingerprint, store=store, payload=payload, snapshot=snapshot))
    if row.requested_by_id != user.pk or row.request_hash != fingerprint or row.deleted_at or row.kind != "gcash":
        raise StateConflict("请重新核对登记。")
    if created:
        audit(row, user, "create")
    return row



@transaction.atomic
def save_gcash_drawer(user, pk, data, files):
    if not isinstance(data, dict) or type(data.get("version")) is not int:
        raise ValidationError("请提供当前登记版本。")
    row = locked_registration(user, "gcash", pk, "edit")
    if row.version != data["version"] or row.status not in {"draft", "registered"}:
        raise StateConflict("记录已变化，请刷新后核对。")
    payload = data.get("payload")
    changes = data.get("changes", [])
    operation = data.get("operation")
    if not isinstance(payload, dict) or set(payload) - FIELDS["gcash"] or not isinstance(changes, list) or len(changes) > 40:
        raise ValidationError("登记内容无效。")
    if operation not in ({"correct"} if row.status == "registered" else {"save", "register"}):
        raise StateConflict("操作与登记状态不一致。")
    store_id = data.get("store_id")
    number = data.get("number", "")
    if not isinstance(number, str) or len(number) > 191 or (store_id is not None and type(store_id) is not int):
        raise ValidationError("请核对店铺和订单号。")
    if row.snapshot.get("historical_backfill") and payload.get("type", row.payload["type"]) != row.payload["type"]:
        raise ValidationError("历史补录不可更改费用类型。")
    association_changed = (store_id != row.store_id or number != registration_number(row))
    if row.snapshot.get("pending_order_number") and association_changed:
        raise ValidationError("待关联记录必须保留原订单号和店铺。")
    if association_changed and (row.status != "draft" or row.snapshot.get("brand")):
        raise ValidationError("已付款或品牌费用不能直接变更归属。")
    if row.snapshot.get("incomplete") or association_changed:
        if store_id:
            store_for(user, "gcash", "edit", store_id)
        elif not row.snapshot.get("incomplete"):
            raise ValidationError("请先选择店铺。")
        if not re.fullmatch(r"[A-Za-z0-9_-]{0,191}", number):
            raise ValidationError("请核对订单号。")
        if number and payload.get("type") != "refund":
            raise ValidationError("仅客户退款可关联订单。")
        order_id = None
        if number and store_id:
            matches = SalesOrder.objects.filter(tenant=user.tenant, store_id=store_id, external_order_id=number)
            if matches.count() != 1:
                raise ValidationError("订单未唯一匹配，请核对店铺和订单号。")
            order_id = matches.get().pk
        before = row.payload
        values = {k: v for k, v in before.items() if k in FIELDS["gcash"]}
        values.update(payload)
        if not store_id or not values.get("amount") or not values.get("paid_at"):
            if not row.snapshot.get("incomplete") or operation != "save":
                raise ValidationError("请补齐店铺、金额和付款日期。")
            row = partial_draft(user, dict(resume=pk, version=row.version, idempotency_key="resume-"+str(pk),
                                           payload=values, store_id=store_id, number=number, has_images=bool(files)))
        else:
            entry = {"order_number": ""} if not number and values.get("type") == "refund" else None
            if entry and row.order_id:
                raise ValidationError("已有订单的退款请填写正确的订单号。")
            checked, _ = create_registration(user, "gcash", store_id, order_id, values, "drawer-"+str(pk),
                                             preview=True, entry=entry)
            if checked.pk:
                raise StateConflict("登记标识冲突。")
            previous = [registration_store(row), registration_number(row)]
            for key in ("daily_refund", "pending_order_number", "incomplete", "draft_number"):
                row.snapshot.pop(key, None)
            row.snapshot.update(checked.snapshot)
            row.store, row.order, row.payload = checked.store, checked.order, checked.payload
            row.version += 1
            row.save()
            audit(row, user, "edit", before, "归属调整 %s → %s" % (previous, [registration_store(row), registration_number(row)]))
    else:
        row = edit_registration(user, "gcash", pk, payload, row.version, data.get("reason", ""))
    for index, change in enumerate(changes):
        if not isinstance(change, dict):
            raise ValidationError("图片操作无效。")
        row = change_media(user, pk, {**change, "version": row.version}, files.get("image"+str(index)))
    if operation == "register":
        row = registration_action(user, "gcash", pk, "register", expected_version=row.version)
    return row



def representation(row, user):
    data = copy.deepcopy(row.payload)
    if row.kind == "gcash":
        data["note"] = gcash_remark(data.pop("reason", ""), data.get("note", ""))
    if row.kind == "gcash" and data.get("paid_at"):
        data["paid_at"] = gcash_payment_date(data["paid_at"])
    sensitive = row.kind == "gcash" and check_user_permission(user, "finance.gcash.sensitive") and scoped(user, "gcash", "sensitive", include_deleted=True).filter(pk=row.pk).exists()
    if row.kind == "gcash" and not sensitive:
        data = masked(data)
    gcash_totals = {}
    platform_totals = {}
    sku_details = []
    if row.kind == "exchange":
        sku_ids = {line.get("sku_id") for key in ("original", "before", "after") for line in row.snapshot.get(key, [])}
        sku_ids.update(change.get(field) for change in data.get("changes", []) for field in ("old_sku_id", "new_sku_id"))
        sku_details = list(ProductSKU.objects.filter(tenant=row.tenant, pk__in=[pk for pk in sku_ids if type(pk) is int])
                           .order_by("pk").values("id", "sku_code", "legacy_sku_code"))
    if row.kind == "gcash" and row.order_id:
        refunds = OrderRegistration.objects.filter(tenant=row.tenant, order=row.order, store=row.store, kind="gcash", status="registered", payload__type="refund")
        for payload in refunds.values_list("payload", flat=True):
            currency = payload["currency"]
            gcash_totals[currency] = gcash_totals.get(currency, Decimal(0)) + Decimal(payload["amount"])
        from django.db.models import Sum
        for refund in RefundReturn.objects.filter(tenant=row.tenant, store=row.store, sales_order=row.order, normalized_status="completed").values("currency").annotate(total=Sum("refund_amount")):
            platform_totals[refund["currency"]] = str(refund["total"])
    return {"id": row.pk, "kind": row.kind, "status": row.status, "version": row.version, "store_id": row.store_id,
            "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None, "deleted_by_name": row.deleted_by.username if row.deleted_by_id else "", "delete_reason": row.delete_reason,
            "approval_status": row.approval.status if row.approval_id else None, "detail_updated": row.status == "completed" if row.kind == "exchange" else None,
            "store": row.store.name if row.store_id else row.snapshot.get("brand", "待补店铺"), "store_code": registration_store(row),
            "order_id": row.order_id, "order_number": registration_number(row),
            "payload": data, "snapshot": {k: v for k, v in row.snapshot.items() if k not in {"expected_images", "removed_media", "note_media"}}, "sku_details": sku_details, "requested_by": row.requested_by_id,
            "requested_by_name": row.requested_by.username, "can_view_evidence": row.kind != "gcash" or sensitive,
            "created_at": row.created_at.isoformat(), "evidence_count": len(active_media(row)),
            "note_images": [{"id": e.id, "name": e.name} for e in active_media(row, True)] if sensitive else [],
            "evidence": [{"id": e.id, "name": e.name} for e in active_media(row)] if row.kind != "gcash" or sensitive else [],
            "duplicate_order_count": OrderRegistration.objects.filter(tenant=row.tenant, kind=row.kind, order=row.order, deleted_at__isnull=True).exclude(pk=row.pk).count() if row.order_id else 0,
            "gcash_registered_refunds": {currency: str(total) for currency, total in gcash_totals.items()}, "platform_completed_refunds": platform_totals,
            "audit": list(WorkflowAuditEvent.objects.filter(tenant=row.tenant, resource_type="order_registration", resource_id=str(row.pk)).order_by("created_at", "id").values("action", "actor_id", "actor__username", "to_status", "masked_detail", "created_at"))}
