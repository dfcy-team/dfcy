from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from .models import ProductReview, ReviewSettings, ReviewPolicy, ReviewEvent
from .service import READ, MANAGE, EXPORT, stores, may_manage, send, confirm_preview, decision, ReviewUnavailable
from .tasks import submit_sync


class Template(serializers.Serializer):
    enabled = serializers.BooleanField(default=True)
    name = serializers.CharField(max_length=60)
    language = serializers.CharField(max_length=30)
    site = serializers.CharField(max_length=10, required=False, allow_blank=True)
    content = serializers.CharField(max_length=500)


class Rule(serializers.Serializer):
    content_mode = serializers.ChoiceField(choices=["text", "empty", "all"], required=False)
    template = serializers.CharField(max_length=60)
    alternatives = serializers.ListField(child=serializers.CharField(max_length=60), max_length=99, required=False)
    language = serializers.CharField(max_length=30, required=False, allow_blank=True)
    delay_minutes = serializers.IntegerField(min_value=0, max_value=1440, required=False)
    stars = serializers.ListField(child=serializers.IntegerField(min_value=4, max_value=5), allow_empty=False)
    include = serializers.ListField(child=serializers.CharField(max_length=80), max_length=100)
    exclude = serializers.ListField(child=serializers.CharField(max_length=80), max_length=100)
    priority = serializers.IntegerField(min_value=1, max_value=999)
    enabled = serializers.BooleanField()


class SettingsInput(serializers.Serializer):
    scheduled = serializers.BooleanField()
    auto_enabled = serializers.BooleanField()
    templates = Template(many=True, max_length=100)
    rules = Rule(many=True, max_length=100)

    def validate(self, data):
        names = {t["name"] for t in data["templates"]}
        live = {t["name"] for t in data["templates"] if t.get("enabled", True)}
        if len(names) != len(data["templates"]) or any(not {r["template"], *r.get("alternatives", [])} <= live for r in data["rules"]):
            raise ValidationError("模板名须唯一，规则须引用有效模板。")
        if data["auto_enabled"] and not any(r["enabled"] and r["stars"] for r in data["rules"]):
            raise ValidationError("请先启用好评回复规则。")
        return data


def trial_proof(user, store, version, settings, alerts):
    import json
    from django.utils.crypto import salted_hmac
    risk = {key: alerts.get(key) for key in ("stars", "good", "negative", "severe")}
    values = [user.pk, store.pk, store.country_code, version, settings["templates"], settings["rules"], risk]
    return salted_hmac("sales_reviews.trial.batch120", json.dumps(values, sort_keys=True), algorithm="sha256").hexdigest()


def require_trial(user, store, policy, cfg, values, alerts, proof):
    from django.utils.crypto import constant_time_compare
    if not values["auto_enabled"]:
        return
    from .alerts import DEFAULT
    prior = {**DEFAULT, **policy.alerts}
    unchanged = all(alerts.get(k) == prior.get(k) for k in ("stars", "good", "negative", "severe"))
    if unchanged and cfg.auto_enabled and values["templates"] == cfg.templates and values["rules"] == cfg.rules:
        return
    expected = trial_proof(user, store, policy.version, values, alerts)
    if not isinstance(proof, str) or not constant_time_compare(expected, proof):
        raise ValidationError("请先用当前配置试算并命中自动规则，再保存。")


class Filters(serializers.Serializer):
    page = serializers.IntegerField(default=1, min_value=1)
    stars = serializers.IntegerField(min_value=1, max_value=5, required=False)
    product = serializers.CharField(required=False, max_length=240)
    sku = serializers.CharField(required=False, max_length=191)
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    state = serializers.ChoiceField(choices=["open", "sent", "history", "blocked"], required=False)


class Reviews(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = READ
    write_permission_code = MANAGE

    def get(self, request, store_id=None):
        if "export" in request.query_params and "view" not in request.query_params:
            raise ValidationError("请指定可导出的评论视图。")
        if "view" in request.query_params:
            from .workspace import read
            from django.http import HttpResponse
            result = read(request)
            return result if isinstance(result, HttpResponse) else success_response(result)
        visible = stores(request.user, READ)
        if store_id is None:
            managed = set(stores(request.user, MANAGE).values_list("pk", flat=True))
            exportable = set(stores(request.user, EXPORT).values_list("pk", flat=True))
            from . import delivery, rules
            from .configuration import can_set_defaults
            from .models import ReviewDefaults
            from apps.permissions.services import check_user_permission
            defaults = ReviewDefaults.objects.filter(tenant=request.user.tenant).first()
            reason = ("非内部员工" if request.user.user_type != "internal" else
                      "缺少管理商品评论权限" if not check_user_permission(request.user, MANAGE) else "店铺不在评论管理授权范围")
            result = {"outbound": rules.OUTBOUND_ALLOWED, "can_set_defaults": bool(managed) and can_set_defaults(request.user),
                      "stores": []}
            for s in visible.select_related("reviewpolicy").order_by("name"):
                supported = s.platform.platform_type != "tiktok"
                result["stores"].append(dict(id=s.pk, code=s.code, name=s.name, platform=s.platform.platform_type,
                    site=s.country_code, manage=s.pk in managed, can_export=s.pk in exportable,
                    readonly_reason=("" if s.pk in managed else reason) if supported else "平台接口未核实",
                    delivery_overrides=[k for k, v in delivery.values(getattr(s, "reviewpolicy", None)).items() if v is not None],
                    delivery=delivery.effective(defaults, getattr(s, "reviewpolicy", None)) if supported else {}))
            if request.query_params.get("initial") == "1" and result["stores"]:
                from .workspace import classified, stats, notification_gaps
                scope = [item["id"] for item in result["stores"]]
                rows = ProductReview.objects.filter(store_id__in=scope, removed_at=None)
                dates = {k: request.query_params[k] for k in ("start", "end") if k in request.query_params}
                summary = stats(classified(rows, scope), dict(dates, overview="1"), timezone.now())
                result["overview"] = dict(summary, badge=summary["open"], notification_gaps=notification_gaps(managed, dates))
            return success_response(result)
        store = get_object_or_404(visible, pk=store_id)
        config = ReviewSettings.objects.filter(store=store).first() or ReviewSettings(store=store)
        filters = Filters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        f = filters.validated_data
        qs = ProductReview.objects.filter(store=store, removed_at=None).select_related("attempt__operator")
        beijing = ZoneInfo("Asia/Shanghai")
        if "start" in f:
            qs = qs.filter(posted__gte=datetime.combine(f["start"], time.min, beijing))
        if "end" in f:
            qs = qs.filter(posted__lte=datetime.combine(f["end"], time.max, beijing))
        for key, lookup in (("stars", "stars"), ("product", "product__icontains"), ("sku", "sku__icontains")):
            if key in f:
                qs = qs.filter(**{lookup: f[key]})
        if f.get("state") == "history":
            qs = qs.filter(attempt__isnull=False).order_by("-attempt__created", "-pk")
        else:
            qs = qs.order_by("-posted", "-pk")
            if f.get("state") == "sent":
                qs = qs.filter(replied=True)
            elif f.get("state") == "open":
                qs = qs.filter(replied=False, attempt__isnull=True)
            elif f.get("state") == "blocked":
                qs = qs.exclude(replied=True).exclude(replied=False, attempt__isnull=True)
        offset = (f["page"]-1)*30
        rows = []
        manage = may_manage(request.user, store_id)
        for review in qs[offset:offset+30]:
            attempt = getattr(review, "attempt", None)
            rows.append(dict(
                id=review.pk, product=review.product, sku=review.sku, posted=review.posted,
                stars=review.stars, text=review.text, images=review.images, response=review.response,
                replied=review.replied, suggested=decision(review, config)[1] if manage else "",
                attempt=dict(status=attempt.status, content=attempt.content, time=attempt.created,
                             operator=attempt.operator.username, automatic=attempt.automatic) if attempt and manage else None,
            ))
        return success_response(dict(rows=rows, count=qs.count(), manage=manage, status=config.status,
                                     last_sync=config.last_sync, settings=SettingsInput(config).data if manage else None))

    def post(self, request, store_id, action):
        store = get_object_or_404(stores(request.user, MANAGE), pk=store_id)
        if store.platform.platform_type == "tiktok":
            raise ValidationError("TikTok Shop 卖家评论接口尚未核实。")
        if action == "settings":
            serializer = SettingsInput(data=request.data)
            serializer.is_valid(raise_exception=True)
            with transaction.atomic():
                config, _ = ReviewSettings.objects.select_for_update().get_or_create(store=store, defaults={"editor": request.user})
                data = serializer.validated_data
                policy, _ = ReviewPolicy.objects.select_for_update().get_or_create(store=store, defaults={"editor": request.user})
                from .alerts import DEFAULT
                require_trial(request.user, store, policy, config, data, {**DEFAULT, **policy.alerts}, request.data.get("trial_proof"))
                if data["auto_enabled"] and not config.auto_enabled:
                    config.enabled_since = timezone.now()
                config.editor = request.user
                for key, value in data.items():
                    setattr(config, key, value)
                config.save()
                policy.version += 1
                policy.editor = request.user
                policy.save()
                ReviewEvent.objects.create(store=store, actor=request.user, kind="config", action="兼容配置保存",
                                           status="saved", data={"version": policy.version})
            return success_response()
        if action == "sync":
            config, _ = ReviewSettings.objects.get_or_create(store=store, defaults={"editor": request.user})
            return success_response(submit_sync(config, request.user, reuse=request.data.get("reuse_recent") is True, retry=request.data.get("retry")))
        if action in ("reply", "confirm-preview"):
            pk = serializers.IntegerField(min_value=1).run_validation(request.data.get("id"))
            content = serializers.CharField(max_length=500).run_validation(request.data.get("content"))
            review = get_object_or_404(ProductReview, pk=pk, store=store)
            try:
                if action == "confirm-preview":
                    return success_response(confirm_preview(review, request.user, content))
                proof = request.data.get("proof") if request.data.get("confirmed") is True else ""
                status = send(pk, store, request.user, content, proof=proof if isinstance(proof, str) else "")
            except ReviewUnavailable as error:
                raise ValidationError(str(error)) from None
            return success_response({"status": status})
        from .workspace import write
        return success_response(write(request, store, action))
