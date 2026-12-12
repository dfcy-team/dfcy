from datetime import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.integrations.lazada_ads_sync import ZONE, sync_store
from apps.integrations.lazada_api_models import LazadaAdsState


class Command(BaseCommand):
    help = "同步已启用的 Lazada 菲律宾广告，重复批次自动跳过"

    def add_arguments(self, parser):
        parser.add_argument("--due", action="store_true", required=True)
        parser.add_argument("--store", type=int, required=True)

    def handle(self, *args, **options):
        now = timezone.localtime(timezone.now(), ZONE)
        if now.time() < time(2, 10):
            return
        states = LazadaAdsState.objects.filter(
            enabled=True, store_id=options["store"]
        ).defer("published", "pending").select_related("actor", "authorization")
        failures = 0
        for state in states:
            auth = state.authorization
            if auth.status != "active" or (auth.expires_at and auth.expires_at <= now):
                LazadaAdsState.objects.filter(pk=state.pk).update(last_error="店铺授权已过期或停用，请重新授权。")
                self.stdout.write(f"{state.store_id} 授权失效，未请求平台")
                continue
            try:
                calls = sync_store(state.actor, auth.pk, now.date())
                if state.intraday and now.time() >= time(12, 10):
                    calls += sync_store(state.actor, auth.pk, now.date(), "intraday")
                self.stdout.write(f"{state.store_id} 请求 {calls} 次")
            except Exception:
                failures += 1
                self.stderr.write(f"{state.store_id} 未完成，请核查权限与同步状态")
        if failures:
            raise CommandError(f"{failures} 家店同步未完成")
