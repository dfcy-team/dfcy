"""Review follow-up and non-deliverable notification previews."""
import re
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.accounts.models import CustomUser
from apps.audit.models import NotificationMessage
from apps.integrations.feishu_delivery import active_user, card, REVIEW_PREVIEW
from apps.integrations.models import FeishuConfigRule, FeishuConnection, FeishuIdentity
from .models import ReviewCase, ReviewEvent, ReviewPolicy
from .rules import _normalize
from .product_alerts import EVENTS, LIMITS, TOPICS, topics
from .worktime import advance, elapsed

CHANNEL_EVENTS = (*EVENTS, "指派", "转交", "重开", "即将超时", "到期升级", "持续超时", "超时升级", "日报", "周报")
LEVELS = {1: "紧急", 2: "高优先", 3: "普通", 4: "关键词"}
DEFAULT = dict(recheck_hours=24, enabled=False, stars=[1, 2, 3], good=[4, 5], negative=[], severe=[], hours=[2, 4, 8, 8], severe_hours=1, calendar=None,
               auto_assign=False, owner=None, supervisor=None, recipients=[], channels=["internal"],
               cross_stores=[], reports_enabled=False, weekly_day=1, weekly_time="09:00", report_scopes=["store"], report_time="09:00", threshold=80, repeat=4, escalation_hours=24, product_limits=LIMITS, topic_rules=TOPICS)
SCENE = REVIEW_PREVIEW


def policy_for(store):
    try:
        policy = deepcopy({**DEFAULT, **store.reviewpolicy.alerts})
        policy["product_limits"] = {**LIMITS, **policy["product_limits"]}
        return policy
    except ReviewPolicy.DoesNotExist:
        return deepcopy(DEFAULT)


def severe_reasons(policy, reasons):
    return {r for r in reasons if r in policy["severe"] or r.startswith("严重投诉 · ")}


def risk(stars, text, policy, corrected=None):
    value = _normalize(text or "")
    hits = []
    if stars in policy["stars"]:
        hits.append((min(stars, 4), f"{stars} 星"))
    for group, rank in (("negative", 4), ("severe", 1)):
        for term in policy[group]:
            if _normalize(term) and _normalize(term) in value:
                hits.append((rank, term))
    if policy.get("topic_levels"):
        for label in sorted(topics(text, policy, corrected)):
            level = policy["topic_levels"].get(label)
            if level == "severe":
                hits.append((1, "严重投诉 · " + label))
            elif level == "normal":
                hits.append((4, "风险 · " + label))
    return min((n for n, _ in hits), default=None), list(dict.fromkeys(t for _, t in hits))


def eligible(store, pk):
    from .service import may_manage
    if not pk:
        return None
    user = CustomUser.objects.filter(pk=pk, tenant_id=store.tenant_id, is_active=True).first()
    if active_user(user) and may_manage(user, store.pk):
        return user


def default_owner(store, policy):
    if policy["auto_assign"]:
        return eligible(store, policy["owner"]) or eligible(store, store.operator_id)


def track(issue, action, actor=None, **data):
    return ReviewEvent.objects.create(store=issue.review.store, review=issue.review, kind="issue",
                                      cycle=issue.cycle, actor=actor, status=issue.state, action=action, data=data)


def warning_at(issue):
    calendar = issue.snapshot.get("calendar")
    duration = elapsed(issue.started, issue.due, calendar)
    return advance(issue.started, duration * (issue.snapshot["threshold"] / 100), calendar)


def phase(issue, now):
    if issue.state == "resolved":
        return "已解决", None
    if now < warning_at(issue):
        return "首次预警", warning_at(issue)
    if now < issue.due:
        return "即将超时", issue.due
    step = timedelta(hours=issue.snapshot["repeat"])
    calendar = issue.snapshot.get("calendar")
    overdue = elapsed(issue.due, now, calendar)
    n = overdue // step
    hours = issue.snapshot.get("escalation_hours", 24)
    escalation = timedelta(hours=hours)
    following = advance(issue.due, (n + 1) * step, calendar)
    if overdue < escalation:
        following = min(following, advance(issue.due, escalation, calendar))
    elif n * step <= escalation:
        return f"超时{hours}小时升级", following
    return (f"超时提醒 {n}" if n else "到期升级"), following


def routes(store, policy, owner_id, stage, severe=False, *, fallback_leader=True):
    event = stage
    if stage in ("首次预警", "严重投诉升级"):
        event = "严重投诉" if severe or stage == "严重投诉升级" else "新增差评"
    elif stage.startswith("超时提醒"):
        event = "持续超时"
    elif stage.endswith("小时升级"):
        event = "超时升级"
    channels = policy.get("channel_rules", {}).get(event, policy["channels"])
    ids = [owner_id, *policy["recipients"]] if stage not in ("转交", "指派") else [owner_id]
    escalation = ""
    if not eligible(store, owner_id):
        escalation = "无人负责或需重新指派"
    elif stage in EVENTS[2:]:
        escalation = stage
    elif stage == "到期升级" or stage.endswith("小时升级"):
        escalation = stage
    elif stage == "严重投诉升级" or (severe and stage == "首次预警"):
        escalation = "紧急风险"
    supervisor = None
    if escalation:
        supervisor = policy["supervisor"] if eligible(store, policy["supervisor"]) else (store.leader_id if fallback_leader else None)
        ids.append(supervisor)
    connection = FeishuConnection.objects.filter(tenant_id=store.tenant_id, enabled=True).exclude(
        app_id="").exclude(app_secret_ref="").exists()
    rules = FeishuConfigRule.objects.filter(tenant_id=store.tenant_id, kind="notification",
                                             enabled=True, config__scene=SCENE)
    targets = {pk for rule in rules for pk in rule.config.get("recipient_user_ids", [])}
    bound = set(FeishuIdentity.objects.filter(tenant_id=store.tenant_id, status="active",
                                             user_id__in=ids).exclude(open_id="").values_list("user_id", flat=True))
    result = []
    for pk in dict.fromkeys(i for i in ids if i):
        user = eligible(store, pk)
        for channel in channels:
            reason = "仅预览，禁止投递"
            if not user:
                reason = "员工停用或无店铺权限"
            elif not policy["enabled"]:
                reason = "通知关闭"
            elif channel == "feishu":
                if not connection:
                    reason = "应用连接未启用"
                elif pk not in bound:
                    reason = "未绑定飞书"
                elif pk not in targets:
                    reason = "未命中已启用的销售评论场景规则"
            roles = []
            if pk == owner_id:
                roles.append("当前负责人")
            if pk in policy["recipients"] and stage not in ("转交", "指派"):
                roles.append("指定接收人")
            if pk == supervisor:
                roles.append(f"主管 · {escalation}")
            role = " / ".join(roles)
            result.append(dict(channel=channel, role=role, name=(user.full_name or user.username) if user else "不可用",
                               id=pk if user else None, reason=reason))
    return result or [dict(id=None, name="无有效接收人", channel="—", reason="未配置接收人或渠道")]


def stage_routes(issue, stage):
    store = issue.review.store
    policy = policy_for(store)
    severe = bool(severe_reasons(issue.snapshot, issue.reasons))
    if stage in ("首次预警", "严重投诉升级"):
        event = "严重投诉" if severe or stage == "严重投诉升级" else "新增差评"
        rule = policy.get("event_rules", {}).get(event, {})
        if not rule.get("enabled", True):
            return []
        policy["recipients"] = rule.get("recipients", policy["recipients"])
    if issue.pk and issue.owner_id:
        previous = ReviewEvent.objects.filter(review=issue.review, cycle=issue.cycle, action="转交").values_list(
            "data__previous_owner", flat=True)
        excluded = set(previous) - {issue.owner_id}
        policy["recipients"] = [pk for pk in policy["recipients"] if pk not in excluded]
    return routes(store, policy, issue.owner_id, stage, severe)


def card_evidence(review, issue):
    return dict(site=review.store.country_code, reasons=[redact(str(r)) for r in issue.reasons],
                topics=sorted(redact(t) for t in topics(review.text, issue.snapshot, review.corrected_topics)))


def record_stage(issue, stage, number=0):
    if issue.historical or not issue.snapshot["enabled"] or issue.state == "resolved":
        return
    if issue.review.stars not in issue.snapshot["stars"] and issue.reasons == [f"{issue.review.stars} 星"]:
        return
    current = policy_for(issue.review.store)
    if not current["enabled"]:
        return
    if issue.review.stars not in current["stars"] and issue.reasons == [f"{issue.review.stars} 星"]:
        return
    routes = stage_routes(issue, stage)
    if not routes:
        return
    review = issue.review
    from .delivery import eligible_since
    channel = "timeout" if stage == "到期升级" or "超时" in stage else "alert"
    in_window = eligible_since(review.store, channel, review)
    snapshot = dict(**card_evidence(review, issue), stars=review.stars, platform=review.platform,
                    product=redact(review.product), sku=redact(review.sku), text=redact(review.text),
                    chinese=redact(translation(review)[0]), posted=review.posted.isoformat(),
                    due=issue.due.isoformat(), state=issue.state, stage=stage, generated=timezone.now().isoformat())
    for route in routes:
        key = f"alert:{issue.pk}:{issue.cycle}:{stage}:{number}:{route['channel']}:{route['id']}"
        event, created = ReviewEvent.objects.get_or_create(unique_key=key, defaults=dict(
            store=issue.review.store, review=issue.review, kind="alert", action=stage,
            cycle=issue.cycle, status="preview", data=dict(route, card=snapshot, delivery_channel=channel, in_window=in_window)))
        if created and route["channel"] == "feishu":
            from .notifications import on_new_event
            on_new_event(event, channel, [route["id"]])


def scan_due():
    now = timezone.now()
    for pk in ReviewCase.objects.filter(next_check__lte=now, review__removed_at=None).order_by("next_check").values_list("pk", flat=True)[:200]:
        with transaction.atomic():
            issue = ReviewCase.objects.select_for_update().select_related("review__store").filter(
                pk=pk, next_check__lte=now).first()
            if not issue:
                continue
            stage, issue.next_check = phase(issue, now)
            policy = policy_for(issue.review.store)
            if policy["enabled"]:
                record_stage(issue, stage)
            else:
                issue.next_check = None
            issue.save(update_fields=["next_check"])


def limit_hours(policy, level, reasons):
    if severe_reasons(policy, reasons):
        return policy.get("severe_hours", 1)
    return policy["hours"][level - 1]


def detect(review, policy, historical=False):
    level, reasons = risk(review.stars, review.text + "\n" + translation(review)[0], policy, review.corrected_topics)
    if not level:
        return
    issue = ReviewCase.objects.select_for_update().filter(review=review).first()
    if not issue and review.imported_history:
        return
    start = issue.started if issue else review.first_seen_at or review.posted
    snapshot = issue.snapshot if issue else policy
    hours = (limit_hours(snapshot, level, reasons) if review.first_seen_at
             else snapshot["hours"][level - 1])
    due = advance(start, timedelta(hours=hours), snapshot.get("calendar"))
    if issue:
        if issue.level > level or set(reasons) - set(issue.reasons):
            urgent = bool(severe_reasons(policy, reasons) - set(issue.reasons))
            issue.level = min(level, issue.level)
            issue.reasons = list(dict.fromkeys(issue.reasons + reasons))
            issue.due = min(issue.due, due)
            if issue.next_check:
                issue.next_check = min(issue.next_check, warning_at(issue))
            issue.version += 1
            issue.save()
            track(issue, "风险变化")
            if urgent and not historical and issue.state != "resolved":
                record_stage(issue, "严重投诉升级")
        return issue
    owner = None if historical else default_owner(review.store, policy)
    issue = ReviewCase.objects.create(review=review, owner=owner, state="working" if owner else "unassigned",
                                      started=start, due=due, snapshot=policy, level=level,
                                      reasons=reasons, historical=historical)
    track(issue, "存量跟进" if historical else "发现风险")
    if not historical and policy["enabled"]:
        stage, issue.next_check = phase(issue, timezone.now())
        issue.save(update_fields=["next_check"])
        record_stage(issue, stage)
    return issue


def related_cases(review, actor):
    from apps.permissions.services import check_user_permission
    from apps.sales_management.aftersales import READ, visible_cases
    cases = visible_cases(actor)
    if not review.order_ref or not check_user_permission(actor, READ):
        return cases.none()
    return cases.filter(store_id=review.store_id, order__tenant_id=actor.tenant_id,
                        order__store_id=review.store_id, order__external_order_id=review.order_ref)


def exchanges(review, actor):
    from apps.permissions.services import check_user_permission
    from apps.sales_management.registration_models import OrderRegistration
    from apps.sales_management.registration_services import scoped
    if not review.order_ref or not check_user_permission(actor, "sales_management.exchange.view"):
        return OrderRegistration.objects.none()
    return scoped(actor, "exchange").filter(store_id=review.store_id, order__tenant_id=actor.tenant_id,
        order__store_id=review.store_id, order__external_order_id=review.order_ref).exclude(
            status__in=["void", "rejected", "cancelled", "withdrawn", "draft"])


def check_after(issue, review, actor, *, lock=False):
    def lookup(rows, pk):
        return (rows.select_for_update() if lock else rows).filter(pk=pk).first()

    if issue.needs_after and not (issue.aftersales_id or issue.exchange_id):
        raise ValidationError("请先关联同店同订单的售后单或换货登记")
    if issue.exchange_id:
        exchange = lookup(exchanges(review, actor), issue.exchange_id)
        if not exchange or exchange.status != "completed":
            raise ValidationError("关联换货尚未完成或不可用")
    if issue.aftersales_id:
        case = lookup(related_cases(review, actor), issue.aftersales_id)
        if not case:
            raise ValidationError("售后单不可用")
        if case.return_status not in ("received", "not_required"):
            raise ValidationError("关联售后尚未完成")
        if case.refund_id:
            from apps.commerce.models import RefundReturn
            refund = lookup(RefundReturn.objects.filter(
                pk=case.refund_id, store_id=review.store_id, tenant_id=actor.tenant_id,
                sales_order_id=case.order_id), case.refund_id)
            if not refund or refund.normalized_status != "completed":
                raise ValidationError("关联退款尚未完成")


def transition(review, actor, action, version, owner_id=None, note="", after_id=None, labels=None, previous_topics=None):
    issue = ReviewCase.objects.select_for_update().filter(review=review).first()
    if action == "classify":
        if review.removed_at or (issue and issue.state == "resolved"):
            raise ValidationError("已删除或已解决的评价不可修改分类")
        policy = policy_for(review.store)
        previous = sorted(topics(review.text, policy, review.corrected_topics))
        if (issue and issue.version != version) or (not issue and (version or previous_topics != previous)):
            raise ValidationError("记录已变化，请刷新后重试")
        if not labels or not set(labels) <= set(policy["topic_rules"]):
            raise ValidationError("请选择本店已配置的问题分类")
        selected = sorted(set(labels))
        review.corrected_topics = "\n" + "\n".join(selected) + "\n"
        review.save(update_fields=["corrected_topics"])
        if issue:
            issue.version += 1
            issue.save(update_fields=["version"])
        if policy.get("topic_levels"):
            issue = detect(review, policy, historical=not review.first_seen_at) or issue
        ReviewEvent.objects.create(store=review.store, review=review, actor=actor, kind="issue",
            action="修正问题分类", cycle=issue.cycle if issue else 0, status=issue.state if issue else "saved",
            data=dict(previous=previous, topics=selected))
        return issue
    if not issue and version == 0:
        issue = detect(review, policy_for(review.store), historical=True)
    elif not issue or issue.version != version:
        raise ValidationError("记录已变化，请刷新后重试")
    if not issue:
        raise ValidationError("此评价没有跟进事项")
    before = issue.state
    allowed = {"unassigned": ("assign", "note"), "working": ("assign", "note", "submit", "resolve"),
               "checking": ("return", "resolve", "note", "assign"), "resolved": ("reopen",)}
    if action in ("require_after", "link_exchange") and before in ("working", "checking"):
        if action == "link_exchange":
            exchange = exchanges(review, actor).select_for_update().filter(pk=after_id).first()
            if not exchange or issue.exchange_id:
                raise ValidationError("换货登记不可用或已关联")
            issue.exchange = exchange
        issue.needs_after = True
        issue.version += 1
        issue.save()
        track(issue, "关联换货" if action == "link_exchange" else "涉及售后", actor, exchange_id=issue.exchange_id)
        return issue
    if action == "link_after" and before in ("working", "checking"):
        if issue.aftersales_id:
            raise ValidationError("已关联售后单")
        case = related_cases(review, actor).select_for_update().filter(pk=after_id).first()
        if not case:
            raise ValidationError("售后单不可用")
        issue.needs_after = True
        issue.aftersales = case
        issue.version += 1
        issue.save()
        track(issue, "关联售后", actor, case_id=case.pk)
        return issue
    if action == "resolve":
        check_after(issue, review, actor, lock=True)
    if action not in allowed[before] or (action in ("note", "return", "resolve") and not note.strip()):
        raise ValidationError("阶段不允许该操作，或缺少必要说明")
    now = timezone.now()
    previous_owner = issue.owner_id
    if action == "assign":
        owner = eligible(review.store, owner_id)
        if not owner:
            raise ValidationError("负责人无效或无该店铺权限")
        issue.owner = owner
        issue.state = "working"
    elif action == "reopen":
        issue.cycle += 1
        issue.historical = False
        issue.resolved = issue.resolved_by = None
        issue.owner = eligible(review.store, issue.owner_id)
        issue.state = "working" if issue.owner else "unassigned"
        issue.started = now
        issue.snapshot = policy_for(review.store)
        hours = limit_hours(issue.snapshot, issue.level, issue.reasons)
        issue.due = advance(now, timedelta(hours=hours), issue.snapshot.get("calendar"))
        issue.next_check = warning_at(issue) if issue.snapshot["enabled"] else None
    elif action != "note":
        if not eligible(review.store, issue.owner_id):
            raise ValidationError("请先重新分配有效负责人")
        issue.state = {"submit": "checking", "return": "working", "resolve": "resolved"}[action]
        if action == "resolve":
            issue.resolved, issue.resolved_by, issue.next_check = now, actor, None
    issue.version += 1
    issue.save()
    label = {"assign": "指派" if before == "unassigned" else "转交", "note": "内部备注",
             "resolve": "解决", "submit": "提交复核", "return": "退回", "reopen": "重开"}[action]
    track(issue, label, actor, previous=before, previous_owner=previous_owner, owner=issue.owner_id, note=note)
    if action in ("assign", "reopen") and policy_for(review.store)["enabled"]:
        record_stage(issue, label, issue.version)
    return issue


def translation(review):
    cached = getattr(review, "translation", None)
    if not review.text.strip():
        return "", "仅评分"
    if cached and cached.source_digest == sha256(review.text.encode()).hexdigest():
        return ("", "翻译失败") if cached.failed else (cached.chinese, "中文译文")
    if cached:
        return "", "原文已变更，旧译文失效"
    return "", "未翻译 · 暂无获准的翻译服务"


def redact(text):
    return re.sub(r"https?://\S+|\S*@\S+|[+\d][\d ().-]{4,}|[A-Za-z0-9_-]{18,}", "＊＊＊", text)[:120]


def preview_routes(review, issue, stage):
    store = review.store
    policy = policy_for(store)
    blocked = ""
    if issue.state == "resolved":
        blocked = "已解决"
    elif issue.historical:
        blocked = "历史回补"
    elif not policy["enabled"] or not issue.snapshot["enabled"]:
        blocked = "通知关闭"
    elif issue.reasons == [f"{review.stars} 星"] and any(
            review.stars not in p["stars"] for p in (policy, issue.snapshot)):
        blocked = "星级未启用"
    candidates = stage_routes(issue, stage) if not blocked else []
    receivers = {item["id"] for item in candidates
                 if item["channel"] == "feishu" and item["reason"] == "仅预览，禁止投递"}
    return blocked, candidates, receivers


def preview_card(review, issue, product):
    store = review.store
    now = timezone.now()
    stage, _ = phase(issue, now)
    path = f"/sales-management/reviews?review={review.pk}&store={store.pk}"
    title = f"{LEVELS[issue.level]} · {stage} · {redact(store.name)}"
    snippet = redact(review.text) or "仅评分"
    seconds = (issue.due - now).total_seconds()
    direction = "剩余" if seconds > 0 else "超时"
    countdown = "已到期" if not seconds else (
        direction + "不足1分钟" if abs(seconds) < 60 else f"{direction} {int(abs(seconds) // 60)} 分钟")
    blocked, candidates, receivers = preview_routes(review, issue, stage)
    if issue.state == "resolved":
        countdown = "已解决"
    owner = eligible(store, issue.owner_id)
    owner_name = (owner.full_name or owner.username) if owner else ("需重新指派" if issue.owner_id else "待分配")
    state = {"unassigned": "待分配", "working": "跟进中", "checking": "待复核", "resolved": "已解决"}[issue.state]
    from .tasks import BJ
    evidence = card_evidence(review, issue)
    body = (f"{review.platform} · {evidence['site']} · {review.stars} 星 · {redact(product)} · {redact(review.sku)}\n"
            f"命中 {'、'.join(evidence['reasons'])} · {'、'.join(evidence['topics']) or '未分类'}\n"
            f"{review.posted.astimezone(BJ):%Y-%m-%d %H:%M} · {snippet}\n{redact(translation(review)[0])}\n"
            f"{owner_name} · {state} · 截止 {issue.due.astimezone(BJ):%Y-%m-%d %H:%M} 北京时间 · 生成时{countdown}")
    message = NotificationMessage(tenant_id=store.tenant_id, title=title, message=snippet, message_type=SCENE)
    try:
        payload = card(title, body + f"\n生成于 {now.astimezone(BJ):%Y-%m-%d %H:%M} 北京时间 · 仅预览", path)
        actions = payload["elements"][-1]["actions"]
        actions[0]["text"]["content"] = "处理这条评价"
        if review.product:
            from apps.integrations.feishu_delivery import system_url
            actions.append(dict(tag="button", text=dict(tag="plain_text", content="商品详情"),
                                type="default", url=system_url(path+"&focus=product")))
    except ValidationError:
        payload = None
    return dict(**evidence, feishu=payload, countdown=countdown, title=message.title, text=message.message, chinese=redact(translation(review)[0]),
                product=redact(product), sku=redact(review.sku), platform=review.platform, stars=review.stars,
                posted=review.posted, state=issue.state, due=issue.due, stage=stage, historical=issue.historical,
                links={"处理这条评价": path, **({"商品详情": path+"&focus=product"} if review.product else {})}, generated=now, owner_name=owner_name,
                blocked=blocked, receivable=len(receivers), routes=candidates, delivery=False)
