"""Version-bound sidecar metadata for runtime settings rejected by old workers."""
from django.conf import settings
from django.utils import timezone
from apps.configcenter.models import ConfigChangeLog

HU_DETAIL_KEY = "hualei_contract_approved"


def legacy_hualei_approval():
    return getattr(settings, "HUALEI_WMS_CONTRACT_APPROVED", False) is True


def hualei_value_for_version(version, *, fallback=None):
    """Read immutable approval metadata attached to a parent runtime version."""
    if version is None:
        return legacy_hualei_approval() if fallback is None else fallback
    if not isinstance(version.value, dict):
        return False
    rows = ConfigChangeLog.objects.filter(
        config_key=version.config_key, scope_key=version.scope_key,
        to_version__lte=version.version,
        action__in=(ConfigChangeLog.Action.CREATE_VERSION, ConfigChangeLog.Action.ROLLBACK),
        masked_detail__has_key=HU_DETAIL_KEY,
    ).order_by("-to_version", "-id")
    for row in rows:
        detail = row.masked_detail if isinstance(row.masked_detail, dict) else {}
        if HU_DETAIL_KEY not in detail:
            continue
        parent = type(version).objects.filter(
            config_key=version.config_key, scope_key=version.scope_key, version=row.to_version,
        ).first()
        if row.to_version == version.version:
            return detail[HU_DETAIL_KEY] if type(detail[HU_DETAIL_KEY]) is bool else False
        if (parent and parent.approved_by_id and parent.approved_by_id != parent.created_by_id
                and parent.effective_at <= timezone.now()
                and parent.status in {"effective", "superseded"}):
            return detail[HU_DETAIL_KEY] if type(detail[HU_DETAIL_KEY]) is bool else False
    return legacy_hualei_approval() if fallback is None else fallback


def split_hualei_runtime_value(value, *, current_version=None):
    """Strip the unsupported Hu key before old-schema runtime validation."""
    import copy
    result = copy.deepcopy(value)
    if not isinstance(result, dict):
        return result, None
    platforms = result.get("platforms")
    if not isinstance(platforms, dict):
        return result, None
    if "hualei_wms" not in platforms:
        return result, None
    hu = platforms.pop("hualei_wms")
    if not isinstance(hu, dict) or set(hu) != {"contract_approved"} or type(hu["contract_approved"]) is not bool:
        from django.core.exceptions import ValidationError
        raise ValidationError("platforms.hualei_wms must contain only a boolean contract_approved.")
    return result, hu["contract_approved"]


ESTP_DETAIL_KEY = "estp_contract_approved"

def estp_value_for_version(version, *, fallback=None):
    """Read immutable approval metadata attached to a parent runtime version."""
    if version is None:
        return False if fallback is None else fallback
    if not isinstance(version.value, dict):
        return False
    rows = ConfigChangeLog.objects.filter(
        config_key=version.config_key, scope_key=version.scope_key,
        to_version__lte=version.version,
        action__in=(ConfigChangeLog.Action.CREATE_VERSION, ConfigChangeLog.Action.ROLLBACK),
        masked_detail__has_key=ESTP_DETAIL_KEY,
    ).order_by("-to_version", "-id")
    for row in rows:
        detail = row.masked_detail if isinstance(row.masked_detail, dict) else {}
        if ESTP_DETAIL_KEY not in detail:
            continue
        parent = type(version).objects.filter(
            config_key=version.config_key, scope_key=version.scope_key, version=row.to_version,
        ).first()
        if row.to_version == version.version:
            return detail[ESTP_DETAIL_KEY] if type(detail[ESTP_DETAIL_KEY]) is bool else False
        if (parent and parent.approved_by_id and parent.approved_by_id != parent.created_by_id
                and parent.effective_at <= timezone.now()
                and parent.status in {"effective", "superseded"}):
            return detail[ESTP_DETAIL_KEY] if type(detail[ESTP_DETAIL_KEY]) is bool else False
    return False if fallback is None else fallback


def split_estp_runtime_value(value, *, current_version=None):
    """Strip the unsupported ESTP key before old-schema runtime validation."""
    import copy
    result = copy.deepcopy(value)
    if not isinstance(result, dict):
        return result, None
    platforms = result.get("platforms")
    if not isinstance(platforms, dict):
        return result, None
    if "estp_wms" not in platforms:
        return result, None
    hu = platforms.pop("estp_wms")
    if not isinstance(hu, dict) or set(hu) != {"contract_approved"} or type(hu["contract_approved"]) is not bool:
        from django.core.exceptions import ValidationError
        raise ValidationError("platforms.estp_wms must contain only a boolean contract_approved.")
    return result, hu["contract_approved"]


def effective_estp_contract():
    from apps.configcenter.models import TenantConfigVersion
    from .production_settings import runtime_snapshot
    version = TenantConfigVersion.objects.filter(pk=runtime_snapshot().get("version_id"),
        config_key="integrations.production.runtime", scope_key="system", approved_by__isnull=False).first()
    if version is None or version.approved_by_id == version.created_by_id:
        return False
    return estp_value_for_version(version)
