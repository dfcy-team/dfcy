"""Local product anomaly previews, never a delivery queue."""
from collections import Counter, defaultdict
from datetime import timedelta
from fractions import Fraction

from django.db import transaction

from .delivery import activation
from .notifications import on_new_event
from .models import ProductReview, ReviewDefaults, ReviewEvent, ReviewPolicy
from .rules import _normalize
from .worktime import BJ

EVENTS = ("新增差评", "严重投诉", "集中差评", "持续差评", "差评率异常", "低评分", "评分下降", "同类投诉")
LIMITS = dict(burst=3, sustained=5, samples=10, percent=10, score=4.5, drop=0.3, topic=3,
              burst_hours=24, sustained_days=7, rate_days=7, topic_days=7, drop_days=7)
TOPICS = {"破损": ("破损", "broken", "damaged"), "包装": ("包装", "packaging"),
          "质量": ("质量", "defective", "poor quality"), "错发": ("错发", "wrong item"),
          "缺件": ("缺件", "missing parts"), "物流": ("物流", "late delivery")}


def topics(text, policy, corrected=None, *, negative=False):
    if corrected is not None:
        return set(corrected.strip().splitlines())
    value = _normalize(text or "")
    rules = policy.get("topic_rules", TOPICS)
    labels = {key for key, terms in rules.items() if any(_normalize(term) in value for term in terms)}
    fallback = "其他" if (text or "").strip() else "无内容差评"
    if negative and not labels and rules.get(fallback) == []:
        labels.add(fallback)
    return labels


def windows(now, policy):
    cfg = {**LIMITS, **policy.get("product_limits", {})}
    tomorrow = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return {"集中差评": now - timedelta(hours=cfg["burst_hours"]),
            "持续差评": tomorrow - timedelta(days=cfg["sustained_days"]),
            "差评率异常": tomorrow - timedelta(days=cfg["rate_days"]),
            "同类投诉": tomorrow - timedelta(days=cfg["topic_days"]),
            "本期": tomorrow - timedelta(days=cfg["drop_days"]),
            "评分下降": tomorrow - timedelta(days=2 * cfg["drop_days"])}


class SampleCounts:
    """Retain only counters and trigger evidence, never entire review objects."""

    def __init__(self):
        self.total = self.points = self.recent = self.recent_points = 0
        self.previous = self.previous_points = self.low = self.burst = 0
        self.rate_total = self.rate_low = 0
        self.topics = Counter()
        self.members = defaultdict(list)

    def add(self, now, start, source, posted, stars, text, correction=None, pk=None):
        if posted > now or not 1 <= stars <= 5:
            return
        def remember(key):
            if pk:
                self.members[key].append((pk, stars))

        self.total += 1
        self.points += stars
        remember("低评分")
        low = stars in source["stars"]
        if low and posted > start["集中差评"]:
            self.burst += 1
            remember("集中差评")
        if low and posted >= start["持续差评"]:
            self.low += 1
            remember("持续差评")
        if posted >= start["差评率异常"]:
            self.rate_total += 1
            self.rate_low += low
            remember("差评率异常")
        if posted >= start["同类投诉"]:
            for tag in topics(text, source, correction):
                self.topics[tag] += 1
                remember(("同类投诉", tag))
        if posted >= start["评分下降"]:
            remember("评分下降")
            if posted >= start["本期"]:
                self.recent += 1
                self.recent_points += stars
            else:
                self.previous += 1
                self.previous_points += stars


def snapshot(samples, name, topic, settings, now):
    periods = windows(now, settings)
    start = periods.get(name)
    members = samples.members[(name, topic) if name == "同类投诉" else name]
    return dict(members=members, rule=dict(limits={**LIMITS, **settings.get("product_limits", {})},
                start=start.isoformat() if start else None, end=now.isoformat(),
                current_start=periods["本期"].isoformat() if name == "评分下降" else None,
                source="有效评价加权" if name in ("低评分", "评分下降") else "有效评价，排除历史补录"))


def evaluate(samples, now, policy):
    start = windows(now, policy)
    counts = SampleCounts()
    for sample in samples:
        counts.add(now, start, policy, *sample)
    return anomalies(counts, policy)


def anomalies(samples, policy, official=None):
    limits = {**LIMITS, **policy.get("product_limits", {})}
    total, points, low, burst = samples.total, samples.points, samples.low, samples.burst
    recent, recent_points = samples.recent, samples.recent_points
    previous, previous_points = samples.previous, samples.previous_points
    hits = {}
    if burst >= limits["burst"]:
        hits["集中差评", ""] = dict(count=burst)
    if low >= limits["sustained"]:
        hits["持续差评", ""] = dict(count=low)
    if samples.rate_total >= limits["samples"] and 100 * samples.rate_low > limits["percent"] * samples.rate_total:
        hits["差评率异常", ""] = dict(count=samples.rate_low, samples=samples.rate_total)
    if official and official.data["value"] is not None:
        if official.data["value"] < limits["score"]:
            hits["低评分", ""] = dict(official=official.data["value"], source="平台官方累计",
                                     collected=official.created.isoformat())
    elif total and Fraction(points, total) < Fraction(str(limits["score"])):
        hits["低评分", ""] = dict(points=points, samples=total, source="有效评价加权")
    if recent and previous:
        delta = Fraction(previous_points, previous) - Fraction(recent_points, recent)
        if delta >= Fraction(str(limits["drop"])):
            hits["评分下降", ""] = dict(drop=float(delta), samples=recent, previous=previous,
                                       points=recent_points, previous_points=previous_points)
    for name, count in samples.topics.items():
        if count >= limits["topic"]:
            hits["同类投诉", name] = dict(count=count)
    return {key: value for key, value in hits.items()
            if policy.get("event_rules", {}).get(key[0], {}).get("enabled", True)}


def signature(cfg):
    return ({**LIMITS, **cfg.get("product_limits", {})}, cfg.get("event_rules", {}),
            cfg.get("product_owners", {}), cfg.get("channel_rules", {}), sorted(cfg["channels"]), cfg["owner"], cfg["supervisor"], sorted(cfg["recipients"]))


def cross_store_preview(scope, now):
    from .alerts import DEFAULT
    scope = scope.filter(removed_at=None).exclude(imported_history=True)
    shops = set(scope.order_by().values_list("store_id", flat=True).distinct())
    if len(shops) < 2:
        return []
    from .service import MANAGE, stores
    configs = ReviewPolicy.objects.filter(store_id__in=shops).select_related("editor", "store").order_by("store_id")
    policies = {p.store_id: {**DEFAULT, **p.alerts} for p in configs}
    matched = [p for p in configs if set(policies[p.store_id]["cross_stores"]) == shops - {p.store_id}]
    rules = []
    if matched:
        if not all(policies.get(key, DEFAULT)["enabled"] for key in shops):
            return []
        for anchor in matched:
            cfg = policies[anchor.store_id]
            if any(signature(cfg) == signature(other) for _, other in rules):
                continue
            if stores(anchor.editor, MANAGE).filter(pk__in=shops).distinct().count() == len(shops):
                rules.append((anchor.store.code, cfg))
    else:
        rules.append(("试算", policies.get(min(shops), DEFAULT)))
    rows = scope.values_list("store_id", "posted", "stars", "text", "corrected_topics").iterator()
    previews = [(anchor, cfg, windows(now, cfg), SampleCounts()) for anchor, cfg in rules]
    for shop, *sample in rows:
        for _, _, start, counts in previews:
            counts.add(now, start, policies.get(shop, DEFAULT), *sample)
    return [dict(name=name, topic=topic, anchor=anchor, **evidence)
            for anchor, cfg, _, counts in previews for (name, topic), evidence in anomalies(counts, cfg).items()]


def after_activation(members, cutoffs):
    if not members or not cutoffs or not all(cutoffs):
        return False
    # Require the whole sample to belong to the current activation window.
    cutoff = max(cutoffs)
    return ProductReview.objects.filter(pk__in=[pk for pk, _ in members], imported_history=False,
        removed_at=None, posted__gt=cutoff, first_seen_at__gt=cutoff).count() == len(members)


@transaction.atomic
def refresh(store, changed, now, *, scheduled=False, from_sync=False):
    from .alerts import DEFAULT, routes
    policy = ReviewPolicy.objects.select_for_update().filter(store=store).first()
    if not policy or not policy.alerts.get("enabled"):
        return
    settings = {**DEFAULT, **policy.alerts}
    if scheduled:
        refresh_cross(policy, settings, now)
    defaults = ReviewDefaults.objects.filter(tenant_id=store.tenant_id).first()
    cutoff = activation(defaults, policy, "alert")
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
            samples = defaultdict(SampleCounts)
            starts = windows(now, settings)
            rows = ProductReview.objects.filter(
                store=store, product__in=keys[start:start + 100], removed_at=None
            ).exclude(imported_history=True).values_list(
                "product", "posted", "stars", "text", "corrected_topics", "pk")
            for product, *sample in rows.iterator():
                samples[product].add(now, starts, settings, *sample)
            ratings = {}
            for event in ReviewEvent.objects.filter(store=store, kind="rating",
                    data__product__in=list(samples)).order_by("-pk").iterator():
                ratings.setdefault(event.data["product"], event)
                if len(ratings) == len(samples):
                    break
            for product, reviews in samples.items():
                yield product, reviews, ratings.get(product)

    routing = {}
    for product, reviews, official in batches():
        for (name, topic), evidence in anomalies(reviews, settings, official).items():
            if existing.pop((product, name, topic), None) or product not in changed:
                continue
            rule = settings.get("event_rules", {}).get(name, {})
            owner = settings.get("product_owners", {}).get(product) or settings.get("owner")
            if (owner, name) not in routing:
                targets = dict(settings, recipients=rule.get("recipients", settings["recipients"]))
                routing[owner, name] = routes(store, targets, owner, name)
            facts = snapshot(reviews, name, topic, settings, now)
            if "official" in evidence:
                facts["members"] = []
                facts["rule"].update(source=evidence["source"], official=evidence["official"],
                                     collected=evidence["collected"])
            facts["in_window"] = after_activation(facts["members"], [cutoff])
            event = ReviewEvent.objects.create(store=store, kind="product_alert", action=name, status="preview",
                data=dict(product=product, topic=topic, version=policy.version, routes=routing[owner, name],
                          **facts, **evidence))
            on_new_event(event, "alert", [r["id"] for r in event.data["routes"] if r["channel"] == "feishu"])
    if existing:
        for event in existing.values():
            event.finished = now
            event.data["recovery"] = ("事件规则已关闭" if not settings.get("event_rules", {}).get(
                event.action, {}).get("enabled", True) else "按当前窗口和阈值复算已不命中")
        ReviewEvent.objects.bulk_update(list(existing.values()), ["finished", "data"], batch_size=50)
    if not from_sync:
        ReviewPolicy.objects.filter(pk=policy.pk).update(product_checked_at=max(checked, now) if checked else now)


def finish_cross(events, now, reason):
    for event in events:
        event.finished = now
        event.data["recovery"] = reason
    ReviewEvent.objects.bulk_update(events, ["finished", "data"], batch_size=50)


def refresh_cross(policy, settings, now):
    """Run under the anchor policy lock. Never place aggregate data in single-store logs."""
    from apps.products.models import ProductSKU
    from .alerts import DEFAULT, eligible, routes
    from .service import MANAGE, stores
    from .workspace import mapped_products
    active = ReviewEvent.objects.filter(store=policy.store, kind="cross_alert", finished__isnull=True)
    peers = set(settings["cross_stores"])
    if not peers:
        finish_cross(active, now, "跨店监控已关闭")
        return
    ids = peers | {policy.store_id}
    shops = stores(policy.editor, MANAGE).filter(tenant_id=policy.store.tenant_id, pk__in=ids).exclude(
        platform__platform_type="tiktok").in_bulk()
    configs = ReviewPolicy.objects.filter(store_id__in=ids, alerts__enabled=True).select_related("editor")
    policies = {p.store_id: {**DEFAULT, **p.alerts} for p in configs}
    if set(shops) != ids or set(policies) != ids:
        finish_cross(active, now, "监控范围授权失效或成员店未启用预警")
        return
    # Equivalent reciprocal rules share the lowest authorized anchor, independent of scan order.
    for candidate in configs:
        if candidate.store_id >= policy.store_id:
            continue
        other = policies[candidate.store_id]
        if (set(other["cross_stores"]) == ids - {candidate.store_id}
                and signature(other) == signature(settings)
                and stores(candidate.editor, MANAGE).filter(pk__in=ids).distinct().count() == len(ids)):
            finish_cross(active, now, "由同范围相同规则的监控店统一记录")
            return
    scope = ProductReview.objects.filter(store_id__in=ids, removed_at=None).exclude(imported_history=True)
    mapping = mapped_products(scope)
    skus = dict(ProductSKU.objects.filter(pk__in=mapping.values(), tenant_id=policy.store.tenant_id)
                .values_list("pk", "spu_id"))
    groups = defaultdict(SampleCounts)
    starts = windows(now, settings)
    members = defaultdict(set)
    rows = scope.values_list("store_id", "product", "sku", "posted", "stars", "text", "corrected_topics", "pk")
    for shop, product, sku, *sample in rows.iterator():
        spu = skus.get(mapping.get((shop, product, sku)))
        if spu:
            groups[spu].add(now, starts, policies[shop], *sample)
            members[spu].add(shop)
    defaults = ReviewDefaults.objects.filter(tenant_id=policy.store.tenant_id).first()
    cutoffs = [activation(defaults, p, "alert") for p in configs]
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
        for (name, topic), evidence in anomalies(samples, settings).items():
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
                if previous.data.get("routes") != data["routes"]:
                    previous.data["routes"] = data["routes"]
                    previous.save(update_fields=["data"])
            else:
                data.update(snapshot(samples, name, topic, settings, now))
                data["in_window"] = after_activation(data["members"], cutoffs)
                event = ReviewEvent.objects.create(store=policy.store, kind="cross_alert", action=name,
                                                   status="preview", data=data)
                on_new_event(event, "alert", [r["id"] for r in data["routes"] if r["channel"] == "feishu"])
    if existing:
        finish_cross(list(existing.values()), now, "按当前商品归集、窗口和规则复算已不命中")
