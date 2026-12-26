"""Bounded preview reads on the existing flash read channel; never writes prices."""
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .domain import MAX_TARGETS, digest, quick_targets
from .models import Activity, Attempt, Batch, Preview
from .sync_checkpoint import SyncCheckpoint


def preview_id(batch_id):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"discount-preview-read:{batch_id}")


@transaction.atomic
def enqueue(user, platform, request, request_id):
    from .services import audit, queue, source

    if platform not in {"shopee", "tiktok"} or request.get("source") != "quick":
        raise ValidationError("本读取通道仅用于SP/TK快速改价预览。")
    stores, activities = source(user, platform, request, load_items=False)
    signature = digest(request)
    batch, created = Batch.objects.get_or_create(tenant=user.tenant, request_id=request_id,
        defaults={"user": user, "platform": platform, "source": "preview_read"})
    if not created:
        if (batch.user_id != user.pk or batch.platform != platform or batch.source != "preview_read"
                or not batch.attempts.exists() or batch.attempts.exclude(target__request_hash=signature).exists()):
            raise ValidationError("请求编号已被不同操作使用。")
        return batch
    rows = []
    from .preview_reuse import source_identity, reusable_source
    identities = {store.pk: source_identity(store, platform) for store in stores}
    for store in stores:
        configs = [{**r, "_row": index + 1} for index, r in enumerate(request["configs"]) if r["store_id"] == store.pk]
        selected = {str(k): v for k, v in activities.items() if v["store_id"] == store.pk}
        rows.append(Attempt(batch=batch, store=store, target={"op": "preview_read", "scope": "quick",
            "configs": configs, "selected": selected, "request_hash": signature,
            "source_identity": identities[store.pk]}))
    reused = reusable_source(user, platform, request, stores, activities, identities)
    if reused:
        expires_at, source_read_at, targets = reused
        message = "复用原有效期内已核对来源；仅重新计算目标价，未调用平台。"
        for row in rows:
            row.status, row.message, row.finished_at = "succeeded", message, timezone.now()
            row.target.update(source_read_at=source_read_at.isoformat(),
                              preview_targets=[t for t in targets if t.get("store_id") == row.store_id])
        Attempt.objects.bulk_create(rows)
        finish(batch, expires_at=expires_at)
        batch.status, batch.message, batch.finished_at = "succeeded", message, timezone.now()
        batch.save(update_fields=["status", "message", "finished_at"])
        audit(user, "discounts.preview.read", batch)
        return batch
    Attempt.objects.bulk_create(rows)
    audit(user, "discounts.preview.read", batch)
    transaction.on_commit(lambda: queue(batch))
    return batch


def read(adapter, attempt):
    checkpoint = SyncCheckpoint(attempt)
    checkpoint.track_quick(adapter)
    state = checkpoint.state
    state.setdefault("rows", list(attempt.target["selected"].values()))
    state.setdefault("collected", [])
    state.setdefault("metadata", {})
    configs = attempt.target["configs"]

    def save():
        detail = state.get("detail") or {}
        attempt.target.update(activities=state["index"], items=len(detail.get("items", [])))
        checkpoint.save()
        if attempt.target.get("op") != "quick_check":
            Attempt.objects.filter(pk=attempt.pk).update(message=f"正在读取预览：已完成{state['index']}/{len(state['rows'])}个活动；当前活动已取得{len(detail.get('items', []))}条规格，正在核对Seller SKU。")

    adapter.match_evidence = state.setdefault("evidence", {})
    adapter.save_checkpoint = save
    identities = None
    if adapter.platform == "tiktok":
        from .tk_quick_read import catalogue
        identities = catalogue(adapter, configs, state, save)
    while state["index"] < len(state["rows"]):
        activity = state["rows"][state["index"]]
        external_id = activity["external_id"]
        adapter.detail_checkpoint = state.setdefault("detail", {"external_id": external_id, "page": 1, "items": [], "complete": False})
        if adapter.platform == "tiktok":
            from .tk_quick_read import detail
            metadata, items = detail(adapter, external_id, identities)
        else:
            rules = [r for r in configs if activity["id"] in r["activity_ids"]]
            metadata, items = adapter.detail_for_rules(external_id, rules)
        state["metadata"][str(activity["id"])] = {**activity,
            **{k: metadata.get(k) for k in ("name", "kind", "status", "start", "end", "product_level")}}
        state["collected"].extend({**item, "activity_id": activity["id"]} for item in items)
        if len(state["collected"]) > MAX_TARGETS:
            raise ValidationError("预览匹配超过2000个活动SKU，请缩小范围。")
        state["seen"].append(external_id)
        state["index"] += 1
        state.pop("detail", None)
        adapter.detail_checkpoint = None
        save()
    activities = {int(k): v for k, v in state["metadata"].items()}
    targets = quick_targets(configs, activities, state["collected"], {attempt.store_id: attempt.store}, adapter.platform, state.get("evidence"))
    for target in targets:
        target["source_scope"] = "quick"
        target["rows"] = [configs[index - 1]["_row"] for index in target.get("rows", [])]
    if len(targets) > MAX_TARGETS:
        raise ValidationError("预览目标超过2000项，请缩小范围。")
    attempt.target.pop("checkpoint", None)
    attempt.target.update(preview_targets=targets, activities=len(activities), items=len(state["collected"]))
    Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
    return "succeeded", "预览来源已完整读取；尚未提交改价。"


@transaction.atomic
def finish(batch, *, expires_at=None):
    targets, configs = [], []
    for attempt in batch.attempts.order_by("store_id", "pk").iterator(chunk_size=1):
        targets.extend(attempt.target.get("preview_targets", []))
        configs.extend(attempt.target["configs"])
        if len(targets) > MAX_TARGETS:
            raise ValidationError("预览目标合计超过2000项，请缩小范围。")
    configs.sort(key=lambda r: r["_row"])
    request = {"source": "quick", "_live_source": True, "configs": [{k: v for k, v in r.items() if k != "_row"} for r in configs]}
    revisions = list(Activity.objects.filter(pk__in={t.get("activity_id") for t in targets}).order_by("pk").values_list("pk", "revision"))
    obj, _ = Preview.objects.get_or_create(pk=preview_id(batch.pk), defaults={"tenant": batch.tenant,
        "user": batch.user, "platform": batch.platform, "source": "quick", "request": request,
        "targets": targets, "fingerprint": digest({"targets": targets, "revisions": revisions}),
        "expires_at": expires_at if expires_at is not None else timezone.now() + timedelta(minutes=10)})
    return obj
