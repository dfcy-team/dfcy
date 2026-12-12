"""Read-only sync freshness and the shared, renewable serial-sync lease."""
import time
from datetime import timedelta
from pathlib import Path

from django.db.models import OuterRef, Subquery, Q
from django.utils import timezone

from .models import AppPacer, Attempt, public_attempt_target
from .provider import PlatformFailure


class SyncLease:
    key = "discounts:sync:global"

    def __init__(self, token):
        self.token = token

    @classmethod
    def claim(cls):
        now = timezone.now()
        AppPacer.objects.get_or_create(pk=cls.key, defaults={"next_at": now})
        token = now + timedelta(seconds=90)
        return cls(token) if AppPacer.objects.filter(pk=cls.key, next_at__lte=now).update(next_at=token) else None

    def _renew(self):
        now = timezone.now()
        token = now + timedelta(seconds=90)
        if not AppPacer.objects.filter(pk=self.key, next_at=self.token, next_at__gt=now).update(next_at=token):
            raise PlatformFailure("同步排队租约已失效；请核对执行记录后重试。")
        self.token = token

    @staticmethod
    def memory_usage():
        memory = Path("/proc/meminfo")
        if not memory.exists():
            return None
        available = next(int(line.split()[1]) for line in memory.read_text().splitlines() if line.startswith("MemAvailable:"))
        rss = next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines() if line.startswith("VmRSS:"))
        return available, rss

    def check(self, progress=None):
        self._renew()
        for attempt in range(13):
            usage = self.memory_usage()
            if usage is None:
                return
            available, rss = usage
            if rss > 768 * 1024:
                raise PlatformFailure(f"任务进程内存{rss // 1024}MiB超过768MiB保护线，已停止本店；未标记同步成功。")
            if available >= 768 * 1024:
                if attempt and progress:
                    progress("内存余量已恢复，继续逐活动同步")
                return
            if attempt == 12:
                raise PlatformFailure(f"主机可用内存{available // 1024}MiB低于768MiB，等待60秒仍未恢复；本店未标记同步成功，请稍后重试。")
            if progress:
                progress(f"内存保护等待：可用{available // 1024}MiB，已等待{attempt * 5}/60秒")
            time.sleep(5)
            self._renew()

    def release(self):
        if self.token is not None:
            AppPacer.objects.filter(pk=self.key, next_at=self.token).update(next_at=timezone.now())
            self.token = None


def latest_validations(attempts, ids):
    # Sort only narrow metadata. MySQL filesort must never carry validation JSON.
    pending, result, cursor = set(ids), {}, None
    while pending:
        query = attempts.filter(store_id__in=pending)
        if cursor:
            query = query.filter(Q(created_at__lt=cursor[0]) | Q(created_at=cursor[0], pk__lt=cursor[1]))
        rows = list(query.order_by("-created_at", "-pk").values("pk", "store_id", "created_at")[:200])
        if not rows:
            break
        values = dict(attempts.filter(pk__in=[row["pk"] for row in rows], target__has_key="validation").order_by().values_list("pk", "target__validation"))
        for row in rows:
            if row["store_id"] in pending and row["pk"] in values:
                result[row["store_id"]] = values[row["pk"]]
                pending.remove(row["store_id"])
        cursor = rows[-1]["created_at"], rows[-1]["pk"]
    return result


def store_sync_states(tenant, platform, ids):
    attempts = Attempt.objects.filter(batch__tenant=tenant, batch__platform=platform, batch__source="sync")
    latest = attempts.filter(store_id=OuterRef("store_id")).order_by("-created_at", "-pk")
    success = attempts.filter(store_id=OuterRef("store_id"), status="succeeded").filter(
        Q(target__scope="full") | ~Q(target__has_key="scope")).order_by("-finished_at", "-pk")
    rows = attempts.filter(store_id__in=ids, pk=Subquery(latest.values("pk")[:1])).annotate(
        last_success=Subquery(success.values("finished_at")[:1]),
        public_target=public_attempt_target()).values(
            "store_id", "status", "message", "public_target", "batch_id", "batch__status", "last_success", "finished_at")
    rows = list(rows)
    validations = latest_validations(attempts, [row["store_id"] for row in rows])
    now = timezone.now()
    result = {}
    for row in rows:
        row["target"] = row["public_target"]
        last = row["last_success"]
        pending = row["status"] == "queued" and row["batch__status"] in {"queued", "running"}
        status = "running" if pending and row["target"].get("started_at") else "queued" if pending else row["status"]
        validation = validations.get(row["store_id"]) or {}
        result[row["store_id"]] = {"status": status, "message": row["message"], "batch_id": str(row["batch_id"]),
            "scope": row["target"].get("scope") or "full", "last_success_at": last, "stale": last is None or now - last >= timedelta(hours=24),
            "validation": validation, "activities": row["target"].get("activities", 0), "items": row["target"].get("items", 0)}
    return result
