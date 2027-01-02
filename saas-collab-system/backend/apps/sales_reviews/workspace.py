"""Authorized review workspace. All previews are read-only and never enqueue delivery."""
from datetime import datetime, time, timedelta
from django.utils.crypto import salted_hmac


from django.db import transaction
from django.db.models import Avg, Case, Count, F, IntegerField, Q, Value, When, DateTimeField
from django.db.models import DateField, Max, Min, Sum
from django.db.models.functions import Cast, Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers as sz
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.accounts.models import CustomUser
from apps.integrations.models import FeishuIdentity
from apps.listings.models import PlatformProductDetail
from apps.masterdata.models import StoreMaster
from apps.products.models import ProductSKU
from apps.permissions.services import check_user_permission
from .alerts import (CHANNEL_EVENTS, DEFAULT, severe_reasons, limit_hours, default_owner, eligible, policy_for, preview_card, preview_routes, phase, redact, risk,
                     related_cases, exchanges, check_after, routes, transition, translation, warning_at)
from .api import SettingsInput, require_trial, trial_proof
from .worktime import advance, elapsed
from .exports import export_xlsx
from . import delivery, rules as delivery_rules
from .configuration import FIELDS, apply_sections, can_set_defaults, merge, snapshot
from .models import ReviewDefaults, ReviewMapping
from .product_alerts import EVENTS, TOPICS, topics, cross_store_preview, finish_cross
from .models import ProductReview, ReviewCase, ReviewEvent, ReviewPolicy, ReviewReply, ReviewSettings
from .service import READ, MANAGE, EXPORT, stores, decision
from .tasks import BJ, submit_sync
from .platforms import client_for, image, ReviewUnavailable


def valid(serializer, data):
    obj = serializer(data=data)
    obj.is_valid(raise_exception=True)
    return obj.validated_data


def number(value):
    return sz.IntegerField(min_value=1, max_value=2**63-1).run_validation(value)


def ids(values):
    return sz.ListField(child=sz.IntegerField(min_value=1, max_value=2**63-1),
                        allow_empty=False, max_length=500).run_validation(values)


def day(value):
    return datetime.combine(sz.DateField().run_validation(value), time.min, BJ)


def window(params):
    start = day(params["start"]) if params.get("start") else None
    end = day(params["end"]) + timedelta(days=1) if params.get("end") else None
    if start and end and start >= end:
        raise ValidationError("起始日期不得晚于结束日期")
    return start, end


def dated(qs, field, params):
    start, end = window(params)
    if start:
        qs = qs.filter(**{field+"__gte": start})
    if end:
        qs = qs.filter(**{field+"__lt": end})
    return qs


def page(qs, params, render):
    offset = (number(params.get("page", 1))-1)*30
    return dict(count=qs.count(), rows=render(list(qs[offset:offset+30])))


def staff(store):
    bound = set(FeishuIdentity.objects.filter(tenant=store.tenant_id, status="active").exclude(
        open_id="").values_list("user_id", flat=True))
    from .service import may_manage
    result = []
    users = CustomUser.objects.filter(tenant_id=store.tenant_id, user_type="internal", is_active=True)
    for user in users.select_related("internal_profile__department"):
        if may_manage(user, store.pk):
            profile = getattr(user, "internal_profile", None)
            department = profile.department if profile and profile.tenant_id == store.tenant_id else None
            team = department.name if department and department.tenant_id == store.tenant_id else "未设部门"
            result.append(dict(id=user.pk, name=f"{user.full_name or user.username} · {team} · #{user.pk}",
                               bound=user.pk in bound))
    return result


def may_configure_feishu(user):
    return user.user_type == "internal" and all(check_user_permission(user, code) for code in (
        "feishu.view", "feishu.notification.manage"))


def config_data(store):
    cfg = getattr(store, "reviewsettings", None) or ReviewSettings(store=store)
    policy = getattr(store, "reviewpolicy", None) or ReviewPolicy(store=store)
    return dict(**SettingsInput(cfg).data, alerts=policy_for(store), interval=policy.interval, sync_minutes=policy.sync_minutes, hour=policy.hour,
                version=policy.version, updated=policy.updated, last_sync=cfg.last_sync, status=cfg.status)


def legacy_due():
    return Case(*[When(stars=i+1, first_seen_at__isnull=True, then=F("posted")+timedelta(hours=h))
                  for i, h in enumerate((2, 4, 24))], output_field=DateTimeField())


def priority(qs):
    # Existing low ratings remain visible without creating synthetic production tickets.
    level = Coalesce("issue__level", "stars", output_field=IntegerField())
    due = legacy_due()
    warn = Case(*[When(stars=i+1, then=F("posted")+timedelta(hours=h*0.8))
                  for i, h in enumerate((2, 4, 24))], output_field=DateTimeField())
    return qs.filter(Q(stars__lte=3, first_seen_at__isnull=True) | Q(issue__isnull=False)).annotate(
        stage=Coalesce("issue__state", Value("unassigned")), rank=level,
        deadline=Coalesce("issue__due", due), warning=Coalesce("issue__warning", warn),
        escalation_at=Coalesce("issue__escalation_at", F("deadline") + timedelta(hours=24)))


def mapped_products(qs):
    # One catalogue query per scoped set. Correlated aggregates under GROUP BY
    # otherwise scan the same variants for every review on MySQL.
    pairs = qs.order_by().values("store_id", "product").distinct()
    stores, products = set(), set()
    for row in pairs:
        stores.add(row["store_id"])
        products.add(row["product"])
    details = PlatformProductDetail.objects.filter(
        store_id__in=stores, tenant_id=F("store__tenant_id"), platform_product_id__in=products,
        internal_sku__tenant_id=F("store__tenant_id"),
        internal_sku__spu__tenant_id=F("store__tenant_id")).exclude(platform_sku="").order_by().values(
            "store_id", "platform_product_id", "platform_sku").annotate(
            matches=Count("internal_sku_id", distinct=True), key=Min("internal_sku_id")).filter(matches=1)
    result = {(d["store_id"], d["platform_product_id"], d["platform_sku"]): d["key"] for d in details}
    manual = ReviewMapping.objects.filter(store_id__in=stores, product__in=products).filter(
        Q(internal=None) | Q(internal__tenant_id=F("store__tenant_id"), internal__spu__tenant_id=F("store__tenant_id")))
    for store, product, sku, key in manual.values_list("store_id", "product", "sku", "internal_id"):
        if key is None:
            result.pop((store, product, sku), None)
        else:
            result[store, product, sku] = key
    return result


def visible_skus(user):
    from apps.permissions.ui_p5_scopes import filter_product_skus, filter_product_spus
    from apps.products.models import ProductSPU
    permission = "products.master.view"
    if not all(check_user_permission(user, code) for code in ("menu.products.products_master.view", permission)):
        raise PermissionDenied()
    parents = filter_product_spus(user, ProductSPU.objects.filter(tenant=user.tenant), permission)
    return filter_product_skus(user, ProductSKU.objects.filter(tenant=user.tenant, spu__in=parents), permission)


@transaction.atomic
def map_variant(store, user, data):
    targets = visible_skus(user)
    product = sz.CharField(max_length=240).run_validation(data.get("product"))
    sku = sz.CharField(max_length=191).run_validation(data.get("sku"))
    code = sz.CharField(max_length=80, allow_blank=True).run_validation(data.get("code"))
    scope = ProductReview.objects.filter(store=store, product=product, sku=sku)
    preview = data.get("preview") is True
    rows = scope if preview else scope.select_for_update()
    samples = list(rows.order_by("pk").values_list("pk", "removed_at"))
    if not samples:
        raise ValidationError("未找到该店铺规格")
    before = mapped_products(scope).get((store.pk, product, sku))
    current = targets.filter(pk=before).first() if before else None
    if before and not current:
        raise PermissionDenied()
    if (current.sku_code if current else "") != data.get("previous"):
        raise ValidationError("关联已变化，请刷新重试")
    target = targets.filter(sku_code=code).first() if code else None
    if code and not target:
        raise ValidationError("未找到有权查看的内部 SKU")
    if before == (target.pk if target else None):
        raise ValidationError("关联未变化")
    skipped = sum(removed is not None for _, removed in samples)
    affected = len(samples) - skipped
    if not affected:
        raise ValidationError("该规格没有有效评价")
    impact = dict(affected=affected, skipped=skipped, previous_spu=current.spu.spu_code if current else "",
                  spu=target.spu.spu_code if target else "", sku=code)
    inputs = (user.pk, store.pk, product, sku, before, data.get("previous"), target.pk if target else None,
              target.spu_id if target else None, samples, impact)
    proof = salted_hmac("review.mapping", repr(inputs), algorithm="sha256").hexdigest()
    if preview:
        return dict(impact, proof=proof)
    if data.get("proof") != proof:
        raise ValidationError("请重新预览关联影响并确认")
    ReviewMapping.objects.update_or_create(store=store, product=product, sku=sku, defaults={"internal":target})
    ReviewEvent.objects.create(store=store, actor=user, kind="mapping", action="关联规格" if target else "解除关联",
        status="saved", data=dict(product=product, sku=sku, previous=before, current=target.pk if target else None))
    return dict(affected=affected)


def unavailable_owners(qs):
    pairs = qs.filter(issue__owner__isnull=False).exclude(issue__state="resolved").order_by().values_list(
        "store_id", "issue__owner_id").distinct()
    blocked = Q(pk__in=[])
    shops = StoreMaster.objects.in_bulk({s for s, _ in pairs})
    for store, owner in pairs:
        if not eligible(shops[store], owner):
            blocked |= Q(store_id=store, issue__owner_id=owner)
    return blocked


def topic_groups(qs):
    policies = dict(ReviewPolicy.objects.filter(store_id__in=qs.values("store_id")).values_list("store_id", "alerts"))
    groups = {}
    for store in qs.values_list("store_id", flat=True).order_by().distinct():
        for name, terms in policies.get(store, {}).get("topic_rules", TOPICS).items():
            groups.setdefault(name, {}).setdefault(tuple(terms), []).append(store)
    for value in qs.exclude(corrected_topics=None).values_list("corrected_topics", flat=True).order_by().distinct():
        for name in value.strip().splitlines():
            groups.setdefault(name, {})
    return groups


def keyword_stores(qs):
    assignments = {}
    for groups in topic_groups(qs).values():
        for terms, stores_for_rule in groups.items():
            for term in terms:
                assignments.setdefault(term, set()).update(stores_for_rule)
    return assignments


def topic_filter(name, groups):
    condition = Q(corrected_topics__contains=f"\n{name}\n")
    for terms, stores_for_rule in groups.get(name, {}).items():
        matches = Q()
        for term in terms:
            matches |= Q(text__icontains=term)
        if not terms and name in ("无内容差评", "其他"):
            matches = Q(sentiment="low") | Q(issue__isnull=False)
            blank = Q(text__regex=r"^\s*$")
            matches &= blank if name == "无内容差评" else ~blank
            for rules in groups.values():
                for words, stores in rules.items():
                    for word in words:
                        matches &= ~Q(store_id__in=stores, text__icontains=word)
        if matches:
            condition |= Q(store_id__in=stores_for_rule, corrected_topics__isnull=True) & matches
    return condition


ANSWERED = Q(replied=True) | Q(attempt__status="sent")
OPENABLE = Q(replied=False, attempt__isnull=True, removed_at=None)
UNKNOWN_REPLY = ((Q(replied__isnull=True) & ~Q(reply_restricted=True) & Q(attempt__isnull=True))
                 | Q(attempt__status="unknown")) & ~ANSWERED
RESTRICTED = ~ANSWERED & ~OPENABLE & ~UNKNOWN_REPLY


def next_reply(qs, current, managed):
    # Keep the list ordering (including its tie breaker), not just the current page.
    found = False
    rows = qs.values_list("pk", "store_id", "platform", "replied", "attempt__pk", "issue__state")
    for index, (pk, store, platform, replied, attempt, stage) in enumerate(rows.iterator(chunk_size=500)):
        if pk == current:
            found = True
        elif (found and store in managed and platform in ("shopee", "lazada")
              and replied is False and not attempt and stage != "resolved"):
            return dict(id=pk, page=index // 30 + 1)
    if not found:
        raise ValidationError("当前评价已不在筛选范围，请刷新列表")
    return dict(id=None, page=None)


def filter_reviews(qs, p, now):
    if p.get("product_platform"):
        qs = qs.filter(platform=p["product_platform"])
    if p.get("keyword"):
        term = p["keyword"]
        qs = qs.filter(text__icontains=term, store_id__in=keyword_stores(qs).get(term, set()))
    if p.get("topic"):
        qs = qs.filter(topic_filter(p["topic"], topic_groups(qs)))
    field = "first_seen_at" if p.get("date_field") == "first_seen" else "posted"
    if p.get("view") == "issues" and p.get("date_field") == "found":
        field = "issue__found"
    if p.get("owner_id"):
        owner = p["owner_id"]
        qs = qs.filter(issue__owner_id=None if owner == "none" else number(owner))
    if p.get("view") == "list" and p.get("follow"):
        qs = qs.filter(issue__state=p["follow"])
    qs = dated(qs, field, p)
    if p.get("content") == "videos":
        qs = qs.filter(videos__isnull=False).exclude(videos=[])
    elif p.get("content") == "images":
        qs = qs.exclude(images=[])
    elif p.get("content") == "text":
        qs = qs.exclude(text="")
    elif p.get("content") == "empty":
        qs = qs.filter(text="")
    if p.get("view") == "list" and p.get("quick") in ("risk", "open", "late"):
        qs = priority(qs)
        if p["quick"] != "risk":
            qs = qs.exclude(stage="resolved")
        if p["quick"] == "late":
            qs = qs.filter(deadline__lte=now)
    if p.get("mapped") or p.get("spu"):
        mapping = mapped_products(qs)
        targets = ({number(p["mapped"])} if p.get("mapped") else set(ProductSKU.objects.filter(
            pk__in=mapping.values(), spu_id=number(p["spu"])).values_list("pk", flat=True)))
        scope = Q(pk__in=[])
        for (store, product, sku), key in mapping.items():
            if key in targets:
                scope |= Q(store_id=store, product=product, sku=sku)
        qs = qs.filter(scope)
    if p.get("review"):
        qs = qs.filter(pk=number(p["review"]))
    if p.get("stars"):
        qs = qs.filter(stars=sz.IntegerField(min_value=1, max_value=5).run_validation(p["stars"]))
    if p.get("metric") in ("good", "low", "neutral"):
        qs = qs.filter(sentiment=p["metric"])
    if p.get("metric") == "valid":
        qs = qs.filter(stars__range=(1, 5))
    for key in ("sku", "product", "store_id"):
        if key in p:
            qs = qs.filter(**{key: number(p[key]) if key == "store_id" else p[key]})
    if p.get("q"):
        word = p["q"][:240]
        names = Q(pk__in=[])
        for shop in qs.order_by().values_list("store_id", flat=True).distinct():
            matching = PlatformProductDetail.objects.filter(store_id=shop, tenant_id=F("store__tenant_id"),
                                                           title__icontains=word).order_by()
            names |= Q(store_id=shop, product__in=matching.values("platform_product_id"))
        from django.db.models.functions import SHA256
        qs = qs.filter(Q(order_ref=word) | Q(sku__icontains=word) | Q(text__icontains=word) | Q(product__icontains=word) |
                       Q(translation__chinese__icontains=word, translation__source_digest=SHA256("text")) | names)
    openable, answered = OPENABLE, ANSWERED
    conditions = {"auto": Q(attempt__status="sent", attempt__automatic=True),
                  "manual": Q(attempt__status="sent", attempt__automatic=False),
                  "unanswered": Q(replied=False) & ~answered, "open": openable, "sent": answered,
                  "failed": Q(attempt__status__in=["unknown", "pending", "rejected"]),
                  "blocked": ~answered & ~openable, "unknown": UNKNOWN_REPLY, "restricted": RESTRICTED,
                  "reply_base": answered | openable}
    if p.get("state") in conditions:
        qs = qs.filter(conditions[p["state"]])
    if p.get("view") == "issues":
        qs = priority(qs)
        stage = p.get("stage", "open")
        if stage in ("open", "late", "late24", "elapsed24", "soon", "backlog"):
            qs = qs.exclude(stage="resolved")
        if p.get("unassigned") == "1":
            qs = qs.exclude(stage="resolved").filter(Q(stage="unassigned") | unavailable_owners(qs))
        if stage == "late":
            qs = qs.filter(deadline__lte=now)
        elif stage == "archive":
            qs = qs.filter(Q(issue__isnull=True) | Q(issue__historical=True) | Q(imported_history=True))
        elif stage == "elapsed24":
            qs = qs.filter(deadline__lte=now-timedelta(hours=24))
        elif stage == "late24":
            qs = qs.filter(escalation_at__lte=now)
        elif stage == "backlog":
            qs = qs.filter(issue__next_check__lte=now)
        elif stage == "soon":
            qs = qs.filter(warning__lte=now, deadline__gt=now)
        elif stage == "unassigned":
            qs = qs.filter(Q(stage=stage) | unavailable_owners(qs))
        elif stage not in ("all", "open"):
            qs = qs.filter(stage=stage)
        if p.get("status") == "archive":
            qs = qs.filter(Q(issue__isnull=True) | Q(issue__historical=True) | Q(imported_history=True))
        elif p.get("status") in ("unassigned", "working", "checking", "resolved"):
            qs = qs.filter(stage=p["status"])
        if p.get("owner"):
            owner = p["owner"][:80]
            qs = qs.filter(Q(issue__owner__full_name__icontains=owner) | Q(issue__owner__username__icontains=owner))
        if p.get("level"):
            qs = qs.filter(rank=number(p["level"]))
        if p.get("sort") == "deadline":
            return qs.order_by(Case(When(stage="resolved", then=1), default=0), "deadline", "-pk")
        if p.get("sort") in ("-posted", "stars"):
            return qs.order_by(p["sort"], "-pk")
        return qs.order_by(Case(When(stage="resolved", then=2), When(deadline__lte=now, then=0), default=1),
                           "deadline", "rank", "-pk")
    if p.get("sort") == "deadline":
        return qs.annotate(sort_due=Coalesce("issue__due", legacy_due())).order_by(
            Case(When(issue__state="resolved", then=1), When(sort_due__isnull=True, then=2), default=0),
            F("sort_due").asc(nulls_last=True), "-pk")
    if p.get("sort") in ("-posted", "posted", "stars", "-stars"):
        return qs.order_by(p["sort"], "-pk")
    return qs.order_by(Case(When(openable, then=0), default=1), "stars", "-posted", "-pk")


def classified(qs, selected):
    # Group matching policies to keep cross-store aggregates weighted by reviews.
    groups = {}
    for store_id, policy in ReviewPolicy.objects.filter(store_id__in=selected).values_list("store_id", "alerts"):
        low = set(policy.get("stars", DEFAULT["stars"]))
        good = set(policy.get("good", DEFAULT["good"])) - low
        groups.setdefault((tuple(sorted(low)), tuple(sorted(good))), []).append(store_id)
    conditions = []
    for (low, good), stores_in_group in groups.items():
        conditions.append(When(store_id__in=stores_in_group, then=Case(
            When(stars__in=low, then=Value("low")), When(stars__in=good, then=Value("good")),
            default=Value("neutral"))))
    return qs.alias(sentiment=Case(*conditions, When(stars__lte=3, then=Value("low")), default=Value("good")))


def totals():
    return dict(total=Count("pk"), valid=Count("pk", filter=Q(stars__range=(1, 5))),
                good=Count("pk", filter=Q(sentiment="good")), low=Count("pk", filter=Q(sentiment="low")),
                avg=Avg("stars", filter=Q(stars__range=(1, 5))),
                unanswered=Count("pk", filter=Q(replied=False) & ~Q(attempt__status="sent")),
                unknown=Count("pk", filter=UNKNOWN_REPLY))


def stats(qs, params, now, user=None):
    qs = qs.order_by()
    start, end = window(params)
    end = end or datetime.combine(now.astimezone(BJ).date()+timedelta(days=1), time.min, BJ)
    start = start or end-timedelta(days=30)
    if not 0 < (end-start).days <= 366:
        raise ValidationError("趋势图请选择 1–366 天")
    active = priority(qs).exclude(stage="resolved").aggregate(
        open=Count("pk"), overdue=Count("pk", filter=Q(deadline__lte=now)))
    lifetime = qs
    prior = dict(qs.filter(posted__gte=start-(end-start), posted__lt=start).values(
        "store_id").annotate(score=Avg("stars")).values_list("store_id", "score"))
    qs = qs.filter(posted__gte=start, posted__lt=end)
    shops = list(qs.values("store_id", "store__code").annotate(**totals()).order_by("avg", "store_id"))
    for shop in shops:
        before = prior.get(shop["store_id"])
        shop["change"] = shop["avg"] - before if before and shop["avg"] else None
    groups_by_topic = topic_groups(qs)
    aliases = {f"category_{i}": name for i, name in enumerate(groups_by_topic)}
    filters = {key: topic_filter(name, groups_by_topic) for key, name in aliases.items()}
    aggregates = {key: Count("pk", filter=condition) for key, condition in filters.items()}
    if params.get("view") == "product":
        aggregates.update({f"avg_{key}": Avg("stars", filter=condition & Q(stars__range=(1, 5)))
                           for key, condition in filters.items()})
    values = qs.aggregate(**aggregates)
    counts = {name: values[key] for key, name in aliases.items()}
    incidents = ReviewEvent.objects.filter(store_id__in=qs.values("store_id"), kind="product_alert",
                                          finished__isnull=True).order_by("-pk").values_list("store_id", "action", "data")
    abnormal = {}
    action_order = {}
    for store, action, data in incidents:
        action_order.setdefault(action, len(action_order))
        item = abnormal.setdefault((store, data["product"]), dict(store_id=store, product=data["product"], labels=[]))
        if action not in item["labels"]:
            item["labels"].append(action)
    if abnormal:
        keys = {product for _, product in abnormal}
        details = PlatformProductDetail.objects.filter(tenant_id=F("store__tenant_id"),
            store_id__in={s for s, _ in abnormal}, platform_product_id__in=keys)
        for s, product, title, url in details.values_list("store_id", "platform_product_id", "title", "platform_image_url"):
            if (s, product) in abnormal:
                abnormal[s, product].update(title=title, picture=image(url))
        for sample in qs.filter(product__in=keys).values("store_id", "product").annotate(**totals()):
            key = sample["store_id"], sample["product"]
            if key in abnormal:
                abnormal[key].update(sample)
    daily = {d["date"]: d for d in qs.annotate(date=Cast(F("posted")+timedelta(hours=8), DateField())).values("date").annotate(**totals())}
    trend = [daily.get(d, dict(date=d, good=0, low=0, total=0))
             for d in (start.date()+timedelta(days=i) for i in range((end-start).days))]
    summary = dict(**active, **qs.aggregate(**totals()), trend=trend,
                   shops=shops, abnormal=list(abnormal.values()), topics={k: v for k, v in counts.items() if v})
    if params.get("view") == "product":
        summary["topic_scores"] = {name: values[f"avg_{key}"] for key, name in aliases.items() if values[key]}
    if params.get("overview") == "1":
        return summary
    distribution = dict(qs.values_list("stars").annotate(n=Count("pk")))
    mapping = mapped_products(lifetime)
    catalog = ProductSKU.objects.select_related("spu").in_bulk(set(mapping.values()))
    dimension = params.get("group", "spu")
    groups = {}
    for row in qs.values("store_id", "product", "sku").annotate(
            **totals(), points=Sum("stars", filter=Q(stars__range=(1, 5)))):
        key = (row["store_id"], row["product"], row["sku"])
        mapped = mapping.get(key)
        sku = catalog.get(mapped)
        if dimension == "unmapped" and sku:
            continue
        spu = sku.spu if sku and dimension == "spu" else None
        identity = key[:2] if dimension == "platform" else spu.pk if spu else mapped or key
        group = groups.setdefault(identity, dict(mapped=mapped if dimension == "sku" else None,
            spu=spu.pk if spu else None, code=spu.spu_code if spu else sku.sku_code if sku and dimension == "sku" else "",
            shop_key=key[0], product_key=key[1], sku_key=None if dimension == "platform" else key[2], variants=[]))
        group["variants"].append(dict(store_id=key[0], product=key[1], sku=key[2],
            internal=sku.sku_code if sku else None, total=row["total"], avg=row["avg"], low=row["low"]))
        for field in ("points", "total", "good", "low", "valid", "unanswered", "unknown"):
            group[field] = group.get(field, 0) + (row[field] or 0)
        group["avg"] = group["points"]/group["valid"] if group["valid"] else None

    def sort_key(g):
        if params.get("sort") == "anomaly":
            return -len(g["labels"]), -g["low"], g["mapped"] or 0, g["shop_key"], g["product_key"], g["sku_key"]
        rank = {"volume": -g["total"], "low": -g["low"], "rate": -g["low"] / max(g["valid"], 1)}.get(
            params.get("sort"), g["avg"] or 6)
        return rank, g["mapped"] or 0, g["shop_key"], g["product_key"], g["sku_key"]

    offset = (number(params.get("page", 1))-1)*30
    word = params.get("product_search", "").strip()[:180]
    labels = set(filter(None, params.get("anomalies", "").split(",")))
    if word:
        title_matches = set(PlatformProductDetail.objects.filter(store_id__in=qs.values("store_id"),
            tenant_id=F("store__tenant_id"), title__icontains=word).values_list("store_id", "platform_product_id"))
        internal = set()
        if user and all(check_user_permission(user, code) for code in (
                "menu.products.products_master.view", "products.master.view")):
            internal = set(visible_skus(user).filter(Q(sku_code__icontains=word) | Q(spu__spu_code__icontains=word)
                | Q(product_name__icontains=word) | Q(spu__product_name__icontains=word)).values_list("pk", flat=True))
    products = []
    for group in groups.values():
        variants = group["variants"]
        group["labels"] = sorted({label for v in variants
            for label in abnormal.get((v["store_id"], v["product"]), {}).get("labels", [])}, key=action_order.get)
        if params.get("anomalous") == "1" and not group["labels"]:
            continue
        if params.get("problems") == "1" and not (group["low"] or group["labels"]):
            continue
        if labels and not labels.issubset(group["labels"]):
            continue
        if word and not any((v["store_id"], v["product"]) in title_matches
                or mapping.get((v["store_id"], v["product"], v["sku"])) in internal
                or word.casefold() in v["product"].casefold() or word.casefold() in v["sku"].casefold()
                for v in variants):
            continue
        products.append(group)
    products.sort(key=sort_key)
    shown = products if params.get("export") == "xlsx" else products[offset:offset+30]
    selected = {id(g) for g in shown}
    cutoff = datetime.combine(now.astimezone(BJ).date()+timedelta(days=1), time.min, BJ)
    periods = {"all": Q(), "week": Q(posted__gte=cutoff-timedelta(days=7)),
               "month": Q(posted__gte=cutoff-timedelta(days=30)),
               "prior": Q(posted__gte=cutoff-timedelta(days=14), posted__lt=cutoff-timedelta(days=7))}
    annotations = {}
    for key, test in periods.items():
        annotations[key+"_points"] = Sum("stars", filter=test)
        annotations[key+"_n"] = Count("pk", filter=test)
    samples = lifetime.filter(posted__lt=cutoff, stars__range=(1, 5)).values(
        "store_id", "product", "sku").annotate(**annotations)
    for sample in samples:
        key = sample["store_id"], sample["product"], sample["sku"]
        mapped = mapping.get(key)
        identity = key[:2] if dimension == "platform" else (
            catalog[mapped].spu_id if mapped and dimension == "spu" else mapped or key)
        group = groups.get(identity)
        if id(group) not in selected:
            continue
        for field in annotations:
            group[field] = group.get(field, 0) + (sample[field] or 0)
    for group in shown:
        for key in periods:
            n = group.get(key+"_n")
            group[key+"_avg"] = group.get(key+"_points", 0)/n if n else None
        group["change"] = group["week_avg"]-group["prior_avg"] if group["week_avg"] and group["prior_avg"] else None
    if dimension == "platform" and shown:
        by_product = {(g["shop_key"], g["product_key"]): g for g in shown}
        snapshots = ReviewEvent.objects.filter(kind="rating", store_id__in={s for s, _ in by_product},
            data__product__in={k for _, k in by_product}).order_by("-pk")
        for event in snapshots.iterator():
            group = by_product.pop((event.store_id, event.data["product"]), None)
            if group and event.data["value"] is not None:
                group.update(official=event.data["value"], rating_at=event.created)
            if not by_product:
                break
    catalog_rows = PlatformProductDetail.objects.filter(
        store_id__in={g["shop_key"] for g in shown}, tenant_id=F("store__tenant_id"),
        platform_product_id__in={g["product_key"] for g in shown}).order_by("pk")
    names = {(s, p): (title, image(url)) for s, p, title, url in catalog_rows.values_list(
        "store_id", "platform_product_id", "title", "platform_image_url")}
    shop_codes = dict(StoreMaster.objects.filter(
        pk__in={v["store_id"] for g in shown for v in g["variants"]}).values_list("pk", "code"))
    for g in shown:
        for variant in g["variants"]:
            variant["shop"] = shop_codes.get(variant["store_id"], "")
        g["title"], g["picture"] = names.get((g["shop_key"], g["product_key"]), ("", ""))
    return dict(**summary, distribution=distribution, as_of=now,
                anomaly_types=sorted({label for item in abnormal.values() for label in item["labels"]}),
                products=dict(count=len(products), rows=shown))


def catalog(rows):
    if not rows:
        return {}
    details = PlatformProductDetail.objects.filter(store_id__in={r.store_id for r in rows},
        tenant_id=rows[0].store.tenant_id, platform_product_id__in={r.product for r in rows}).order_by("pk")
    result = {}
    for d in details.values("store_id", "platform_product_id", "platform_sku", "title", "platform_image_url", "variant"):
        key = (d["store_id"], d["platform_product_id"])
        value = (d["title"], image(d["platform_image_url"]))
        result.setdefault(key, (*value, ""))
        result[key+(d["platform_sku"],)] = (*value, d["variant"] if d["platform_sku"] else "")
    return result


def issue_for(row):
    issue = getattr(row, "issue", None)
    if issue or row.stars > 3 or row.first_seen_at:
        return issue
    return ReviewCase(review=row, level=row.stars, reasons=[f"{row.stars} 星"], snapshot=DEFAULT,
                      historical=True, version=0, started=row.posted,
                      due=row.posted+timedelta(hours=(2, 4, 24)[row.stars-1]))


def serialize_rows(rows, managed, detail=False):
    products = catalog(rows)
    policies = dict(ReviewPolicy.objects.filter(store_id__in={r.store_id for r in rows}).values_list("store_id", "alerts"))
    owners = {r.issue.owner_id for r in rows if getattr(r, "issue", None) and r.issue.owner_id}
    bound = set(FeishuIdentity.objects.filter(tenant_id=rows[0].store.tenant_id, user_id__in=owners, status="active")
                .exclude(open_id="").values_list("user_id", flat=True)) if owners else set()
    results = []
    for r in rows:
        title, picture, variant = products.get((r.store_id, r.product, r.sku), products.get((r.store_id, r.product), ("", "", "")))
        issue = issue_for(r)
        attempt = getattr(r, "attempt", None)
        chinese, note = translation(r)
        can = r.store_id in managed
        state = ("平台已删除" if r.removed_at else "已回复" if r.replied or (attempt and attempt.status == "sent") else
                 "平台拒绝" if attempt and attempt.status == "rejected" else "待核实" if attempt else
                 "平台限制回复" if r.reply_restricted else "平台不可回复或状态未知" if r.replied is None else "待回复")
        result = dict(id=r.pk, removed_at=r.removed_at, first_seen_at=r.first_seen_at, imported_history=r.imported_history, store=r.store_id, store_code=r.store.code, name=r.store.name, site=r.store.country_code,
            platform=r.platform, title=title, picture=picture, variant=variant, product=r.product, sku=r.sku, posted=r.posted,
            stars=r.stars, text=r.text, chinese=chinese, translation=note, manage=can,
            videos=[safe for src in (r.videos or []) if (safe := image(src))],
            images=[safe for src in (r.images or []) if (safe := image(src))], response=r.response,
            replied=r.replied, reply_state=state, attempt=attempt.status if attempt else None)
        rules = policies.get(r.store_id, {})
        result["sentiment"] = ("low" if r.stars in rules.get("stars", DEFAULT["stars"]) else
                               "good" if r.stars in rules.get("good", DEFAULT["good"]) else "neutral")
        result["topics"] = sorted(topics(r.text, rules, r.corrected_topics,
                                         negative=result["sentiment"] == "low" or hasattr(r, "issue")))
        if attempt and attempt.status == "sent":
            result["reply_method"] = "自动回复" if attempt.automatic else "人工回复"
        elif r.replied:
            result["reply_method"] = "平台已回复，方式未知"
        else:
            result["reply_reason"] = ("只读" if not can else "平台接口未核实" if r.platform == "tiktok" else
                "请先核对平台回执" if attempt else "平台限制" if r.reply_restricted else "平台状态未知" if r.replied is None else
                "跟进已结案" if issue and issue.state == "resolved" else "外发关闭，仅预览")
        if issue:
            owner = issue.owner
            revoked = bool(owner and issue.state != "resolved" and not eligible(r.store, owner.pk))
            calendar = issue.snapshot.get("calendar")
            duration = elapsed(issue.started, issue.due, calendar)
            current = min(issue.resolved or timezone.now(), issue.due)
            worked = elapsed(issue.started, max(current, issue.started), calendar)
            result["issue"] = dict(work_progress=int(100 * worked / duration) if duration else 100,
                                   calendar_active=bool(calendar), level=issue.level, reasons=issue.reasons, due=issue.due, started=issue.started,
                state=issue.state, cycle=issue.cycle, version=issue.version, historical=issue.historical,
                warning=warning_at(issue), found=issue.found, resolved=issue.resolved, notes=r.notes,
                owner=None if revoked else issue.owner_id,
                owner_name="需重新指派" if revoked else (owner.full_name or owner.username) if owner else "",
                last_follow=getattr(r, "last_follow", None), bound=issue.owner_id in bound, notifications=r.notifications)
            if detail and can:
                result["card"] = preview_card(r, issue, title or r.product)
        results.append(result)
    return results



def config_diff(previous, current):
    def safe(value):
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, (list, tuple)):
            return [safe(item) for item in value]
        if isinstance(value, dict):
            return {redact(k): safe(v) for k, v in value.items()}
        return value

    def fields(config):
        return {**{k: v for k, v in config.items() if k != "alerts"},
                **{"alerts." + k: v for k, v in config["alerts"].items()}}

    before, after = fields(previous), fields(current)
    names = after.keys() | {k for k in before if k.startswith("alerts.")}
    return {k: [safe(before.get(k)), safe(after.get(k))] for k in sorted(names)
            if before.get(k) != after.get(k)}


def notification_gaps(shop_ids, params):
    logs = ReviewEvent.objects.filter(store_id__in=shop_ids, kind="delivery",
        status__in=["unattempted", "unknown", "skipped"])
    return dated(logs, "created", params).count()


def log_data(event):
    data = event.data.copy()
    if event.kind == "delivery" and event.status == "unknown":
        data["reason"] = "结果未知，请核查回执，禁止重发"
    if event.kind == "product_alert":
        data.pop("members", None)
    if event.kind == "revision":
        return dict(stars=data["stars"], text=redact(data["text"]), chinese=redact(data["chinese"]),
                    image_count=len(data["images"] or []), video_count=len(data["videos"] or []))
    for key in ("note", "reason", "name", "content"):
        if data.get(key):
            data[key] = redact(data[key])
    return data


def incident_entry(event):
    data = event.data
    return dict(id=event.pk, action=event.action, created=event.created, finished=event.finished,
                product=data.get("product"), topic=data.get("topic"), rule=data.get("rule"),
                version=data.get("version"), sample_count=len(data.get("members", [])),
                store_count=len(data.get("stores", [event.store_id])),
                recovery=data.get("recovery") or ("旧记录未保存原因" if event.finished else ""))


def incident_history(events, allowed, page_number):
    offset = 50*(number(page_number)-1)
    result, count = [], 0
    for event in events.iterator(chunk_size=50):
        if allowed(event):
            if offset <= count < offset+50:
                result.append(incident_entry(event))
            count += 1
    return result, count


def product_summary(qs, params, now, user):
    if not (params.get("mapped") or params.get("spu") or (params.get("store_id") and params.get("product"))):
        raise ValidationError("请选择商品")
    keys = {k: params[k] for k in ("spu", "mapped", "product", "sku", "store_id") if k in params}
    scope = filter_reviews(qs, keys, now).order_by()
    if not scope.exists():
        from rest_framework.exceptions import NotFound
        raise NotFound("未找到可见商品评价")
    end = datetime.combine(now.astimezone(BJ).date() + timedelta(days=1), time.min, BJ)
    options = params.copy()
    options["group"] = "spu" if params.get("spu") else "sku" if params.get("mapped") else "platform"
    result = stats(scope, options, now)
    if params.get("cross_store") == "1":
        if not params.get("spu") or not params.get("stores"):
            raise ValidationError("请选择授权店铺和内部 SPU")
        result["cross_alerts"] = cross_store_preview(scope, now)
        shops = set(scope.values_list("store_id", flat=True).distinct())
        result["cross_history"] = []
        events = ReviewEvent.objects.filter(store_id__in=shops, kind="cross_alert",
            data__spu=number(params["spu"])).order_by("-pk")
        result["cross_history"], result["cross_total"] = incident_history(
            events, lambda e: set(e.data["stores"]) <= shops, params.get("cross_page", 1))
    for key, days in (("week", 7), ("month", 30)):
        start = end - timedelta(days=days)
        current = scope.filter(posted__gte=start, posted__lt=end).aggregate(**totals())
        previous = scope.filter(posted__gte=start-timedelta(days=days), posted__lt=start).aggregate(score=Avg("stars"))
        result[key] = dict(**current, previous=previous["score"])
    result["lifetime"] = scope.aggregate(**totals())
    result["master"] = all(check_user_permission(user, code) for code in (
        "menu.products.products_master.view", "products.master.view"))
    if result["master"]:
        variants = [v for g in result["products"]["rows"] for v in g["variants"]]
        allowed = dict(visible_skus(user).filter(sku_code__in=[v["internal"] for v in variants if v["internal"]])
                       .values_list("sku_code", "spu_id"))
        managed = set(stores(user, MANAGE).exclude(platform__platform_type="tiktok").values_list("pk", flat=True))
        for variant in variants:
            variant["master_id"] = allowed.get(variant["internal"])
            variant["can_map"] = bool(variant["sku"] and variant["store_id"] in managed and
                                      (not variant["internal"] or variant["master_id"]))
    period = dated(scope, "posted", params)
    result["sku_summary"] = list(period.exclude(sku="").values("sku").annotate(
        **totals(), latest=Max("posted")).order_by("-latest", "sku"))
    result["comparison"] = list(period.values("platform", "store_id", "store__code", "product", "sku").annotate(
        **totals()).order_by("-total", "store__code", "sku"))
    names = {}
    for store_id, product, sku, name in PlatformProductDetail.objects.filter(
            tenant_id=F("store__tenant_id"), store_id__in=period.values("store_id"),
            platform_product_id__in=period.values("product")).exclude(variant="").values_list(
                "store_id", "platform_product_id", "platform_sku", "variant"):
        names.setdefault((store_id, product, sku), set()).add(name)
    by_sku = {}
    for row in result["comparison"]:
        variants = names.get((row["store_id"], row["product"], row["sku"]), set())
        by_sku.setdefault(row["sku"], set()).update(variants)
    for row in result["sku_summary"]:
        variants = by_sku.get(row["sku"], set())
        row["variant"] = next(iter(variants)) if len(variants) == 1 else ""
    result["by_platform"] = list(period.values("platform").annotate(**totals()).order_by("platform"))
    result["by_store"] = list(period.values("platform", "store_id", "store__code").annotate(
        **totals(), latest=Max("posted")).order_by("-latest", "store__code", "store_id"))
    assignments = keyword_stores(period)
    words = {}
    result["keyword_scores"] = {}
    keys = list(assignments)
    for start in range(0, len(keys), 100):
        chunk = keys[start:start+100]
        conditions = [Q(text__icontains=term, store_id__in=assignments[term]) for term in chunk]
        values = period.aggregate(
            **{f"word_{i}": Count("pk", filter=q) for i, q in enumerate(conditions)},
            **{f"avg_{i}": Avg("stars", filter=q & Q(stars__range=(1, 5))) for i, q in enumerate(conditions)})
        for i, term in enumerate(chunk):
            if values[f"word_{i}"]:
                words[term] = values[f"word_{i}"]
                result["keyword_scores"][term] = values[f"avg_{i}"]
    result["keywords"] = {k: v for k, v in sorted(words.items(), key=lambda pair: -pair[1]) if v}
    buckets = period.filter(posted__gte=datetime.combine(result["trend"][0]["date"], time.min, BJ)).annotate(day=Cast(F("posted")+timedelta(hours=8), DateField())).values(
        "day", "stars").annotate(n=Count("pk"))
    by_day = {}
    for bucket in buckets:
        by_day.setdefault(bucket["day"], {})[bucket["stars"]] = bucket["n"]
    for point in result["trend"]:
        point["stars"] = by_day.get(point["date"], {})
    pairs = set(scope.values_list("store_id", "product").distinct())
    result["rating_history"] = []
    result["rating"] = dict(value=result["lifetime"]["avg"], source="已同步评价加权", at=None)
    if options["group"] == "platform" and "sku" not in params and len(pairs) == 1:
        shop, product = next(iter(pairs))
        snapshots = ReviewEvent.objects.filter(store_id=shop, kind="rating", data__product=product).order_by("-pk")[:50]
        result["rating_history"] = [dict(value=e.data["value"], source=e.data["platform"], at=e.created) for e in snapshots]
        if result["rating_history"] and result["rating_history"][0]["value"] is not None:
            result["rating"] = result["rating_history"][0]
    history = ReviewEvent.objects.filter(store_id__in={s for s, _ in pairs}, kind="product_alert").order_by("-pk")
    result["history"], result["history_total"] = incident_history(
        history, lambda e: (e.store_id, e.data["product"]) in pairs, params.get("history_page", 1))
    result["abnormal"] = [item for item in result["abnormal"] if (item["store_id"], item["product"]) in pairs]
    result["as_of"] = now
    return result


def read(request):
    p, user, now = request.query_params, request.user, timezone.now()
    view = p["view"]
    visible = stores(user, READ)
    scopes = set(visible.values_list("pk", flat=True))
    selected = set(ids(p["stores"].split(","))) if p.get("stores") else scopes
    if selected - scopes:
        raise PermissionDenied()
    if "export" in p:
        if (request.method != "GET" or p.getlist("export") != ["xlsx"]
                or len(p.getlist("view")) != 1 or len(p.getlist("stores")) > 1
                or view not in ("list", "issues", "stats") or (view == "stats" and p.get("overview") == "1")):
            raise ValidationError("当前请求不支持评论导出。")
        if not selected or not selected.issubset(stores(user, EXPORT).values_list("pk", flat=True)):
            raise PermissionDenied("所选店铺不在评论导出授权范围内。")
    managed = set(stores(user, MANAGE).values_list("pk", flat=True)) & selected
    if view == "evidence":
        event = get_object_or_404(ReviewEvent, pk=number(p.get("event")), store_id__in=selected,
                                  kind__in=("product_alert", "cross_alert"))
        shops = set(event.data.get("stores", [event.store_id]))
        if not shops <= selected:
            raise PermissionDenied()
        members = event.data.get("members", [])
        offset = 30*(number(p.get("page", 1))-1)
        sample = members[offset:offset+30]
        current = ProductReview.objects.filter(store_id__in=shops).in_bulk(pk for pk, _ in sample)
        rows = [dict(id=pk, trigger_stars=stars, stars=current[pk].stars, removed=bool(current[pk].removed_at),
                     posted=current[pk].posted) for pk, stars in sample if pk in current]
        fields = ("count", "samples", "points", "previous", "previous_points", "drop")
        return dict(**incident_entry(event), rows=rows, facts={k: event.data[k] for k in fields if k in event.data})
    all_reviews = ProductReview.objects.filter(store_id__in=scopes)
    if view != "detail":
        all_reviews = all_reviews.filter(removed_at=None)
    qs = all_reviews.filter(store_id__in=selected)
    quick_counts = None
    if view == "list" and p.get("quick_counts") == "1":
        # Shortcuts reset advanced filters. Only open/overdue span every date.
        period = dated(qs, "posted", p) if p.get("start") or p.get("end") else qs.filter(
            posted__gte=datetime.combine(now.astimezone(BJ).date()-timedelta(days=29), time.min, BJ))
        quick_counts = classified(period, selected).aggregate(
            all=Count("pk"), low=Count("pk", filter=Q(sentiment="low")),
            openable=Count("pk", filter=Q(replied=False, attempt__isnull=True)))
        quick_counts["risk"] = priority(period).count()
        quick_counts.update(priority(qs).exclude(stage="resolved").aggregate(
            open=Count("pk"), late=Count("pk", filter=Q(deadline__lte=now))))
    events = ReviewEvent.objects.filter(store_id__in=selected).exclude(kind="cross_alert").select_related("store", "actor").order_by("-pk")

    def logs(items):
        return [dict(id=e.pk, store=redact(e.store.name), store_id=e.store_id, review=e.review_id,
                     actor=redact(e.actor.full_name or e.actor.username) if e.actor else "系统",
                     action=e.action, kind=e.kind, status=e.status, created=e.created,
                     finished=e.finished, cycle=e.cycle, data=log_data(e) if e.store_id in managed else {})
                for e in items]

    def with_checks(rows):
        pending = {f"review-check:{r['kind']}:{abs(r['id'])}": r for r in rows
                   if r["status"] == "unknown" and r["kind"] in ("reply", "delivery") and r["store_id"] in managed}
        for entry in ReviewEvent.objects.filter(kind="receipt", store_id__in=managed, unique_key__in=pending):
            pending[entry.unique_key]["checked"] = log_data(entry)["note"]
        return rows

    if view == "logs":
        events = dated(events, "created", p).exclude(Q(kind="report") & ~Q(actor=user) & ~Q(data__scope="store"))
        for key in ("kind", "status"):
            if p.get(key):
                events = events.filter(**{key: p[key]})
        if p.get("actor"):
            events = events.filter(Q(actor__full_name__icontains=p["actor"]) | Q(actor__username__icontains=p["actor"]))
        if p.get("reason"):
            events = events.filter(store_id__in=managed, data__reason__icontains=p["reason"])
        if p.get("reason") or p.get("kind") not in (None, "", "reply"):
            return page(events, p, lambda items: with_checks(logs(items)))
        replies = dated(ReviewReply.objects.filter(review__store_id__in=selected), "created", p)
        if p.get("actor"):
            replies = replies.filter(Q(operator__full_name__icontains=p["actor"]) | Q(operator__username__icontains=p["actor"]))
        if p.get("status"):
            replies = replies.filter(status=p["status"])
        timeline = events.order_by().annotate(source=Value("event")).values_list("created", "source", "pk").union(
            replies.order_by().annotate(source=Value("reply")).values_list("created", "source", "pk"),
            all=True).order_by("-created", "source", "-pk")

        def render(keys):
            event_rows = logs(events.filter(pk__in=[pk for _, kind, pk in keys if kind == "event"]))
            rows = {("event", e["id"]): e for e in event_rows}
            for a in replies.select_related("operator", "review__store").filter(
                    pk__in=[pk for _, kind, pk in keys if kind == "reply"]):
                shop = a.review.store
                rows["reply", a.pk] = dict(id=-a.pk, store=redact(shop.name), store_id=shop.pk, review=a.review_id,
                    actor=redact(a.operator.full_name or a.operator.username), kind="reply", action="自动回复" if a.automatic else "人工回复",
                    status=a.status, created=a.created, finished=None, cycle=0,
                    data={"content": redact(a.content)} if shop.pk in managed else {})
            return with_checks([rows[kind, pk] for _, kind, pk in keys if (kind, pk) in rows])
        return page(timeline, p, render)
    if view == "task":
        return logs([get_object_or_404(events, pk=number(p.get("task")), kind="sync")])[0]
    if view == "config":
        shop = get_object_or_404(visible.filter(pk__in=selected), pk=number(p.get("store")))
        data = config_data(shop)
        if set(data["alerts"]["cross_stores"]) - set(stores(user, MANAGE).values_list("pk", flat=True)):
            data["alerts"]["cross_stores"] = []
            data["cross_restricted"] = True
        data["events"] = EVENTS
        data["channel_events"] = CHANNEL_EVENTS
        defaults = ReviewDefaults.objects.filter(tenant=user.tenant).first()
        data["transport_enabled"] = delivery_rules.OUTBOUND_ALLOWED
        data["delivery_defaults"] = delivery.values(defaults, global_mode=True)
        data["delivery"] = delivery.values(getattr(shop, "reviewpolicy", None))
        data["defaults_version"] = defaults.version if defaults else 0
        data["default_sections"] = list(defaults.sections) if defaults else []
        policy = getattr(shop, "reviewpolicy", None)
        data["overrides"] = (policy.overrides if policy.overrides is not None else list(FIELDS)) if policy else []
        data["can_set_defaults"] = shop.pk in managed and can_set_defaults(user)
        if p.get("mode") == "defaults":
            if not data["can_set_defaults"]:
                raise PermissionDenied()
            # Never seed a tenant-wide draft from the selected shop's overrides.
            initial = config_data(StoreMaster())
            for section in defaults.sections.values() if defaults else ():
                merge(initial, section)
            for key in ("scheduled", "auto_enabled", "templates", "rules", "alerts", "interval", "hour", "sync_minutes"):
                data[key] = initial[key]
            data["delivery"] = data["delivery_defaults"].copy()
            data["section_fields"] = FIELDS
            data["updated"] = None
        if shop.pk not in managed:
            for field in ("recipients", "owner", "supervisor", "event_rules", "product_owners", "cross_stores"):
                data["alerts"].pop(field, None)
        else:
            data["staff"] = staff(shop)
            data["manage_feishu"] = may_configure_feishu(user)
        return data
    if view == "report":
        from .reports import report
        return report(qs, p, now, user, selected, managed)
    if p.get("topic") in ("无内容差评", "其他"):
        qs = classified(qs, selected)
    if view in ("stats", "product") and p.get("topic"):
        qs = qs.filter(topic_filter(p["topic"], topic_groups(qs)))
    if view == "product":
        return product_summary(classified(qs, selected), p, now, user)
    if view == "stats" or p.get("metric") in ("good", "low", "neutral"):
        qs = classified(qs, selected)
    if view == "stats":
        summary = stats(qs, p, now, user)
        summary["notification_gaps"] = notification_gaps(managed, p)
        if p.get("export") == "xlsx" and "products" in summary:
            return export_xlsx(view, summary["products"]["rows"], user, selected)
        summary["badge"] = (summary["open"] if selected == scopes else
                            priority(all_reviews).exclude(stage="resolved").count())
        return summary
    if view not in ("list", "issues", "detail"):
        raise ValidationError("未知视图")
    if view == "issues" and p.get("mine") == "1":
        qs = qs.filter(issue__owner=user, store_id__in=managed).exclude(issue__state="resolved")
    handoff = None
    if view == "issues":
        active = priority(qs).exclude(stage="resolved")
        revoked = unavailable_owners(active)
        handoff = active.aggregate(
            earliest=Min("deadline"), revoked=Count("pk", filter=revoked),
            unassigned=Count("pk", filter=Q(stage="unassigned") | revoked),
            soon=Count("pk", filter=Q(warning__lte=now, deadline__gt=now)),
            late=Count("pk", filter=Q(deadline__lte=now)),
            late24=Count("pk", filter=Q(escalation_at__lte=now)),
            elapsed24=Count("pk", filter=Q(deadline__lte=now-timedelta(hours=24))),
            legacy=Count("pk", filter=Q(issue__isnull=True)),
            actual=Count("pk", filter=Q(issue__isnull=False)),
            backlog=Count("pk", filter=Q(issue__next_check__lte=now)),
            waiting_since=Min("issue__next_check", filter=Q(issue__next_check__lte=now)),
            oldest=Min("deadline", filter=Q(deadline__lte=now)))
        if p.get("revoked") == "1":
            qs = qs.filter(revoked).exclude(issue__state="resolved")
        oldest = handoff["oldest"]
        handoff["oldest"] = int((now-oldest).total_seconds() // 60) if oldest else None
    cohort = None
    if view == "issues" and p.get("date_field") == "found":
        from .reports import owner_stats
        qs = qs.filter(store_id__in=managed, issue__historical=False)
        sample = filter_reviews(qs, p.dict() | {"stage": "all", "owner_id": ""}, now)
        owners = owner_stats(sample, now)
        cohort = dict(owners=owners, total=sum(r["active"] + r["done"] for r in owners),
                      done=sum(r["done"] for r in owners), late=sum(r["late"] for r in owners))
    reply_base = filter_reviews(qs, p.dict() | {"state": ""}, now) if quick_counts is not None and p.get("state") else None
    qs = filter_reviews(qs, p, now).select_related("store__platform", "attempt", "translation", "issue__owner")
    if view == "issues" and p.get("no_receiver") == "1":
        missing = []
        active = qs.filter(store_id__in=managed, issue__historical=False).exclude(issue__state="resolved")
        for review in active.select_related("store__reviewpolicy").iterator(chunk_size=200):
            stage, _ = phase(review.issue, now)
            blocked, _, receivers = preview_routes(review, review.issue, stage)
            if not blocked and not receivers:
                missing.append(review.pk)
        qs = qs.filter(pk__in=missing)
    if view == "list" and p.get("next_reply"):
        return next_reply(qs, number(p["next_reply"]), managed)
    reply_counts = None
    if quick_counts is not None:
        reply_counts = (qs if reply_base is None else reply_base).order_by().aggregate(sent=Count("pk", filter=ANSWERED),
            open=Count("pk", filter=OPENABLE), restricted=Count("pk", filter=RESTRICTED),
            unknown=Count("pk", filter=UNKNOWN_REPLY))
        reply_counts["denominator"] = reply_counts["sent"] + reply_counts["open"]
    if view == "issues":
        qs = qs.annotate(last_follow=Max("events__created", filter=Q(events__kind="issue", events__actor__isnull=False)))
    qs = qs.annotate(notes=Count("events", filter=Q(events__action="内部备注")),
                     notifications=Count("events", filter=Q(events__kind="alert")))
    if view in ("list", "issues") and p.get("export") == "xlsx":
        return export_xlsx(view, qs, user, selected)
    if view == "detail":
        row = get_object_or_404(qs, pk=number(p.get("review")))
        if p.get("roster") == "only":
            if row.store_id not in managed:
                raise PermissionDenied()
            return dict(staff=staff(row.store))
        result = serialize_rows([row], managed, True)[0]
        from .translation import provider
        result["translation_enabled"] = row.store_id in managed and bool(provider(row.store))
        result["events"] = logs(events.filter(review=row))
        from apps.sales_management.aftersales import READ as after_read
        result.update(linked_order=None, order_id=None, order_status=None, after_cases=[],
                      order_reason="平台未提供关联单号" if not row.order_ref else "无订单查看权限",
                      after_reason="平台未提供关联单号" if not row.order_ref else "无售后查看权限")
        permission = "sales_management.orders.view"
        if row.order_ref and check_user_permission(user, permission):
            from apps.commerce.models import SalesOrder
            from apps.sales_management.scopes import filter_sales_queryset
            orders = SalesOrder.objects.filter(tenant=user.tenant, store_id=row.store_id,
                                               external_order_id=row.order_ref)
            matches = list(filter_sales_queryset(user, permission, orders).values("pk", "normalized_status")[:2])
            if len(matches) == 1:
                result.update(linked_order=row.order_ref, order_id=matches[0]["pk"],
                              order_status=matches[0]["normalized_status"], order_reason="")
            else:
                result["order_reason"] = "未关联可见订单" if not matches else "订单匹配不唯一"
        if row.order_ref and check_user_permission(user, after_read):
            result["after_cases"] = list(related_cases(row, user).values("id", "return_status", "source_key"))
            result["after_reason"] = "" if result["after_cases"] else "未关联可见售后单"
        if row.store_id in managed and not row.removed_at:
            result["topic_options"] = list(policy_for(row.store)["topic_rules"])
        if row.store_id in managed and result.get("issue"):
            result["exchanges"] = list(exchanges(row, user).values("id", "status"))
            if hasattr(row, "issue"):
                issue = row.issue
                result["after_id"] = next((c["id"] for c in result["after_cases"] if c["id"] == issue.aftersales_id), None)
                result["exchange_id"] = next((c["id"] for c in result["exchanges"] if c["id"] == issue.exchange_id), None)
                result["needs_after"] = bool(issue.needs_after or issue.aftersales_id or issue.exchange_id)
                try:
                    check_after(issue, row, user)
                    result["after_blocked"] = ""
                except ValidationError as error:
                    result["after_blocked"] = str(error.detail[0])
        if row.store_id in managed and hasattr(row, "attempt"):
            a = row.attempt
            result["receipt"] = dict(content=a.content, operator=a.operator.full_name or a.operator.username,
                                     automatic=a.automatic, status=a.status, created=a.created)
        if row.store_id in managed:
            cfg = getattr(row.store, "reviewsettings", None) or ReviewSettings(store=row.store)
            result["draft_key"] = salted_hmac("review.draft", f"{user.tenant_id}:{user.pk}:{row.store_id}:{row.pk}",
                                              algorithm="sha256").hexdigest()
            result["templates"] = [t for t in cfg.templates if t.get("enabled", True)
                                   and (not t.get("site") or t["site"].upper() == row.store.country_code.upper())]
            result["suggestion_trace"] = {}
            result["mode"], result["suggestion"] = decision(row, cfg, result["suggestion_trace"])
            if p.get("roster") != "defer":
                result["staff"] = staff(row.store)
            result["manage_feishu"] = may_configure_feishu(user)
        return result
    return dict(**page(qs, p, lambda rows: serialize_rows(rows, managed)), now=now,
                handoff=handoff, cohort=cohort, quick_counts=quick_counts, reply_counts=reply_counts,
                notification_gaps=notification_gaps(managed, p) if view == "issues" else 0,
                badge=priority(all_reviews).exclude(stage="resolved").count())


class CalendarInput(sz.Serializer):
    days = sz.ListField(child=sz.IntegerField(min_value=1, max_value=7), min_length=1, max_length=7)
    slots = sz.ListField(child=sz.ListField(child=sz.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d$"),
                                           min_length=2, max_length=2), min_length=1, max_length=12)
    holidays = sz.ListField(child=sz.DateField(), max_length=366)
    extra = sz.ListField(child=sz.DateField(), max_length=366)

    def validate(self, data):
        slots = sorted(data["slots"])
        for i, (start, end) in enumerate(slots):
            if start == end or (i and slots[i-1][1] > start) or (
                    start > end and (i != len(slots)-1 or end > slots[0][0])):
                raise sz.ValidationError("工作时段为空或交叠")
        if set(data["holidays"]) & set(data["extra"]):
            raise sz.ValidationError("同一天不能同时休假和调休上班")
        data["slots"] = slots
        for key in ("holidays", "extra"):
            data[key] = [day.isoformat() for day in data[key]]
        return data


class ProductThresholds(sz.Serializer):
    burst_hours = sz.IntegerField(min_value=1, max_value=24 * 366, default=24)
    sustained_days = sz.IntegerField(min_value=1, max_value=366, default=7)
    rate_days = sz.IntegerField(min_value=1, max_value=366, default=7)
    topic_days = sz.IntegerField(min_value=1, max_value=366, default=7)
    drop_days = sz.IntegerField(min_value=1, max_value=366, default=7)
    burst = sz.IntegerField(min_value=1, max_value=100000)
    sustained = sz.IntegerField(min_value=1, max_value=100000)
    samples = sz.IntegerField(min_value=1, max_value=100000)
    percent = sz.IntegerField(min_value=0, max_value=100)
    score = sz.FloatField(min_value=0.01, max_value=5)
    drop = sz.FloatField(min_value=0.01, max_value=4)
    topic = sz.IntegerField(min_value=1, max_value=100000)


class EventRuleInput(sz.Serializer):
    enabled = sz.BooleanField()
    recipients = sz.ListField(child=sz.IntegerField(min_value=1), max_length=50)


class PolicyInput(sz.Serializer):
    recheck_hours = sz.IntegerField(min_value=1, max_value=168, default=24)
    cross_stores = sz.ListField(child=sz.IntegerField(min_value=1), max_length=50, default=list)
    reports_enabled = sz.BooleanField(default=False)
    weekly_day = sz.IntegerField(min_value=1, max_value=7, default=1)
    weekly_time = sz.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d$", required=False)
    report_scopes = sz.ListField(child=sz.ChoiceField(choices=["company", "store", "owner"]),
                                 min_length=1, max_length=3, default=["store"])
    report_time = sz.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d$", default="09:00")
    channel_rules = sz.DictField(child=sz.ListField(
        child=sz.ChoiceField(choices=["internal", "feishu"]), max_length=2), required=False)
    topic_levels = sz.DictField(child=sz.ChoiceField(choices=["normal", "severe"]), required=False)
    event_rules = sz.DictField(child=EventRuleInput(), required=False)
    product_owners = sz.DictField(child=sz.IntegerField(min_value=1), required=False)

    def validate_event_rules(self, rules):
        if set(rules) - set(EVENTS):
            raise sz.ValidationError("未知预警类型")
        return rules

    def validate_product_owners(self, owners):
        if len(owners) > 500 or any(not key.strip() or len(key)>240 for key in owners):
            raise sz.ValidationError("商品负责人配置无效")
        return owners

    topic_rules = sz.DictField(child=sz.ListField(child=sz.CharField(max_length=60),
                                                max_length=30), required=False)

    def validate_topic_rules(self, rules):
        if any(not terms and name not in ("无内容差评", "其他") for name, terms in rules.items()):
            raise sz.ValidationError("普通分类至少需要一个关键词")
        if not 1 <= len(rules) <= 30 or any(
                not name.strip() or name != name.strip() or len(name)>30 or len(name.splitlines()) != 1 for name in rules):
            raise sz.ValidationError("请配置 1 至 30 个名称有效的问题分类")
        return rules

    product_limits = ProductThresholds(required=False)
    good = sz.ListField(child=sz.IntegerField(min_value=1, max_value=5), max_length=5, required=False)

    def validate(self, data):
        if set(data.get("channel_rules", {})) - set(CHANNEL_EVENTS):
            raise sz.ValidationError("未知渠道事件")
        if set(data.get("topic_levels", {})) - set(data.get("topic_rules", TOPICS)):
            raise sz.ValidationError("风险等级须对应有效分类")
        data.setdefault("good", sorted(set(DEFAULT["good"]) - set(data["stars"])))
        if set(data["good"]) & set(data["stars"]):
            raise sz.ValidationError("好评与差评星级不能重叠")
        return data

    calendar = CalendarInput(allow_null=True, default=None)
    escalation_hours = sz.IntegerField(min_value=1, max_value=720, default=24)
    severe_hours = sz.IntegerField(min_value=1, max_value=168, default=1)
    enabled = sz.BooleanField()
    auto_assign = sz.BooleanField()
    owner = sz.IntegerField(min_value=1, allow_null=True)
    supervisor = sz.IntegerField(min_value=1, allow_null=True)
    recipients = sz.ListField(child=sz.IntegerField(min_value=1), max_length=50)
    channels = sz.ListField(child=sz.ChoiceField(choices=["internal", "feishu"]), max_length=2)
    threshold = sz.IntegerField(min_value=1, max_value=99)
    repeat = sz.IntegerField(min_value=1, max_value=48)
    hours = sz.ListField(child=sz.IntegerField(min_value=1, max_value=168), min_length=4, max_length=4)
    stars = sz.ListField(child=sz.IntegerField(min_value=1, max_value=5), max_length=5)
    negative = sz.ListField(child=sz.CharField(max_length=80), max_length=100)
    severe = sz.ListField(child=sz.CharField(max_length=80), max_length=100)


@transaction.atomic
def reuse_translations(store, selected):
    from hashlib import sha256
    from .models import ReviewTranslation
    if len(selected) > 30:
        raise ValidationError("单次补译最多 30 条")
    rows = list(ProductReview.objects.select_for_update().filter(
        store=store, removed_at=None, pk__in=selected).order_by("pk"))
    if len(rows) != len(set(selected)):
        raise PermissionDenied()
    digests = {r.pk: sha256(r.text.encode()).hexdigest() for r in rows if r.text.strip()}
    valid = ReviewTranslation.objects.filter(review__store=store, review__removed_at=None,
        source_digest__in=digests.values(), failed=False).exclude(chinese="").order_by("-pk")
    existing = set()
    sources = {}
    for item in valid.values("review_id", "source_digest", "chinese", "review__text").iterator():
        key = item["source_digest"]
        if sha256(item["review__text"].encode()).hexdigest() != key:
            continue
        existing.add(item["review_id"])
        sources.setdefault(key, item["chinese"])
    cached = copied = 0
    for pk, key in digests.items():
        if pk in existing:
            cached += 1
        elif key in sources:
            ReviewTranslation.objects.update_or_create(review_id=pk,
                defaults=dict(source_digest=key, chinese=sources[key], failed=False))
            copied += 1
    return dict(cached=cached, copied=copied, unavailable=len(digests)-cached-copied)


def trial_batch(store, settings):
    samples = ProductReview.objects.filter(store=store, platform=store.platform.platform_type,
        removed_at=None).select_related("translation", "attempt").order_by("-posted", "-pk")[:120]
    config = ReviewSettings(store=store, **settings)
    rows = []
    for sample in samples:
        # Simulate this draft as enabled at publication without making old reviews executable.
        config.enabled_since = sample.posted
        trace = {}
        mode, content = decision(sample, config, trace)
        if sample.imported_history:
            reason = "历史导入不参与自动回复"
        elif sample.replied or getattr(getattr(sample, "attempt", None), "status", None) == "sent":
            reason = "已回复"
        elif sample.replied is None:
            reason = "平台回复状态未知"
        elif hasattr(sample, "attempt"):
            reason = "已有回复记录，禁止重复"
        else:
            reason = "" if mode == "auto" else trace.get("reason") or "未命中自动规则"
        rows.append(dict(id=sample.pk, stars=sample.stars, posted=sample.posted, reason=reason,
                         template=trace.get("template", ""), content="" if reason else content))
    return dict(rows=rows, hits=sum(not r["reason"] for r in rows))


def write(request, store, action):
    d, user = request.data, request.user
    version = sz.IntegerField(min_value=0)
    if action == "check-receipt":
        kind = sz.ChoiceField(choices=["delivery", "reply"]).run_validation(d.get("kind"))
        pk = number(d.get("id"))
        note = sz.CharField(max_length=200).run_validation(d.get("note"))
        with transaction.atomic():
            if kind == "delivery":
                row = get_object_or_404(ReviewEvent.objects.select_for_update(), pk=pk, store=store,
                                        kind=kind, status="unknown")
            else:
                row = get_object_or_404(ReviewReply.objects.select_for_update(), pk=pk,
                                        review__store=store, status="unknown")
            _, created = ReviewEvent.objects.get_or_create(unique_key=f"review-check:{kind}:{pk}",
                defaults=dict(store=store, actor=user, review_id=row.review_id, kind="receipt",
                    status="saved", action="核查飞书回执" if kind == "delivery" else "核查买家回复",
                    data=dict(source=pk, channel=kind, note=redact(note))))
            if not created:
                raise ValidationError("已登记核查结果，请查看回执核查日志")
        return dict(checked=True)
    if action == "translate-draft":
        from .translation import translate
        row = get_object_or_404(ProductReview, store=store, pk=number(d.get("id")), removed_at=None, replied=False)
        if hasattr(row, "attempt") or row.reply_restricted:
            raise ValidationError("评价已不可回复")
        text = sz.CharField(max_length=500).run_validation(d.get("text"))
        target = sz.ChoiceField(choices=["en","fil","ms","id","vi","th"]).run_validation(d.get("target"))
        translated = translate(store, user, text, "zh", target)
        if len(translated) > 500:
            raise ValidationError("译文超过平台字数限制，请缩短草稿")
        return dict(translated=translated)
    if action == "translate":
        from .translation import fill
        result = fill(store, user, ids(d.get("ids")), d.get("force") is True)
        label = "机器翻译" if "translated" in result else "译文缓存检查"
        ReviewEvent.objects.create(store=store, actor=user, kind="translation", action=label,
                                   status="skipped" if result["unavailable"] else "success", data=result)
        return result
    if action == "mapping":
        return map_variant(store, user, d)
    if action == "copy":
        from .configuration import copy_sections
        return copy_sections(store, user, d)
    if action == "history":
        start, end = window(d)
        today = timezone.now().astimezone(BJ).date()
        if not start or not end or start.date() < today-timedelta(days=6) or end.date() > today+timedelta(days=1):
            raise ValidationError("补同步仅支持最近七个北京时间自然日")
        cfg, _ = ReviewSettings.objects.get_or_create(store=store, defaults={"editor": user})
        return submit_sync(cfg, user, window=(start, end), retry=d.get("retry"))
    if action == "assign":
        items = sz.ListField(child=sz.DictField(), allow_empty=False, max_length=30).run_validation(d.get("items"))
        owner = number(d.get("owner"))
        if not eligible(store, owner):
            raise ValidationError("负责人无效或已失去权限")
        keys = [number(i.get("id")) for i in items]
        if ProductReview.objects.filter(store=store, pk__in=keys).count() != len(keys):
            raise PermissionDenied()
        results = []
        for item, pk in zip(items, keys):
            try:
                with transaction.atomic():
                    row = get_object_or_404(ProductReview.objects.select_for_update(), store=store, pk=pk)
                    issue = transition(row, user, "assign", version.run_validation(item.get("version")), owner)
                    results.append(dict(id=pk, state=issue.state))
            except ValidationError:
                results.append(dict(id=pk, reason="状态或版本变化，请刷新后单独核对"))
        return dict(rows=results)
    if action == "follow":
        with transaction.atomic():
            row = get_object_or_404(ProductReview.objects.select_for_update(), store=store, pk=number(d.get("id")))
            note = sz.CharField(max_length=2000, allow_blank=True).run_validation(d.get("note", ""))
            owner = number(d["owner"]) if d.get("owner") else None
            issue = transition(row, user, d.get("operation"), version.run_validation(d.get("version")), owner, note,
                               after_id=number(d["after_id"]) if d.get("after_id") else None,
                               previous_topics=d.get("previous_topics"),
                               labels=sz.ListField(child=sz.CharField(max_length=30), max_length=30).run_validation(
                                   d.get("topics", [])))
            return dict(version=issue.version, state=issue.state) if issue else dict(version=0, state="saved")
    if action == "preview":
        selected = ids(d.get("ids"))
        if len(selected) > 30:
            raise ValidationError("单次预览最多 30 条")
        rows = ProductReview.objects.filter(store=store, pk__in=selected).select_related("attempt")
        if len(rows) != len(set(selected)):
            raise PermissionDenied()
        cfg = getattr(store, "reviewsettings", None) or ReviewSettings(store=store)
        try:
            auth = client_for(store).authorization
        except ReviewUnavailable:
            auth = None
        defaults_version = ReviewDefaults.objects.filter(tenant=user.tenant).values_list("version", flat=True).first()
        previous = sz.DictField(child=sz.CharField(max_length=64)).run_validation(d.get("previous", {}))
        result = []
        for row in rows:
            trace = {}
            mode, content = decision(row, cfg, trace)
            reason = ""
            attempt = getattr(row, "attempt", None)
            if row.removed_at:
                reason = "平台已删除"
            elif row.replied or (attempt and attempt.status == "sent"):
                reason = "已回复"
            elif attempt:
                reason = "平台已拒绝，须人工核对" if attempt.status == "rejected" else "已有回执待核实，不可重发"
            elif row.replied is None:
                reason = "平台回复状态未知"
            elif mode in ("skip", "manual"):
                reason = trace.get("reason") or "需人工处理"
            if not reason and (not auth or auth.platform_store_id != row.shop or auth.platform != row.platform
                               or (auth.expires_at and auth.expires_at <= timezone.now())):
                reason = "授权无效或店铺绑定已变更"
            language = next((t["language"] for t in cfg.templates if t["name"] == trace.get("template")), "")
            delay = trace.get("delay_minutes", 0) if mode == "auto" else 0
            inputs = (user.pk, store.pk, defaults_version, row.pk, row.shop, row.stars, row.text, row.replied, cfg.updated,
                      getattr(getattr(store, "reviewpolicy", None), "version", 0), mode, content, language, delay)
            fingerprint = salted_hmac("review.preview", repr(inputs), algorithm="sha256").hexdigest()
            if previous and previous.get(str(row.pk)) != fingerprint:
                reason = "评价、规则或授权已变化，请重新预览"
            if row.imported_history and mode == "auto":
                reason = "历史导入不参与自动回复"
            result.append(dict(id=row.pk, reason=reason, language=language, content="" if reason else content,
                               mode=mode, delay_minutes=delay, fingerprint=fingerprint))
        return dict(rows=result, outbound=False)
    if action not in ("configure", "trial"):
        raise ValidationError("不支持此操作")
    alerts = valid(PolicyInput, d.get("alerts"))
    alerts.setdefault("weekly_time", alerts["report_time"])
    peers = set(alerts["cross_stores"])
    if peers and (store.pk in peers or len(peers) != len(alerts["cross_stores"]) or
                  stores(user, MANAGE).filter(pk__in=peers).exclude(platform__platform_type="tiktok").count() != len(peers)):
        raise PermissionDenied("请选择其他有管理权限的有效店铺")
    event_users = {pk for rule in alerts.get("event_rules", {}).values() for pk in rule["recipients"]}
    event_users.update(alerts.get("product_owners", {}).values())
    for pk in (event_users | {alerts["owner"], alerts["supervisor"], *alerts["recipients"]}) - {None}:
        if not eligible(store, pk):
            raise ValidationError("请选择有本店权限的有效员工")
    settings = valid(SettingsInput, d)
    sync_minutes = sz.ChoiceField(choices=[5, 10, 15], allow_null=True).run_validation(d.get("sync_minutes"))
    interval = sz.ChoiceField(choices=[1, 3, 24]).run_validation(d.get("interval"))
    hour = sz.IntegerField(min_value=0, max_value=23).run_validation(d.get("hour"))
    if action == "configure" and d.get("mode") in ("defaults", "restore"):
        return apply_sections(store, user, dict(**settings, alerts=alerts, interval=interval, hour=hour,
            sync_minutes=sync_minutes, version=version.run_validation(d.get("version")),
            **({"delivery": d.get("delivery")} if d.get("update_delivery") is True else {})), d["mode"],
            sz.ListField(child=sz.ChoiceField(choices=list(FIELDS))).run_validation(d.get("sections")),
            version.run_validation(d.get("defaults_version")))
    if action == "trial":
        stars = sz.IntegerField(min_value=1, max_value=5).run_validation(d.get("stars"))
        text = sz.CharField(max_length=3000, allow_blank=True).run_validation(d.get("text", ""))
        level, reasons = risk(stars, text, alerts)
        store.reviewpolicy = ReviewPolicy(alerts=alerts)
        row = ProductReview(store=store, platform=store.platform.platform_type, stars=stars, text=text, replied=False)
        row.posted = timezone.now()
        trace = {}
        mode, suggestion = decision(row, ReviewSettings(store=store, enabled_since=row.posted, **settings), trace)
        if mode == "manual":
            trace.setdefault("reason", "命中风险预警" if level else "无适用的启用模板或规则")
        owner = default_owner(store, alerts)
        clock = None
        if level:
            start = (sz.DateTimeField(default_timezone=BJ).run_validation(d["trial_start"]) if d.get("trial_start")
                     else row.posted.astimezone(BJ))
            duration = timedelta(hours=limit_hours(alerts, level, reasons))
            calendar = alerts.get("calendar")
            due = advance(start, duration, calendar)
            clock = dict(start=start.isoformat(), due=due.isoformat(),
                         warning=advance(start, duration * (alerts["threshold"]/100), calendar).isoformat(),
                         escalation=advance(due, timedelta(hours=alerts["escalation_hours"]), calendar).isoformat())
        batch = trial_batch(store, settings)
        return dict(level=level, reasons=reasons, mode=mode, suggestion=suggestion, trace=trace, outbound=False,
                    batch=batch, clock=clock,
                    trial_proof=trial_proof(user, store, d.get("version"), settings, alerts) if mode == "auto" or batch["hits"] else None,
                    hours=limit_hours(alerts, level, reasons) if level else None,
                    owner=(owner.full_name or owner.username) if owner else "",
                    routes=routes(store, alerts, owner and owner.pk, "首次预警",
                                  bool(severe_reasons(alerts, reasons))) if level else [])
    with transaction.atomic():
        cfg, _ = ReviewSettings.objects.select_for_update().get_or_create(store=store, defaults={"editor": user})
        policy, created = ReviewPolicy.objects.select_for_update().get_or_create(store=store, defaults={"editor": user})
        store.reviewpolicy = policy
        store.reviewsettings = cfg
        old = config_data(store)
        candidate = dict(**settings, alerts=alerts, interval=interval, hour=hour, sync_minutes=sync_minutes)
        overrides = set(policy.overrides if policy.overrides is not None else ([] if created else FIELDS))
        overrides.update(key for key in FIELDS if snapshot(old,key) != snapshot(candidate,key))
        policy.overrides = sorted(overrides)
        if set(policy.alerts.get("cross_stores", [])) - set(stores(user, MANAGE).values_list("pk", flat=True)):
            raise PermissionDenied("跨店监控范围已变化，请由具备完整权限的管理员调整")
        if policy.version != version.run_validation(d.get("version")):
            raise ValidationError("配置已更新，请重新加载")
        if "delivery" in d:
            current = ReviewDefaults.objects.filter(tenant=user.tenant).values_list("version", flat=True).first() or 0
            if current != version.run_validation(d.get("defaults_version")):
                raise ValidationError("全局配置已更新，请重新加载")
            delivery.change(policy, d["delivery"], store, user)
        require_trial(user, store, policy, cfg, settings, alerts, d.get("trial_proof"))
        if settings["auto_enabled"] and not cfg.auto_enabled:
            cfg.enabled_since = timezone.now()
        changes = [key for key, value in settings.items() if getattr(cfg, key) != value]
        for key, value in settings.items():
            setattr(cfg, key, value)
        cfg.editor = user
        cfg.save()
        for key, value in dict(alerts=alerts, interval=interval, hour=hour, sync_minutes=sync_minutes).items():
            if getattr(policy, key) != value:
                changes.append(key)
            setattr(policy, key, value)
        if not alerts["enabled"] or set(old["alerts"].get("cross_stores", [])) != peers:
            finish_cross(ReviewEvent.objects.filter(store=store, kind="cross_alert", finished__isnull=True),
                         timezone.now(), "预警关闭或跨店范围变更")
        policy.editor = user
        policy.version += 1
        policy.save()
        ReviewEvent.objects.create(store=store, actor=user, kind="config", action="保存配置", status="saved",
                                   data=dict(version=policy.version, changed=changes, diff=config_diff(old, candidate)))
        return dict(version=policy.version)
