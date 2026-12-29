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
    shops = set(scope.order_by().values_list("store_id", flat=True).distinct())
    if len(shops) < 2:
        return []
    policies = {p.store_id: {**DEFAULT, **p.alerts} for p in ReviewPolicy.objects.filter(store_id__in=shops)}
    rows = scope.values_list("store_id", "posted", "stars", "text", "corrected_topics").iterator()
    samples = ((*sample, policies.get(store, DEFAULT)) for store, *sample in rows)
    return [dict(name=name, topic=topic, **evidence)
            for (name, topic), evidence in evaluate(samples, now, DEFAULT).items()]


@transaction.atomic
def refresh(store, changed, now, *, scheduled=False, from_sync=False):
    from .alerts import DEFAULT, routes
    policy = ReviewPolicy.objects.select_for_update().filter(store=store).first()
    if not policy or not policy.alerts.get("enabled"):
        return
    settings = {**DEFAULT, **policy.alerts}
    active = ReviewEvent.objects.filter(store=store, kind="product_alert", finished__isnull=True)
    existing = {(e.data["product"], e.action, e.data["topic"]): e for e in active}
    changed = set(changed)
    checked = policy.product_checked_at
    if scheduled or not checked or policy.updated > checked or checked.astimezone(BJ).date() != now.astimezone(BJ).date():
        # Revisit dormant products on window rollover or rule change, never import-only history.
        changed.update(ProductReview.objects.filter(store=store, imported_history=False)
                       .values_list("product", flat=True).distinct())
    products = (changed | {key[0] for key in existing}) - {""}
    def batches():
        keys = sorted(products)
        for start in range(0, len(keys), 100):
            samples = defaultdict(list)
            rows = ProductReview.objects.filter(store=store, product__in=keys[start:start + 100]).values_list(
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
