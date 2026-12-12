from celery import shared_task
from django.conf import settings
from .models import READ_SOURCES
from time import monotonic


def _bounded_sync_guard(lease, deadline):
    from .sync_checkpoint import SyncSliceExpired

    def check(progress=None):
        if monotonic() >= deadline:
            raise SyncSliceExpired("Readonly discount sync execution slice exhausted.")
        lease.check(progress)
        if monotonic() >= deadline:
            raise SyncSliceExpired("Readonly discount sync execution slice exhausted.")
    return check


@shared_task(acks_late=False, max_retries=0)
def execute(batch_id):
    if not getattr(settings, "DISCOUNTS_WORKERS_ENABLED", False):
        from .models import Attempt, Batch
        Batch.objects.filter(pk=batch_id, status="queued").update(status="dispatch_failed", message="折扣执行服务未启用；未调用平台。")
        Attempt.objects.filter(batch_id=batch_id, status="queued").update(status="dispatch_failed", message="执行服务未启用")
        from .notice import after_finish
        after_finish(batch_id)
        return
    from .services import run_batch
    from .models import Batch
    if Batch.objects.filter(pk=batch_id, source__in=READ_SOURCES, status="queued").exists():
        from .sync_state import SyncLease
        lease = SyncLease.claim()
        if lease is None:
            execute.apply_async(args=[batch_id], queue="shopee-flash-sync", countdown=10, retry=False)
            return
        try:
            run_batch(batch_id, sync_guard=_bounded_sync_guard(lease, monotonic() + 180))
        finally:
            lease.release()
        if Batch.objects.filter(pk=batch_id, source__in=READ_SOURCES, status="queued").exists():
            execute.apply_async(args=[batch_id], queue="shopee-flash-sync", countdown=10, retry=False)
    else:
        run_batch(batch_id)


@shared_task(acks_late=False, max_retries=0)
def notify_executor(batch_id):
    from .notice import deliver
    deliver(batch_id)
