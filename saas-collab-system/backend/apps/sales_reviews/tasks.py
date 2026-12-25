from celery import shared_task


@shared_task
def dispatch_review_sync():
    from .models import ReviewSettings
    for pk in ReviewSettings.objects.filter(scheduled=True).values_list("pk", flat=True):
        sync_reviews.apply_async(args=[pk], queue="sales-reviews", retry=False)


@shared_task
def sync_reviews(pk, actor_id=None):
    from apps.accounts.models import CustomUser
    from .models import ReviewSettings
    from .service import may_manage, synchronize, ReviewUnavailable
    config = ReviewSettings.objects.select_related("store__platform", "editor").get(pk=pk)
    if actor_id is None and not config.scheduled:
        return
    actor = CustomUser.objects.get(pk=actor_id) if actor_id else config.editor
    if not may_manage(actor, config.store_id):
        ReviewSettings.objects.filter(pk=pk).update(status="店铺管理权限已失效")
        return
    if not ReviewSettings.objects.filter(pk=pk).exclude(status="同步中").update(status="同步中"):
        return
    try:
        synchronize(config)
    except ReviewUnavailable as error:
        ReviewSettings.objects.filter(pk=pk).update(status=str(error))
    except Exception:
        ReviewSettings.objects.filter(pk=pk).update(status="同步未完成，请核对平台授权及接口状态")
