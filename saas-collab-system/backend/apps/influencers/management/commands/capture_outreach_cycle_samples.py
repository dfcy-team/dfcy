from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.models import ConnectionCapability, MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient, _default_transport
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed

from ...models import OutreachCycleSnapshot, OutreachTask
from ...outreach_cycle_metrics import collect_product_capture
from ...outreach_cycle_storage import _expected_kind, _local_date, _scope, _start, store_capture
from ...scopes import filter_queryset


class Command(BaseCommand):
    help = "Read one TikTok product's sample applications for a due outreach cycle observation."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--task-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--commit", action="store_true", help="Persist complete evidence; otherwise preview counts only.")

    def handle(self, *, tenant_id, task_id, actor_id, commit, **options):
        actor = get_user_model().objects.filter(pk=actor_id, tenant_id=tenant_id, is_active=True).first()
        if actor is None or not check_user_permission(actor, "integrations.run_live_readonly"):
            raise CommandError("Actor is not authorized for live readonly collection")
        tasks = OutreachTask.objects.filter(
            pk=task_id, tenant_id=tenant_id, is_deleted=False, store__platform__platform_type="tiktok",
        ).select_related("store")
        task = filter_queryset(actor, tasks, "influencers.outreach.manage").first()
        if task is None or not task.external_product_id:
            raise CommandError("Task not found in scope or has no product ID")
        moment = timezone.now()
        kind = _expected_kind(task, moment)
        if kind is None:
            raise CommandError("No baseline, weekly, or final capture is due today")
        day, start, scope = _local_date(moment), _start(task), _scope(task)
        existing = OutreachCycleSnapshot.objects.filter(
            tenant_id=tenant_id, task=task, store_id=scope.store_id, product_id=scope.product_id,
            business_date=day, kind=kind,
        )
        if start is not None:
            existing = existing.filter(cycle_started_at=start, captured_at__gte=start)
        if kind == "final":
            existing = existing.filter(captured_at__gte=task.finalized_at)
        if commit and existing.exists():
            self.stdout.write("Snapshot already recorded; no request sent.")
            return
        authorization = MarketplaceStoreAuthorization.objects.select_related("integration_config").filter(
            tenant_id=tenant_id, store_id=scope.store_id, platform="tiktok", status="active",
        )
        try:
            auth = authorization.get()
        except (MarketplaceStoreAuthorization.DoesNotExist, MarketplaceStoreAuthorization.MultipleObjectsReturned) as exc:
            raise CommandError("Task store has no unique active TikTok authorization") from exc
        if ("seller.affiliate_collaboration.read" not in (auth.scopes or [])
            or not ConnectionCapability.objects.filter(authorization=auth, capability_code="AFFILIATE",
                read_enabled=True, status="active").exists()
            or not integration_values_allowed(actor, "integrations.run_live_readonly", platform="tiktok",
                environment=auth.integration_config.environment, regions=[auth.region],
                config_id=auth.integration_config_id, store_id=auth.store_id)):
            raise CommandError("Affiliate readonly capability or store permission is missing")
        platform_code = None

        def transport(*args, **kwargs):
            nonlocal platform_code
            response = _default_transport(*args, **kwargs)
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = None
            platform_code = str(payload.get("code", "")) if isinstance(payload, dict) else None
            return response

        def fetch_page(product, cursor):
            query = {"shop_cipher": auth.shop_cipher, "page_size": 50}
            if cursor:
                query["page_token"] = cursor
            payload = client._request(
                "/affiliate_seller/202508/sample_applications/search", query=query,
                body={"product_id": product}, method="POST",
            )
            return payload.get("data") if isinstance(payload, dict) else None

        try:
            client = TikTokReadonlyClient(auth.integration_config, auth,
                                          http_client=PlatformHttpClient(max_retries=0, transport=transport))
            capture = collect_product_capture(scope, day, fetch_page)
            if _local_date(timezone.now()) != day:
                raise ValueError("Capture crossed a business-day boundary")
            if not capture.complete:
                raise ValueError("Platform pagination or total could not be verified")
            created = False
            if commit:
                _, created = store_capture(capture, captured_at=moment, cycle_started_at=start)
        except (APIException, ValueError) as exc:
            status = getattr(exc, "http_status", None)
            if status == 429 or platform_code in {"36009002", "45101004"}:
                delay = max(600, getattr(exc, "retry_after", None) or 0)
                if platform_code == "45101004":
                    delay = max(86400, delay)
                raise OutreachCycleRateLimited(delay) from None
            reason = type(exc).__name__
            raise CommandError(f"Capture failed without storing a snapshot: {reason}") from None
        self.stdout.write(f"{kind} {day}: {len(capture.applications)} sample applications; snapshot_created={created}")


class OutreachCycleRateLimited(CommandError):
    def __init__(self, retry_after):
        super().__init__("TikTok rate limited the request; no snapshot stored.")
        self.retry_after = retry_after
