from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Case, Count, F, Q, Value, When
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .domain import digest, matches, money, MAX_TARGETS
from .models import Attempt, Batch, Preview
from .permissions import require_stores


def snapshot(batch, rules, numbers, activities, signature):
    names = {str(key): a.get("name", "") for key, a in activities.items()}
    batch.preview = Preview.objects.create(tenant=batch.tenant, user=batch.user, platform=batch.platform,
        source="record", request={"configs": rules, "row_numbers": numbers, "names": names},
        targets=[], fingerprint=signature, expires_at=timezone.now())
    batch.save(update_fields=["preview"])


def filtered(rows, visible, params, user):
    if params.get("active"):
        rows = rows.filter(user=user, source__in=["quick_check","quick","restore"], status__in=["running","queued"])
    if params.get("actor"):
        rows = rows.filter(user__username__icontains=params["actor"][:100])
    for field, key in (("created_at__gte","from"), ("created_at__lt","to")):
        if params.get(key):
            try:
                day = date.fromisoformat(params[key]) + timedelta(days=int(key == "to"))
                rows = rows.filter(**{field: datetime.combine(day, time.min, ZoneInfo("Asia/Shanghai"))})
            except (ValueError, OverflowError):
                raise ValidationError("日期无效") from None
    criteria = {field: params[k][:255] for k,field in (("store","store__code__icontains"),
        ("spu","target__spu__iexact"),("sku","target__seller_sku__icontains")) if params.get(k)}
    if criteria:
        rows = rows.filter(pk__in=Attempt.objects.filter(store__in=visible, **criteria).values("batch_id"))
    return rows


def lines(batch, attempts):
    if not batch.preview_id or not Preview.objects.filter(pk=batch.preview_id,source="record").exists():
        return None
    saved = Preview.objects.values_list("request",flat=True).get(pk=batch.preview_id)
    stores = dict(attempts.values_list("store_id","store__code").distinct())
    configs = {}
    for n,rule in zip(saved["row_numbers"], saved["configs"]):
        if rule["store_id"] in stores:
            configs[n] = {**rule, "line": n, "store": stores[rule["store_id"]], "counts": Counter(),
                "activities": [saved["names"].get(str(k), str(k)) for k in rule["activity_ids"]],
                "matched": 0, "covered": 0}
    if batch.source == "quick_check":
        return list(configs.values())
    for store, activity, sku, winners, status in attempts.order_by().values_list("store_id","target__activity_id",
            "target__seller_sku","target__rows",outcome()).iterator(chunk_size=100):
        for n in winners or []:
            if n in configs:
                configs[n]["counts"][status] += 1
                configs[n]["matched"] += int(bool(sku))
        if not sku:
            continue
        for n, rule in configs.items():
            if rule["store_id"] != store or n in (winners or []):
                continue
            if batch.platform != "lazada" and str(activity) not in map(str, rule["activity_ids"]):
                continue
            if matches(rule, {"seller_sku":sku}, batch.platform):
                rule["covered"] += 1
            elif sku.startswith(rule["spu"] + "-"):
                rule.setdefault("hint",sku)
    return list(configs.values())


SUBMITTING = Q(status="uncertain", finished_at__isnull=True, batch__status="running", message="正在提交，结果须回查")
NOT_SUBMITTED = Q(status="dispatch_failed") | Q(status="failed", message__contains="前序操作中断")
ERROR_STATES = ["failed", "changed", "blocked", "conflict"]


def outcome():
    return Case(When(SUBMITTING, then=Value("submitting")),
                When(NOT_SUBMITTED, then=Value("not_submitted")), default=F("status"))


def result_counts(attempts):
    return dict(attempts.order_by().values_list(outcome()).annotate(n=Count("pk")))


def detail_filter(attempts, params):
    result = params.get("result") or ""
    if result.startswith("reason:"):
        reason = result[7:]
        attempts = attempts.filter(status__in=ERROR_STATES + ["skipped", "uncertain", "dispatch_failed"]).exclude(SUBMITTING)
        categories = {
            "missing": Q(message__contains="查无商品"),
            "spec": Q(message__contains="规格不符") | Q(message__contains="指定颜色"),
            "activity": Q(message__contains="未参加所选活动"),
            "incomplete": Q(message__contains="不完整") | Q(message__contains="分页未完成"),
            "limit": Q(message__contains="限流") | Q(message__contains="HTTP 429"),
            "interrupted": Q(message__contains="前序"),
            "conflict": Q(status="conflict"),
            "rejected": Q(message__contains="拒绝"),
        }
        if reason == "difference":
            from decimal import Decimal, InvalidOperation
            ids = []
            for pk, actual, expected in attempts.values_list("pk", "target__readback_price", "target__after__price").iterator(chunk_size=100):
                try:
                    if actual is not None and expected is not None and Decimal(str(actual)) != Decimal(str(expected)):
                        ids.append(pk)
                except InvalidOperation:
                    continue
            attempts = attempts.filter(pk__in=ids)
        elif reason == "other":
            for condition in categories.values():
                attempts = attempts.exclude(condition)
        elif reason in categories:
            attempts = attempts.filter(categories[reason])
        elif reason != "all":
            raise ValidationError("失败类型无效")
    if params.get("result") == "not_submitted":
        attempts = attempts.filter(NOT_SUBMITTED)
    elif params.get("result") == "errors":
        attempts = attempts.filter(status__in=ERROR_STATES).exclude(NOT_SUBMITTED)
    states = {"changed":["succeeded"], "failed":["failed","changed","blocked","conflict","dispatch_failed","uncertain"],
              "noop":["noop"], "unmatched":["skipped"], "uncertain":["uncertain"]}
    if params.get("result") in states:
        attempts = attempts.filter(status__in=states[params["result"]]).exclude(SUBMITTING)
    if params.get("line"):
        line = params["line"]
        ids = [pk for pk,ns in attempts.values_list("pk","target__rows").iterator(chunk_size=100)
               if line in map(str, ns or [])]
        attempts = attempts.filter(pk__in=ids)
    return attempts


def reversible(t):
    before, after = t.get("before") or {}, t.get("after") or {}
    return bool(t.get("op") == "price" and not t.get("verify_only") and t.get("auth_id")
        and t.get("external_id") and t.get("product_id") and t.get("sku_id") and t.get("seller_sku")
        and t.get("currency") and before.get("original_price") and before.get("price") and after.get("price")
        and t.get("readback_price") is not None and money(t["readback_price"], t["currency"]) == money(after["price"], t["currency"]))


@transaction.atomic
def restore(user, platform, pk, request_id, ids):
    from .services import queue, audit, equivalent
    if not isinstance(ids,list) or not 1 <= len(ids) <= MAX_TARGETS or any(type(i) is not int or i < 1 or i >= 2**63 for i in ids) or len(set(ids)) != len(ids):
        raise ValidationError("请确认要恢复的执行明细。")
    original = Batch.objects.select_for_update().filter(tenant=user.tenant, platform=platform, pk=pk,
        source="quick").exclude(status__in=["running","queued"]).first()
    if not original:
        raise ValidationError("请从已结束的快速改价批次中选择。")
    selected = original.attempts.filter(pk__in=ids,status="succeeded")
    if selected.count() != len(ids):
        raise ValidationError("只允许恢复该批次回读成功的价格。")
    stores = require_stores(user,platform,list(selected.values_list("store_id",flat=True).distinct()),"execute")
    signature = digest([str(pk), sorted(ids)])
    batch,created = Batch.objects.get_or_create(tenant=user.tenant,request_id=request_id,
        defaults=dict(user=user,platform=platform,source="restore",parent=original))
    if not created:
        if batch.source != "restore" or batch.user_id != user.pk or not batch.attempts.filter(target__request_hash=signature).exists():
            raise ValidationError("该请求编号已被使用。")
        return batch
    currencies = {store.pk:store.currency for store in stores}
    pending = []
    for a in selected.order_by().iterator(chunk_size=50):
        t = a.target
        try:
            if not reversible(t) or t["currency"] != currencies[a.store_id]:
                raise ValueError("该项缺少可恢复的价格或身份信息")
            price = money(t["before"]["price"],t["currency"],original=t["before"]["original_price"])
            before = t["after"]
            if equivalent(before, {"price":price}):
                raise ValueError("该项没有价格变化")
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        target = {**t,"before":before,"after":{**before,"price":price},"requested_price":price,
                  "restore_of":a.pk,"request_hash":signature,"status":"ready","message":""}
        target.pop("readback_price",None)
        pending.append(Attempt(batch=batch,store_id=a.store_id,target=target))
        if len(pending) == 50:
            Attempt.objects.bulk_create(pending)
            pending.clear()
    Attempt.objects.bulk_create(pending)
    audit(user,"discounts.submit",batch)
    transaction.on_commit(lambda:queue(batch))
    return batch
