"""One externally clocked SyncJob per authorized Lazada PH store."""
from contextlib import contextmanager
from datetime import date, timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .lazada_ads_sync import ZONE
from .lazada_api_models import LazadaAdsState, LazadaAdsPeriod
from .models import SyncJob, SyncRun


def managed(job):
    return (job.resource_type == "advertising_report" and job.schedule_type == "cron"
            and job.integration_config.platform == "lazada" and "lazada_slot" in job.sync_scope)


def next_slot(job, now=None):
    now = timezone.localtime(now or timezone.now(), ZONE)
    i = job.sync_scope["lazada_slot"]
    slots = [(8, 10+5*i), (8, 30+3*i), (9, 10+5*i), (9, 55+2*i),
             *((h, 3*i) for h in (10, 14, 18, 22)), (23, 30+i)]
    for hour, minute in slots:
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at > now:
            return at
    return (now + timedelta(days=1)).replace(hour=8, minute=10+5*i, second=0, microsecond=0)


def validate(job):
    auth = job.store_authorization
    cfg = job.integration_config
    if not (managed(job) and auth and auth.tenant_id == job.tenant_id == cfg.tenant_id
            and auth.integration_config_id == cfg.pk and auth.region == "PH"
            and cfg.environment == "production" and cfg.status != "disabled"
            and cfg.network_enabled and cfg.sync_read_enabled and auth.status == "active"
            and (not auth.expires_at or auth.expires_at > timezone.now())):
        raise ValidationError("请核对 Lazada 店铺授权与只读配置。")


@transaction.atomic
def register(state, slot):
    if slot not in (0, 1, 2) or not state.enabled or state.authorization.store_id != state.store_id:
        raise ValidationError("无效的店铺或时间配置。")
    job, created = SyncJob.objects.select_for_update().get_or_create(
        tenant_id=state.tenant_id, store_authorization=state.authorization, resource_type="advertising_report",
        defaults=dict(integration_config=state.authorization.integration_config, schedule_type="cron",
                      max_retry_count=0, sync_scope={"lazada_slot": slot, "execution_mode": "live_readonly"}))
    validate(job)
    if job.sync_scope["lazada_slot"] != slot:
        raise ValidationError("原任务时段与当前配置不一致。")
    if created:
        job.next_run_at = next_slot(job)
        job.save(update_fields=["next_run_at"])
    return job


@contextmanager
def execution(state, key, *, manual_user=None):
    now = timezone.now()
    with transaction.atomic():
        job = SyncJob.objects.select_for_update().filter(
            tenant_id=state.tenant_id, store_authorization__store_id=state.store_id,
            resource_type="advertising_report", integration_config__platform="lazada").get()
        if not managed(job) or job.store_authorization_id != state.authorization_id:
            raise ValidationError("店铺与任务绑定已变化。")
        if not job.is_enabled or job.status in ("disabled", "running") or job.lock_token:
            if manual_user:
                raise ValidationError("任务已停用或正在执行。")
            run = None
        else:
            run, created = SyncRun.objects.get_or_create(
                tenant_id=state.tenant_id, sync_job=job, idempotency_key=key,
                defaults=dict(run_id=uuid4().hex, started_at=now, enqueued_at=now,
                              masked_log={"execution_mode": "live_readonly", "trigger": "manual" if manual_user else "cron",
                                          "actor_id": (manual_user or state.actor).pk}))
            if created:
                job.status = "running"
                job.lock_token = run.run_id
                job.lock_acquired_at = job.last_run_at = now
                job.lock_expires_at = now + timedelta(minutes=10)
                job.save()
            else:
                run = None
    if run is None:
        yield None
        return
    try:
        validate(job)
        yield run
    except Exception:
        run.status = "failed"
        run.failed_count = 1
        run.error_code = "LAZADA_ADS_SYNC"
        run.masked_error_message = "核对授权、快照完整性及采集状态，未覆盖已保存报表。"
        raise
    else:
        run.status = "success"
    finally:
        with transaction.atomic():
            locked = SyncJob.objects.select_for_update().get(pk=job.pk)
            if locked.lock_token == run.run_id:
                run.finished_at = timezone.now()
                run.save()
                locked.status = "idle" if run.status == "success" else "failed"
                locked.lock_token = ""
                locked.lock_acquired_at = locked.lock_expires_at = None
                locked.next_run_at = next_slot(locked)
                locked.save()


def manual(job, actor, history_date):
    from .management.commands.sync_lazada_ads import collect_history, sync_store
    now = timezone.localtime(timezone.now(), ZONE)
    state = LazadaAdsState.objects.filter(tenant_id=job.tenant_id, enabled=True,
        store_id=job.store_authorization.store_id, authorization_id=job.store_authorization_id).first()
    if not state:
        raise ValidationError("未找到已启用的店铺采集配置。")
    try:
        day = date.fromisoformat(history_date) if history_date else now.date()
    except (ValueError, TypeError):
        raise ValidationError("日期格式应为 YYYY-MM-DD。") from None
    if history_date and day >= now.date():
        raise ValidationError("仅可恢复过去日期。")
    if not history_date and (now.hour, now.minute) < (8, 10 + 5 * job.sync_scope["lazada_slot"]):
        raise ValidationError("请在早间日报时段后操作。")
    from .lazada_api_service import scoped_authorizations
    if not scoped_authorizations(actor, execute=True).filter(pk=state.authorization_id).exists():
        raise ValidationError("无此店铺的只读执行权限。")
    key = f"lz:manual:{day}:{now:%Y%m%d%H%M}"
    try:
        with execution(state, key, manual_user=actor) as run:
            if not run:
                raise ValidationError("该分钟内已提交，请查看运行记录。")
            state.refresh_from_db()
            if not state.enabled or state.authorization_id != job.store_authorization_id:
                raise ValidationError("采集配置已变更。")
            if history_date:
                collect_history(state, day, cache_only=True)
                if not LazadaAdsPeriod.objects.filter(state=state, kind="smax_history", start=day, end=day,
                        data__totals={k: state.published["stores"][0]["order"]["series"][k][
                            state.published["days"].index(day.isoformat())] for k in ("spend", "revenue")}).exists():
                    raise ValidationError("历史快照不完整。")
            else:
                calls = sync_store(state.actor, state.authorization_id, day)
                if state.intraday and now.hour >= 10:
                    calls += sync_store(state.actor, state.authorization_id, day, "intraday")
                run.skipped_count = int(not calls)
            return run
    except Exception as exc:
        raise ValidationError("未完成，请检查运行记录、店铺授权和历史快照完整性。") from exc
