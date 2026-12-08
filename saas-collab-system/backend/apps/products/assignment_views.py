import re
from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from apps.common.responses import success_response
from apps.audit.services import write_operation_log
from apps.permissions.ui_p5_scopes import filter_product_spus
from .models import ProductSPU, ProductSPUAssignment
from .permissions import ProductBusinessPermission

class AssignmentPermission(ProductBusinessPermission):
    read_permission_code = write_permission_code = "products.master.manage"

class AssignmentInput(serializers.Serializer):
    owner_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False)
    leader_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)

def users(request):
    return get_user_model().objects.filter(tenant=request.user.tenant, is_active=True, user_type="internal")

def scoped(request):
    return filter_product_spus(request.user, ProductSPU.objects.filter(tenant=request.user.tenant), "products.master.manage")

def person(user):
    return {"id": user.pk, "name": user.full_name or user.username, "username": user.username}

def payload(spu):
    assignment = ProductSPUAssignment.objects.filter(spu=spu).select_related("leader").first()
    owners = list(assignment.owners.order_by("pk")) if assignment else []
    leader = assignment.leader if assignment else None
    return {"owner_ids": [u.pk for u in owners], "leader_id": leader.pk if leader else None, "owners": [person(u) for u in owners], "leader": person(leader) if leader else None}

def save(request, spu, values):
    before = payload(spu)
    ids = set(values.get("owner_ids", before["owner_ids"]))
    leader = values.get("leader_id", before["leader_id"])
    required = ids | ({leader} if leader else set())
    if set(users(request).filter(pk__in=required).values_list("pk", flat=True)) != required:
        raise ValidationError("人员必须是当前租户启用的内部用户。")
    assignment, _ = ProductSPUAssignment.objects.get_or_create(spu=spu)
    assignment.leader_id = leader
    assignment.save(update_fields=["leader"])
    assignment.owners.set(ids)
    after = payload(spu)
    write_operation_log(tenant=request.user.tenant, user=request.user, module="products", action="product_spu.assignment", object_type="ProductSPU", object_id=spu.pk, before_data=before, after_data=after)
    return after

@api_view(["GET"])
@permission_classes([AssignmentPermission])
def assignment_options(request):
    return success_response([person(u) for u in users(request).order_by("username")])

@api_view(["GET", "PATCH"])
@permission_classes([AssignmentPermission])
@transaction.atomic
def assignment_detail(request, pk):
    spu = get_object_or_404(ProductSPU.objects.filter(tenant=request.user.tenant, pk__in=scoped(request).values("pk")).select_for_update(of=("self",)), pk=pk)
    if request.method == "GET":
        return success_response(payload(spu))
    data = AssignmentInput(data=request.data)
    data.is_valid(raise_exception=True)
    return success_response(save(request, spu, data.validated_data))

def resolve_rows(request):
    rows = request.data.get("rows")
    if request.FILES.get("file"):
        from openpyxl import load_workbook
        upload = request.FILES["file"]
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError("Excel文件不得超过5MB")
        try:
            workbook = load_workbook(upload, read_only=True, data_only=True)
            iterator = workbook.worksheets[0].iter_rows(values_only=True)
            headers = list(next(iterator))
            if headers[:4] != ["spu_code", "legacy_spu_code", "owner_names", "leader_name"]:
                raise ValueError("模板列头不符")
            rows = []
            for number, values in enumerate(iterator, 2):
                if not any(v is not None for v in values):
                    continue
                rows.append({**dict(zip(headers[:4], values[:4])), "row_number": number})
                if len(rows) > 500:
                    raise ValueError("最多500行")
            workbook.close()
        except Exception as exc:
            raise ValidationError("Excel读取失败，请检查模板和行数") from exc
        request._assignment_source_rows = rows
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValidationError("每次须提供1至500行。")
    people = list(users(request))
    results, seen = [], set()
    for number, row in enumerate(rows, 2):
        result = {"row_number": row.get("row_number", number) if isinstance(row, dict) else number, "errors": []}
        try:
            if not isinstance(row, dict):
                raise ValueError("行必须为对象")
            matches = []
            for field in ("spu_code", "legacy_spu_code"):
                code = str(row.get(field) or "").strip()
                if code:
                    found = list(scoped(request).filter(**{field: code}).values_list("pk", flat=True)[:2])
                    if len(found) != 1:
                        raise ValueError("SPU编码不存在、无权限或匹配多条")
                    matches.append(found[0])
            if not matches or len(set(matches)) != 1:
                raise ValueError("新旧SPU编码不一致或未填写")
            if matches[0] in seen:
                raise ValueError("同一SPU重复出现")
            seen.add(matches[0])
            def lookup(name):
                found = [u for u in people if u.username == name]
                if not found:
                    found = [u for u in people if u.full_name == name]
                if len(found) != 1:
                    raise ValueError("人员不存在、停用、非内部用户或重名：" + name)
                return found[0].pk
            names = re.split(r"[;；、\n]+", str(row.get("owner_names") or ""))
            leader = str(row.get("leader_name") or "").strip()
            result.update(spu_id=matches[0], owner_ids=sorted({lookup(n.strip()) for n in names if n.strip()}), leader_id=lookup(leader) if leader else None)
        except ValueError as exc:
            result["errors"].append(str(exc))
        result["status"] = "error" if result["errors"] else "ready"
        results.append(result)
    return results

@api_view(["POST"])
@permission_classes([AssignmentPermission])
@transaction.atomic
def assignment_import(request):
    results = resolve_rows(request)
    valid = all(r["status"] == "ready" for r in results)
    if request.path.rstrip("/").endswith("import"):
        if not valid:
            raise ValidationError({"rows": results})
        for row in results:
            spu = get_object_or_404(ProductSPU.objects.filter(tenant=request.user.tenant, pk__in=scoped(request).values("pk")).select_for_update(of=("self",)), pk=row["spu_id"])
            save(request, spu, row)
    return success_response({"results": results, "valid": valid, "error_count": sum(bool(r["errors"]) for r in results), "count": len(results), "rows": getattr(request, "_assignment_source_rows", request.data.get("rows"))})

@api_view(["GET"])
@permission_classes([AssignmentPermission])
def assignment_template(request):
    from io import BytesIO
    from django.http import HttpResponse
    from openpyxl import Workbook
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "SPU负责人"
    sheet.append(["spu_code", "legacy_spu_code", "owner_names", "leader_name"])
    notes = workbook.create_sheet("说明")
    notes.append(["新旧SPU编码至少填一项，同时填写必须对应同一SPU；负责人以分号或顿号分隔，优先填写账号；负责人和组长留空表示清空；最多500行。"])
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="spu-assignments.xlsx"'
    return response
