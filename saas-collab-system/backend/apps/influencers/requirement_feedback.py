from io import BytesIO
from itertools import islice
import json
import warnings

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.audit.services import write_operation_log
from apps.permissions.services import check_user_permission
from .models import SystemRequirementSource, InfluencerRequirement, InfluencerRequirementDocument, InfluencerRequirementImage
from .requirement_documents import document_uploads, save_documents

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_REQUIREMENT_IMAGES = 6
IMAGE_PREVIEW_EDGE = 480
IMAGE_PREVIEW_BYTES = 32 * 1024
Status = InfluencerRequirement.Status
NEXT_STATUS = {
    Status.PENDING: (Status.ACCEPTED,),
    Status.ACCEPTED: (Status.IN_PROGRESS, Status.COMPLETED),
    Status.IN_PROGRESS: (Status.COMPLETED,),
}


def available_statuses(user, status, accepted_by_id, can_review, assignee_id=None):
    if not can_review:
        return ()
    if user.is_superuser and status == Status.COMPLETED:
        return (Status.IN_PROGRESS,)
    if status == Status.PENDING and assignee_id not in (None, user.pk):
        return ()
    if status == Status.PENDING or user.is_superuser or accepted_by_id == user.pk:
        return NEXT_STATUS.get(status, ())
    return ()


def assigned_to(user):
    return Q(accepted_by_id=user.pk) | Q(accepted_by_id__isnull=True, assignee_id=user.pk)


def source_options(user):
    from apps.permissions.menu_registry import load_menu_registry
    from apps.permissions.models import Permission
    from apps.permissions.services import get_user_permission_codes

    allowed = set(get_user_permission_codes(user, Permission.PermissionType.MENU))
    options = []
    for item in load_menu_registry()["menus"]:
        meta = item["metadata"]
        path = meta.get("path", "")
        if not path.startswith("/") or path.startswith("//") or any(ch in path for ch in ":?#%\\"):
            continue
        if path == "/workflow/requirements" or (not user.is_superuser and item["code"] not in allowed):
            continue
        if meta.get("parent") and meta.get("status", "active") == "active":
            options.append({"path": path, "module": meta["parent"], "name": item["name"]})
    options.append({"path": "/workflow/requirements", "module": "流程协同", "name": "系统需求反馈"})
    return options


from .requirement_reports import inherited, report, LEGACY

class RequirementBase(APIView):
    system = False

    def has_role(self, user, role):
        if self.system:
            return check_user_permission(user, "workflow.requirements." + role)
        return check_user_permission(user, "influencers.requirements." + ("review" if role == "process" else role))

    def scoped(self, user):
        rows = InfluencerRequirement.objects.filter(tenant_id=user.tenant_id)
        if not self.system:
            rows = rows.filter(Q(system_source__isnull=True)|Q(system_source__category=LEGACY))
        if self.has_role(user, "review"):
            return rows
        allowed = Q(author_id=user.pk)
        if self.system and self.has_role(user, "process"):
            allowed |= assigned_to(user)
        elif self.system and inherited(user):
            allowed |= Q(system_source__category=LEGACY, accepted_by_id=user.pk)
        return rows.filter(allowed)

    def validate_assignee(self, user, assignee_id):
        if assignee_id is None:
            return
        person = dispatcher_candidates(user).filter(pk=assignee_id).first()
        if not person or not self.has_role(person, "process"):
            raise serializers.ValidationError({"assignee_id": "请选择本租户有需求处理权限的启用账号。"})


def dispatcher_candidates(user):
    return get_user_model().objects.filter(tenant_id=user.tenant_id, user_type="internal", is_active=True)


def can_edit_requirement(user, author_id, status, can_review, can_submit):
    return can_review or (can_submit and author_id == user.pk and status == Status.PENDING)


def content_revision(pk, title, description, status, image_ids, document_ids):
    payload = json.dumps([pk, title, description, status, image_ids, document_ids], ensure_ascii=False)
    return salted_hmac("influencer-requirement-content", payload, algorithm="sha256").hexdigest()


def image_content(upload):
    if upload.size > MAX_IMAGE_BYTES:
        raise serializers.ValidationError("每张图片不能超过 2 MB。")
    content = upload.read(MAX_IMAGE_BYTES + 1)
    if not content or len(content) > MAX_IMAGE_BYTES:
        raise serializers.ValidationError("图片为空或超过 2 MB。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as image:
                if image.format not in {"JPEG", "PNG", "WEBP"} or image.width * image.height > 20_000_000:
                    raise ValueError("unsupported image")
                image.load()
                # Re-encode without metadata; a small source may expand as JPEG.
                rgb = ImageOps.exif_transpose(image).convert("RGB")
                for max_edge in (None, 2048, 1280):
                    if max_edge is not None:
                        rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    for quality in (90, 75, 60, 45):
                        output = BytesIO()
                        rgb.save(output, format="JPEG", quality=quality)
                        if output.tell() <= MAX_IMAGE_BYTES:
                            return output.getvalue()
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise serializers.ValidationError("请上传有效的 JPG、PNG 或 WebP 图片，像素不能超过 2000 万。")
    raise serializers.ValidationError("图片处理后超过 2 MB，请缩小图片后上传。")


def image_preview(content):
    try:
        with Image.open(BytesIO(content)) as source:
            if source.width * source.height > 20_000_000:
                return None
            source.draft("RGB", (IMAGE_PREVIEW_EDGE, IMAGE_PREVIEW_EDGE))
            image = ImageOps.exif_transpose(source).convert("RGB")
        for edge, quality in ((IMAGE_PREVIEW_EDGE, 72), (360, 64), (240, 55)):
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, format="JPEG", quality=quality, optimize=True)
            if output.tell() <= IMAGE_PREVIEW_BYTES:
                return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return None


class RequirementImpactInput(serializers.Serializer):
    problem_solved = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    estimated_minutes_saved = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=10080)
    priority = serializers.ChoiceField(choices=InfluencerRequirement.Priority.choices, required=False)


class RequirementInput(RequirementImpactInput):
    title = serializers.CharField(max_length=120, label="需求标题")
    description = serializers.CharField(max_length=3000, label="需求说明")
    assignee_id = serializers.IntegerField(required=False, min_value=1)


class RequirementFeedbackPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if user.user_type != "internal" or not user.is_active or not user.tenant_id:
            return False
        if request.method == "POST" and view.system:
            return view.has_role(user, "submit")
        return any(view.has_role(user, role) for role in ("submit", "process", "review"))


class RequirementProgressPermission(RequirementFeedbackPermission):
    def has_permission(self, request, view):
        if view.system and "workflow_action" in request.data:
            return super().has_permission(request, view)
        return super().has_permission(request, view) and (
            view.has_role(request.user, "process") or view.has_role(request.user, "review")
        )


class InfluencerRequirementView(RequirementBase):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request):
        can_review = self.has_role(request.user, "review")
        can_submit = self.has_role(request.user, "submit")
        if "assignee_q" in request.query_params:
            term = request.query_params["assignee_q"].strip()
            if len(term) > 80:
                raise serializers.ValidationError({"assignee_q": "姓名或账号不能超过 80 字。"})
            matches = dispatcher_candidates(request.user)
            if term:
                matches = matches.filter(Q(full_name__icontains=term) | Q(username__icontains=term))
            matches = matches.order_by("username", "id")
            eligible = (person for person in matches.iterator(chunk_size=50) if self.has_role(person, "process"))
            return success_response({"results": [
                {"id": person.pk, "full_name": person.full_name, "username": person.username}
                for person in islice(eligible, 20)
            ]})
        if "dispatcher_q" in request.query_params:
            if not can_review:
                raise PermissionDenied()
            term = request.query_params["dispatcher_q"].strip()
            if not 1 <= len(term) <= 80:
                raise serializers.ValidationError({"dispatcher_q": "请输入 1 至 80 字的姓名或账号。"})
            matches = dispatcher_candidates(request.user).filter(
                Q(full_name__icontains=term) | Q(username__icontains=term)
            ).order_by("username", "id").values("id", "full_name", "username")[:20]
            return success_response({"results": list(matches)})
        rows = self.scoped(request.user)
        moved = SystemRequirementSource.objects.filter(requirement__tenant_id=request.user.tenant_id,category=LEGACY).exists()
        legacy_worker = self.system and moved and inherited(request.user)
        can_process = self.has_role(request.user, "process")
        if self.system:
            scope = request.query_params.get("scope", "mine")
            if scope=="report":
                if not can_review:
                    raise PermissionDenied()
                return report(rows,request.query_params)
            if scope == "todo":
                from .requirement_workflow import todos
                if not can_process and legacy_worker:
                    rows=rows.filter(Q(author_id=request.user.pk,workflow_state__stage="released")|Q(accepted_by_id=request.user.pk,system_source__category=LEGACY))
                return todos(rows,request.user,can_process or legacy_worker,assigned_to)
            if "requirement_id" in request.query_params:
                ident = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(request.query_params["requirement_id"])
                rows = rows.filter(pk=ident)
            if scope == "mine":
                rows = rows.filter(author_id=request.user.pk)
            elif scope == "legacy":
                rows=rows.filter(system_source__category=LEGACY)
            elif scope == "assigned":
                if not can_process and legacy_worker:
                    rows=rows.filter(system_source__category=LEGACY,accepted_by_id=request.user.pk)
                elif not can_process:
                    raise PermissionDenied()
                rows = rows.filter(assigned_to(request.user))
            elif scope == "all":
                if not can_review:
                    raise PermissionDenied()
            else:
                raise serializers.ValidationError({"scope": "无效的需求范围"})
        rows = rows.order_by("-pk")
        paginator = Paginator(rows.values(
            "id", "title", "description", "created_at", "author_id", "author__username", "author__full_name",
            "status", "accepted_at", "accepted_by_id", "accepted_by__username", "accepted_by__full_name",
            "rating", "problem_solved", "estimated_minutes_saved",
            "priority", "dispatcher_id", "dispatcher__full_name", "dispatcher__username",
            "assignee_id", "assignee__full_name", "assignee__username",
        ), 20)
        page = paginator.get_page(request.query_params.get("page", 1))
        results = list(page)
        visible_attachments = [row["id"] for row in results ]
        sources = {source.requirement_id: source for source in
                   SystemRequirementSource.objects.filter(requirement_id__in=visible_attachments)} if self.system else {}
        images = InfluencerRequirementImage.objects.filter(requirement_id__in=visible_attachments).values("id", "requirement_id")
        grouped = {}
        for image in images:
            grouped.setdefault(image["requirement_id"], []).append(image["id"])
        documents = {}
        for doc in InfluencerRequirementDocument.objects.filter(requirement_id__in=visible_attachments).values(
            "requirement_id", "id", "filename", "size_bytes",
        ):
            documents.setdefault(doc.pop("requirement_id"), []).append(doc)
        if self.system:
            from .requirement_workflow import Flow, describe
            workflows = Flow.objects.in_bulk(sources.keys())
        for row in results:
            author_id = row.pop("author_id")
            if self.system:
                source = sources.get(row["id"])
                row.update(source_module=source.source_module if source else "达人管理",
                           source_path=source.source_path if source else "/influencers/requirements",
                           category=source.category if source else "improvement")
            row["can_edit"] = can_edit_requirement(request.user, author_id, row["status"], can_review, can_submit)
            row["image_ids"] = grouped.get(row["id"], [])
            row["documents"] = documents.get(row["id"], [])
            if row["can_edit"]:
                row["content_revision"] = content_revision(
                    row["id"], row["title"], row["description"], row["status"], row["image_ids"],
                    [doc["id"] for doc in row["documents"]],
                )
            accepted_by_id = row.pop("accepted_by_id")
            owner = accepted_by_id or row["assignee_id"]
            row["can_process"] = can_process and (not self.system or owner == request.user.pk or
                                                  (can_review and owner is None) or request.user.is_superuser)
            row["available_statuses"] = available_statuses(
                request.user, row["status"], accepted_by_id, row["can_process"], row["assignee_id"],
            )
            if self.system and source:
                carried=legacy_worker and source.category==LEGACY and accepted_by_id==request.user.pk
                row["workflow"] = describe(workflows.get(row["id"]),request.user,author_id,owner,can_process or carried,row["status"])
                row["available_statuses"] = [s for s in row["available_statuses"] if s == Status.ACCEPTED]
        return success_response({"results": results, "count": paginator.count, "page": page.number,
                                 "source_options": source_options(request.user) if self.system and can_submit else [],
                                 "can_submit": can_submit, "can_process": can_process or legacy_worker,
                                 "has_legacy": moved, "moved": not self.system and moved and check_user_permission(request.user,"workflow.requirements.submit"),
                                 "can_review": can_review, "task_dispatch_available": True,
                                 "assignee_available": True,
                                 "image_edit_available": True, "document_upload_available": True})

    def post(self, request):
        if not self.system and SystemRequirementSource.objects.filter(requirement__tenant_id=request.user.tenant_id,category=LEGACY).exists():
            raise serializers.ValidationError("请从流程协同的系统需求反馈提交。")
        if self.system:
            path = request.data.get("source_path", "/workflow/requirements")
            source = next((item for item in source_options(request.user) if item["path"] == path), None)
            if not source or request.data.get("source_module", source["module"]) != source["module"]:
                raise serializers.ValidationError({"source_path": "请选择有权查看的来源页面"})
            category = serializers.ChoiceField(choices=("feature", "improvement", "bug", "data", "permission")).run_validation(
                request.data.get("category", "improvement")
            )
        form = RequirementInput(data=request.data)
        form.is_valid(raise_exception=True)
        self.validate_assignee(request.user, form.validated_data.get("assignee_id"))
        uploads = request.FILES.getlist("images")
        if len(uploads) > MAX_REQUIREMENT_IMAGES:
            raise serializers.ValidationError(f"最多上传 {MAX_REQUIREMENT_IMAGES} 张图片。")
        contents = [image_content(upload) for upload in uploads]
        documents = document_uploads(request)
        with transaction.atomic():
            row = InfluencerRequirement.objects.create(
                tenant_id=request.user.tenant_id, author=request.user, **form.validated_data,
            )
            if self.system:
                SystemRequirementSource.objects.create(requirement=row, source_module=source["module"],
                                                       source_path=path, category=category)
            InfluencerRequirementImage.objects.bulk_create([
                InfluencerRequirementImage(requirement=row, content=content, position=position)
                for position, content in enumerate(contents)
            ])
            save_documents(row, documents)
            if self.system and row.assignee_id:
                from .requirement_bell import notify
                notify(row, request.user, assignment=True)
        return success_response({"id": row.pk}, status=201)


class RequirementProgressInput(RequirementImpactInput):
    status = serializers.ChoiceField(choices=(Status.ACCEPTED, Status.IN_PROGRESS, Status.COMPLETED), required=False)
    rating = serializers.ChoiceField(choices=InfluencerRequirement.Rating.choices, allow_blank=True, required=False)
    description = serializers.CharField(required=False, max_length=3000)
    dispatcher_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    assignee_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("请填写要更新的字段。")
        return attrs


class RequirementContentInput(serializers.Serializer):
    title = serializers.CharField(max_length=120)
    description = serializers.CharField(max_length=3000)
    content_revision = serializers.RegexField(r"\A[0-9a-f]{64}\Z")
    image_order = serializers.JSONField(required=False)

    def validate(self, attrs):
        if set(self.initial_data) - set(self.fields) - {"images", "documents"}:
            raise serializers.ValidationError("只能修改需求标题、正文或附件。")
        return attrs


def update_requirement_images(row, existing, order, uploads):
    new_keys = {f"new:{i}": upload for i, upload in enumerate(uploads)}
    # Existing requirements above the new cap may retain or remove old images.
    limit = MAX_REQUIREMENT_IMAGES if uploads else max(MAX_REQUIREMENT_IMAGES, len(existing))
    if (
        not isinstance(order, list) or len(order) > limit or len(new_keys) > MAX_REQUIREMENT_IMAGES
        or any(not ((type(key) is int and key in existing) or (isinstance(key, str) and key in new_keys)) for key in order)
        or len(set(order)) != len(order) or not new_keys.keys() <= set(order)
    ):
        raise serializers.ValidationError({"image_order": f"请选择本需求的图片，最多 {MAX_REQUIREMENT_IMAGES} 张且不能重复。"})
    if order == existing and not uploads:
        return False
    contents = {key: image_content(upload) for key, upload in new_keys.items()}
    kept = {key for key in order if type(key) is int}
    row.images.filter(pk__in=set(existing) - kept).delete()
    added = []
    for position, key in enumerate(order):
        if type(key) is int:
            row.images.filter(pk=key).update(position=position)
        else:
            added.append(InfluencerRequirementImage(requirement=row, position=position, content=contents[key]))
    InfluencerRequirementImage.objects.bulk_create(added)
    return True


class RequirementContentConflict(APIException):
    status_code = 409
    default_detail = "需求已变化，请刷新后再修改。"


class InfluencerRequirementContentView(RequirementBase):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    @transaction.atomic
    def patch(self, request, pk):
        can_review = self.has_role(request.user, "review")
        can_submit = self.has_role(request.user, "submit")
        row = get_object_or_404(self.scoped(request.user).select_for_update(), pk=pk)
        if not self.system and hasattr(row,'system_source'):
            raise serializers.ValidationError("需求已迁入系统需求反馈，请从新入口操作。")
        if not can_edit_requirement(request.user, row.author_id, row.status, can_review, can_submit):
            raise PermissionDenied("只有发布人可修改自己的待接收需求，或由审核人员修改。")
        form = RequirementContentInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        image_ids = list(row.images.values_list("pk", flat=True))
        document_ids = list(row.documents.values_list("pk", flat=True))
        revision = content_revision(row.pk, row.title, row.description, row.status, image_ids, document_ids)
        if not constant_time_compare(data["content_revision"], revision):
            raise RequirementContentConflict()
        documents = document_uploads(request, existing_count=len(document_ids))
        uploads = request.FILES.getlist("images")
        if (uploads or "images" in request.data) and "image_order" not in data:
            raise serializers.ValidationError({"image_order": "请提供图片顺序。"})
        images_changed = "image_order" in data and update_requirement_images(row, image_ids, data["image_order"], uploads)
        changed = [field for field in ("title", "description") if getattr(row, field) != data[field]]
        if changed:
            for field in changed:
                setattr(row, field, data[field])
            row.save(update_fields=changed)
        if documents:
            save_documents(row, documents)
        edited = changed + (["images"] if images_changed else []) + (["documents"] if documents else [])
        if edited:
            write_operation_log(
                tenant=request.user.tenant, user=request.user, module="influencers",
                action="requirement_feedback_content_update", object_type="influencer_requirement",
                object_id=row.pk, after_data={"fields": edited},
            )
        return success_response({"id": row.pk})


class InfluencerRequirementProgressView(RequirementBase):
    permission_classes = [IsAuthenticated, RequirementProgressPermission]

    @transaction.atomic
    def patch(self, request, pk):
        if self.system and "workflow_action" in request.data:
            from .requirement_workflow import advance
            row = get_object_or_404(self.scoped(request.user).select_for_update(), pk=pk)
            carried=(row.accepted_by_id==request.user.pk and getattr(getattr(row,'system_source',None),'category',None)==LEGACY and inherited(request.user))
            return advance(row,request,self.has_role(request.user,"process") or carried)
        form = RequirementProgressInput(data=request.data)
        form.is_valid(raise_exception=True)
        changes = form.validated_data
        target = changes.get("status")
        row = get_object_or_404(self.scoped(request.user).select_for_update(), pk=pk)
        if not self.system and hasattr(row,'system_source'):
            raise serializers.ValidationError("需求已迁入系统需求反馈，请从新入口操作。")
        if self.system:
            if target and target != Status.ACCEPTED and hasattr(row,'system_source'):
                raise serializers.ValidationError("请通过评估、排期及验收流程更新系统需求。")
            reviewer = self.has_role(request.user, "review")
            owner = row.accepted_by_id or row.assignee_id
            if target and (not self.has_role(request.user, "process") or
                           (owner != request.user.pk and not (reviewer and owner is None) and not request.user.is_superuser)):
                raise PermissionDenied()
            if not reviewer and (set(changes) != {"status"} or owner != request.user.pk):
                raise PermissionDenied()
        if "assignee_id" in changes:
            if target is not None or row.status != Status.PENDING:
                raise serializers.ValidationError({"assignee_id": "只能为待接收的需求指定完成人，请单独保存。"})
            self.validate_assignee(request.user, changes["assignee_id"])
        if "dispatcher_id" in changes:
            dispatcher_id = changes["dispatcher_id"]
            if dispatcher_id is not None and dispatcher_id != row.dispatcher_id and not dispatcher_candidates(
                request.user
            ).filter(pk=dispatcher_id).exists():
                raise serializers.ValidationError({"dispatcher_id": "请选择本租户已启用的内部账号。"})
        if target is not None:
            if row.accepted_by_id is not None and row.accepted_by_id != request.user.pk and not request.user.is_superuser:
                raise PermissionDenied("该需求已由其他人员接收。")
            if row.status == Status.PENDING and row.assignee_id not in (None, request.user.pk):
                raise PermissionDenied("该需求已指定其他完成人。")
            if target not in available_statuses(request.user, row.status, row.accepted_by_id, True, row.assignee_id):
                raise serializers.ValidationError({"status": "当前进度已变化，请刷新列表后重试。"})
        fields = list(changes)
        before = {field: getattr(row, field) for field in fields if field not in {"description", "problem_solved"}}
        for field, value in changes.items():
            setattr(row, field, value)
        if target == Status.ACCEPTED:
            row.accepted_by = request.user
            row.accepted_at = timezone.now()
            fields.extend(["accepted_by", "accepted_at"])
        row.save(update_fields=fields)
        if self.system and (target or ("assignee_id" in changes and before["assignee_id"] != row.assignee_id)):
            from .requirement_bell import notify
            notify(row, request.user, assignment=not target)
        write_operation_log(
            tenant=request.user.tenant, user=request.user, module="influencers",
            action="requirement_feedback_update", object_type="influencer_requirement", object_id=row.pk,
            before_data=before,
            after_data={**{field: getattr(row, field) for field in before}, "fields": fields},
        )
        return success_response({"id": row.pk, "status": row.status})


class InfluencerRequirementImageView(RequirementBase):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request, pk, image_id):
        requirement = get_object_or_404(self.scoped(request.user), pk=pk)
        image = get_object_or_404(InfluencerRequirementImage, pk=image_id, requirement=requirement)
        content = bytes(image.content)
        if request.query_params.get("variant") == "preview":
            content = image_preview(content)
            if content is None:
                return HttpResponse(status=404, headers={"Cache-Control": "private, no-store"})
        response = HttpResponse(content, content_type="image/jpeg")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class InfluencerRequirementDocumentView(RequirementBase):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request, pk, document_id):
        requirement = get_object_or_404(self.scoped(request.user), pk=pk)
        document = get_object_or_404(InfluencerRequirementDocument, pk=document_id, requirement=requirement)
        response = FileResponse(BytesIO(document.content), as_attachment=True, filename=document.filename,
                                content_type="application/octet-stream")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
