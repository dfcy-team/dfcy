"""Read-time reports. Scheduled markers contain no message or executable payload."""
from datetime import timedelta

from django.db.models import Avg, Count, Min, Q
from rest_framework.exceptions import PermissionDenied, ValidationError

from .delivery import activation
from .models import ProductReview, ReviewDefaults, ReviewEvent, ReviewPolicy
from .worktime import BJ, elapsed


def bounds(now, period):
    today = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "weekly":
        end = today - timedelta(days=today.weekday())
        return end - timedelta(days=7), end
    if period != "daily":
        raise ValidationError("无效报告周期")
    return today - timedelta(days=1), today


def mark_reports(now):
    from .alerts import eligible
    from .service import MANAGE, stores
    local = now.astimezone(BJ)
    for policy in ReviewPolicy.objects.filter(alerts__reports_enabled=True).select_related("store").iterator():
        cfg = policy.alerts
        daily = cfg.get("report_time", "09:00")
        periods = []
        if local.strftime("%H:%M") == daily:
            periods.append("daily")
        if local.isoweekday() == cfg.get("weekly_day", 1) and local.strftime("%H:%M") == cfg.get("weekly_time", daily):
            periods.append("weekly")
        if not periods or not eligible(policy.store, policy.editor_id):
            continue
        defaults = ReviewDefaults.objects.filter(tenant_id=policy.store.tenant_id).first()
        for kind in periods:
            channels = cfg.get("channel_rules", {}).get("日报" if kind=="daily" else "周报", cfg.get("channels", []))
            start, end = bounds(now, kind)
            for scope in cfg.get("report_scopes", ["store"]):
                if scope == "store":
                    users = [policy.editor_id]
                elif scope == "company":
                    users = [cfg.get("supervisor") or policy.store.leader_id]
                else:
                    users = [cfg.get("owner") or policy.store.operator_id, *cfg.get("recipients", [])]
                    users.extend(cfg.get("product_owners", {}).values())
                for pk in set(users) - {None}:
                    actor = eligible(policy.store, pk)
                    if not actor:
                        continue
                    target = str(policy.store_id) if scope == "store" else f"{scope}:{actor.pk}"
                    key = f"report:{target}:{kind}:{start.date()}"
                    if ReviewEvent.objects.filter(unique_key=key).exists():
                        continue
                    qs = ProductReview.objects.filter(removed_at=None, posted__gte=start, posted__lt=end).exclude(imported_history=True)
                    if scope == "store":
                        qs = qs.filter(store_id=policy.store_id)
                    else:
                        qs = qs.filter(store__in=stores(actor, MANAGE))
                    if scope == "owner":
                        qs = qs.filter(issue__owner=actor)
                    total = qs.count()
                    policies = [policy] if scope == "store" else [
                        getattr(shop, "reviewpolicy", None) for shop in
                        stores(actor, MANAGE).exclude(platform__platform_type="tiktok").select_related("reviewpolicy")]
                    in_window = bool(total and policies and all(
                        (cutoff := activation(defaults, p, kind)) and start >= cutoff for p in policies))
                    event, created = ReviewEvent.objects.get_or_create(unique_key=key, defaults=dict(
                        store_id=policy.store_id, actor=actor, kind="report", action="日报" if kind=="daily" else "周报",
                        status="preview" if total else "skipped", data=dict(scope=scope, total=total, channels=channels, in_window=in_window,
                            store_ids=[policy.store_id] if scope == "store" else sorted(
                                stores(actor, MANAGE).exclude(platform__platform_type="tiktok").values_list("pk", flat=True)),
                            start=start.date().isoformat(), end=(end.date()-timedelta(days=1)).isoformat())))
                    if created and "feishu" in channels:
                        from .notifications import on_new_event
                        on_new_event(event, kind, [actor.pk])


def report(qs, params, now, user, selected, managed):
    from .workspace import classified, stats, totals, priority, number, page, topic_groups, topic_filter
    scope = params.get("scope", "company")
    if scope == "store" and len(selected) != 1:
        raise ValidationError("店铺报告请选择一家店铺")
    employees = []
    if scope == "owner":
        from .alerts import eligible
        from apps.masterdata.models import StoreMaster
        shops = StoreMaster.objects.filter(pk__in=managed, tenant_id=user.tenant_id).select_related("reviewpolicy")
        supervised = {}
        for shop in shops:
            policy = getattr(shop, "reviewpolicy", None)
            supervisor = policy and policy.alerts.get("supervisor")
            if (supervisor or shop.leader_id) == user.pk:
                supervised[shop.pk] = shop
        members = {}
        for shop_id, pk in qs.filter(store_id__in=supervised, issue__owner__isnull=False).order_by().values_list(
                "store_id", "issue__owner_id").distinct():
            if pk == user.pk:
                continue
            person = eligible(supervised[shop_id], pk)
            if person:
                if pk not in members:
                    employees.append(dict(id=pk, name=person.full_name or person.username))
                members.setdefault(pk, set()).add(shop_id)
        employee = number(params.get("employee") or user.pk)
        if employee != user.pk and employee not in members:
            raise PermissionDenied()
        qs = qs.filter(issue__owner_id=employee, store_id__in=managed if employee == user.pk else members[employee])
    elif scope not in ("company", "store"):
        raise ValidationError("无效报告范围")
    start, end = bounds(now, params.get("period", "daily"))
    span = dict(start=start.date().isoformat(), end=(end.date()-timedelta(days=1)).isoformat())
    qs = classified(qs, selected).order_by()
    current = qs.filter(posted__gte=start, posted__lt=end)
    drill = params.get("drill")
    if drill:
        if params.get("report_start") and params["report_start"] != span["start"]:
            raise ValidationError("报告周期已变化，请重新计算")
        if drill in ("open", "late"):
            sample = priority(qs).exclude(stage="resolved")
            if drill == "late":
                sample = sample.filter(deadline__lte=now)
        elif drill == "store_low":
            sample = current.filter(store_id=number(params.get("store_id")), sentiment="low")
        elif drill in ("product", "incident"):
            source = current if drill == "product" else priority(qs).exclude(stage="resolved")
            sample = source.filter(store_id=number(params.get("store_id")), product=params.get("product"))
        elif drill == "topic":
            sample = current.filter(topic_filter(params.get("topic"), topic_groups(current)))
        elif drill in ("stars", "store_id", "platform", "total"):
            value = number(params.get(drill)) if drill in ("store_id", "stars") else params.get(drill)
            sample = current if drill == "total" else current.filter(**{drill: value})
        else:
            raise ValidationError("无效报告明细")
        return page(sample.order_by("-posted", "-pk").values("id", "store__code", "stars", "posted", "product"),
                    params, lambda rows: rows)
    summary = stats(qs, dict(**span, overview="1"), now)
    summary["employees"] = employees
    summary["platforms"] = list(current.values("platform").annotate(total=Count("pk")).order_by("platform"))
    active = priority(qs).exclude(stage="resolved")
    pending = {(r["store_id"], r["product"]):r["n"] for r in active.values("store_id", "product").annotate(n=Count("pk"))}
    if scope == "owner" and summary["abnormal"]:
        keys = {item["product"] for item in summary["abnormal"]}
        assigned = set(qs.filter(product__in=keys).values_list("store_id", "product").distinct())
        summary["abnormal"] = [item for item in summary["abnormal"]
                               if (item["store_id"], item["product"]) in assigned]
    for item in summary["abnormal"]:
        item["pending"] = pending.get((item["store_id"], item["product"]), 0)
    previous = qs.filter(posted__gte=start-(end-start), posted__lt=start)
    summary.update(**span, prior_start=(start-(end-start)).date(), prior_end=start.date()-timedelta(days=1), as_of=now, silent=not summary["total"], previous=previous.aggregate(**totals()),
                   distribution={str(n): count for n, count in current.values_list("stars").annotate(n=Count("pk"))})
    fields = ("store_id", "product")
    old = {(r["store_id"],r["product"]):r for r in previous.filter(stars__range=(1, 5)).values(*fields).annotate(n=Count("pk"),avg=Avg("stars"))}
    products = list(current.values(*fields,"store__code").annotate(**totals()).order_by("-low","store_id","product"))
    declines = []
    for product in products:
        before = old.get((product["store_id"],product["product"]))
        if before and product["avg"] is not None and before["avg"] > product["avg"]:
            declines.append(dict(**product, prior=before["avg"], prior_n=before["n"], drop=before["avg"]-product["avg"]))
    summary["top_low"] = [p for p in products if p["low"]][:10]
    summary["declines"] = sorted(declines, key=lambda p: -p["drop"])[:10]
    oldest = priority(qs).exclude(stage="resolved").filter(deadline__lte=now).aggregate(d=Min("deadline"))["d"]
    summary["oldest_minutes"] = int((now-oldest).total_seconds()/60) if oldest else None
    owners = qs.filter(store_id__in=managed, issue__isnull=False).filter(
        ~Q(issue__state="resolved") | Q(issue__resolved__gte=start, issue__resolved__lt=end))
    summary["owners"] = owner_stats(owners, now)
    return summary


def owner_stats(owners, now):
    by_owner = {}
    for pk, name, state, started, resolved, calendar, due in owners.values_list(
            "issue__owner_id", "issue__owner__full_name", "issue__state", "issue__started",
            "issue__resolved", "issue__snapshot__calendar", "issue__due").iterator(chunk_size=500):
        row = by_owner.setdefault(pk, dict(issue__owner_id=pk, issue__owner__full_name=name,
                                          done=0, active=0, late=0, seconds=0))
        if state == "resolved":
            row["done"] += 1
            row["seconds"] += elapsed(started, resolved, calendar).total_seconds()
        else:
            row["active"] += 1
            row["late"] += int(due <= now)
    for row in by_owner.values():
        seconds = row.pop("seconds")
        row["minutes"] = round(seconds / (60 * row["done"])) if row["done"] else None
    return list(by_owner.values())
