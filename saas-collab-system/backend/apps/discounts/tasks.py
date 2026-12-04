from celery import shared_task
from django.conf import settings
from time import monotonic


def _bounded_sync_guard(lease, deadline):
    from .provider import PlatformFailure

    def check(progress=None):
        if monotonic() >= deadline:
            raise PlatformFailure("Readonly discount sync execution budget exhausted; incomplete cache is not marked successful.")
        lease.check(progress)
        if monotonic() >= deadline:
            raise PlatformFailure("Readonly discount sync execution budget exhausted; incomplete cache is not marked successful.")
    return check


@shared_task(acks_late=False, max_retries=0)
def execute(batch_id):
    if not getattr(settings, "DISCOUNTS_WORKERS_ENABLED", False):
        from .models import Attempt, Batch
        Batch.objects.filter(pk=batch_id, status="queued").update(status="dispatch_failed", message="折扣执行服务未启用；未调用平台。")
        Attempt.objects.filter(batch_id=batch_id, status="queued").update(status="dispatch_failed", message="执行服务未启用")
        return
    from .services import run_batch
    from .models import Batch
    if Batch.objects.filter(pk=batch_id, source="sync", status="queued").exists():
        from .sync_state import SyncLease
        lease = SyncLease.claim()
        if lease is None:
            execute.apply_async(args=[batch_id], queue="shopee-flash-sync", countdown=10, retry=False)
            return
        try:
            run_batch(batch_id, sync_guard=_bounded_sync_guard(lease, monotonic() + 180))
        finally:
            lease.release()
    else:
        run_batch(batch_id)
