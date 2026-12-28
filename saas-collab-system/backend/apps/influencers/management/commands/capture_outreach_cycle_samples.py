from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.models import ConnectionCapability, MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient, _default_transport
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed

from ...models import OutreachCycleSnapshot, OutreachTask
from ...outreach_cycle_metrics import collect_product_capture, count_sample_creators
from ...outreach_cycle_storage import (
    _expected_kind, _local_date, _scope, _start, completed_window, store_capture,
    store_completed_window, window_rows,
)
from ...scopes import filter_queryset


SAFE_VALIDATION_REASONS = frozenset({
    "Capture crossed a business-day boundary",
    "Platform pagination or total could not be verified",
    "Invalid application time window",
    "Invalid sample application response",
    "Invalid sample application cursor",
    "Invalid sample application row",
    "Unexpected product or unresolved application identity",
    "Invalid sample application status",
    "Missing sample application status",
    "Pending-only query returned a different application status",
    "Missing or invalid sample application create_time",
    "Task scope changed while collecting evidence",
})


PENDING_CAPTURE_MAX_PAGES = 40


class OutreachCycleCaptureFailed(CommandError):
    def __init__(self, exc, *, platform_code, http_status):
        self.reason = type(exc).__name__
        if isinstance(exc, ValueError) and str(exc) in SAFE_VALIDATION_REASONS:
            self.reason = str(exc)
        code = "" if platform_code is None else str(platform_code)
        self.platform_code = code if code.isascii() and code.isdecimal() and len(code) <= 12 else None
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        super().__init__(f"Capture failed without storing a snapshot: {self.reason}")


class Command(BaseCommand):
    help = "Read one TikTok product's sample applications for a due outreach cycle observation."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--task-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--commit", action="store_true", help="Persist complete evidence; otherwise preview counts only.")
        parser.add_argument("--preview-task-window", action="store_true",
                            help="Read only: count creators by application create_time in the task window.")
        parser.add_argument("--capture-completed-window", action="store_true",
                            help="Use the completed task's exact application window; --commit stores evidence.")
        parser.add_argument("--pending-daily", action="store_true",
                            help="Observe distinct pending sample applicants on the current task day.")

    def handle(self, *, tenant_id, task_id, actor_id, commit, preview_task_window=False,
               capture_completed_window=False, pending_daily=False, **options):
        if sum((preview_task_window, capture_completed_window, pending_daily)) > 1:
            raise CommandError("Choose one outreach capture mode")
        if preview_task_window and commit:
            raise CommandError("A task-window preview cannot be persisted")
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
        window = None
        closed = None
        if capture_completed_window:
            closed = completed_window(task, moment)
            if closed is None:
                raise CommandError("Task must be completed with a valid time window")
            start, end, kind = closed
            window = (start, end)
            overlapping = OutreachTask.objects.filter(
                tenant_id=tenant_id, store_id=task.store_id, external_product_id=task.external_product_id,
                is_deleted=False, started_at__lt=end,
            ).exclude(pk=task.pk).exclude(status=OutreachTask.Status.CANCELLED).filter(
                Q(finalized_at__isnull=True) | Q(finalized_at__gt=start),
            ).exists()
            if overlapping:
                raise CommandError("Another task overlaps the same store and product window")
            if commit and window_rows(task, start, end).filter(kind=kind).exists():
                self.stdout.write("Snapshot already recorded; no request sent.")
                return
        elif preview_task_window:
            window = (task.started_at, task.finalized_at or moment)
            if window[0] is None or not window[0] < window[1] <= moment:
                raise CommandError("Task has no valid started-at and cutoff timestamps")
        if closed is None:
            kind = "window_preview" if preview_task_window else _expected_kind(task, moment, pending_daily=pending_daily)
        if kind is None:
            raise CommandError("No eligible capture for the current task state")
        day, start, scope = _local_date(moment), _start(task, pending_daily=pending_daily), _scope(task)
        if pending_daily:
            window = (start, moment)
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
        response_status = None

        def transport(*args, **kwargs):
            nonlocal platform_code, response_status
            platform_code = response_status = None
            response = _default_transport(*args, **kwargs)
            response_status = response.status_code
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
            body = {"product_id": product}
            if pending_daily:
                body["status"] = "PENDING"
            payload = client._request(
                "/affiliate_seller/202508/sample_applications/search", query=query,
                body=body, method="POST",
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            if pending_daily and isinstance(data, dict):
                rows = data.get("sample_applications")
                if isinstance(rows, list) and any(
                    isinstance(row, dict) and row.get("status") != "PENDING" for row in rows
                ):
                    raise ValueError("Pending-only query returned a different application status")
            return data

        try:
            client = TikTokReadonlyClient(auth.integration_config, auth,
                                          http_client=PlatformHttpClient(max_retries=0, transport=transport))
            capture = collect_product_capture(
                scope, day, fetch_page, created_between=window, pending_only=pending_daily,
                **({"max_pages": PENDING_CAPTURE_MAX_PAGES} if pending_daily else {}),
            )
            if _local_date(timezone.now()) != day:
                raise ValueError("Capture crossed a business-day boundary")
            if not capture.complete:
                raise ValueError("Platform pagination or total could not be verified")
            created = False
            if commit and closed is not None:
                _, created = store_completed_window(capture, start=closed[0], end=closed[1], moment=moment, kind=kind)
            elif commit:
                _, created = store_capture(capture, captured_at=moment, cycle_started_at=start, pending_daily=pending_daily)
        except (APIException, ValueError) as exc:
            status = getattr(exc, "http_status", None)
            if status == 429 or platform_code in {"36009002", "45101004"}:
                delay = max(600, getattr(exc, "retry_after", None) or 0)
                if platform_code == "45101004":
                    delay = max(86400, delay)
                raise OutreachCycleRateLimited(delay) from None
            raise OutreachCycleCaptureFailed(
                exc, platform_code=platform_code, http_status=status or response_status,
            ) from None
        if window is not None:
            applicants, approved, unverified = count_sample_creators(capture)
            self.stdout.write(f"{kind} {window[0].isoformat()} to {window[1].isoformat()}: "
                              f"applicants={applicants} confirmed_approved={approved} unverified_approval={unverified}"
                              f" snapshot_created={created}")
        else:
            self.stdout.write(f"{kind} {day}: {len(capture.applications)} sample applications; snapshot_created={created}")


class OutreachCycleRateLimited(CommandError):
    def __init__(self, retry_after):
        super().__init__("TikTok rate limited the request; no snapshot stored.")
        self.retry_after = retry_after
