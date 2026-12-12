"""Non-executable sheet snapshots, scoped to the submitting account."""
from datetime import timedelta
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from .models import Batch, Preview
from .permissions import require_stores, stores_for

SOURCE = "sheet_draft"
TTL = timedelta(days=30)
FIELDS = {"spu":255, "spec1":255, "spec2":255, "price":40, "start":40, "end":40}


class Conflict(APIException):
    status_code = 409
    default_detail = "草稿已在其他页面更新，请重新打开或另存为。"


def scoped(user, platform):
    stores_for(user, platform, "view")
    stores_for(user, platform, "execute")
    return Preview.objects.filter(user=user, tenant=user.tenant, platform=platform, source=SOURCE)


def completed(user, platform, ids):
    return {str(pk) for pk in Batch.objects.filter(user=user, tenant=user.tenant, platform=platform,
        source="quick", status="succeeded", pk__in=ids).values_list("pk", flat=True)}


def get_one(query, pk, user, platform, revision=None):
    try:
        key = uuid.UUID(str(pk))
    except ValueError:
        raise ValidationError("草稿编号无效。") from None
    obj = query.filter(pk=key, expires_at__gt=timezone.now()).first()
    if not obj or (obj.request.get("batch") and completed(user, platform, [obj.request["batch"]])):
        raise ValidationError("草稿已过期、已执行或不可用。")
    if revision is not None and obj.fingerprint != revision:
        raise Conflict()
    return obj


def validate(user, platform, rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        raise ValidationError("草稿须有 1 至 200 行。")
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - FIELDS.keys() - {"store_id","activity_ids","time_mode"}:
            raise ValidationError("不支持的草稿字段。")
        if any(not isinstance(row.get(k,""),str) or len(row.get(k,"")) > size for k,size in FIELDS.items()):
            raise ValidationError("草稿单元格内容无效或过长。")
        store = row.get("store_id","")
        if store != "":
            if type(store) is not int or not 0 < store < 2**63:
                raise ValidationError("草稿店铺编号无效。")
            ids.add(store)
        acts = row.get("activity_ids",[])
        if (not isinstance(acts,list) or len(acts)>200 or any(type(x) is not int or not 0<x<2**63 for x in acts)
                or (acts and (not store or platform=="lazada")) or row.get("time_mode","keep") not in ("keep","set")):
            raise ValidationError("草稿活动或时间格式无效。")
    if ids:
        require_stores(user,platform,sorted(ids),"view")
        require_stores(user,platform,sorted(ids),"execute")


def header(obj, name, count):
    return {"id":str(obj.pk), "name":name, "count":count, "revision":obj.fingerprint,
            "saved_at":obj.expires_at-TTL, "expires_at":obj.expires_at}


def read(user, platform, key, page):
    query = scoped(user,platform)
    if key != "list":
        obj = get_one(query,key,user,platform)
        rows = obj.request["rows"]
        validate(user,platform,rows)
        return {**header(obj,obj.request["name"],len(rows)), "rows":rows}
    # Sort scalar IDs only. Never load sheet payloads while listing drafts.
    ids = list(query.filter(expires_at__gt=timezone.now()).order_by("-expires_at","pk")
               .values_list("pk",flat=True)[(page-1)*20:page*20+1])
    from django.db.models import F
    meta = query.filter(pk__in=ids[:20]).defer("request","targets").annotate(
        title=F("request__name"), count=F("request__count"), submitted=F("request__batch")).in_bulk()
    done = completed(user,platform,[m.submitted for m in meta.values() if m.submitted])
    return {"rows":[header(meta[i],meta[i].title,meta[i].count) for i in ids[:20]
                    if i in meta and meta[i].submitted not in done], "more":len(ids)>20, "page":page}


def prune(query, user, platform):
    expired = list(query.filter(expires_at__lte=timezone.now())
                   .values_list("pk",flat=True)[:20])
    if expired:
        query.filter(pk__in=expired, expires_at__lte=timezone.now()).delete()
    refs = list(query.filter(request__batch__isnull=False).values_list("pk","fingerprint","request__batch")[:20])
    done = completed(user,platform,[pk for _,_,pk in refs])
    if done:
        from django.db.models import Q
        matches = Q()
        for key, revision, pk in refs:
            if pk in done:
                matches |= Q(pk=key, fingerprint=revision, request__batch=pk)
        query.filter(matches).delete()


@transaction.atomic
def mutate(user, platform, data):
    query = scoped(user, platform)
    action = data.get("action")
    if action not in ("save","delete") or set(data)-{"action","id","revision","name","rows"}:
        raise ValidationError("草稿操作无效。")
    obj = None
    if "id" in data or "revision" in data or action=="delete":
        obj = get_one(query.select_for_update(), data.get("id"),user,platform,data.get("revision") or "")
        if action=="delete":
            obj.delete()
            return {"deleted":True}
    name = data.get("name")
    if not isinstance(name,str) or not 1 <= len(name.strip()) <= 60:
        raise ValidationError("草稿名称须为 1 至 60 个字。")
    rows = data.get("rows")
    validate(user, platform, rows)
    if obj is None:
        obj = Preview(user=user,tenant=user.tenant,platform=platform,source=SOURCE,targets=[])
    obj.request = {"name":name.strip(), "rows":rows, "count":len(rows)}
    obj.fingerprint = uuid.uuid4().hex
    obj.expires_at = timezone.now()+TTL
    obj.save()
    transaction.on_commit(lambda:prune(query,user,platform),robust=True)
    return header(obj,name.strip(),len(rows))


@transaction.atomic
def submit(user, platform, data, request_id, numbers, ref):
    from .direct import enqueue
    existing = Batch.objects.filter(tenant=user.tenant,request_id=request_id).exists()
    batch = enqueue(user,platform,data,request_id,numbers)
    if existing or ref is None:
        return batch
    if not isinstance(ref,dict) or set(ref)!={"id","revision"}:
        raise ValidationError("草稿版本无效。")
    obj = get_one(scoped(user,platform).select_for_update(),ref["id"],user,platform,ref["revision"] or "")
    rows = obj.request["rows"]
    # Bind only the exact submitted sheet revision. A later save drops this link.
    nonblank = [n for n,row in enumerate(rows,1) if row.get("store_id") or row.get("activity_ids")
                or any(row.get(k) for k in FIELDS) or row.get("time_mode")=="set"]
    if nonblank != numbers:
        raise Conflict()
    for n, config in zip(numbers,data["configs"]):
        row = rows[n-1]
        for k, value in config.items():
            cell = row.get(k, "keep" if k=="time_mode" else [] if k=="activity_ids" else "")
            if (cell.strip() if isinstance(cell,str) else cell) != value:
                raise Conflict()
    obj.request["batch"] = str(batch.pk)
    obj.save(update_fields=["request"])
    return batch
