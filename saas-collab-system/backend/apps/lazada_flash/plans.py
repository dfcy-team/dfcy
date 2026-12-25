from datetime import datetime, timedelta, timezone as utc
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers as s
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from apps.common.module_gate import get_module_status
from apps.common.responses import success_response
from .automation import people
from .common import FlashView, audit, MarketplaceStoreAuthorization, visible_stores
from .models import LazadaAutomation, LazadaFlashPlan as Plan, LazadaFlashPlanStore as Member

ZONE = ZoneInfo("Asia/Manila")


class Conflict(APIException):
    status_code = 409
    default_detail = "版本或请求内容冲突，请重新加载。"


class Unavailable(APIException):
    status_code = 503
    default_detail = "ADAPTER_UNAVAILABLE"


def route(tenant, store):
    routes = getattr(settings, "LAZADA_FLASH_PREVIEW_ROUTES", {})
    key = f"{tenant}:{store}"
    value = routes.get(key, "legacy")
    if key in routes and value == "legacy":
        from .models import LazadaFlashStoreTask
        if LazadaFlashStoreTask.objects.filter(tenant_id=tenant, store_id=store,
                state__in=["deferred", "preparing", "waiting", "running", "manual_required"]).exists():
            return "drain"
    return value if value in ("legacy", "v1") else "drain"


def writable():
    if get_module_status("marketing") != "enabled":
        raise PermissionDenied("营销管理当前不可写。")


def stores_for(user, action="view"):
    stores = visible_stores(user).filter(status="active", platform__platform_type="lazada")
    if action != "view":
        stores = stores.filter(pk__in=visible_stores(user, action).values("pk"))
    valid = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=user.tenant_id, platform="lazada", region__iexact="ph", status="active", revoked_at=None,
        integration_config__tenant_id=user.tenant_id, integration_config__status="verified",
    ).filter(Q(expires_at=None) | Q(expires_at__gt=timezone.now()))
    return stores.filter(timezone="Asia/Manila", pk__in=valid.values("store_id"))


def scoped(user, ids, action="view"):
    shops = {x.pk: x for x in stores_for(user, action).filter(pk__in=ids)}
    if set(shops) != set(ids):
        raise NotFound()
    return shops


class Strict(s.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - self.fields.keys():
            raise ValidationError("只接受规定的业务字段。")
        return super().to_internal_value(data)


class Rules(Strict):
    discount_percent = s.IntegerField(min_value=1, max_value=90, required=False)
    stock = s.IntegerField(min_value=1, max_value=999999, required=False)
    hours = s.ListField(child=s.ChoiceField(choices=[0, 6, 12, 18]), min_length=1, max_length=4, required=False)

    def validate_hours(self, hours):
        if len(hours) != len(set(hours)):
            raise ValidationError("场次不能重复。")
        return sorted(hours)


class MemberInput(Strict):
    store_id = s.IntegerField(min_value=1)
    rule_override = Rules(required=False)


class Moment(Strict):
    time = s.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    day = s.DateField(required=False, allow_null=True)
    enabled = s.BooleanField(default=True)

    def validate(self, data):
        data["day"] = str(data["day"]) if data.get("day") else None
        return data


class Notification(Strict):
    mode = s.ChoiceField(choices=["disabled", "owner", "custom", "fallback"])
    recipients = s.ListField(child=s.IntegerField(min_value=1), max_length=50, default=list)
    fallback = s.ListField(child=s.IntegerField(min_value=1), max_length=50, default=list)


class PlanInput(Strict):
    name = s.CharField(max_length=100)
    timezone = s.ChoiceField(choices=["Asia/Manila"], default="Asia/Manila")
    stores = MemberInput(many=True, allow_empty=False, max_length=100)
    schedule = Moment(many=True, allow_empty=False, max_length=48)
    rule_config = Rules(default=dict)
    notification = Notification(required=False)
    enabled = s.BooleanField(default=False)
    version = s.IntegerField(min_value=1, required=False)


def next_due(schedule, after):
    local = after.astimezone(ZONE)
    options = []
    for entry in schedule:
        if not entry.get("enabled", True):
            continue
        day = entry.get("day") or local.date().isoformat()
        start = datetime.fromisoformat(day + "T" + entry["time"]).replace(tzinfo=ZONE)
        if start <= local and not entry.get("day"):
            start += timedelta(days=1)
        if start > local:
            options.append(start.astimezone(utc.utc))
    return min(options, default=None)


def plan_data(plan):
    members = list(plan.members.values("store_id", "rule_override"))
    return dict(id=plan.pk, name=plan.name, version=plan.version, enabled=plan.enabled,
                timezone=plan.timezone, schedule=plan.schedule, next_due_at=plan.next_due_at,
                rule_config=plan.rule_config, notification=plan.notification, stores=members,
                legacy=bool(plan.legacy_store_id), last_tick=plan.last_tick,
                managed=all(route(plan.tenant_id, m["store_id"]) == "v1" for m in members))


def validate_notify(tenant, config):
    ids = set(config.get("recipients", []) + config.get("fallback", []))
    if ids and people(tenant).filter(user_id__in=ids).values("user_id").distinct().count() != len(ids):
        raise ValidationError("请重新选择有效通知对象。")
    mode = config.get("mode")
    if mode in ("custom", "fallback") and not config.get("recipients" if mode == "custom" else "fallback"):
        raise ValidationError("请选择通知对象。")


class Plans(FlashView):
    http_method_names = ["get", "head", "post", "options"]

    def get(self, request, pk=None):
        user = request.user
        ids = set(stores_for(user).values_list("pk", flat=True))
        query = Plan.objects.filter(tenant_id=user.tenant_id).prefetch_related("members").order_by("-pk")
        if pk:
            query = query.filter(pk=pk)
        rows = [plan_data(p) for p in query if p.members.all() and all(m.store_id in ids for m in p.members.all())]
        try:
            configurable = set(stores_for(user, "configure").values_list("pk", flat=True))
        except PermissionDenied:
            configurable = set()
        for row in rows:
            if any(m["store_id"] not in configurable for m in row["stores"]):
                row.pop("notification", None)
        if pk:
            if not rows:
                raise NotFound()
            return success_response(rows[0])
        return success_response({"rows": rows})

    def post(self, request):
        return self.save(request)

    def patch(self, request, pk):
        return self.save(request, pk)

    @transaction.atomic
    def save(self, request, pk=None):
        writable()
        user = request.user
        fields = PlanInput(data=request.data, partial=bool(pk))
        fields.is_valid(raise_exception=True)
        data = fields.validated_data
        if pk:
            plan = Plan.objects.select_for_update().filter(tenant_id=user.tenant_id, pk=pk).first()
            if not plan:
                raise NotFound()
            scoped(user, plan.members.values_list("store_id", flat=True), "configure")
            if data.pop("version", None) != plan.version:
                raise Conflict()
            plan.version += 1
        else:
            if "version" in data:
                raise ValidationError("新建时不传版本。")
            plan = Plan(tenant_id=user.tenant_id)
        members = data.pop("stores", None)
        if members is not None:
            # Partial updates replace complete member/schedule lists, never partially merge items.
            validated = MemberInput(data=members, many=True, allow_empty=False)
            validated.is_valid(raise_exception=True)
            members = validated.validated_data
        else:
            members = list(plan.members.values("store_id", "rule_override"))
        ids = [m["store_id"] for m in members]
        if len(set(ids)) != len(ids):
            raise ValidationError("店铺不能重复。")
        scoped(user, ids, "configure")
        if "schedule" in data:
            moments = Moment(data=data["schedule"], many=True, allow_empty=False)
            moments.is_valid(raise_exception=True)
            data["schedule"] = moments.validated_data
        if "notification" in data:
            fields = Notification(data=data["notification"])
            fields.is_valid(raise_exception=True)
            data["notification"] = fields.validated_data
        for key, value in data.items():
            setattr(plan, key, value)
        if len({(m.get("day"), m["time"]) for m in plan.schedule}) != len(plan.schedule):
            raise ValidationError("计划时间重复。")
        validate_notify(user.tenant_id, plan.notification)
        plan.owner_id = user.pk
        plan.next_due_at = None
        if plan.enabled:
            scoped(user, ids, "execute")
            if any(route(user.tenant_id, i) != "v1" for i in ids):
                raise Conflict("请先完成店铺接管。")
            plan.next_due_at = next_due(plan.schedule, timezone.now())
            if not plan.next_due_at:
                raise ValidationError("没有未来可用的计划时间。")
        plan.save()
        plan.members.all().delete()
        Member.objects.bulk_create([Member(plan=plan, **m) for m in members])
        audit(user, "lazada_plan_save", plan, {"version": plan.version})
        return success_response(plan_data(plan), status=200 if pk else 201)


class PlanDetail(Plans):
    http_method_names = ["get", "head", "patch", "options"]


@transaction.atomic
def map_legacy(tenant_id):
    created = 0
    for old in LazadaAutomation.objects.select_for_update().filter(tenant_id=tenant_id):
        plan, new = Plan.objects.get_or_create(tenant_id=tenant_id, legacy_store_id=old.store_id, defaults={
            "owner_id": old.operator_id, "name": f"原单店计划 · {old.store_id}", "schedule": old.schedules,
            "last_tick": old.last_tick, "version": max(1, old.version),
            "notification": dict(mode=old.mode, recipients=old.recipients, fallback=old.fallback)})
        if new:
            Member.objects.create(plan=plan, store_id=old.store_id)
            created += 1
    return created
