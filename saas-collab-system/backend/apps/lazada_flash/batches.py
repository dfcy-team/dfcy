from types import SimpleNamespace

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from rest_framework import serializers as s
from rest_framework.exceptions import NotFound, ValidationError

from apps.common.module_gate import is_module_enabled
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from .automation import recipients
from .bindings import authorized
from apps.common.responses import success_response
from .common import FlashView, audit, visible_stores
from .lazada_preview import snapshot
from .lazada_views import rule_for
from .plans import Conflict, Plan, Strict, Unavailable, route, scoped, stores_for, writable
from .live import lock_rules
from .rpa_adapter import Batch, Task, OPEN, REVIEW, context_for, service, summary
from .tasks import prepare, refresh


class Selection(Strict):
    item_id = s.RegexField(r"^[0-9]{1,64}$")
    sku_id = s.RegexField(r"^[0-9]{1,64}$")
    price = s.RegexField(r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$")
    quantity = s.IntegerField(min_value=1)
    limit = s.IntegerField(min_value=0, max_value=0, default=0)


class Hint(Strict):
    run_count = s.IntegerField(min_value=1, max_value=28, required=False)
    store_id = s.IntegerField(min_value=1)
    source = s.RegexField(r"^(?:[0-9]{1,24}|catalog)$", required=False)
    start = s.RegexField(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$", required=False)
    snapshot = s.RegexField(r"^[a-f0-9]{64}$", required=False)
    skip = s.BooleanField(required=False)
    selection = Selection(many=True, allow_empty=False, required=False)

    def validate(self, data):
        if "skip" in data:
            if data["skip"] and len(data) == 2:
                return data
            raise ValidationError("跳过的店铺不可指定场次。")
        if data.get("source") == "catalog" and (data.get("run_count") != 1 or "selection" in data):
            raise ValidationError("在售商品仅支持按店铺规则预览一场。")
        if "run_count" in data and "selection" in data:
            raise ValidationError("自选规格仅适用于指定单场。")
        if len(data) > 1 and not {"source", "start", "snapshot"} <= data.keys():
            raise ValidationError("指定活动时请提供完整的预览快照。")
        return data


class Trigger(Strict):
    mode = s.ChoiceField(choices=["live"], required=False)
    request_id = s.UUIDField()
    stores = Hint(many=True, allow_empty=False, max_length=100, required=False)
    plan_id = s.IntegerField(min_value=1, required=False)
    version = s.IntegerField(min_value=1, required=False)
    parent_batch_id = s.IntegerField(min_value=1, required=False)
    store_ids = s.ListField(child=s.IntegerField(min_value=1), min_length=1, max_length=100, required=False)

    def validate(self, data):
        if "mode" in data:
            if set(data) != {"request_id", "mode", "store_ids"}:
                raise ValidationError("正式运行只允许指定店铺。")
        elif set(data) - {"request_id"} not in ({"stores"}, {"plan_id", "version"}, {"parent_batch_id", "store_ids"}):
            raise ValidationError("请选择计划、临时预览或关联复核。")
        data["request_id"] = str(data["request_id"])
        return data


@transaction.atomic
def create_batch(user, data, due=None):
    writable()
    tenant = user.tenant_id
    digest = snapshot(data)
    existing = Batch.objects.filter(tenant_id=tenant, request_id=data["request_id"]).first()
    if existing:
        if existing.actor_id != user.pk or existing.payload_hash != digest:
            raise Conflict()
        scoped(user, list(existing.tasks.values_list("store_id", flat=True)), "execute")
        return existing
    plan = parent = None
    config, notification = {}, {}
    live = data.get("mode") == "live"
    if live:
        members = [dict(store_id=i) for i in data["store_ids"]]
    elif "plan_id" in data:
        plan = Plan.objects.select_for_update().get(tenant_id=tenant, pk=data["plan_id"])
        if plan.version != data["version"]:
            raise Conflict()
        members = list(plan.members.values("store_id", "rule_override"))
        config, notification = plan.rule_config, plan.notification
    elif "parent_batch_id" in data:
        parent = Batch.objects.get(tenant_id=tenant, pk=data["parent_batch_id"])
        members = list({t.store_id: dict(store_id=t.store_id, rule_override=t.snapshot["override"],
                            **({"source": "catalog"} if t.snapshot.get("hint", {}).get("source") == "catalog" else {}))
                        for t in parent.tasks.filter(store_id__in=data["store_ids"], state__in=REVIEW)}.values())
        if len(members) != len(data["store_ids"]):
            raise NotFound()
    else:
        members = data["stores"]
    ids = [m["store_id"] for m in members]
    if not ids or len(ids) != len(set(ids)):
        raise ValidationError("店铺为空或重复。")
    if due:
        # A revoked platform grant skips that shop. A revoked operator scope blocks the entire trigger.
        scope = visible_stores(user, "execute").filter(pk__in=visible_stores(user).values("pk"))
        shops = {shop.pk: shop for shop in scope.filter(pk__in=ids, platform__platform_type="lazada")}
        if set(shops) != set(ids):
            raise NotFound()
        valid = set(stores_for(user, "execute").filter(pk__in=ids).values_list("pk", flat=True))
    else:
        shops = scoped(user, ids, "execute")
        valid = set(shops)
    if any(route(tenant, i) != "v1" for i in ids):
        raise Conflict("存在未接管的店铺。")
    service()
    rules = lock_rules(tenant, ids) if live else {}
    batch, new = Batch.objects.get_or_create(tenant_id=tenant, request_id=data["request_id"], defaults=dict(
        actor_id=user.pk, plan=plan, plan_version=plan.version if plan else None, parent_batch=parent,
        payload_hash=digest, trigger="scheduled" if due else "review" if parent else "manual",
        due_at=due or timezone.now(), snapshot=dict(name="正式运行" if live else plan.name if plan else "临时预览", live=live)))
    if not new:
        if batch.actor_id != user.pk or batch.payload_hash != digest:
            raise Conflict()
        return batch
    notify = SimpleNamespace(**({"mode": "disabled", "recipients": [], "fallback": []} | notification))
    for m in members:
        store = shops[m["store_id"]]
        auth = authorized(store) if store.pk in valid else None
        unavailable = not auth or not auth.platform_store_id or store.timezone != "Asia/Manila"
        if unavailable and not due:
            raise Conflict("请核对菲律宾店铺授权及当地时区。")
        if live:
            from apps.rpa.models import RPAStoreBinding
            if not RPAStoreBinding.objects.filter(agent__tenant_id=tenant, store_id=str(store.pk),
                    platform="lazada", status="verified", verified_at__isnull=False, takeover=True,
                    seller_ref=str(auth.platform_store_id)).exists():
                raise Conflict("请先核对站斧绑定与卖家身份。")
        rule = rules[store.pk] if live else rule_for(store)
        disabled = getattr(rule, "run_state", "enabled") in ("disabled", "deleted")
        unavailable = unavailable or disabled
        override = config | m.get("rule_override", {})
        effective = dict(hours=rule.hours, stock=rule.stock, discount_percent=rule.discount_percent,
                         version=rule.version) | override
        task = Task.objects.create(batch=batch, tenant_id=tenant, store_id=store.pk,
            state="skipped" if unavailable else "preparing", reason="STORE_DISABLED" if disabled else "SCOPE_CHANGED" if unavailable else "",
            snapshot=dict(live=live, code=store.code, timezone=store.timezone,
                          seller="" if unavailable else str(auth.platform_store_id), rule=effective,
                          override=override, notify=recipients(store, notify),
                          hint={k: v for k, v in m.items() if k not in ("store_id", "rule_override")}))
        if not unavailable:
            count = m.get("run_count", getattr(rule, "run_count", 1) if plan or live else 1)
            if count > getattr(rule, "run_count", 1):
                raise Conflict("场次数已变更，请重新预览。")
            for ordinal in range(2, count+1):
                Task.objects.create(batch=batch, tenant_id=tenant, store_id=store.pk, ordinal=ordinal,
                                    state="deferred", snapshot=task.snapshot)
            transaction.on_commit(lambda pk=task.pk: prepare.delay(pk), robust=True)
    if due or not batch.tasks.exclude(state="skipped").exists():
        refresh(batch.pk)
    audit(user, "lazada_live_batch" if live else "lazada_preview_batch", batch, {"stores": ids})
    return batch


def visible_tasks(user):
    return Task.objects.filter(tenant_id=user.tenant_id, store_id__in=visible_stores(user).values("pk"))


def task_links(user, tasks):
    permission = "rpa.tasks.view"
    if not is_module_enabled("rpa") or not check_user_permission(user, permission):
        return {}
    scopes = get_permission_data_scopes(user, permission)
    unrestricted = any(s["scope_type"] == "all" for s in scopes)
    allowed = set()
    for scope in scopes:
        ids = (scope.get("config") or {}).get("rpa_task_ids")
        if scope["scope_type"] == "custom" and isinstance(ids, list):
            allowed.update(str(i) for i in ids if str(i).isdigit())
    return {t.pk: f"/rpa/tasks/{t.rpa_task}" for t in tasks if t.rpa_task and t.rpa_task.isdigit()
            and (unrestricted or t.rpa_task in allowed)}


def describe(batch, tasks, detail, user=None):
    row = dict(id=batch.pk, live=batch.snapshot.get("live", False), name=batch.snapshot["name"], plan_id=batch.plan_id, version=batch.plan_version,
               parent_batch_id=batch.parent_batch_id, trigger=batch.trigger, due_at=batch.due_at, **summary(tasks))
    row["slots"] = len(tasks)
    row["stores"] = len({t.store_id for t in tasks})
    if detail:
        complete = bool(user and batch.actor_id == user.pk and len(tasks) == batch.tasks.count())
        row["notify_status"] = batch.notify_status if complete else None
        row["can_notify"] = complete and batch.notify_status == "failed"
        links = task_links(user, tasks) if user else {}
        row["can_cancel"] = bool(user and batch.actor_id == user.pk and len(tasks) == batch.tasks.count()
                                 and any(t.state in ("deferred", "preparing", "waiting", "running") for t in tasks))
        ids = [t.rpa_task for t in tasks if t.rpa_task and t.state in OPEN]
        progress = {}
        if ids:
            try:
                progress = {p["task_id"]: p for p in service().get_progress(context=context_for(batch), task_ids=ids)}
            except Exception:
                row["progress_unavailable"] = True
        row["tasks"] = []
        for t in tasks:
            current = progress.get(t.rpa_task, {})
            running = current.get("status") in ("claimed", "running")
            row["tasks"].append(dict(id=t.pk, ordinal=t.ordinal, task_link=links.get(t.pk), store_id=t.store_id, state="running" if running else t.state,
                reason=t.reason or current.get("wait_reason"), counts=t.counts, review=t.state in REVIEW,
                step=current.get("step_code") or t.step_code, checked=current.get("checked"),
                cancel_requested=t.cancel_requested, snapshot={k: v for k, v in t.snapshot.items()
                    if k in ("activity_id", "code", "timezone", "rule", "wire", "excluded")}))
    return row


class Batches(FlashView):
    http_method_names = ["get", "head", "post", "options"]

    def post(self, request):
        fields = Trigger(data=request.data)
        fields.is_valid(raise_exception=True)
        batch = create_batch(request.user, fields.validated_data)
        return success_response({"id": batch.pk}, status=202)

    def get(self, request, pk=None):
        visible = visible_tasks(request.user)
        query = Batch.objects.filter(tenant_id=request.user.tenant_id, pk__in=visible.values("batch_id")).order_by("-pk")
        if pk:
            return success_response(describe(query.get(pk=pk), list(visible.filter(batch_id=pk)), True, request.user))
        params = request.query_params
        if params.get("batch_id"):
            key = str(params["batch_id"]).removeprefix("FL-")
            query = query.filter(pk=s.IntegerField(min_value=1).run_validation(key))
        if params.get("store_id"):
            selected = visible.filter(store_id=s.IntegerField(min_value=1).run_validation(params["store_id"]))
            query = query.filter(pk__in=selected.values("batch_id"))
        if params.get("plan_id"):
            query = query.filter(plan_id=s.IntegerField(min_value=1).run_validation(params["plan_id"]))
        if params.get("trigger"):
            query = query.filter(trigger=params["trigger"])
        for key, lookup in (("from", "due_at__gte"), ("to", "due_at__lt")):
            if params.get(key):
                query = query.filter(**{lookup: s.DateTimeField().run_validation(params[key])})
        rows = []
        query = query.prefetch_related(Prefetch("tasks", queryset=visible.defer("snapshot"), to_attr="permitted"))
        for batch in query:
            row = describe(batch, batch.permitted, False)
            if not params.get("status") or params["status"] == row["status"]:
                rows.append(row)
        return success_response({"rows": rows})


class BatchDetail(Batches):
    http_method_names = ["get", "head", "options"]


class Differences(FlashView):
    def get(self, request, pk):
        task = visible_tasks(request.user).get(pk=pk)
        start = (s.IntegerField(min_value=1, max_value=100000).run_validation(request.query_params.get("page", 1))-1)*50
        rows = task.differences.order_by("sku_id", "field").values("sku_id", "field", "expected", "actual", "reason")
        return success_response(dict(total=rows.count(), rows=list(rows[start:start+50])))


class Cancel(FlashView):
    @transaction.atomic
    def post(self, request, pk):
        if request.data:
            raise ValidationError("取消无需额外参数。")
        batch = Batch.objects.get(pk=pk, tenant_id=request.user.tenant_id, actor_id=request.user.pk)
        ids = set(batch.tasks.values_list("store_id", flat=True))
        if ids - set(visible_stores(request.user, "execute").values_list("pk", flat=True)):
            raise NotFound()
        submission_started = False
        for task in batch.tasks.filter(state__in=OPEN).order_by("pk"):
            if not task.rpa_task:
                task = Task.objects.select_for_update().get(pk=task.pk)
                if task.rpa_task:
                    raise Conflict("任务刚刚派发，请刷新后取消。")
            status = "cancelled"
            if task.rpa_task:
                try:
                    reply = service().cancel(context=context_for(batch), task_id=task.rpa_task,
                                             request_id=f"stop-{task.pk}", reason="用户停止运行" if batch.snapshot.get("live") else "用户取消预览")
                    status = reply["status"]
                    submission_started |= reply.get("reason") == "SUBMISSION_STARTED"
                except Exception:
                    raise Unavailable() from None
            task = Task.objects.select_for_update().get(pk=task.pk)
            if task.state not in OPEN:
                continue
            if task.rpa_task and status == "cancelled" and not task.receipt_id:
                receipt = service().get_receipt(context=context_for(batch), task_id=task.rpa_task)
                if not receipt.get("finished_at"):
                    raise Conflict()
            if status != "cancelled" and not reply.get("cancel_requested"):
                continue
            task.cancel_requested = True
            if status == "cancelled":
                task.state = "cancelled"
            task.save()
        refresh(pk)
        audit(request.user, "lazada_live_cancel" if batch.snapshot.get("live") else "lazada_preview_cancel", batch)
        return success_response({"id": pk, "submission_started": submission_started})


class RetryNotice(FlashView):
    def post(self, request, pk):
        from .tasks import send_summary
        batch = Batch.objects.get(pk=pk, tenant_id=request.user.tenant_id, actor_id=request.user.pk)
        ids = set(batch.tasks.values_list("store_id", flat=True))
        if (request.data or not ids or ids - set(visible_tasks(request.user).filter(batch=batch).values_list("store_id", flat=True))
                or ids - set(visible_stores(request.user, "execute").values_list("pk", flat=True))):
            raise NotFound()
        if batch.notify_status != "failed":
            raise Conflict("仅能重试发送失败的通知。")
        send_summary(batch.pk)
        batch.refresh_from_db(fields=["notify_status"])
        audit(request.user, "lz_retry_notice", batch, {"status": batch.notify_status})
        return success_response({"status": batch.notify_status})
