from celery import shared_task
from django.conf import settings


@shared_task(acks_late=False, max_retries=0)
def execute(batch_id):
    if not getattr(settings, "DISCOUNTS_WORKERS_ENABLED", False):
        from .models import Attempt, Batch
        Batch.objects.filter(pk=batch_id, status="queued").update(status="dispatch_failed", message="折扣执行服务未启用；未调用平台。")
        Attempt.objects.filter(batch_id=batch_id, status="queued").update(status="dispatch_failed", message="执行服务未启用")
        return
    from .services import run_batch
    run_batch(batch_id)
