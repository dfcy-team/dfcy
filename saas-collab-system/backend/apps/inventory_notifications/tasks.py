from django.conf import settings
from datetime import timedelta
import time
from celery import shared_task
from django.utils import timezone
from django.db.models import Q,F
from .models import Reminder,Delivery
from .services import prepare,deliver
@shared_task(name='inventory_notifications.dispatch',queue='inventory-notifications',ignore_result=True,soft_time_limit=50,time_limit=55)
def dispatch():
    if not getattr(settings, "INVENTORY_REMINDERS_ENABLED", False):
        return {"status": "disabled"}
    deadline=time.monotonic()+35
    for pk in Reminder.objects.filter(enabled=True,next_run_at__lte=timezone.now()).filter(Q(next_retry_at__isnull=True)|Q(next_retry_at__lte=timezone.now())).order_by('next_run_at','pk').values_list('pk',flat=True)[:100]:
        if time.monotonic()>=deadline:return
        try:prepare(pk)
        except Exception:Reminder.objects.filter(pk=pk).update(last_error='生成报表失败，等待重试')
    due=Delivery.objects.filter(state='pending').filter(Q(next_attempt_at__isnull=True)|Q(next_attempt_at__lte=timezone.now())).order_by('next_attempt_at','pk')
    for pk in due.values_list('pk',flat=True)[:200]:
        if time.monotonic()>=deadline:return
        try:
            from .feishu_adapter import send_delivery
            deliver(pk,feishu_adapter=send_delivery)
        except Exception as exc:
            Delivery.objects.filter(pk=pk,state='pending').update(error=str(exc)[:300],attempts=F('attempts')+1,next_attempt_at=timezone.now()+timedelta(minutes=5))
