"""Confirmed sheet requests. No platform I/O until the bounded reader owns the store."""
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .domain import MAX_TARGETS, digest, matches, money, quick_targets, observe
from .models import Attempt, Batch
from .permissions import require_stores
from .provider import authorization
from .sync_checkpoint import SyncCheckpoint


@transaction.atomic
def enqueue(user, platform, request, request_id, numbers):
    from .services import audit, queue, source

    rules = request["configs"]
    if (not isinstance(numbers, list) or len(numbers) != len(rules)
            or any(type(n) is not int or not 1 <= n <= 200 for n in numbers)
            or sorted(set(numbers)) != numbers):
        raise ValidationError("配置行号无效。")
    signature = digest([rules, numbers])
    if platform == "lazada":
        stores = require_stores(user, platform, sorted({r["store_id"] for r in rules}), "execute")
        activities = {}
    else:
        stores, activities = source(user, platform, request, load_items=False)
    by_id = {s.pk: s for s in stores}
    for rule in rules:
        if not rule["spu"] or bool(rule["activity_ids"]) != (platform != "lazada"):
            raise ValidationError("请核对SPU和所选活动。")
        if platform == "lazada" and rule["time_mode"] == "set" and not (rule["start"] or rule["end"]):
            raise ValidationError("请至少填写一个日期。")
        try:
            money(rule["price"], by_id[rule["store_id"]].currency)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
    batch, created = Batch.objects.get_or_create(tenant=user.tenant, request_id=request_id,
        defaults={"user": user, "platform": platform, "source": "quick_check", "message": "等待后台核对商品和价格"})
    if not created:
        if (batch.user_id != user.pk or batch.platform != platform or batch.source not in ("quick_check", "quick")
                or not batch.attempts.filter(target__request_hash=signature).exists()):
            raise ValidationError("请求编号已被不同操作使用。")
        return batch
    from .records import snapshot
    snapshot(batch, rules, numbers, activities, signature)
    for store in stores:
        auth = authorization(store, platform)
        configs = [{**row, "_row": n} for row, n in zip(rules, numbers) if row["store_id"] == store.pk]
        selected = {str(k): v for k, v in activities.items() if v["store_id"] == store.pk}
        Attempt.objects.create(batch=batch, store=store, target={"op": "quick_check", "scope": "quick",
            "configs": configs, "selected": selected, "request_hash": signature,
            "currency": store.currency, "auth_id": auth.pk})
    audit(user, "discounts.submit", batch)
    transaction.on_commit(lambda: queue(batch))
    return batch


def check_store(attempt, platform):
    if (attempt.store.currency != attempt.target["currency"]
            or authorization(attempt.store, platform).pk != attempt.target["auth_id"]):
        raise ValidationError("店铺币种或授权已变更，请重新确认。")


def read(adapter, attempt):
    platform = adapter.platform
    check_store(attempt, platform)
    if platform == "shopee":
        from .preview_read import read as read_sp
        read_sp(adapter, attempt)
        return "succeeded", "已核对商品和价格"
    checkpoint = SyncCheckpoint(attempt)
    checkpoint.track_quick(adapter)
    state = checkpoint.state
    configs = attempt.target["configs"]
    collected = state.setdefault("collected", [])
    metadata = state.setdefault("metadata", {})

    evidence = state.setdefault("evidence", {"gap": bool(state["seen"])}) if platform == "lazada" else None

    by_prefix = {}
    for rule in configs:
        by_prefix.setdefault(rule["spu"].strip().partition("-")[0], []).append(rule)

    def collect(key, meta, items):
        state["sku_count"] = state.get("sku_count", 0) + len(items)
        if platform == "lazada" and not items:
            evidence["gap"] = True
        for item in items:
            rules = by_prefix.get(str(item.get("seller_sku") or "").strip().partition("-")[0], ())
            if platform == "lazada":
                observe(evidence, rules, item, platform)
            if any(matches(rule, item, platform) for rule in rules):
                metadata[key] = {**meta, "store_id": attempt.store_id, "id": key}
                collected.append({**item, "activity_id": key})
                if len(collected) > MAX_TARGETS:
                    raise ValidationError("匹配超过2000个SKU，请缩小范围。")
        attempt.target.update(items=len(collected), activities=len(metadata))

    if platform == "tiktok":
        from .tk_quick_read import catalogue, detail
        identities = catalogue(adapter, configs, state, checkpoint.save)
        for key, activity in attempt.target["selected"].items():
            if key in state["seen"]:
                continue
            meta, items = detail(adapter, activity["external_id"], identities)
            if meta.get("product_level") == "PRODUCT":
                raise ValidationError("商品级活动无法按规格安全核对，请选择规格级活动。")
            collect(key, meta, items)
            state["seen"].append(key)
            checkpoint.save()
    else:
        seen = set(state["seen"])
        while True:
            offset = len(seen)
            data = adapter.call("/products/get", query={"limit": 20, "filter": "all", "offset": offset})
            rows = data.get("products")
            if not isinstance(rows, list) or len(rows) > 20:
                raise ValidationError("商品分页不完整。")
            for row in rows:
                key = str(row.get("item_id") or "")
                if not key.isdigit() or key in seen or len(seen) >= 10000 or not isinstance(row.get("skus"), list):
                    raise ValidationError("商品身份或分页无效，或超过10000个商品。")
                seen.add(key)
                state["seen"].append(key)
                collect(key, *adapter.lazada_detail(row))
            total = int(data.get("total_products", -1))
            if "total_products" in data and (total < len(seen) or total != state.setdefault("total", total)):
                raise ValidationError("商品总数与分页不一致。")
            if total == len(seen) or (total < 0 and len(rows) < 20):
                break
            if not rows:
                raise ValidationError("商品分页未完成。")
            checkpoint.save()
        evidence["catalogue"] = True
    # The checkpoint JSON uses string keys. Match local activity IDs as integers.
    activities = {k: {**m, "id": int(k)} for k, m in metadata.items()}
    targets = quick_targets(configs, activities, collected, {attempt.store_id: attempt.store}, platform, state.get("evidence"))
    for target in targets:
        target["source_scope"] = "quick"
        target["rows"] = [configs[n-1]["_row"] for n in target["rows"]]
        if platform == "lazada":
            target.pop("activity_id", None)
    attempt.target.pop("checkpoint", None)
    attempt.target.update(preview_targets=targets)
    Attempt.objects.filter(pk=attempt.pk).update(target=attempt.target)
    return "succeeded", "已核对商品和价格"


@transaction.atomic
def promote(batch):
    from .services import queue

    batch = Batch.objects.select_for_update().get(pk=batch.pk, status="running", source="quick_check")
    rows, seen = [], set()
    for attempt in batch.attempts.order_by().iterator(chunk_size=1):
        data = attempt.target
        if attempt.status != "succeeded" or not data.get("preview_targets"):
            raise ValidationError("店铺核对未完成。")
        rules = {r["_row"]: r for r in data["configs"]}
        for t in data["preview_targets"]:
            if len(rows) >= MAX_TARGETS or t["store_id"] != attempt.store_id:
                raise ValidationError("匹配超过2000项或店铺范围不一致。")
            if t.get("sku_id") is not None:
                identity = (attempt.store_id, t["external_id"], t["product_id"], t["sku_id"])
                if identity in seen:
                    raise ValidationError("活动规格重复，未发送改价。")
                seen.add(identity)
            t.update({k: data[k] for k in ("request_hash", "currency", "auth_id")})
            rule = rules[t["rows"][0]]
            t["spu"] = rule["spu"]
            if len(t["rows"]) == 1:
                t["requested_price"] = rule["price"]
            status = "queued" if t["status"] == "ready" else t["status"]
            rows.append(Attempt(batch=batch, store_id=attempt.store_id, target=t, status=status,
                message=t.get("message", ""), finished_at=None if status == "queued" else timezone.now()))
    if not rows:
        raise ValidationError("没有可核对的配置。")
    batch.attempts.all().delete()
    Attempt.objects.bulk_create(rows, batch_size=50)
    queued = any(a.status == "queued" for a in rows)
    batch.source = "quick"
    if queued:
        batch.status = "queued"
    elif all(a.status == "noop" for a in rows):
        batch.status = "succeeded"
    else:
        batch.status = "partial" if any(a.status == "noop" for a in rows) else "failed"
    batch.message = "已核对，等待执行" if queued else "核对完成，无需写入，请查看逐项结果"
    batch.finished_at = None if queued else timezone.now()
    batch.save(update_fields=["source", "status", "message", "finished_at"])
    if queued:
        transaction.on_commit(lambda: queue(batch))
