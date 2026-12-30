"""Import the read-only export of the specified Feishu view; dry run by default."""
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.masterdata.models import StoreMaster
from apps.influencers.models import OutreachCRMRow
from apps.influencers.outreach_crm import FIELDS, INVITE_FIELDS, MULTI, RATES
from apps.integrations.feishu_identity_service import FeishuIdentityService
from apps.integrations.models import FeishuConnection


SOURCES = {
    "im": ("MNMMbxvKSavruWsX7JicStF8nVf", "tbldTJ6Oe5Q0BmEh", "vewB3cWsie"),
    "invite": ("XS9Obtdoja4BH6sbSNqcc0ygnTc", "tblGNOc49KZ7gjhi", "vewcG8Lbie"),
}


def fetch_view(tenant_id, channel="im"):
    service = FeishuIdentityService()
    connection = FeishuConnection.objects.filter(tenant_id=tenant_id, enabled=True).first()
    base, table, view = SOURCES[channel]
    path = f"/open-apis/bitable/v1/apps/{base}/tables/{table}/records?view_id={view}&page_size=200"
    items, seen, total = [], set(), None
    for page in service._get_pages(path=path, token=service._tenant_token(connection), message="建联 CRM 读取失败"):
        if total is None:
            total = page["total"]
        if page["total"] != total or total > 100000:
            raise CommandError("分页期间记录数变更或超出上限")
        items.extend(page["items"])
        if not page["has_more"]:
            break
        token = page.get("page_token")
        if not token or token in seen or not page["items"] or len(items) >= total:
            raise CommandError("飞书分页异常，未导入")
        seen.add(token)
    return {"table": table, "view": view, "items": items, "total": total}


def normalize(fields, channel):
    values = {}
    for key in (INVITE_FIELDS if channel == "invite" else FIELDS):
        value = fields.get(key)
        if key in ("店铺名", "创建时间"):
            continue
        if key == "下发人":
            value = (value or {}).get("name")
        elif key == "父记录":
            value = ", ".join(r for link in (value or []) for r in (link.get("record_ids") or []))
        elif key in RATES and value not in (None, ""):
            try:
                ratio = Decimal(str(value))
                if not ratio.is_finite() or not 0 <= ratio <= 1:
                    raise CommandError("飞书佣金比例超出 0 到 1 范围")
                value = format((ratio * 100).normalize(), "f")
            except InvalidOperation as exc:
                raise CommandError("佣金格式错误") from exc
        elif key in MULTI:
            if value is not None and (not isinstance(value, list) or any(not isinstance(v, str) for v in value)):
                raise CommandError(f"{key} 必须是多选列表")
            value = value or []
        elif isinstance(value, list):
            value = "".join(segment.get("text") or "" for segment in value)
        elif value is not None:
            if not isinstance(value, (str, int)):
                raise CommandError(f"{key} 不支持此字段类型")
            value = str(value).strip()
        values[key] = value
    return values


def import_rows(snapshot, tenant_id, apply, channel="im"):
    _, table, view = SOURCES[channel]
    if snapshot.get("table") != table or snapshot.get("view") != view:
        raise CommandError("来源表或视图不匹配")
    records = snapshot["items"]
    if not records or snapshot["total"] != len(records):
        raise CommandError("快照不完整")
    stores = defaultdict(list)
    for store in StoreMaster.objects.filter(tenant_id=tenant_id, platform__platform_type="tiktok"):
        stores[store.name.strip()].append(store.pk)
    seen, accepted = set(), {}
    counts = Counter(total=len(records))
    for record in records:
        rid, fields = record["record_id"], record["fields"]
        if not rid or rid in seen:
            raise CommandError("重复或无效的记录 ID")
        seen.add(rid)
        shop = (fields.get("店铺名") or "").strip()
        if not shop:
            counts["missing_store"] += 1
            continue
        if len(stores[shop]) != 1:
            counts["unmatched_store"] += 1
            continue
        created = datetime.fromtimestamp(int(fields["创建时间"]) / 1000, tz=timezone.utc)
        accepted[rid] = (stores[shop][0], created, normalize(fields, channel))
    with transaction.atomic():
        existing = {r.source_id: r for r in OutreachCRMRow.objects.filter(
            tenant_id=tenant_id, source_id__isnull=False).select_for_update()}
        for rid, (store_id, created, fields) in accepted.items():
            row = existing.get(rid)
            if row and row.channel != channel:
                raise CommandError("来源记录 ID 跨渠道冲突")
            if row and row.store_id != store_id:
                counts["store_changed"] += 1
                continue
            if row and row.fields == fields and row.created_at == created:
                counts["unchanged"] += 1
                continue
            counts["updated" if row else "created"] += 1
            if apply:
                if row:
                    row.version += 1
                else:
                    row = OutreachCRMRow(tenant_id=tenant_id, store_id=store_id, source_id=rid, channel=channel)
                row.fields, row.created_at = fields, created
                row.save()
    return dict(counts)


class Command(BaseCommand):
    help = "读取飞书建联 CRM 的完整 JSON 快照，默认仅核对；指定 --apply 才写入"

    def add_arguments(self, parser):
        parser.add_argument("--tenant", type=int, required=True)
        parser.add_argument("--channel", choices=tuple(SOURCES), default="im")
        parser.add_argument("--from-feishu", action="store_true", help="通过租户已配置的飞书连接读取原视图")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        if options["tenant"] != 1:
            raise CommandError("该飞书视图只绑定原业务租户")
        try:
            snapshot = fetch_view(options["tenant"], options["channel"]) if options["from_feishu"] else json.load(sys.stdin)
            counts = import_rows(snapshot, options["tenant"], options["apply"], options["channel"])
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise CommandError("记录结构异常，已停止导入") from exc
        self.stdout.write(json.dumps(dict(applied=options["apply"], **counts)))
