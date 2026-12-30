"""TikTok targeted invitation recipients; never mix in Feishu invitation rows."""
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = "/affiliate_seller/202508/target_collaborations/"


SINCE = datetime(2026, 12, 1, tzinfo=BJ)


def binding(task):
    key = [task.tenant_id, task.pk, task.store_id, task.task_no,
           task.external_product_id, task.dispatch_time.isoformat()]
    if task.status == "completed":
        key.extend(["completed", task.finalized_at.isoformat()])
    return key


def cached(task):
    db = os.environ.get("OUTREACH_SEND_DB")
    if not db:
        return None
    try:
        snapshot = json.loads(Path(db).with_name(f"target-invites-{task.tenant_id}.json").read_text(encoding="utf-8"))
        row = snapshot["results"][str(task.pk)]
        if snapshot["tenant"] == task.tenant_id and row["binding"] == binding(task) and all(
            type(row[k]) is int and row[k] >= 0 for k in ("invite", "matched", "recipients")
        ):
            return row, snapshot["captured"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def fetch(request, product, start, end):
    rows = {}
    for state in ("VALID", "CANCELING", "COMPLETED"):
        tokens, ids = set(), set()
        token = None
        expected = None
        for _ in range(200):
            query = {"page_size": 50}
            if token:
                query["page_token"] = token
            data = request(ROOT + "search", query, {
                "collaboration_status": state,
                "search_param": {"keyword_type": "PRODUCT_ID", "keyword": product},
            })
            page = data["target_collaborations"]
            if not isinstance(page, list):
                raise ValueError("missing_page")
            if "total_count" in data:
                count = int(data["total_count"])
                if expected is not None and count != expected:
                    raise ValueError("changing_total")
                expected = count
            for item in page:
                key = str(item["id"])
                created = int(item["create_time"])
                if not key.isdigit() or created <= 0 or rows.get(key, created) != created:
                    raise ValueError("invalid_invitation")
                ids.add(key)
                rows[key] = created
            token = data.get("next_page_token")
            if not token:
                if expected is not None and len(ids) != expected:
                    raise ValueError("partial_page")
                break
            if token in tokens:
                raise ValueError("pagination_loop")
            tokens.add(token)
        else:
            raise ValueError("page_limit")

    for key, created in rows.items():
        if not start <= created <= end:
            continue
        detail = request(ROOT + key, {}, None)["target_collaboration"]
        products = {str(p["id"]) for p in detail["products"]}
        if product not in products:
            continue
        if str(detail.get("id", key)) != key or detail.get("next_page_token"):
            raise ValueError("partial_detail")
        people = {}
        for person in detail["creators"]:
            uid = person["creator_open_id"]
            if not uid:
                raise ValueError("missing_creator")
            people[uid] = person.get("username") or ""
        if len(people) != int(detail["creator_invited_count"]):
            raise ValueError("partial_recipients")
        yield created, people


def api(task):
    from apps.integrations.models import MarketplaceStoreAuthorization, ConnectionCapability
    from apps.integrations.net_guard import PlatformHttpClient
    from apps.integrations.readonly_clients import TikTokReadonlyClient

    auth = MarketplaceStoreAuthorization.objects.select_related("integration_config").get(
        tenant_id=task.tenant_id, store_id=task.store_id, platform="tiktok", status="active")
    if "seller.affiliate_collaboration.read" not in auth.scopes or not ConnectionCapability.objects.filter(
        authorization=auth, capability_code="AFFILIATE", read_enabled=True, status="active"
    ).exists():
        raise PermissionError("affiliate")
    client = TikTokReadonlyClient(auth.integration_config, auth, http_client=PlatformHttpClient(max_retries=0))

    def request(path, query, body):
        time.sleep(0.4)
        options = {"method": "POST", "body": body} if body is not None else {"method": "GET"}
        return client._request(path, query={"shop_cipher": auth.shop_cipher, **query}, **options)["data"]

    return request


def day_start(task):
    return task.dispatch_time.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)


def distribute(group, invitations, now):
    """Each product search already yields one item per invitation ID."""
    assigned = defaultdict(list)
    windows = [(day_start(t).timestamp(), t.dispatch_time.timestamp(),
                (t.finalized_at if t.status == "completed" else now).timestamp(), t.pk) for t in group]
    for created, people in invitations:
        candidates = [(day, start, pk) for day, start, end, pk in windows if day <= created <= end]
        if not candidates:
            continue
        # Latest dispatch day, then last dispatch by send time or first one that morning.
        def priority(item):
            day, start, pk = item
            return day, start <= created, start if start <= created else -start, -pk
        owner = max(candidates, key=priority)[2]
        assigned[owner].append((created, people))
    return assigned


def calculate(task, invitations, now):
    from apps.influencers.models import SampleFulfillment, normalize_tiktok_username

    handles = defaultdict(dict)
    unique = set()
    sent = 0
    start = day_start(task)
    for created, recipients in invitations:
        if created < start.timestamp() or created > now.timestamp():
            continue
        sent += len(recipients)
        unique.update(recipients)
        for uid, username in recipients.items():
            handle = normalize_tiktok_username(username)
            if handle:
                handles[handle].setdefault(uid, created)
                handles[handle][uid] = min(handles[handle][uid], created)
    matches = 0
    samples = SampleFulfillment.objects.filter(
        tenant_id=task.tenant_id, outreach_task_id=task.pk, store_id=task.store_id,
        sample_sent_at__range=(start, now), is_deleted=False,
    ).exclude(status=SampleFulfillment.Status.CANCELLED).select_related("influencer").prefetch_related("items")
    for sample in samples:
        products = {i.external_product_id for i in sample.items.all() if i.external_product_id}
        if task.external_product_id not in (products or {sample.external_product_id}):
            continue
        owners = handles.get(normalize_tiktok_username(sample.influencer.handle))
        if owners and len(owners) == 1 and min(owners.values()) <= sample.sample_sent_at.timestamp():
            matches += 1
    return dict(binding=binding(task), invite=sent, recipients=len(unique), matched=matches)


def collect(tenant, now):
    from apps.influencers.models import OutreachTask

    from django.db.models import Q

    tasks = OutreachTask.objects.filter(Q(status="in_progress") | Q(status="completed", started_at__gte=SINCE),
                                        tenant_id=tenant, is_deleted=False,
                                        store__platform__platform_type="tiktok")
    groups, results, failed = defaultdict(list), {}, {}
    for task in tasks:
        if not task.dispatch_time or task.dispatch_time > now or not task.external_product_id.isdigit():
            failed[task.task_no] = "invalid_binding"
            continue
        if task.status == "completed":
            if not task.finalized_at or not task.dispatch_time <= task.finalized_at <= now:
                failed[task.task_no] = "invalid_finish"
                continue
        groups[task.store_id, task.external_product_id].append(task)
    for (_, product), group in groups.items():
        try:
            # A change in ownership must invalidate even a closed task's cached count.
            scope = sorted([binding(t) for t in group])
            if all(t.status == "completed" for t in group):
                prior = [cached(t) for t in group]
                if all(item and item[0].get("midnight_scope") == scope for item in prior):
                    results.update({str(t.pk): item[0] for t, item in zip(group, prior)})
                    continue
            first = min(day_start(t) for t in group)
            last = max(t.finalized_at if t.status == "completed" else now for t in group)
            invites = distribute(group, fetch(api(group[0]), product, first.timestamp(), last.timestamp()), now)
            batch = {}
            for task in group:
                end = task.finalized_at if task.status == "completed" else now
                batch[str(task.pk)] = dict(calculate(task, invites[task.pk], end), midnight_scope=scope)
            results.update(batch)
        except Exception as exc:
            for task in group:
                failed[task.task_no] = type(exc).__name__
    return dict(tenant=tenant, captured=now.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S"),
                results=results, failed=failed)

def combined_counts(task, ledger):
    db = os.environ.get("OUTREACH_SEND_DB")
    closed = task.status == "completed" and task.started_at and task.started_at >= SINCE
    if (task.status != "in_progress" and not closed) or task.is_deleted:
        return ledger
    result = dict(ledger or {"message": None, "captured": "", "running": 0, "pending": 0})
    result.update(invite=None, total=None, invite_source="TikTok", invite_captured=None)
    if not db or not task.dispatch_time or (closed and not task.finalized_at):
        return result
    match = cached(task)
    if match:
        row, stamp = match
        if closed:
            stamp = task.finalized_at.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S")
        result.update(invite=row["invite"], matched_samples=row["matched"],
                      invited_people=row["recipients"], invite_captured=stamp)
        if ledger and (ledger["message"] is not None or not (ledger["pending"] or ledger["running"])):
            result["total"] = row["invite"] + (ledger["message"] or 0)
    return result
