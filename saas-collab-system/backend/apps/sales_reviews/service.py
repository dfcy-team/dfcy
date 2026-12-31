import re
from hashlib import sha256
from time import perf_counter

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.masterdata.models import StoreMaster
from apps.permissions.services import check_user_permission
from .models import ProductReview, ReviewEvent, ReviewReply, ReviewSettings
from .alerts import policy_for, risk, detect, translation, eligible
from . import rules, delivery
from .platforms import client_for, post_reply, lazada_rows, shopee_rows, ReviewUnavailable
from .rules import ReplyRule, decide_reply
from apps.sales_management.scopes import filter_sales_queryset

READ = "sales_management.reviews.view"
MANAGE = "sales_management.reviews.manage"
EXPORT = "sales_management.reviews.export"


def stores(user, code):
    if not user.is_active or (code in (MANAGE, EXPORT) and user.user_type != "internal") or not check_user_permission(user, code):
        return StoreMaster.objects.none()
    qs = StoreMaster.objects.filter(tenant=user.tenant, status="active", platform__tenant=user.tenant, platform__platform_type__in=["shopee", "lazada", "tiktok"])
    if code in (MANAGE, EXPORT):
        qs = qs.filter(pk__in=stores(user, READ).order_by().values("pk"))
    return filter_sales_queryset(user, code, qs.select_related("platform"),
                                 {"store_ids": "pk", "platforms": "platform__platform_type", "regions": "country_code"})


def may_manage(user, store_id):
    return (user.is_active and user.user_type == "internal" and check_user_permission(user, MANAGE)
            and stores(user, MANAGE).filter(pk=store_id).exists())


def decision(review, config, trace=None):
    if review.removed_at or review.replied is not False or hasattr(review, "attempt"):
        return "skip", ""
    policy = policy_for(config.store)
    level, reasons = risk(review.stars, review.text + "\n" + translation(review)[0], policy, review.corrected_topics)
    if review.stars not in policy["good"] or level:
        if trace is not None:
            trace["reason"] = ("命中风险，转人工：" + "、".join(reasons)) if level else "不属于好评，转人工"
        return "manual", ""
    templates = {t["name"]: t for t in config.templates if t.get("enabled", True)}
    rules = []
    for rule in config.rules:
        if not rule["enabled"] or review.stars not in rule["stars"]:
            continue
        language = rule.get("language")
        names = dict.fromkeys([rule["template"], *rule.get("alternatives", [])])
        candidates = [t for name in names if (t := templates.get(name)) and t.get("language")
                      and (not t.get("site") or t["site"].upper() == config.store.country_code.upper())
                      and (language is None or t["language"] == language)]
        if not candidates:
            # Keep exclusions in force even when a higher priority template is unavailable.
            candidates = [dict(name="", content="")]
        seed = f"{review.store_id}:{review.platform}:{review.external_id}:{review.text}:{rule['priority']}"
        template = candidates[int.from_bytes(sha256(seed.encode()).digest()[:8], "big") % len(candidates)]
        rules.append(ReplyRule(review.store_id, review.platform, template["content"], rule["stars"],
                               rule["include"], rule["exclude"], rule["priority"], template["name"],
                               language or "", rule.get("delay_minutes", 0), rule.get("content_mode", "legacy")))
    return decide_reply(store_id=review.store_id, platform=review.platform, stars=review.stars,
                        text=review.text, replied=review.replied, rules=rules, trace=trace,
                        auto_enabled=bool(config.auto_enabled and config.enabled_since and review.posted >= config.enabled_since))


def manual_proof(review, user, content, client):
    from django.utils.crypto import salted_hmac
    from .models import ReviewDefaults
    auth = client.authorization
    defaults = ReviewDefaults.objects.filter(tenant_id=review.store.tenant_id).values_list("version", flat=True).first()
    fields = (user.pk, user.tenant_id, review.store_id, review.pk, review.external_id, review.shop,
              review.platform, review.product, review.sku, review.order_ref, review.text, review.stars,
              review.posted.isoformat(), review.imported_history, review.images, review.videos, review.response,
              content, auth.pk, auth.platform, auth.platform_store_id, defaults,
              getattr(getattr(review.store, "reviewpolicy", None), "version", 0),
              delivery.current_activation(review.store, "manual"))
    return salted_hmac("reviews.single.confirm", repr(fields), algorithm="sha256").hexdigest()


def confirm_preview(review, user, content):
    from django.core import signing
    if review.reply_restricted or review.removed_at or review.replied is not False or hasattr(review, "attempt"):
        raise ValidationError("评价已变化或存在回复记录，请重新加载")
    enabled = bool(delivery.current_activation(review.store, "manual"))
    result = dict(historical=not delivery.eligible_since(review.store, "manual", review),
                  enabled=enabled, outbound=enabled and rules.OUTBOUND_ALLOWED, content=content,
                  review=review.pk, stars=review.stars, original=review.text, product=review.product)
    if result["outbound"]:
        client = client_for(review.store)
        result["proof"] = signing.dumps(manual_proof(review, user, content, client), salt="reviews.confirm")
    return result


def verify_confirmation(review, user, content, client, proof):
    from django.core import signing
    from django.utils.crypto import constant_time_compare
    try:
        digest = signing.loads(proof, salt="reviews.confirm", max_age=180)
    except (signing.BadSignature, TypeError, ValueError, UnicodeError):
        raise ValidationError("请重新预览并确认单条回复") from None
    if not constant_time_compare(digest, manual_proof(review, user, content, client)):
        raise ValidationError("评价、回复、授权或配置已变化，请重新预览")


def auto_snapshot(review, config, content):
    from django.utils.crypto import salted_hmac
    key = (review.pk, review.store_id, review.text, review.stars, review.posted, review.shop,
           config.updated, config.editor_id, content, delivery.current_activation(config.store, "auto"))
    return salted_hmac("reviews.delayed", repr(key), algorithm="sha256").hexdigest()


def send(review_id, store, user, content=None, *, proof="", scheduled_snapshot=None):
    if not rules.OUTBOUND_ALLOWED:
        raise PermissionDenied("评论外发关闭，仅可预览")
    automatic = content is None
    if not may_manage(user, store.pk):
        raise PermissionDenied()
    with transaction.atomic():
        review = ProductReview.objects.select_for_update().get(pk=review_id, store=store)
        if automatic and not delivery.eligible_since(store, "auto", review):
            return
        if not automatic:
            if not proof:
                raise ValidationError("请先预览并明确确认单条回复")
            if not delivery.current_activation(store, "manual"):
                raise PermissionDenied("人工回复已关闭")
        if review.reply_restricted or review.removed_at or review.replied is not False or hasattr(review, "attempt"):
            if automatic:
                return
            raise ValidationError("已回复、不可回复或存在发送记录，请核对平台。")
        client = client_for(store)
        if review.shop != client.authorization.platform_store_id or review.platform != client.authorization.platform:
            raise ValidationError("店铺绑定已变更。")
        if automatic:
            config = ReviewSettings.objects.select_for_update().get(store=store)
            trace = {}
            action, content = decision(review, config, trace)
            if action != "auto" or config.editor_id != user.pk or review.imported_history:
                return
            delay = trace.get("delay_minutes") or 0
            if delay:
                from datetime import timedelta
                due = review.first_seen_at + timedelta(minutes=delay)
                if (not due <= timezone.now() < due + timedelta(minutes=5)
                        or scheduled_snapshot != auto_snapshot(review, config, content)):
                    return
            elif scheduled_snapshot:
                return
        else:
            verify_confirmation(review, user, content, client, proof)
        from .platforms import verify_remote
        verify_remote(client, review)
        if not eligible(store, user.pk):
            raise PermissionDenied()
        attempt = ReviewReply.objects.create(review=review, operator=user, content=content, automatic=automatic)
    try:
        status = post_reply(client, review, content, operator=user, automatic=automatic, proof=proof)
    except Exception:
        # An interrupted request may already have taken effect. Never replay it.
        status = "unknown"
    with transaction.atomic():
        if status == "sent":
            ProductReview.objects.filter(pk=review_id).update(replied=True, response=content)
        ReviewReply.objects.filter(pk=attempt.pk).update(status=status)
    return status


def video_identity(urls):
    # Shopee rotates delivery hosts for the same video. Keep the region, path and query.
    return [re.sub(r"^https://down-(?:aka|bs|tx|ws|zl)-(?=[a-z]{2}\.vod\.susercontent\.com/)",
                   "https://down-", url) if isinstance(url, str) else url for url in urls or []]


def timed_rows(rows, metrics):
    iterator = iter(rows)
    metrics.update(read_ms=0, save_ms=0)
    while True:
        started = perf_counter()
        try:
            row = next(iterator)
        except StopIteration:
            return
        finally:
            metrics["read_ms"] += (perf_counter() - started) * 1000
        started = perf_counter()
        try:
            yield row
        finally:
            metrics["save_ms"] += (perf_counter() - started) * 1000


def synchronize(config, window=None, metrics=None, *, event=None):
    metrics = metrics if metrics is not None else {}
    store = config.store
    changed_products = set()
    scored = set()
    started = timezone.now()
    recheck = event and event.data.get("recheck")
    kind = ("七日内补录" if window else "首次导入" if not config.last_sync else
            "变更复查" if recheck else "例行增量")
    metrics.update(sync_kind=kind, earliest=None, latest=None, coverage_complete=False,
                   gap="本轮未完成，保留原水位。请检查授权、限流与分页后重试本店。")
    client = client_for(store)
    auth = client.authorization
    if auth.platform == "shopee":
        rows = shopee_rows(client)
    elif window:
        rows = lazada_rows(client, store, None, window=window, metrics=metrics)
    else:
        # The seven-day recheck includes the current increment, so read each product only once.
        rows = lazada_rows(client, store, None if recheck else config.last_sync, metrics=metrics)
    policy = policy_for(store)
    count = added = scanned = updated = 0
    earliest = latest = None
    for external_id, values in timed_rows(rows, metrics):
        if not external_id.isdecimal() or (values.get("confirmed_removed") is not True and not 1 <= values.get("stars", 0) <= 5):
            raise ReviewUnavailable("平台评论格式异常")
        scanned += 1
        if window and ("posted" not in values or not window[0] <= values["posted"] < window[1]):
            continue
        # Only explicit adapter signals qualify. A missing page or field proves neither event.
        values = values.copy()
        removed = values.pop("confirmed_removed", False) is True
        if not removed:
            posted = values["posted"]
            earliest = min(earliest or posted, posted)
            latest = max(latest or posted, posted)
            metrics.update(earliest=earliest.isoformat(), latest=latest.isoformat())
        rating = values.pop("official_rating", ...)
        with transaction.atomic():
            product = values.get("product")
            if product and product not in scored and rating is not ...:
                if rating is not None and (type(rating) not in (int, float) or not 1 <= rating <= 5):
                    raise ReviewUnavailable("平台累计评分格式异常")
                ReviewEvent.objects.create(store=store, kind="rating", action="累计评分快照",
                    status="saved", data=dict(product=product, value=rating, platform=auth.platform))
                scored.add(product)
                changed_products.add(product)
            if removed:
                prior = ProductReview.objects.select_for_update().filter(store=store, platform=auth.platform,
                    shop=auth.platform_store_id, external_id=external_id, removed_at=None).first()
                if prior:
                    changed_products.add(prior.product)
                    prior.removed_at = timezone.now()
                    prior.save(update_fields=["removed_at"])
                    ReviewEvent.objects.create(store=store, review=prior, kind="removed", action="平台确认删除",
                                               status="saved")
                    updated += 1
                count += 1
                continue
            review, created = ProductReview.objects.select_for_update().get_or_create(
                store=store, platform=auth.platform, shop=auth.platform_store_id, external_id=external_id, defaults={
                    **values, "first_seen_at": timezone.now(), "imported_history": bool(window) or not config.last_sync})
            if review.removed_at:
                count += 1
                continue
            changed = created or review.stars != values["stars"] or review.text != values.get("text", "")
            if not created:
                videos_changed = "videos" in values and values["videos"] != review.videos
                if videos_changed and auth.platform == "shopee":
                    videos_changed = video_identity(values["videos"]) != video_identity(review.videos)
                if changed or videos_changed or values.get("images", review.images) != review.images:
                    ReviewEvent.objects.create(store=store, review=review, kind="revision", action="原评变更",
                        status="saved", data=dict(text=review.text, stars=review.stars,
                                                  chinese=translation(review)[0], images=review.images, videos=review.videos))
                if review.order_ref:
                    values.pop("order_ref", None)
                if review.replied is True:
                    values.pop("replied")
                    values.pop("response")
                if any(getattr(review, name) != value for name, value in values.items()):
                    ProductReview.objects.filter(pk=review.pk).update(**values)
                    updated += 1
                for name, value in values.items():
                    setattr(review, name, value)
            if event and changed and not review.imported_history:
                ReviewEvent.objects.create(store=store, actor=event.actor, review=review, kind="source",
                    action="首次同步" if created else "同步更新", status="saved",
                    data=dict(task=event.pk, source=event.data.get("source", "manual")))
            if changed and not window and config.last_sync and not review.imported_history:
                changed_products.add(review.product)
            if changed:
                detect(review, policy, historical=bool(window) or not config.last_sync)
            added += int(created)
        if (created and not review.imported_history and config.auto_enabled and rules.OUTBOUND_ALLOWED
                and not (event and event.data.get("retry_of"))
                and delivery.eligible_since(store, "auto", review, start=event.created if event else started)
                and eligible(store, config.editor_id)):
            trace = {}
            mode, content = decision(review, config, trace)
            if mode == "auto" and trace.get("delay_minutes"):
                from .tasks import delayed_reply
                seconds = trace["delay_minutes"] * 60
                delayed_reply.apply_async(args=[review.pk, store.pk, config.editor_id, auto_snapshot(review, config, content)],
                                          countdown=seconds, expires=seconds + 300, retry=False, queue="sales-reviews")
            elif mode == "auto":
                send(review.pk, store, config.editor)
        count += 1
    if not window and config.last_sync and policy["enabled"]:
        from .product_alerts import refresh
        refresh(store, changed_products, timezone.now(), from_sync=True)
    if auth.platform == "shopee":
        gap = "仅覆盖接口可见分页，更早历史未知。可对近七日按日期补录。"
    elif not metrics.get("products"):
        gap = "无可查询的订单商品，请先核对订单商品资料后补录。"
    else:
        gap = "仅查询已知订单商品，七日为当前查询窗口。更早历史及缺失商品未核实。"
    metrics.update(coverage_complete=True, gap=gap)
    result = dict(read=scanned, added=added, updated=updated, **metrics)
    result["read_ms"] = round(result["read_ms"], 1)
    result["save_ms"] = round(result["save_ms"], 1)
    if window:
        ReviewSettings.objects.filter(pk=config.pk).update(status=f"历史同步 {count} 条")
    else:
        ReviewSettings.objects.filter(pk=config.pk).update(last_sync=started, status=f"已同步 {count} 条")
    return result
