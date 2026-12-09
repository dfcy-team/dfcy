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
from .models import InfluencerRequirement, InfluencerRequirementDocument, InfluencerRequirementImage
from .requirement_documents import document_uploads, save_documents
from .requirement_tracking import AlreadyTracked, linked_issues, tracking_rows, tracking_rule

MAX_IMAGE_BYTES = 2 * 1024 * 1024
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


def scoped_requirements(user):
    rows = InfluencerRequirement.objects.filter(tenant_id=user.tenant_id)
    if not check_user_permission(user, "influencers.requirements.review"):
        rows = rows.filter(author_id=user.pk)
    return rows


def dispatcher_candidates(user):
    return get_user_model().objects.filter(tenant_id=user.tenant_id, user_type="internal", is_active=True)


def can_complete_requirement(user):
    return check_user_permission(user, "influencers.requirements.review")


def validate_assignee(user, assignee_id):
    if assignee_id is None:
        return
    candidate = dispatcher_candidates(user).filter(pk=assignee_id).first()
    if candidate is None or not can_complete_requirement(candidate):
        raise serializers.ValidationError({"assignee_id": "请选择本租户有需求处理权限的启用账号。"})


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
    permission_codes = ("influencers.requirements.submit", "influencers.requirements.review")
    message = "无权访问达人模块需求反馈。"

    def has_permission(self, request, view):
        user = request.user
        return user.user_type == "internal" and any(
            check_user_permission(user, code) for code in self.permission_codes
        )


class RequirementProgressPermission(RequirementFeedbackPermission):
    permission_codes = ("influencers.requirements.review",)
    message = "只有需求审核人员可以接收或更新进度。"


class InfluencerRequirementView(APIView):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request):
        can_review = check_user_permission(request.user, "influencers.requirements.review")
        can_submit = check_user_permission(request.user, "influencers.requirements.submit")
        if "assignee_q" in request.query_params:
            term = request.query_params["assignee_q"].strip()
            if not 1 <= len(term) <= 80:
                raise serializers.ValidationError({"assignee_q": "请输入 1 至 80 字的姓名或账号。"})
            matches = dispatcher_candidates(request.user).filter(
                Q(full_name__icontains=term) | Q(username__icontains=term)
            ).order_by("username", "id")
            eligible = (person for person in matches.iterator(chunk_size=50) if can_complete_requirement(person))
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
        rows = InfluencerRequirement.objects.filter(tenant_id=request.user.tenant_id)
        if "requirement_id" in request.query_params:
            rows = rows.filter(pk=serializers.IntegerField(min_value=1, max_value=2**63-1).run_validation(
                request.query_params["requirement_id"],
            ))
        paginator = Paginator(rows.values(
            "id", "title", "description", "created_at", "author_id", "author__username", "author__full_name",
            "status", "accepted_at", "accepted_by_id", "accepted_by__username", "accepted_by__full_name",
            "rating", "problem_solved", "estimated_minutes_saved",
            "priority", "dispatcher_id", "dispatcher__full_name", "dispatcher__username",
            "assignee_id", "assignee__full_name", "assignee__username",
        ), 20)
        page = paginator.get_page(request.query_params.get("page", 1))
        results = list(page)
        tracking = tracking_rows(request.user, [row["id"] for row in results])
        tracking_ready = bool(tracking_rule(request.user.tenant_id))
        visible_attachments = [row["id"] for row in results if can_review or row["author_id"] == request.user.pk]
        images = InfluencerRequirementImage.objects.filter(requirement_id__in=visible_attachments).values("id", "requirement_id")
        grouped = {}
        for image in images:
            grouped.setdefault(image["requirement_id"], []).append(image["id"])
        documents = {}
        for doc in InfluencerRequirementDocument.objects.filter(requirement_id__in=visible_attachments).values(
            "requirement_id", "id", "filename", "size_bytes",
        ):
            documents.setdefault(doc.pop("requirement_id"), []).append(doc)
        for row in results:
            author_id = row.pop("author_id")
            row["can_edit"] = can_edit_requirement(request.user, author_id, row["status"], can_review, can_submit)
            row["image_ids"] = grouped.get(row["id"], [])
            row["documents"] = documents.get(row["id"], [])
            if row["can_edit"]:
                row["content_revision"] = content_revision(
                    row["id"], row["title"], row["description"], row["status"], row["image_ids"],
                    [doc["id"] for doc in row["documents"]],
                )
            accepted_by_id = row.pop("accepted_by_id")
            row["tracking"] = tracking.get(str(row["id"]))
            row["can_start_tracking"] = (
                tracking_ready and not row["tracking"] and row["status"] != Status.COMPLETED
                and (can_review or (can_submit and author_id == request.user.pk))
            )
            row["tracking_default_assignee_id"] = (accepted_by_id or row["assignee_id"]) if row["can_start_tracking"] else None
            row["available_statuses"] = () if row["tracking"] else available_statuses(
                request.user, row["status"], accepted_by_id, can_review, row["assignee_id"],
            )
        return success_response({"results": results, "count": paginator.count, "page": page.number,
                                 "can_review": can_review, "task_dispatch_available": True,
                                 "assignee_available": True, "tracking_ready": tracking_ready,
                                 "image_edit_available": True, "document_upload_available": True})

    def post(self, request):
        form = RequirementInput(data=request.data)
        form.is_valid(raise_exception=True)
        validate_assignee(request.user, form.validated_data.get("assignee_id"))
        uploads = request.FILES.getlist("images")
        if len(uploads) > 3:
            raise serializers.ValidationError("最多上传 3 张图片。")
        contents = [image_content(upload) for upload in uploads]
        documents = document_uploads(request)
        with transaction.atomic():
            row = InfluencerRequirement.objects.create(
                tenant_id=request.user.tenant_id, author=request.user, **form.validated_data,
            )
            InfluencerRequirementImage.objects.bulk_create([
                InfluencerRequirementImage(requirement=row, content=content, position=position)
                for position, content in enumerate(contents)
            ])
            save_documents(row, documents)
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
    if (
        not isinstance(order, list) or len(order) > 3 or len(new_keys) > 3
        or any(not ((type(key) is int and key in existing) or (isinstance(key, str) and key in new_keys)) for key in order)
        or len(set(order)) != len(order) or not new_keys.keys() <= set(order)
    ):
        raise serializers.ValidationError({"image_order": "请选择本需求的图片，最多 3 张且不能重复。"})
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


class InfluencerRequirementContentView(APIView):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    @transaction.atomic
    def patch(self, request, pk):
        can_review = check_user_permission(request.user, "influencers.requirements.review")
        can_submit = check_user_permission(request.user, "influencers.requirements.submit")
        row = get_object_or_404(scoped_requirements(request.user).select_for_update(), pk=pk)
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


class InfluencerRequirementProgressView(APIView):
    permission_classes = [IsAuthenticated, RequirementProgressPermission]

    @transaction.atomic
    def patch(self, request, pk):
        form = RequirementProgressInput(data=request.data)
        form.is_valid(raise_exception=True)
        changes = form.validated_data
        target = changes.get("status")
        row = get_object_or_404(scoped_requirements(request.user).select_for_update(), pk=pk)
        if (target is not None or "assignee_id" in changes) and linked_issues(row.tenant_id, [row.pk]).exists():
            raise AlreadyTracked()
        if "assignee_id" in changes:
            if target is not None or row.status != Status.PENDING:
                raise serializers.ValidationError({"assignee_id": "只能为待接收的需求指定完成人，请单独保存。"})
            validate_assignee(request.user, changes["assignee_id"])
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
        write_operation_log(
            tenant=request.user.tenant, user=request.user, module="influencers",
            action="requirement_feedback_update", object_type="influencer_requirement", object_id=row.pk,
            before_data=before,
            after_data={**{field: getattr(row, field) for field in before}, "fields": fields},
        )
        return success_response({"id": row.pk, "status": row.status})


class InfluencerRequirementImageView(APIView):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request, pk, image_id):
        requirement = get_object_or_404(scoped_requirements(request.user), pk=pk)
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


class InfluencerRequirementDocumentView(APIView):
    permission_classes = [IsAuthenticated, RequirementFeedbackPermission]

    def get(self, request, pk, document_id):
        requirement = get_object_or_404(scoped_requirements(request.user), pk=pk)
        document = get_object_or_404(InfluencerRequirementDocument, pk=document_id, requirement=requirement)
        response = FileResponse(BytesIO(document.content), as_attachment=True, filename=document.filename,
                                content_type="application/octet-stream")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
