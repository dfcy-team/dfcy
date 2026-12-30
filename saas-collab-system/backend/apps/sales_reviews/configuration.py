"""Section inheritance. Store rows remain the effective settings used by workers."""
from copy import deepcopy

from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.masterdata.models import StoreMaster
from . import delivery
from .models import ReviewDefaults, ReviewPolicy, ReviewSettings, ReviewEvent
from .service import MANAGE, stores

FIELDS = {
    "base": ("stars", "good", "interval", "sync_minutes", "hour", "recheck_hours"),
    "reply": ("templates", "rules"),
    "topics": ("topic_levels", "topic_rules", "negative", "severe"),
    "alerts": ("product_limits", "event_rules"),
    "clock": ("hours", "severe_hours", "calendar", "threshold", "repeat", "escalation_hours"),
    "notice": ("reports_enabled", "report_time", "weekly_day", "weekly_time", "report_scopes", "channel_rules", "channels", "recipients", "owner", "supervisor", "auto_assign"),
}
ROOT = {"templates", "rules", "interval", "sync_minutes", "hour"}


def snapshot(data, section):
    values = {key: deepcopy((data if key in ROOT else data["alerts"]).get(key)) for key in FIELDS[section]}
    for optional in ("topic_levels", "channel_rules"):
        if optional in values and values[optional] is None:
            values[optional] = {}
    # The form round-trips tuple defaults as JSON lists and absent event rules as {}.
    if section == "topics" and values["topic_rules"] is not None:
        values["topic_rules"] = {name: list(terms) for name, terms in values["topic_rules"].items()}
    if section == "alerts" and values["event_rules"] is None:
        values["event_rules"] = {}
    return values


def merge(data, values):
    for key, value in values.items():
        if value is not None or key in ("owner", "supervisor", "calendar", "sync_minutes"):
            (data if key in ROOT else data["alerts"])[key] = deepcopy(value)


def can_set_defaults(user):
    supported = StoreMaster.objects.filter(tenant=user.tenant, status="active",
                                          platform__platform_type__in=["shopee", "lazada"])
    return supported.exists() and not supported.exclude(pk__in=stores(user, MANAGE).values("pk")).exists()


@transaction.atomic
def apply_sections(store, user, data, mode, names, expected):
    from .workspace import config_data
    if (not names and (mode != "defaults" or "delivery" not in data)) or not set(names) <= FIELDS.keys():
        raise ValidationError("请选择有效设置区域")
    if mode == "defaults" and not can_set_defaults(user):
        raise PermissionDenied()
    defaults, _ = ReviewDefaults.objects.select_for_update().get_or_create(
        tenant=user.tenant, defaults={"editor":user})
    if defaults.version != expected:
        raise ValidationError("全局配置已更新，请重新加载")
    if mode == "defaults":
        source = ReviewPolicy.objects.filter(store=store).values_list("version", flat=True).first() or 0
        if source != data["version"]:
            raise ValidationError("配置已更新，请重新加载")
        if "delivery" in data:
            changed = delivery.change(defaults, data["delivery"], store, user)
            if not names and not changed:
                raise ValidationError("没有配置变更")
        for name in names:
            values = snapshot(data, name)
            if name == "reply":
                for rule in values["rules"]:
                    rule["enabled"] = False
            defaults.sections[name] = values
        defaults.version += 1
        defaults.editor = user
        defaults.save()
        if not names:
            return dict(updated=0, defaults_version=defaults.version)
        targets = stores(user, MANAGE).exclude(platform__platform_type="tiktok").order_by("pk")
    else:
        if set(names) - defaults.sections.keys():
            raise ValidationError("所选区域尚无全局默认设置")
        targets = [store]
    updated = 0
    for target in targets:
        cfg, _ = ReviewSettings.objects.select_for_update().get_or_create(store=target, defaults={"editor":user})
        policy, created = ReviewPolicy.objects.select_for_update().get_or_create(store=target, defaults={"editor":user})
        if mode == "restore" and policy.version != data["version"]:
            raise ValidationError("配置已更新，请重新加载")
        overrides = set(policy.overrides if policy.overrides is not None else ([] if created else FIELDS))
        if mode == "restore":
            overrides.difference_update(names)
        selected = set(names) - overrides
        if not selected:
            continue
        target.reviewpolicy = policy
        target.reviewsettings = cfg
        current = config_data(target)
        before = {key: snapshot(current, key) for key in selected}
        for key in selected:
            merge(current, defaults.sections[key])
        from .alerts import eligible
        alerts = current["alerts"]
        people = {alerts["owner"], alerts["supervisor"], *alerts["recipients"]}
        for rule in alerts.get("event_rules", {}).values():
            people.update(rule["recipients"])
        if any(not eligible(target, pk) for pk in people if pk):
            raise ValidationError("存在无目标店铺权限的员工，未修改任何店铺")
        if "reply" in selected:
            cfg.templates, cfg.rules, cfg.auto_enabled = current["templates"], current["rules"], False
            cfg.save(update_fields=["templates", "rules", "auto_enabled", "updated"])
        policy.alerts = alerts
        policy.interval, policy.hour, policy.sync_minutes = current["interval"], current["hour"], current["sync_minutes"]
        policy.overrides = sorted(overrides)
        policy.version += 1
        policy.editor = user
        policy.save()
        ReviewEvent.objects.create(store=target, actor=user, kind="config", status="saved",
            action="恢复继承" if mode=="restore" else "全局默认更新",
            data=dict(version=policy.version, sections=sorted(selected), before=before,
                      after={key:snapshot(current,key) for key in selected}))
        updated += 1
    return dict(updated=updated, defaults_version=defaults.version)


def copy_sections(source, user, data):
    from types import SimpleNamespace
    from rest_framework import serializers as sz
    from .workspace import config_data, ids, write
    from .alerts import eligible
    sections = sz.ListField(child=sz.ChoiceField(choices=list(FIELDS)), allow_empty=False).run_validation(
        data.get("sections"))
    targets = list(dict.fromkeys(ids(data.get("targets"))))
    confirm = sz.BooleanField().run_validation(data.get("confirm", False))
    versions = sz.DictField(child=sz.IntegerField(min_value=0)).run_validation(data.get("versions", {}))
    src = config_data(source)
    if src["version"] != data.get("version"):
        raise ValidationError("来源配置已变化，请重新加载")
    allowed = stores(user, MANAGE).exclude(platform__platform_type="tiktok").in_bulk(targets)
    rows = []
    from .alerts import default_owner, routes

    def receivers(shop, alerts):
        owner = default_owner(shop, alerts)
        return routes(shop, alerts, owner and owner.pk, "首次预警")

    for pk in targets:
        row = dict(id=pk, reason="", saved=False, changed=[])
        rows.append(row)
        if pk not in allowed or pk == source.pk:
            row["reason"] = "只读、平台不适用或非有效目标"
            continue
        target = allowed[pk]
        proposed = config_data(target)
        original = deepcopy(proposed["alerts"])
        differences = []
        row["version"] = proposed["version"]
        if confirm and versions.get(str(pk)) != proposed["version"]:
            row["reason"] = "未预览或目标配置已变化"
            continue
        for key in sections:
            values = snapshot(src, key)
            if key == "reply":
                existing = {t["name"] for t in proposed["templates"]}
                if any(t["name"] in existing for t in values["templates"]):
                    row["reason"] = "存在同名模板，不覆盖原配置"
                    break
                for rule in values["rules"]:
                    rule["enabled"] = False
                values["templates"] = proposed["templates"] + values["templates"]
                values["rules"] = proposed["rules"] + values["rules"]
            before = snapshot(proposed, key)
            if values != before:
                differences.extend(dict(section=key, field=k, before=before[k], after=v)
                                   for k, v in values.items() if v != before[k])
                row["changed"].append(key)
                merge(proposed, values)
        if row["reason"]:
            continue
        alerts = proposed["alerts"]
        people = {alerts["owner"], alerts["supervisor"], *alerts["recipients"]}
        for event in alerts.get("event_rules", {}).values():
            people.update(event["recipients"])
        if any(not eligible(target, person) for person in people if person):
            row["reason"] = "人员无目标店铺权限或已停用"
        elif not row["changed"]:
            row["reason"] = "无需变更"
        elif not confirm:
            row["differences"] = differences
            row["receivers"] = dict(before=receivers(target, original), after=receivers(target, alerts))
        elif confirm:
            try:
                with transaction.atomic():
                    current = ReviewPolicy.objects.select_for_update().filter(store_id=source.pk).first()
                    if (current.version if current else 0) != src["version"]:
                        raise ValidationError("来源配置已变化")
                    if not stores(user, MANAGE).filter(pk=pk).exists():
                        raise PermissionDenied()
                    write(SimpleNamespace(user=user, data=proposed), target, "configure")
                    row["saved"] = True
            except (ValidationError, PermissionDenied):
                row["reason"] = "配置、人员或权限已变化，请重新预览"
    return dict(rows=rows)
