"""Local product anomaly previews, never a delivery queue."""
from collections import Counter, defaultdict
from datetime import timedelta
from fractions import Fraction

from django.db import transaction

from .models import ProductReview, ReviewEvent, ReviewPolicy
from .rules import _normalize
from .worktime import BJ

EVENTS = ("新增差评", "严重投诉", "集中差评", "持续差评", "差评率异常", "低评分", "评分下降", "同类投诉")
LIMITS = dict(burst=3, sustained=5, samples=10, percent=10, score=4.5, drop=0.3, topic=3)
TOPICS = {"破损": ("破损", "broken", "damaged"), "包装": ("包装", "packaging"),
          "质量": ("质量", "defective", "poor quality"), "错发": ("错发", "wrong item"),
          "缺件": ("缺件", "missing parts"), "物流": ("物流", "late delivery")}


def topics(text, policy, corrected=None):
    if corrected is not None:
        return set(corrected.strip().splitlines())
    value = _normalize(text or "")
    return {key for key, terms in policy.get("topic_rules", TOPICS).items() if any(_normalize(term) in value for term in terms)}


def evaluate(samples, now, policy):
    limits = {**LIMITS, **policy.get("product_limits", {})}
    start = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    total = points = recent = recent_points = previous = previous_points = low = burst = 0
    counts = Counter()
    for posted, stars, text, *correction in samples:
        source = correction.pop() if len(correction) == 2 else policy
        if posted > now or not 1 <= stars <= 5:
            continue
        total += 1
        points += stars
        if posted >= start:
            recent += 1
            recent_points += stars
            counts.update(topics(text, source, *correction))
            if stars in source["stars"]:
                low += 1
                burst += posted > now - timedelta(hours=24)
        elif posted >= start - timedelta(days=7):
            previous += 1
            previous_points += stars
    hits = {}
    if burst >= limits["burst"]:
        hits["集中差评", ""] = dict(count=burst)
    if low >= limits["sustained"]:
        hits["持续差评", ""] = dict(count=low)
    if recent >= limits["samples"] and 100 * low > limits["percent"] * recent:
        hits["差评率异常", ""] = dict(count=low, samples=recent)
    if total and Fraction(points, total) < Fraction(str(limits["score"])):
        hits["低评分", ""] = dict(points=points, samples=total, source="有效评价加权")
    if recent and previous:
        delta = Fraction(previous_points, previous) - Fraction(recent_points, recent)
        if delta >= Fraction(str(limits["drop"])):
            hits["评分下降", ""] = dict(drop=float(delta), samples=recent, previous=previous)
    for name, count in counts.items():
        if count >= limits["topic"]:
            hits["同类投诉", name] = dict(count=count)
    return {key: value for key, value in hits.items()
            if policy.get("event_rules", {}).get(key[0], {}).get("enabled", True)}


def cross_store_preview(scope, now):
    from .alerts import DEFAULT
    scope = scope.filter(removed_at=None).exclude(imported_history=True)
    shops = set(scope.order_by().values_list("store_id", flat=True).distinct())
    if len(shops) < 2:
        return []
    policies = {p.store_id: {**DEFAULT, **p.alerts} for p in ReviewPolicy.objects.filter(store_id__in=shops)}
    rows = scope.values_list("store_id", "posted", "stars", "text", "corrected_topics").iterator()
    rules = next((policies[key] for key in sorted(policies)
                  if set(policies[key].get("cross_stores", [])) == shops - {key}), policies.get(min(shops), DEFAULT))
    samples = ((*sample, policies.get(store, DEFAULT)) for store, *sample in rows)
    return [dict(name=name, topic=topic, **evidence)
            for (name, topic), evidence in evaluate(samples, now, rules).items()]


@transaction.atomic
def refresh(store, changed, now, *, scheduled=False, from_sync=False):
    from .alerts import DEFAULT, routes
    policy = ReviewPolicy.objects.select_for_update().filter(store=store).first()
    if not policy or not policy.alerts.get("enabled"):
        return
    settings = {**DEFAULT, **policy.alerts}
    if scheduled:
        refresh_cross(policy, settings, now)
    active = ReviewEvent.objects.filter(store=store, kind="product_alert", finished__isnull=True)
    existing = {(e.data["product"], e.action, e.data["topic"]): e for e in active}
    changed = set(changed)
    checked = policy.product_checked_at
    if scheduled or not checked or policy.updated > checked or checked.astimezone(BJ).date() != now.astimezone(BJ).date():
        # Revisit dormant products on window rollover or rule change, never import-only history.
        changed.update(ProductReview.objects.filter(store=store, imported_history=False, removed_at=None)
                       .values_list("product", flat=True).distinct())
    products = (changed | {key[0] for key in existing}) - {""}
    def batches():
        keys = sorted(products)
        for start in range(0, len(keys), 100):
            samples = defaultdict(list)
            rows = ProductReview.objects.filter(
                store=store, product__in=keys[start:start + 100], removed_at=None
            ).exclude(imported_history=True).values_list(
                "product", "posted", "stars", "text", "corrected_topics")
            for product, *sample in rows.iterator():
                samples[product].append(sample)
            yield from samples.items()

    routing = {}
    for product, reviews in batches():
        for (name, topic), evidence in evaluate(reviews, now, settings).items():
            if existing.pop((product, name, topic), None) or product not in changed:
                continue
            rule = settings.get("event_rules", {}).get(name, {})
            owner = settings.get("product_owners", {}).get(product) or settings.get("owner")
            if (owner, name) not in routing:
                targets = dict(settings, recipients=rule.get("recipients", settings["recipients"]))
                routing[owner, name] = routes(store, targets, owner, name)
            ReviewEvent.objects.create(store=store, kind="product_alert", action=name, status="preview",
                data=dict(product=product, topic=topic, version=policy.version, routes=routing[owner, name], **evidence))
    if existing:
        active.filter(pk__in=[event.pk for event in existing.values()]).update(finished=now)
    if not from_sync:
        ReviewPolicy.objects.filter(pk=policy.pk).update(product_checked_at=max(checked, now) if checked else now)


def refresh_cross(policy, settings, now):
    """Run under the anchor policy lock. Never place aggregate data in single-store logs."""
    from apps.products.models import ProductSKU
    from .alerts import DEFAULT, eligible, routes
    from .service import MANAGE, stores
    from .workspace import mapped_products
    active = ReviewEvent.objects.filter(store=policy.store, kind="cross_alert", finished__isnull=True)
    peers = set(settings["cross_stores"])
    if not peers:
        active.update(finished=now)
        return
    ids = peers | {policy.store_id}
    shops = stores(policy.editor, MANAGE).filter(tenant_id=policy.store.tenant_id, pk__in=ids).exclude(
        platform__platform_type="tiktok").in_bulk()
    configs = ReviewPolicy.objects.filter(store_id__in=ids, alerts__enabled=True).select_related("editor")
    policies = {p.store_id: {**DEFAULT, **p.alerts} for p in configs}
    if set(shops) != ids or set(policies) != ids:
        active.update(finished=now)
        return
    # Equivalent reciprocal rules share the lowest authorized anchor, independent of scan order.
    def signature(cfg):
        return ({**LIMITS, **cfg.get("product_limits", {})}, cfg.get("event_rules", {}),
                cfg.get("product_owners", {}), cfg["owner"], cfg["supervisor"], sorted(cfg["recipients"]))

    for candidate in configs:
        if candidate.store_id >= policy.store_id:
            continue
        other = policies[candidate.store_id]
        if (set(other["cross_stores"]) == ids - {candidate.store_id}
                and signature(other) == signature(settings)
                and stores(candidate.editor, MANAGE).filter(pk__in=ids).distinct().count() == len(ids)):
            active.update(finished=now)
            return
    scope = ProductReview.objects.filter(store_id__in=ids, removed_at=None).exclude(imported_history=True)
    mapping = mapped_products(scope)
    skus = dict(ProductSKU.objects.filter(pk__in=mapping.values(), tenant_id=policy.store.tenant_id)
                .values_list("pk", "spu_id"))
    groups = defaultdict(list)
    members = defaultdict(set)
    rows = scope.values_list("store_id", "product", "sku", "posted", "stars", "text", "corrected_topics")
    for shop, product, sku, *sample in rows.iterator():
        spu = skus.get(mapping.get((shop, product, sku)))
        if spu:
            groups[spu].append((*sample, policies[shop]))
            members[spu].add(shop)
    existing = {(e.data["spu"], e.action, e.data["topic"]): e for e in active}
    allowed = {}

    def authorized(pk):
        if pk and pk not in allowed:
            allowed[pk] = all(eligible(shop, pk) for shop in shops.values())
        return pk if pk and allowed[pk] else None

    routing = {}
    for spu, samples in groups.items():
        if len(members[spu]) < 2:
            continue
        for (name, topic), evidence in evaluate(samples, now, settings).items():
            owner = authorized(settings.get("product_owners", {}).get(f"spu:{spu}") or settings["owner"])
            if (owner, name) not in routing:
                rule = settings.get("event_rules", {}).get(name, {})
                recipients = [pk for pk in rule.get("recipients", settings["recipients"]) if authorized(pk)]
                targets = dict(settings, supervisor=authorized(settings["supervisor"]) or authorized(policy.store.leader_id),
                               recipients=recipients)
                routing[owner, name] = routes(policy.store, targets, owner, name, fallback_leader=False)
            data = dict(spu=spu, stores=sorted(ids), topic=topic, version=policy.version,
                        routes=routing[owner, name], **evidence)
            previous = existing.pop((spu, name, topic), None)
            if previous:
                if previous.data != data:
                    previous.data = data
                    previous.save(update_fields=["data"])
            else:
                ReviewEvent.objects.create(store=policy.store, kind="cross_alert", action=name,
                                           status="preview", data=data)
    if existing:
        active.filter(pk__in=[e.pk for e in existing.values()]).update(finished=now)
