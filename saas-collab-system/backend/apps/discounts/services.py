import uuid
import logging
from time import monotonic
from types import SimpleNamespace
from datetime import timedelta
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.audit.services import write_operation_log
from apps.integrations.credential_access import CredentialAccessError
from .notice import after_finish
from .domain import MAX_TARGETS, digest, money, quick_targets
from .models import READ_SOURCES, Activity, AppPacer, Attempt, Batch, Item, Preview, StoreLease
from .permissions import require_stores, stores_for
from .provider import DiscountAdapter, PlatformFailure, TikTokReadThrottled, authorization

ITEM_FIELDS = ("product_id", "sku_id", "seller_sku", "spu", "spec1", "spec2", "original_price", "price",
               "discount", "purchase_limit", "start", "end")
ACTIVITY_FIELDS = ("id", "store_id", "external_id", "name", "kind", "product_level", "status", "start", "end", "revision")


def plain_item(row):
    return {k: str(row[k]) if isinstance(row[k], Decimal) else row[k] for k in ITEM_FIELDS}


def lazada_status(item, store):
    def parse(value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo(store.timezone))
        except (ValueError, TypeError, KeyError):
            raise ValidationError("LZ促销时间格式或店铺时区无效。") from None
    start, end = parse(item.get("start")), parse(item.get("end"))
    now = timezone.now()
    return "upcoming" if start and start > now else "expired" if end and end <= now else "ongoing"


def safe_error(exc):
    if isinstance(exc, (ValidationError, CredentialAccessError, PlatformFailure)):
        detail = exc.detail if isinstance(exc, ValidationError) else str(exc)
        return ("；".join(str(v) for v in detail) if isinstance(detail, list) else str(detail))[:240]
    return "操作未完成，请核对服务状态；未自动重试。"


def audit(user, action, batch):
    write_operation_log(tenant=user.tenant, user=user, module="marketing", action=action,
                        object_type="discounts", object_id=str(batch.pk), after_data={"source": batch.source})


@transaction.atomic
def save_activity(store, platform, metadata, items, generation, *, full_sync=False):
    if len(items) > 10000:
        raise ValidationError("活动商品超出安全上限。")
    keys = [(i["product_id"], i["sku_id"]) for i in items]
    if len(keys) != len(set(keys)) or any(not p or not s for p, s in keys):
        raise ValidationError("平台商品标识重复或缺失。")
    revision = digest({"metadata": metadata, "items": sorted(items, key=lambda i: (i["product_id"], i["sku_id"]))})
    if full_sync and platform != "lazada" and metadata.get("items_available", True):
        previous = Activity.objects.select_for_update().filter(store=store, platform=platform, external_id=metadata["external_id"],
            revision=revision, items_available=True).first()
        if previous and previous.items.count() == len(items) and all(getattr(previous, field) == metadata.get(field)
                for field in ("name", "kind", "status", "start", "end", "product_level")):
            previous.generation = generation
            previous.save(update_fields=["generation", "synced_at"])
            return previous
    activity, _ = Activity.objects.update_or_create(store=store, external_id=metadata["external_id"], defaults={
        "tenant_id": store.tenant_id, "platform": platform, "generation": generation, "revision": revision,
        "items_available": metadata.get("items_available", True),
        **{k: metadata.get(k) for k in ("name", "kind", "status", "start", "end", "product_level")},
    })
    if not activity.items_available:
        return activity
    if full_sync:
        # Compare native field types, retain unchanged primary keys and delete only absent rows.
        incoming = dict(zip(keys, items))
        obsolete = []
        columns = (*ITEM_FIELDS, "promotion_status")
        fields = [Item._meta.get_field(name) for name in columns]
        for pk, *values in activity.items.order_by().values_list("pk", *columns).iterator(chunk_size=200):
            key = tuple(values[:2])
            row = incoming.get(key)
            if row is not None:
                status = lazada_status(row, store) if platform == "lazada" else metadata["status"]
                if status == values[-1] and all(f.to_python(row.get(f.name)) == v for f,v in zip(fields[:-1], values)):
                    del incoming[key]
                    continue
            obsolete.append(pk)
        for start in range(0, len(obsolete), 100):
            activity.items.filter(pk__in=obsolete[start:start+100]).delete()
        items = list(incoming.values())
    else:
        activity.items.all().delete()
    for start in range(0, len(items), 100):
        Item.objects.bulk_create([Item(activity=activity, promotion_status=lazada_status(i, store) if platform == "lazada" else metadata["status"],
                                       **{k: i.get(k) for k in ITEM_FIELDS}) for i in items[start:start + 100]], batch_size=100)
    return activity


def queue(batch, *, countdown=0):
    from .tasks import execute
    if not getattr(settings, "DISCOUNTS_WORKERS_ENABLED", False):
        Batch.objects.filter(pk=batch.pk, status="queued").update(status="dispatch_failed", message="折扣执行服务未启用；未投递、未调用平台。")
        Attempt.objects.filter(batch=batch, status="queued").update(status="dispatch_failed", message="执行服务未启用，未提交平台")
        after_finish(batch.pk)
        return
    try:
        execute.apply_async(args=[str(batch.pk)], queue="shopee-flash-sync" if batch.source in READ_SOURCES else "shopee-flash", retry=False, **({"countdown": countdown} if countdown else {}))
    except Exception:
        Batch.objects.filter(pk=batch.pk, status="queued").update(status="dispatch_failed", message="任务投递失败，未调用平台；可手动重新提交。")
        Attempt.objects.filter(batch=batch, status="queued").update(status="dispatch_failed", message="任务未投递，未提交平台")
        after_finish(batch.pk)


def sync_scope_matches(batch, scope):
    return {(value or "full") for value in batch.attempts.values_list("target__scope", flat=True)} == {scope}


@transaction.atomic
def sync(user, platform, store_ids, request_id, scope="full"):
    if scope not in {"full", "quick"} or (scope == "quick" and platform not in {"shopee", "tiktok"}):
        raise ValidationError("同步范围无效。")
    stores = require_stores(user, platform, store_ids, "sync")
    AppPacer.objects.get_or_create(pk="discounts:sync:enqueue", defaults={"next_at": timezone.now()})
    AppPacer.objects.select_for_update().get(pk="discounts:sync:enqueue")
    for store in stores:
        authorization(store, platform)
    prior = Batch.objects.filter(tenant=user.tenant, request_id=request_id).first()
    if prior:
        if prior.user_id != user.pk or prior.platform != platform or prior.source != "sync" or set(prior.attempts.values_list("store_id", flat=True)) != set(store_ids) or not sync_scope_matches(prior, scope):
            raise ValidationError("请求编号已被不同操作使用。")
        return prior
    existing = Batch.objects.filter(tenant=user.tenant, platform=platform, source="sync", status__in={"queued", "running"},
        attempts__store_id__in=store_ids)
    scope_filter = Q(attempts__target__scope=scope)
    if scope == "full":
        scope_filter |= ~Q(attempts__target__has_key="scope")
    existing = existing.filter(scope_filter).distinct().first()
    if existing:
        if existing.user_id == user.pk and set(existing.attempts.values_list("store_id", flat=True)) == set(store_ids):
            return existing
        raise ValidationError("所选店铺已在同步队列中，请等待当前同步完成。")
    batch, created = Batch.objects.get_or_create(tenant=user.tenant, request_id=request_id,
        defaults={"user": user, "platform": platform, "source": "sync"})
    if not created:
        if batch.user_id != user.pk or batch.platform != platform or batch.source != "sync" or set(batch.attempts.values_list("store_id", flat=True)) != set(store_ids) or not sync_scope_matches(batch, scope):
            raise ValidationError("请求编号已被不同操作使用。")
        return batch
    Attempt.objects.bulk_create([Attempt(batch=batch, store=s, target={"op": "sync", "scope": scope}) for s in stores])
    audit(user, "discounts.sync", batch)
    transaction.on_commit(lambda: queue(batch))
    return batch


def source(user, platform, request, action="execute", load_items=True):
    configs = request.get("configs") or []
    if request.get("source") == "quick":
        ids = list({r.get("store_id") for r in configs if isinstance(r, dict)})
        stores = require_stores(user, platform, ids, action)
        activity_ids = {a for r in configs for a in r.get("activity_ids", [])}
        rows = Activity.objects.filter(tenant=user.tenant, platform=platform, store__in=stores)
        if platform != "lazada":
            rows = rows.filter(pk__in=activity_ids)
        activities = {a["id"]: a for a in rows.values(*ACTIVITY_FIELDS)[:201]}
        if len(activities) > 200:
            raise ValidationError("每次最多处理200个活动，请缩小范围。")
        if platform != "lazada" and set(activities) != activity_ids:
            raise ValidationError("所选活动不存在或超出店铺范围。")
        for rule in configs:
            if any(activities[a]["store_id"] != rule["store_id"] for a in rule.get("activity_ids", []) if a in activities):
                raise ValidationError("活动不属于该配置行店铺。")
        if not load_items:
            return stores, activities
        # Stream database rows, retain only bounded matched targets.
        if platform == "shopee" and getattr(settings, "DISCOUNTS_LIVE_ENABLED", False):
            from .quick_read import live_targets
            return stores, live_targets(configs, activities, stores)
        matching = Q(pk__in=[])
        for rule in configs:
            spu = str(rule.get("spu") or "").strip()
            if not spu:
                continue
            selected = [a for a in activities if activities[a]["store_id"] == rule["store_id"]
                        and (platform == "lazada" or a in rule.get("activity_ids", []))]
            matching |= Q(activity_id__in=selected) & (Q(spu__iexact=spu) | Q(seller_sku__istartswith=spu))
        items = ({**plain_item(r), "activity_id": r["activity_id"]} for r in Item.objects.filter(
            matching, activity_id__in=activities).order_by("pk").values("activity_id", *ITEM_FIELDS).iterator(chunk_size=200))
        targets = quick_targets(configs, activities, items, {s.pk: s for s in stores}, platform)
        return stores, targets
    store = require_stores(user, platform, [request.get("store_id")], action)[0]
    if request.get("op") == "create":
        if platform == "lazada":
            raise ValidationError("LZ本期不创建新促销配置。")
        after = validate_metadata(request.get("after") or {}, platform, create=True)
        edits = request.get("items") or []
        if not edits or any(edit.get("op") != "add" for edit in edits):
            raise ValidationError("新建活动须选择至少一个商品规格。")
        draft = SimpleNamespace(platform=platform, status="upcoming", pk=None, external_id="", name=after["name"],
            kind="FIXED_PRICE", product_level="VARIATION", revision="", start=after["start"], end=after["end"],
            items=SimpleNamespace(all=lambda: []))
        children = edit_targets(draft, {"items": edits}, store)
        return [store], [{"store_id": store.pk, "op": "create", "after": after, "before": {},
                          "activity_name": after["name"], "children": children, "status": "ready"}]
    activity = Activity.objects.filter(pk=request.get("activity_id"), tenant=user.tenant, platform=platform, store=store).first()
    if not activity:
        raise ValidationError("活动不存在或超出店铺范围。")
    return [store], edit_targets(activity, request, store)


def validate_metadata(after, platform, *, create=False, activity=None):
    if not isinstance(after, dict) or set(after) - {"name", "start", "end"}:
        raise ValidationError("活动编辑字段无效。")
    values = {k: getattr(activity, k) for k in ("name", "start", "end")} if activity else {}
    values.update(after)
    if not isinstance(values.get("name"), str) or not values["name"].strip() or len(values["name"]) > 100:
        raise ValidationError("活动名称须为1至100个字符。")
    start, end = values.get("start"), values.get("end")
    minimum = 3600 if platform == "shopee" else 600
    if type(start) is not int or type(end) is not int or end - start < minimum or end <= int(timezone.now().timestamp()):
        raise ValidationError("活动起止时间无效或持续时间不足。")
    if create and start <= int(timezone.now().timestamp()):
        raise ValidationError("新活动开始时间须晚于当前时间。")
    if activity and activity.status == "ongoing" and start != activity.start:
        raise ValidationError("进行中活动不能修改开始时间。")
    if platform == "shopee":
        if end - start > 180 * 86400:
            raise ValidationError("Shopee活动不得超过180天。")
        if activity and ((activity.end is not None and end > activity.end) or (activity.start is not None and start < activity.start)):
            raise ValidationError("Shopee活动只能推迟开始或提前结束，不能延长。")
    return values if create else {k: v for k, v in after.items() if v != getattr(activity, k)}


def edit_targets(activity, request, store):
    if activity.platform != "lazada" and activity.status not in {"ongoing", "upcoming", "draft"}:
        raise ValidationError("已结束或停用的活动不能修改。")
    base = {"store_id": store.pk, "activity_id": activity.pk, "external_id": activity.external_id,
            "activity_name": activity.name, "kind": activity.kind, "product_level": activity.product_level,
            "revision": activity.revision, "status": "ready"}
    base["activity_before"] = {k: getattr(activity, k) for k in ("name", "start", "end", "kind", "status")}
    if request.get("op") in {"end", "delete"}:
        if activity.platform == "lazada" or (request["op"] == "delete" and activity.platform != "shopee"):
            raise ValidationError("当前平台不支持此活动操作。")
        return [{**base, "op": request["op"], "before": {"status": activity.status}, "after": {"status": "expired" if activity.platform == "shopee" else "deactivated"}}]
    targets = []
    metadata = request.get("after") or {}
    if metadata:
        if activity.platform == "lazada":
            raise ValidationError("LZ仅修改SKU促销配置。")
        changes = validate_metadata(metadata, activity.platform, activity=activity)
        if changes:
            targets.append({**base, "op": "metadata", "before": {k: getattr(activity, k) for k in changes}, "after": changes})
    edits = request.get("items") or []
    if not isinstance(edits, list) or len(edits) > 500:
        raise ValidationError("单次最多编辑500个SKU。")
    current = {(i.product_id, i.sku_id): plain_item({k: getattr(i, k) for k in ITEM_FIELDS})
               for i in activity.items.all()[:10001]}
    seen = set()
    for edit in edits:
        key = (str(edit.get("product_id", "")), str(edit.get("sku_id", "")))
        if key in seen:
            raise ValidationError("同一SKU不能重复编辑。")
        seen.add(key)
        op = edit.get("op", "price")
        if op not in {"price", "remove", "add"}:
            raise ValidationError("商品编辑操作无效。")
        before = current.get(key)
        if op != "add" and before is None:
            raise ValidationError("商品不在当前活动中。")
        if op == "add" and (before is not None or activity.platform == "lazada" or not all(k.isdigit() for k in key)):
            raise ValidationError("添加商品标识无效或已存在。")
        before = before or {}
        after = {**before, **{k: v for k, v in edit.items() if k in {"price", "discount", "purchase_limit", "start", "end"}}}
        if op != "remove":
            if activity.kind == "DIRECT_DISCOUNT":
                try:
                    value = Decimal(str(after.get("discount")))
                except InvalidOperation:
                    raise ValidationError("折扣比例无效。") from None
                if not value.is_finite() or not 0 < value < 100:
                    raise ValidationError("折扣比例须在0至100之间。")
                after["discount"] = str(value)
            else:
                if op == "price" and (before.get("original_price") is None or before.get("price") is None):
                    raise ValidationError("原价或原促销价缺失，请先重新同步商品。")
                try:
                    after["price"] = money(after.get("price"), store.currency, original=before.get("original_price"))
                except ValueError as exc:
                    raise ValidationError(str(exc)) from None
            limit = after.get("purchase_limit")
            if limit is not None and (type(limit) is not int or limit < (-1 if activity.platform == "tiktok" else 0) or limit > 999999):
                raise ValidationError("限购数量无效。")
            if activity.platform == "lazada":
                for field in ("start", "end"):
                    if not isinstance(after.get(field, ""), str) or (before.get(field) and not after.get(field)):
                        raise ValidationError("LZ不能清空已有促销日期。")
                if after.get("start") and after.get("end") and after["start"] >= after["end"]:
                    raise ValidationError("促销结束时间须晚于开始时间。")
                lazada_status(after, store)
        changed = op in {"add", "remove"} or digest(before) != digest(after)
        targets.append({**base, "op": op, "product_id": key[0], "sku_id": key[1], "seller_sku": before.get("seller_sku", ""),
                        "before": before, "after": after if op != "remove" else {}, "status": "ready" if changed else "noop"})
    return targets


def preview(user, platform, request):
    stores, targets = source(user, platform, request)
    if platform == "shopee" and request.get("source") == "quick" and getattr(settings, "DISCOUNTS_LIVE_ENABLED", False):
        request = {**request, "_live_source": True}
    unavailable = {}
    for store in stores:
        try:
            auth = authorization(store, platform)
            if platform == "tiktok" and not {"seller.promotion.info", "seller.promotion.write"}.issubset(set(auth.scopes or [])):
                unavailable[store.pk] = "商城授权缺少促销权限；尚未读取实时活动，不能判断是否匹配"
        except (ValidationError, CredentialAccessError):
            unavailable[store.pk] = "未授权或授权待恢复；尚未读取实时活动，不能判断是否匹配"
    for target in targets:
        if target["store_id"] in unavailable:
            target.update(status="blocked", message=unavailable[target["store_id"]])
    if len(targets) > MAX_TARGETS:
        raise ValidationError("预览超过2000个目标，请拆分。")
    revisions = list(Activity.objects.filter(pk__in={t.get("activity_id") for t in targets}).order_by("pk").values_list("pk", "revision"))
    obj = Preview.objects.create(tenant=user.tenant, user=user, platform=platform, source=request.get("source", "manage"),
        request=request, targets=targets, fingerprint=digest({"targets": targets, "revisions": revisions}),
        expires_at=timezone.now() + timedelta(minutes=10))
    return obj


@transaction.atomic
def submit(user, platform, preview_id, request_id):
    obj = Preview.objects.select_for_update().filter(pk=preview_id, tenant=user.tenant, user=user, platform=platform).first()
    if not obj or obj.source not in {"quick","manage"} or obj.expires_at <= timezone.now():
        raise ValidationError("预览已失效，请重新预览。")
    if platform in {"shopee", "tiktok"} and obj.source == "quick" and obj.request.get("_live_source"):
        # No platform I/O while holding the preview row lock. The worker re-reads
        # every target immediately before the write and verifies it afterwards.
        source_stores = require_stores(user, platform, sorted({t["store_id"] for t in obj.targets}), "execute")
        targets = obj.targets
    else:
        source_stores, targets = source(user, platform, obj.request)
    for store in source_stores:
        authorization(store, platform)
    revisions = list(Activity.objects.filter(pk__in={t.get("activity_id") for t in targets}).order_by("pk").values_list("pk", "revision"))
    if digest({"targets": targets, "revisions": revisions}) != obj.fingerprint:
        raise ValidationError("来源已变化，请重新预览并确认。")
    existing = Batch.objects.filter(preview=obj).first()
    if existing:
        return existing
    if not any(t["status"] == "ready" for t in targets):
        raise ValidationError("没有可执行变化。")
    if Batch.objects.filter(tenant=user.tenant, request_id=request_id).exists():
        raise ValidationError("请求编号已被使用。")
    stores = {s.pk: s for s in require_stores(user, platform, list({t["store_id"] for t in targets}), "execute")}
    for store in stores.values():
        authorization(store, platform)
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform=platform, source=obj.source, preview=obj, request_id=request_id)
    Attempt.objects.bulk_create([Attempt(batch=batch, store=stores[t["store_id"]], target=t,
                                         status="queued" if t["status"] == "ready" else t["status"], message=t.get("message", "")) for t in targets], batch_size=100)
    audit(user, "discounts.submit", batch)
    transaction.on_commit(lambda: queue(batch))
    return batch


@transaction.atomic
def retry(user, platform, batch_id, request_id, *, verify=False):
    parent = Batch.objects.filter(pk=batch_id, tenant=user.tenant, platform=platform).first()
    if not parent or parent.status in {"queued", "running"}:
        raise ValidationError("当前批次不可重试。")
    if parent.source in {"preview_read", "quick_check"} or (parent.source == "restore" and not verify):
        raise ValidationError("预览读取失败后请重新预览；不会重放旧预览或改价。")
    attempts = list(parent.attempts.filter(status__in={"uncertain"} if verify else {"failed", "dispatch_failed"})[:MAX_TARGETS])
    if not attempts:
        raise ValidationError("没有可重试失败项；待核对的提交不能直接重试。")
    require_stores(user, platform, list({a.store_id for a in attempts}), "execute" if parent.source != "sync" else "sync")
    existing = Batch.objects.filter(tenant=user.tenant, request_id=request_id).first()
    if existing:
        if existing.parent_id != parent.pk or existing.user_id != user.pk:
            raise ValidationError("请求编号已被使用。")
        return existing
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform=platform, source="verify" if verify else parent.source, parent=parent, request_id=request_id)
    Attempt.objects.bulk_create([Attempt(batch=batch, store_id=a.store_id, target={**a.target, "verify_only": verify, "retry_only": not verify}) for a in attempts], batch_size=100)
    audit(user, "discounts.retry", batch)
    transaction.on_commit(lambda: queue(batch))
    return batch


@transaction.atomic
def recover(user, platform, batch_id):
    batch = Batch.objects.select_for_update().filter(pk=batch_id, tenant=user.tenant, platform=platform).first()
    if not batch:
        raise ValidationError("批次不存在。")
    require_stores(user, platform, list(batch.attempts.values_list("store_id", flat=True).distinct()), "sync" if batch.source == "sync" else "execute")
    if batch.status != "running":
        return batch
    cutoff = timezone.now() - timedelta(minutes=15)
    leases = list(StoreLease.objects.select_for_update().filter(batch=batch))
    if batch.created_at > cutoff or any(lease.claimed_at and lease.claimed_at > cutoff for lease in leases):
        raise ValidationError("任务仍有近期执行心跳，不能接管；请稍后核对。")
    batch.status, batch.message, batch.finished_at = "uncertain", "中断任务已停止接管；已提交项仅允许回查，未提交项可手动重试", timezone.now()
    batch.save(update_fields=["status", "message", "finished_at"])
    batch.attempts.filter(status="queued").update(status="dispatch_failed", message="中断前未提交，可手动重试", finished_at=timezone.now())
    StoreLease.objects.filter(batch=batch).update(batch=None, claimed_at=None)
    audit(user, "discounts.recover", batch)
    after_finish(batch.pk)
    return batch


def heartbeat(batch_id, store_id):
    if not Batch.objects.filter(pk=batch_id, status="running").exists():
        raise ValidationError("任务已被停止接管；未发起下一次平台请求。")
    if not StoreLease.objects.filter(store_id=store_id, batch_id=batch_id).update(claimed_at=timezone.now()):
        raise ValidationError("店铺执行权已变化；未发起下一次平台请求。")


def execute_target(adapter, attempt):
    target = attempt.target
    op = target["op"]
    if op == "quick_check":
        from .direct import read
        return read(adapter, attempt)
    if op == "preview_read":
        from .preview_read import read
        return read(adapter, attempt)
    if op == "sync":
        if attempt.target.get("scope") == "quick":
            from .quick_read import refresh_headers
            headers = refresh_headers(attempt.store, adapter)
            attempt.target["headers"] = sorted(headers)
            Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
            return "succeeded", "进行中活动目录已读取；目标SKU将在预览时实时读取，非整店同步。"
        # Reject legacy resumes before constructing or interpreting their checkpoint.
        binding_key = "sp_binding_v1" if adapter.platform == "shopee" else "sync_binding_v1"
        if (not attempt.target.get(binding_key)
                and any(k in attempt.target for k in ("checkpoint", "sync_generation", "sync_slices"))):
            raise ValidationError("旧同步断点缺少店铺授权信息，请重新同步。")
        from . import provider
        if binding_key not in attempt.target:
            attempt.target[binding_key] = provider.sp_binding(provider.authorization(attempt.store, adapter.platform))
        generation = uuid.UUID(attempt.target["sync_generation"]) if attempt.target.get("sync_generation") else uuid.uuid4()
        attempt.target["sync_generation"] = str(generation)
        from .sync_checkpoint import SyncCheckpoint
        checkpoint = SyncCheckpoint(attempt)
        adapter.save_checkpoint = checkpoint.save
        adapter.sync_checkpoint = checkpoint
        for metadata, items in adapter.activities():
            if adapter.guard:
                adapter.guard()
            provider.check_sync_binding(attempt.target, adapter.platform, provider.authorization(attempt.store, adapter.platform))
            save_activity(attempt.store, adapter.platform, metadata, items, generation, full_sync=True)
            attempt.target["activities"] = attempt.target.get("activities", 0) + 1
            attempt.target["items"] = attempt.target.get("items", 0) + len(items)
            if not metadata.get("items_available", True):
                attempt.target["unavailable_activities"] = attempt.target.get("unavailable_activities", 0) + 1
            if adapter.platform == "lazada":
                Attempt.objects.filter(pk=attempt.pk).update(message=f"已保存{attempt.target['activities']}个促销商品、{attempt.target['items']}个SKU")
        provider.check_sync_binding(attempt.target, adapter.platform, provider.authorization(attempt.store, adapter.platform))
        Activity.objects.filter(store=attempt.store, platform=adapter.platform).exclude(generation=generation).delete()
        attempt.target.pop("checkpoint", None)
        Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
        unavailable = attempt.target.get("unavailable_activities", 0)
        return "succeeded", f"同步完成；{unavailable}个历史活动明细未完整获取或规格待核对，已标注缺口并保留旧缓存" if unavailable else "同步完成"
    if op == "create":
        if target.get("verify_only"):
            if not target.get("external_id"):
                return "uncertain", "创建结果缺少唯一平台ID，请在平台核对后同步；不会重复创建"
            metadata, items = adapter.detail(target["external_id"])
            save_activity(attempt.store, adapter.platform, metadata, items, uuid.uuid4())
            return ("succeeded", "仅回查，已确认创建的活动") if all(metadata.get(k) == v for k, v in target["after"].items()) else ("uncertain", "仅回查，活动信息尚未确认")
        # Create is not idempotent at the platform: unknown responses must never be automatically retried.
        candidates = [{**{k: "" for k in ITEM_FIELDS}, "product_id": child["product_id"], "sku_id": child["sku_id"],
                       "original_price": None, "price": None} for child in target.get("children", [])]
        # Read and validate every chosen SKU before creating anything at the platform.
        adapter.enrich(candidates)
        for child, candidate in zip(target.get("children", []), candidates):
            if candidate.get("original_price") is None:
                raise ValidationError("新建活动商品原价未完整读取，未创建活动。")
            try:
                money(child["after"]["price"], adapter.store.currency, original=candidate["original_price"])
            except ValueError as exc:
                raise ValidationError(str(exc)) from None
        Attempt.objects.filter(pk=attempt.pk).update(status="uncertain", message="正在创建，结果须回查")
        try:
            result = adapter.write(target)
        except PlatformFailure as exc:
            if not exc.uncertain:
                Attempt.objects.filter(pk=attempt.pk).update(status="queued")
            raise
        external = str(result.get("discount_id") if adapter.platform == "shopee" else result.get("activity_id") or result.get("id") or "")
        if not external.isdigit():
            return "uncertain", "创建结果缺少唯一平台ID，请在平台核对后同步；不会重复创建"
        with transaction.atomic():
            attempt.target = {**target, "external_id": external}
            Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
            Attempt.objects.bulk_create([Attempt(batch=attempt.batch, store=attempt.store,
                target={**child, "external_id": external}) for child in target.get("children", [])], batch_size=100)
        return "succeeded", "活动已创建，商品逐项执行并独立记录"
    metadata, items = adapter.detail(target["external_id"])
    save_activity(attempt.store, adapter.platform, metadata, items, uuid.uuid4())
    if target.get("verify_only"):
        if op in {"price", "remove", "add"}:
            current = next((i for i in items if i["product_id"] == target["product_id"] and i["sku_id"] == target["sku_id"]), None)
            verified = current is None if op == "remove" else current is not None and equivalent(current, target["after"])
        else:
            verified = all(metadata.get(k) == v for k, v in target["after"].items())
        return ("succeeded", "仅回查，已确认目标状态") if verified else ("uncertain", "仅回查，尚未确认目标；未写入平台")
    if op in {"price", "remove", "add"}:
        current = next((i for i in items if i["product_id"] == target["product_id"] and i["sku_id"] == target["sku_id"]), None)
        if (op == "remove" and current is None) or (op != "remove" and current and equivalent(current, target["after"])):
            return "noop", "平台已达到目标，无需重复写入"
        if op == "add" and current is not None:
            return "changed", "参与商品已变化，请重新预览"
        if op == "add":
            candidate = {k: "" for k in ITEM_FIELDS}
            candidate.update(product_id=target["product_id"], sku_id=target["sku_id"], original_price=None, price=None)
            adapter.enrich([candidate])
            if target.get("kind") != "DIRECT_DISCOUNT":
                if candidate["original_price"] is None:
                    return "changed", "商品原价未完整读取，请先核对商品"
                try:
                    money(target["after"]["price"], adapter.store.currency, original=candidate["original_price"])
                except ValueError as exc:
                    return "changed", str(exc)
        if op != "add" and (current is None or not equivalent(current, target["before"])):
            return "changed", "平台价格、规格或日期已变化，请重新预览"
    else:
        if all(metadata.get(k) == v for k, v in target["after"].items()):
            return "noop", "平台已达到目标"
        if not all(metadata.get(k) == v for k, v in target["before"].items()):
            return "changed", "活动信息已变化，请重新预览"
    if adapter.platform != "lazada" and metadata["status"] not in {"ongoing", "upcoming", "draft"}:
        return "changed", "活动状态已变化，请重新预览"
    # Persist uncertain BEFORE the network call. A process crash cannot leave a retryable write.
    Attempt.objects.filter(pk=attempt.pk).update(status="uncertain", message="正在提交，结果须回查")
    try:
        adapter.write(target)
    except PlatformFailure as exc:
        if not exc.uncertain:
            Attempt.objects.filter(pk=attempt.pk).update(status="queued")
        raise
    metadata, items = adapter.detail(target["external_id"])
    save_activity(attempt.store, adapter.platform, metadata, items, uuid.uuid4())
    if op in {"price", "add", "remove"}:
        current = next((i for i in items if i["product_id"] == target["product_id"] and i["sku_id"] == target["sku_id"]), None)
        confirmed = current is None if op == "remove" else current is not None and equivalent(current, target["after"])
    else:
        confirmed = all(metadata.get(k) == v for k, v in target["after"].items())
    return ("succeeded", "已回查确认") if confirmed else ("uncertain", "平台已接收，回查未确认；请勿重复提交")


def equivalent(current, expected):
    for key in ("price", "discount", "purchase_limit", "start", "end"):
        if key not in expected:
            continue
        a, b = current.get(key), expected.get(key)
        if key in {"price", "discount"} and a is not None and b is not None:
            if Decimal(str(a)) != Decimal(str(b)):
                return False
        elif a != b:
            return False
    return True


def run_batch(batch_id, sync_guard=None):
    try:
        return _run_batch(batch_id, sync_guard)
    finally:
        after_finish(batch_id)


def _run_batch(batch_id, sync_guard=None):
    batch = Batch.objects.select_related("user", "tenant").get(pk=batch_id)
    if not Batch.objects.filter(pk=batch_id, status="queued").update(status="running"):
        return
    pending_rows = batch.attempts.filter(status="queued").select_related("store").order_by("store_id", "pk")
    pending = list(pending_rows.values_list("pk", flat=True)[:MAX_TARGETS + 1]) if batch.source in READ_SOURCES else list(pending_rows[:MAX_TARGETS + 1])
    if len(pending) > MAX_TARGETS:
        Batch.objects.filter(pk=batch_id).update(status="failed", message="批次超出安全上限", finished_at=timezone.now())
        return
    groups = []
    price_groups = {}
    for attempt in ([] if batch.source in READ_SOURCES else pending):
        if attempt.target.get("op") == "price" and not attempt.target.get("verify_only"):
            key = (attempt.store_id, attempt.target.get("external_id"))
            price_groups.setdefault(key, []).append(attempt)
        else:
            groups.append([attempt])
    groups = list(price_groups.values()) + groups
    if batch.source in READ_SOURCES:
        # Each checkpoint is bounded but can be several MiB. Load one store's
        # attempt at a time, rather than expanding every store's JSON together.
        groups = ([pending_rows.get(pk=pk)] for pk in pending)
    deferred = None
    for group in groups:
        attempt = group[0]
        leased = False
        adapter = None
        started = monotonic()
        status, message = "failed", "执行未完成"
        try:
            require_stores(batch.user, batch.platform, [attempt.store_id], "sync" if batch.source == "sync" else "execute")
            with transaction.atomic():
                StoreLease.objects.get_or_create(store=attempt.store)
                lease = StoreLease.objects.select_for_update().get(store=attempt.store)
                if lease.batch_id is not None:
                    raise PlatformFailure("该店铺有未结束操作，请先核对；未自动重试。")
                lease.batch, lease.claimed_at = batch, timezone.now()
                lease.save()
                leased = True
            if batch.source == "restore":
                auth = authorization(attempt.store, batch.platform)
                if any(row.target.get("auth_id") != auth.pk or row.target.get("currency") != attempt.store.currency for row in group):
                    raise ValidationError("店铺币种或授权已变更，请重新确认。")
            adapter = DiscountAdapter(attempt.store, batch.platform)
            def guard():
                if sync_guard:
                    def waiting(message):
                        Attempt.objects.filter(pk=attempt.pk).update(message=message)
                        heartbeat(batch.pk, attempt.store_id)
                    sync_guard(waiting)
                heartbeat(batch.pk, attempt.store_id)
            adapter.guard = guard
            if batch.source in READ_SOURCES:
                # Read-only continuations retain counters and their generation.
                if not attempt.target.get("checkpoint"):
                    attempt.target.pop("validation", None)
                    attempt.target.update(activities=0, items=0, unavailable_activities=0)
                attempt.target["started_at"] = timezone.now().isoformat()
                message = "正在同步此店铺"
                if batch.source == "quick_check":
                    message = f"正在核对商品与价格 · 续跑 {attempt.target.get('sync_slices', 0)} 次"
                Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target, message=message)
                def observed(passed, reason):
                    previous = attempt.target.get("validation", {})
                    # A later successful read must not conceal an earlier failure in this run.
                    if passed and previous.get("status") == "passed" and (batch.source == "sync" or (batch.source == "quick_check" and batch.platform == "shopee")):
                        return
                    if previous.get("status") == "failed" and passed:
                        return
                    attempt.target["validation"] = {"status": "passed" if passed else "failed", "checked_at": timezone.now().isoformat(), "message": reason}
                    Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
                adapter.read_observer = observed
                adapter.enrichment_cache = {}
            if attempt.target.get("op") == "price" and not attempt.target.get("verify_only"):
                if attempt.target.get("auth_id"):
                    from .direct import check_store
                    check_store(attempt, batch.platform)
                deferred = execute_price_group(adapter, group)
                if not deferred:
                    continue
                break
            status, message = execute_target(adapter, attempt)
            if attempt.target.get("op") == "create" and status == "succeeded" and not attempt.target.get("verify_only"):
                children = list(batch.attempts.filter(status="queued").exclude(pk__in=[a.pk for g in groups for a in g]).select_related("store"))
                groups.extend([[child] for child in children])
        except Exception as exc:
            from .sync_checkpoint import SyncSliceExpired
            if isinstance(exc, SyncSliceExpired) and batch.source in READ_SOURCES and attempt.target.get("checkpoint"):
                slices = attempt.target.get("sync_slices", 0) + 1
                attempt.target["sync_slices"] = slices
                Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
                status = "queued" if slices < 20 else "failed"
                message = "已保存同步断点，等待下一片继续读取；尚未完整同步。" if status == "queued" else "同步达到20片安全上限；请核对来源后重试。"
            else:
                # A post-write read failure is still an uncertain write, not a retryable failure.
                sent = Attempt.objects.filter(pk=attempt.pk, status="uncertain").exists()
                status = "uncertain" if sent or getattr(exc, "uncertain", False) else "failed"
                message = safe_error(exc)
                if isinstance(exc, SyncSliceExpired) and batch.source == "sync" and batch.platform == "tiktok":
                    message = "TikTok 活动同步超过单次读取时限，未完成同步。请勿连续重试。"
        finally:
            if batch.source in READ_SOURCES and adapter is not None:
                adapter.detail_checkpoint = None
                adapter.sync_checkpoint = None
                adapter.save_checkpoint = None
                adapter.enrichment_cache = None
            queued_ids = [] if deferred else [a.pk for a in group]
            for current in Attempt.objects.filter(pk__in=queued_ids, status__in={"queued", "uncertain"}).only("pk", "status"):
                price_group = attempt.target.get("op") == "price" and not attempt.target.get("verify_only")
                final = ("uncertain" if current.status == "uncertain" else "failed") if price_group else status
                detail = "本组前序操作中断，此项未提交；可手动重试" if price_group and current.status == "queued" else message
                Attempt.objects.filter(pk=current.pk).update(status=final, message=detail, finished_at=None if final == "queued" else timezone.now())
            if leased:
                StoreLease.objects.filter(store=attempt.store, batch=batch).update(batch=None, claimed_at=None)
            if batch.platform == "shopee" and batch.source in {"quick_check", "quick"} and getattr(adapter, "metrics", None):
                logging.getLogger(__name__).info(
                    "discount batch=%s store=%s stage=%s elapsed_ms=%d metrics=%s",
                    batch.pk, attempt.store_id, batch.source, round((monotonic() - started) * 1000), adapter.metrics)
        if status == "queued" and batch.source in READ_SOURCES:
            break
    if deferred:
        delay, note = deferred
        if Batch.objects.filter(pk=batch_id, status="running").update(status="queued", message=note):
            transaction.on_commit(lambda: queue(batch, countdown=delay))
        return
    counts = dict(batch.attempts.values_list("status").annotate(n=Count("id")))
    state = "queued" if counts.get("queued") and batch.source in READ_SOURCES else "uncertain" if counts.get("uncertain") else "partial" if any(counts.get(s) for s in ("failed", "changed")) else "succeeded"
    if not counts.get("succeeded") and any(counts.get(s) for s in ("failed", "changed")) and state not in {"uncertain", "queued"}:
        state = "failed"
    if batch.source == "quick_check":
        if state == "succeeded":
            try:
                from .direct import promote
                promote(batch)
                return
            except Exception as exc:
                state = "failed"
                Batch.objects.filter(pk=batch.pk, status="running").update(message=safe_error(exc))
        elif state != "queued":
            state = "failed"
            Batch.objects.filter(pk=batch.pk).update(message="核对失败，整批未提交改价，请查看店铺详情")
    if batch.source in {"quick","restore"}:
        if state == "succeeded" and any(counts.get(s) for s in ("skipped", "blocked", "conflict")):
            state = "partial"
        Batch.objects.filter(pk=batch.pk, message="已核对，等待执行").update(message="请查看逐项执行和回读结果")
    if batch.source == "preview_read" and state == "succeeded":
        try:
            from .preview_read import finish
            finish(batch)
        except Exception as exc:
            state = "failed"
            Batch.objects.filter(pk=batch.pk).update(message=safe_error(exc))
    Batch.objects.filter(pk=batch.pk, status="running").update(status=state, finished_at=None if state == "queued" else timezone.now())


def execute_price_group(adapter, attempts):
    scoped = adapter.platform in {"shopee", "tiktok"} and all(a.target.get("source_scope") == "quick" for a in attempts)
    windowed = scoped and adapter.platform == "shopee" and all(a.target.get("auth_id") for a in attempts)

    def read(window=None):
        if scoped:
            targets = [a.target for a in attempts]
            if windowed and window is not None:
                # Keep all variants on selected links for PH price range diagnostics.
                links = {a.target["product_id"] for a in window}
                targets = [t for t in targets if t["product_id"] in links]
            return adapter.detail_for_targets(attempts[0].target["external_id"], targets)
        return adapter.detail(attempts[0].target["external_id"])
    @transaction.atomic
    def throttled():
        # Only called before sending a chunk. Never reschedule a write or its readback.
        waiting = Attempt.objects.filter(pk__in=[a.pk for a in attempts], status="queued")
        pending = list(waiting.select_for_update().order_by("pk"))
        if not pending:
            return None
        if not scoped or adapter.platform != "tiktok" or pending[0].batch.source != "quick":
            waiting.update(status="failed", message="写前核对失败，未提交。TikTok 读取限流（HTTP 429）。", finished_at=timezone.now())
            return None
        tries = max(row.target.get("tk_read_waits", 0) for row in pending)
        if tries >= 2:
            waiting.update(status="failed", message="写前核对失败，未提交。TikTok 接口限流（HTTP 429），两次等待后仍未恢复。", finished_at=timezone.now())
            return None
        delay = (60, 120)[tries]
        note = f"TikTok 写前读取限流（HTTP 429），未提交项将在约{delay}秒后重新核对（{tries+1}/2）。"
        # The first chunk can leave the queue before the next throttle.
        for row in pending:
            row.target["tk_read_waits"] = tries + 1
            row.message = note
        Attempt.objects.bulk_update(pending, ["target", "message"], batch_size=100)
        return delay, note

    try:
        metadata, items = read()
    except TikTokReadThrottled:
        return throttled()
    except (PlatformFailure, ValidationError) as exc:
        Attempt.objects.filter(pk__in=[a.pk for a in attempts], status="queued").update(
            status="failed", message=("写前核对失败，未提交。" + safe_error(exc))[:240], finished_at=timezone.now())
        raise
    if not scoped and not attempts[0].target.get("auth_id"):
        fresh = save_activity(attempts[0].store, adapter.platform, metadata, items, uuid.uuid4())
    current = {(i["product_id"], i["sku_id"]): i for i in items}
    valid = []
    skipped = {}
    for attempt in attempts:
        t = attempt.target
        item = current.get((t["product_id"], t["sku_id"]))
        state = message = None
        if (t.get("auth_id") or (scoped and adapter.platform == "tiktok")) and item and not _tiktok_identity_matches(item, t):
            state, message = "changed", "Seller SKU或原价已变化，请重新预览"
        elif item and equivalent(item, t["after"]):
            state, message = "noop", "平台已达到目标"
        elif adapter.platform != "lazada" and metadata["status"] not in {"ongoing", "upcoming", "draft"}:
            state, message = "changed", "活动状态已变化，请重新预览"
        elif not item or not equivalent(item, t["before"]):
            state, message = "changed", "来源已变化，请重新预览"
        elif t.get("activity_before") and any(metadata.get(k) != v for k, v in t["activity_before"].items()):
            state, message = "changed", "活动名称、时间或类型已变化，请重新预览"
        elif not scoped and not t.get("auth_id") and not t.get("retry_only") and t.get("revision") and fresh.revision != t["revision"]:
            state, message = "changed", "活动时间、商品或价格已变化，请重新预览"
        elif metadata["kind"] != t.get("kind", "FIXED_PRICE") or metadata.get("product_level", "VARIATION") != t.get("product_level", "VARIATION"):
            state, message = "changed", "活动类型或商品层级已变化"
        if state:
            skipped.setdefault((state, message), []).append(attempt.pk)
        else:
            valid.append(attempt)
    for (state, message), ids in skipped.items():
        for start in range(0, len(ids), 200):
            Attempt.objects.filter(pk__in=ids[start:start+200], status="queued").update(
                status=state, message=message, finished_at=timezone.now())
    for offset in range(0, len(valid), 20):
        chunk = valid[offset:offset + 20]
        if offset and adapter.platform != "tiktok" and attempts[0].target.get("auth_id"):
            # The previous chunk's readback is the freshest snapshot of this activity.
            unchanged = []
            for a in chunk:
                t = a.target
                item = current.get((t["product_id"], t["sku_id"]))
                if (item and _tiktok_identity_matches(item, t) and equivalent(item, t["before"])
                        and all(metadata.get(k) == v for k, v in t["activity_before"].items())):
                    unchanged.append(a)
                else:
                    Attempt.objects.filter(pk=a.pk).update(status="changed", message="来源已变化，未提交此项", finished_at=timezone.now())
            chunk = unchanged
            if not chunk:
                # Without a write there is no readback to refresh the following group.
                if windowed and offset + 20 < len(valid):
                    metadata, items = read(valid[offset + 20:offset + 40])
                    current = {(i["product_id"], i["sku_id"]): i for i in items}
                continue
        if scoped and adapter.platform == "tiktok":
            try:
                chunk = _tiktok_recheck_chunk(adapter, chunk)
            except TikTokReadThrottled:
                return throttled()
            if not chunk:
                continue
        Attempt.objects.filter(pk__in=[a.pk for a in chunk]).update(status="uncertain", message="正在提交，结果须回查")
        try:
            errors = adapter.write_prices([a.target for a in chunk])
        except PlatformFailure as exc:
            if not exc.uncertain:
                Attempt.objects.filter(pk__in=[a.pk for a in chunk]).update(status="failed", message=str(exc), finished_at=timezone.now())
            raise
        try:
            if scoped and adapter.platform == "tiktok":
                # The next chunk has its own mandatory live recheck.
                metadata, items = adapter.detail_for_targets(chunk[0].target["external_id"], [a.target for a in chunk])
            else:
                metadata, items = read(chunk + valid[offset + 20:offset + 40])
        except (PlatformFailure, ValidationError) as exc:
            raise PlatformFailure(("写后回读失败，结果待核对，请勿重复提交。" + safe_error(exc))[:240], uncertain=True) from None
        if not scoped and not attempts[0].target.get("auth_id"):
            save_activity(attempts[0].store, adapter.platform, metadata, items, uuid.uuid4())
        current = {(i["product_id"], i["sku_id"]): i for i in items}
        for a in chunk:
            key = (a.target["product_id"], a.target["sku_id"])
            actual = current.get(key)
            if actual and a.target.get("auth_id") and not _tiktok_identity_matches(actual, a.target):
                actual = None
            a.target["readback_price"] = actual.get("price") if actual else None
            confirmed = actual is not None and equivalent(actual, a.target["after"])
            state = "succeeded" if confirmed else "failed" if key in errors or (key[0], "None") in errors else "uncertain"
            message = "已回查确认" if confirmed else "回查未确认，请勿直接重复提交"
            if state == "failed":
                reasons = getattr(adapter, "price_errors", {})
                reason = reasons.get(key) or reasons.get((key[0], "None")) if isinstance(reasons, dict) else ""
                message = "平台逐项拒绝" + ("。" + reason if reason else "")
            a.status, a.message, a.finished_at = state, message, timezone.now()
        Attempt.objects.filter(status="uncertain").bulk_update(chunk, ["target", "status", "message", "finished_at"], batch_size=20)


def _tiktok_identity_matches(item, target):
    before = target["before"]
    return (item.get("seller_sku") == target.get("seller_sku")
            and item.get("original_price") is not None and before.get("original_price") is not None
            and Decimal(str(item["original_price"])) == Decimal(str(before["original_price"])))


def _tiktok_recheck_chunk(adapter, attempts):
    metadata, items = adapter.detail_for_targets(attempts[0].target["external_id"], [a.target for a in attempts])
    current = {(i["product_id"], i["sku_id"]): i for i in items}
    ready = []
    for attempt in attempts:
        target = attempt.target
        item = current.get((target["product_id"], target["sku_id"]))
        same_activity = all(metadata.get(k) == v for k, v in target.get("activity_before", {}).items())
        if item and same_activity and _tiktok_identity_matches(item, target) and equivalent(item, target["before"]):
            ready.append(attempt)
        else:
            Attempt.objects.filter(pk=attempt.pk).update(status="changed", message="提交前来源已变化，本项未发送，请重新预览", finished_at=timezone.now())
    return ready
