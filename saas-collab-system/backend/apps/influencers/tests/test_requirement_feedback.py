import json
import pytest
from io import BytesIO
from datetime import timedelta
from unittest.mock import patch
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from apps.influencers.requirement_feedback import (
    InfluencerRequirementContentView, InfluencerRequirementDocumentView, InfluencerRequirementView,
    InfluencerRequirementImageView, InfluencerRequirementProgressView,
)
from apps.influencers.models import InfluencerRequirement, InfluencerRequirementDocument, InfluencerRequirementImage
from apps.influencers.requirement_tracking import visible_tracking_issues
from apps.influencers.tests.test_import_compatibility import sample_records
from apps.permissions.models import Permission, Role, UserRole
from apps.issue_tracking.models import Issue, MenuRule, Notification
from apps.tenants.models import Department

pytestmark = pytest.mark.django_db


def grant(user, suffix):
    code = f"influencers.requirements.{suffix}"
    permission, _ = Permission.objects.get_or_create(code=code)
    role = Role.objects.create(tenant=user.tenant, code=suffix, name=suffix)
    role.permissions.add(permission)
    UserRole.objects.create(tenant=user.tenant, user=user, role=role)


def call(user, method="get", payload=None):
    factory = APIRequestFactory()
    request = getattr(factory, method)("/requirements/", payload or {}, format="json")
    force_authenticate(request, user)
    return InfluencerRequirementView.as_view()(request)


def test_requirement_permissions_and_tenant_isolation(sample_records):
    submitter = sample_records["executor"]
    reviewer = sample_records["user"]
    other = sample_records["other_user"]
    assert call(submitter).status_code == 403
    assert call(submitter, "post", {"title": "Example", "description": "Example"}).status_code == 403
    grant(submitter, "submit")
    grant(reviewer, "review")
    grant(other, "review")
    assert call(submitter, "post", {"title": "", "description": "Example"}).status_code == 400
    assert call(submitter, "post", {"title": "Example", "description": "Example", "tenant": other.tenant_id}).status_code == 201
    assert call(reviewer, "post", {"title": "Review example", "description": "Example"}).status_code == 201
    shared = call(submitter).data["data"]
    assert shared["count"] == 2
    assert {row["title"] for row in shared["results"]} == {"Example", "Review example"}
    assert all(not row["available_statuses"] for row in shared["results"])
    assert call(reviewer).data["data"]["count"] == 2
    assert call(other).data["data"]["count"] == 0


def test_edit_content_is_tenant_scoped_and_does_not_change_workflow(sample_records):
    author, reviewer, outsider = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(outsider, "review")
    coworker = get_user_model().objects.create_user(
        tenant=author.tenant, username="feedback-edit-coworker", user_type="internal",
    )
    role = UserRole.objects.get(user=author, role__code="submit").role
    UserRole.objects.create(tenant=author.tenant, user=coworker, role=role)
    pk = call(author, "post", {"title": "Original", "description": "Original details"}).data["data"]["id"]
    row = InfluencerRequirement.objects.get(pk=pk)
    created_at = row.created_at
    image = InfluencerRequirementImage.objects.create(requirement=row, content=b"unchanged")

    def visible(user):
        return call(user).data["data"]["results"][0]

    def edit(user, revision, **extra):
        request = APIRequestFactory().patch(
            f"/requirements/{pk}/content/",
            {"title": "Revised", "description": "New details", "content_revision": revision, **extra},
            format="json",
        )
        force_authenticate(request, user)
        return InfluencerRequirementContentView.as_view()(request, pk=pk)

    assert not visible(coworker)["can_edit"]
    assert "content_revision" not in visible(coworker)
    assert visible(author)["can_edit"]
    first = visible(author)["content_revision"]
    assert edit(coworker, first).status_code == 404
    assert edit(outsider, first).status_code == 404
    assert edit(author, first, status="completed").status_code == 400
    assert edit(author, first, title=" ").status_code == 400
    assert edit(author, first).status_code == 200
    assert edit(author, first).status_code == 409
    assert visible(reviewer)["description"] == "New details"

    accept = APIRequestFactory().patch(f"/requirements/{pk}/progress/", {"status": "accepted"}, format="json")
    force_authenticate(accept, reviewer)
    assert InfluencerRequirementProgressView.as_view()(accept, pk=pk).status_code == 200
    revision = visible(reviewer)["content_revision"]
    assert not visible(author)["can_edit"]
    assert edit(author, revision).status_code == 403
    assert edit(reviewer, revision, title="Reviewed").status_code == 200
    row.refresh_from_db()
    assert (row.title, row.author_id, row.created_at) == ("Reviewed", author.pk, created_at)
    assert row.status == "accepted"
    assert row.accepted_by_id == reviewer.pk
    assert InfluencerRequirementImage.objects.get(pk=image.pk).requirement_id == pk


def test_content_edit_can_reorder_replace_and_remove_only_own_images(sample_records):
    author = sample_records["executor"]
    grant(author, "submit")
    one = InfluencerRequirement.objects.create(tenant=author.tenant, author=author, title="A", description="Details")
    two = InfluencerRequirement.objects.create(tenant=author.tenant, author=author, title="B", description="Details")
    a, b = [InfluencerRequirementImage.objects.create(requirement=one, content=b"x") for _ in range(2)]
    outside = InfluencerRequirementImage.objects.create(requirement=two, content=b"x")

    def visible():
        return next(x for x in call(author).data["data"]["results"] if x["id"] == one.pk)

    def patch(order, revision, files=None):
        payload = {"title": "A", "description": "Details", "content_revision": revision, "image_order": order}
        if files is not None:
            payload.update(image_order=json.dumps(order), images=files)
        request = APIRequestFactory().patch("/requirements/content/", payload, format="multipart" if files is not None else "json")
        force_authenticate(request, author)
        return InfluencerRequirementContentView.as_view()(request, pk=one.pk)

    before = visible()
    assert before["image_ids"] == [a.pk, b.pk]
    assert patch([a.pk, outside.pk], before["content_revision"]).status_code == 400
    assert patch([a.pk, a.pk], before["content_revision"]).status_code == 400
    assert patch([b.pk, a.pk], before["content_revision"]).status_code == 200
    assert visible()["image_ids"] == [b.pk, a.pk]
    assert patch([], before["content_revision"]).status_code == 409
    bad = SimpleUploadedFile("bad.png", b"bad", content_type="image/png")
    revision = visible()["content_revision"]
    assert patch(["new:0"], revision, [bad]).status_code == 400
    assert visible()["image_ids"] == [b.pk, a.pk]
    buf = BytesIO()
    Image.new("RGB", (3, 3), "blue").save(buf, "PNG")
    png = SimpleUploadedFile("new.png", buf.getvalue(), content_type="image/png")
    assert patch(["new:0", b.pk], revision, [png]).status_code == 200
    after = visible()
    assert after["image_ids"][1:] == [b.pk]
    assert after["image_ids"][0] not in (a.pk, b.pk, outside.pk)
    assert not one.images.filter(pk=a.pk).exists()
    assert two.images.filter(pk=outside.pk).exists()


def test_requirement_document_upload_append_and_private_download(sample_records):
    author, reviewer, other = (sample_records[k] for k in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(other, "review")
    coworker = get_user_model().objects.create_user(
        tenant=author.tenant, username="document-coworker", user_type="internal",
    )
    role = UserRole.objects.get(user=author, role__code="submit").role
    UserRole.objects.create(tenant=author.tenant, user=coworker, role=role)
    factory = APIRequestFactory()
    pdf = b"%PDF-1.7\n%%EOF\n"

    def create(name, data):
        request = factory.post("/requirements/", {
            "title": "A request", "description": "Details", "documents": SimpleUploadedFile(name, data),
        }, format="multipart")
        force_authenticate(request, author)
        return InfluencerRequirementView.as_view()(request)

    assert create("wrong.pdf", b"not a pdf").status_code == 400
    assert create("macro.docm", pdf).status_code == 400
    assert create("large.pdf", b"x" * (3 * 1024 * 1024 + 1)).status_code == 400
    assert not InfluencerRequirement.objects.filter(tenant=author.tenant).exists()
    result = create("测试报告.pdf", pdf)
    assert result.status_code == 201
    pk = result.data["data"]["id"]
    document = InfluencerRequirementDocument.objects.get(requirement_id=pk)
    reviewer_row = call(reviewer).data["data"]["results"][0]
    assert reviewer_row["documents"] == [{"id": document.pk, "filename": "测试报告.pdf", "size_bytes": len(pdf)}]
    assert call(coworker).data["data"]["results"][0]["documents"] == []

    def download(user, requirement_id=pk):
        request = factory.get("/requirements/documents/")
        force_authenticate(request, user)
        return InfluencerRequirementDocumentView.as_view()(request, pk=requirement_id, document_id=document.pk)

    assert download(other).status_code == 404
    assert download(coworker).status_code == 404
    assert download(reviewer, pk + 999).status_code == 404
    for person in (reviewer, author):
        response = download(person)
        assert response.status_code == 200
        assert response["Content-Disposition"].startswith("attachment;")
        assert response["X-Content-Type-Options"] == "nosniff"
        assert b"".join(response.streaming_content) == pdf

    revision = call(author).data["data"]["results"][0]["content_revision"]
    workbook = BytesIO()
    with ZipFile(workbook, "w") as package:
        for name in ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml"):
            package.writestr(name, "<test/>")

    def append(rev):
        req = factory.patch("/requirements/content/", {
            "title": "A request", "description": "Details", "content_revision": rev,
            "documents": SimpleUploadedFile("costs.xlsx", workbook.getvalue()),
        }, format="multipart")
        force_authenticate(req, author)
        return InfluencerRequirementContentView.as_view()(req, pk=pk)

    assert append(revision).status_code == 200
    assert append(revision).status_code == 409
    revision = call(author).data["data"]["results"][0]["content_revision"]
    assert append(revision).status_code == 200
    revision = call(author).data["data"]["results"][0]["content_revision"]
    assert append(revision).status_code == 400
    assert InfluencerRequirementDocument.objects.filter(requirement_id=pk).count() == 3


def test_requirement_progress_tracks_reviewer_and_keeps_tenant_scope(sample_records):
    author, reviewer, other = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(other, "review")
    coworker = get_user_model().objects.create_user(
        tenant=author.tenant, username="second-feedback-reviewer", user_type="internal",
    )
    review_role = UserRole.objects.get(user=reviewer, role__code="review").role
    UserRole.objects.create(tenant=author.tenant, user=coworker, role=review_role)
    created = call(author, "post", {"title": "Example", "description": "Example", "status": "completed"})
    pk = created.data["data"]["id"]

    def progress(user, status):
        request = APIRequestFactory().patch(f"/requirements/{pk}/progress/", {
            "status": status, "accepted_by": other.pk,
        }, format="json")
        force_authenticate(request, user)
        return InfluencerRequirementProgressView.as_view()(request, pk=pk)

    assert call(author).data["data"]["results"][0]["status"] == "pending"
    assert call(reviewer).data["data"]["results"][0]["available_statuses"] == ("accepted",)
    assert progress(author, "accepted").status_code == 403
    assert progress(other, "accepted").status_code == 404
    assert progress(reviewer, "completed").status_code == 400
    assert progress(reviewer, "accepted").status_code == 200
    assert progress(coworker, "accepted").status_code == 403
    assert progress(coworker, "completed").status_code == 403
    assert progress(reviewer, "accepted").status_code == 400
    assert progress(reviewer, "in_progress").status_code == 200
    assert progress(reviewer, "completed").status_code == 200
    row = InfluencerRequirement.objects.get(pk=pk)
    assert row.accepted_by_id == reviewer.pk
    assert row.accepted_at
    visible = call(author).data["data"]["results"][0]
    assert visible["author__username"] == author.username
    assert visible["accepted_by__username"] == reviewer.username
    assert visible["status"] == "completed"
    assert visible["available_statuses"] == ()


def test_feedback_evaluation_and_admin_reopen(sample_records):
    author, reviewer, outsider = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(outsider, "review")
    admin = get_user_model().objects.create_user(
        tenant=author.tenant, username="feedback-admin", user_type="internal", is_superuser=True,
    )
    response = call(author, "post", {
        "title": "Evaluation", "description": "Details", "problem_solved": "Avoid repeated work",
        "estimated_minutes_saved": 0, "rating": "high",
    })
    assert response.status_code == 201
    pk = response.data["data"]["id"]

    def edit(user, **data):
        request = APIRequestFactory().patch(f"/requirements/{pk}/progress/", data, format="json")
        force_authenticate(request, user)
        return InfluencerRequirementProgressView.as_view()(request, pk=pk)

    initial = call(author).data["data"]["results"][0]
    assert initial["rating"] == "" and initial["estimated_minutes_saved"] == 0
    assert initial["problem_solved"] == "Avoid repeated work"
    assert edit(author, rating="high").status_code == 403
    assert edit(outsider, rating="high").status_code == 404
    assert edit(reviewer, estimated_minutes_saved=-1).status_code == 400
    assert edit(reviewer, rating="invalid").status_code == 400
    assert edit(reviewer, rating="high", estimated_minutes_saved=15).status_code == 200
    assert edit(reviewer, status="accepted").status_code == 200
    assert edit(reviewer, status="completed").status_code == 200
    original_acceptance = InfluencerRequirement.objects.get(pk=pk).accepted_at
    assert call(admin).data["data"]["results"][0]["available_statuses"] == ("in_progress",)
    assert edit(admin, status="in_progress", problem_solved="Updated outcome").status_code == 200
    row = InfluencerRequirement.objects.get(pk=pk)
    assert (row.rating, row.estimated_minutes_saved, row.problem_solved) == ("high", 15, "Updated outcome")
    assert row.status == "in_progress" and row.accepted_by_id == reviewer.pk
    assert row.accepted_at == original_acceptance


def test_requirement_dispatch_metadata_and_candidate_scope(sample_records):
    author, reviewer, outsider = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(outsider, "review")
    people = get_user_model().objects
    eligible = people.create_user(tenant=author.tenant, username="dispatch-active", user_type="internal")
    inactive = people.create_user(tenant=author.tenant, username="dispatch-inactive", user_type="internal", is_active=False)
    foreign = people.create_user(tenant=outsider.tenant, username="dispatch-outside", user_type="internal")
    lookup = {"dispatcher_q": "dispatch-"}
    assert call(author, payload=lookup).status_code == 403
    assert [row["id"] for row in call(reviewer, payload=lookup).data["data"]["results"]] == [eligible.pk]

    created = call(author, "post", {"title": "Dispatch", "description": "Initial scope",
                                   "priority": "high", "dispatcher_id": eligible.pk})
    pk = created.data["data"]["id"]
    initial = InfluencerRequirement.objects.get(pk=pk)
    assert initial.priority == "high" and initial.dispatcher_id is None

    def edit(user, **data):
        request = APIRequestFactory().patch(f"/requirements/{pk}/progress/", data, format="json")
        force_authenticate(request, user)
        return InfluencerRequirementProgressView.as_view()(request, pk=pk)

    assert edit(author, dispatcher_id=eligible.pk).status_code == 403
    assert edit(outsider, dispatcher_id=foreign.pk).status_code == 404
    assert edit(reviewer, dispatcher_id=foreign.pk, priority="urgent").status_code == 400
    assert edit(reviewer, dispatcher_id=inactive.pk).status_code == 400
    assert edit(reviewer, priority="future").status_code == 400
    initial.refresh_from_db()
    assert initial.priority == "high" and initial.dispatcher_id is None
    assert edit(reviewer, dispatcher_id=eligible.pk, priority="urgent",
                description="Updated scope", problem_solved="Save time").status_code == 200
    result = call(author).data["data"]["results"][0]
    assert result["dispatcher_id"] == eligible.pk and result["priority"] == "urgent"
    assert result["description"] == "Updated scope" and result["problem_solved"] == "Save time"
    assert result["accepted_by__username"] is None and result["status"] == "pending"
    assert edit(reviewer, dispatcher_id=None).status_code == 200
    assert call(author).data["data"]["results"][0]["dispatcher_id"] is None


@pytest.mark.django_db(transaction=True)
def test_assignee_is_tenant_scoped_and_only_selected_reviewer_can_accept(sample_records):
    author, assignee, outsider = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(assignee, "review")
    grant(outsider, "review")
    reviewer = get_user_model().objects.create_user(
        tenant=author.tenant, username="feedback-assignee-other-reviewer", user_type="internal",
    )
    role = UserRole.objects.get(user=assignee, role__code="review").role
    UserRole.objects.create(tenant=author.tenant, user=reviewer, role=role)
    base = {"title": "Assigned task", "description": "Details"}
    for invalid in (author, outsider):
        assert call(author, "post", {**base, "assignee_id": invalid.pk}).status_code == 400
    results = call(author, payload={"assignee_q": reviewer.username}).data["data"]["results"]
    assert [entry["id"] for entry in results] == [reviewer.pk]
    assert call(author, payload={"assignee_q": outsider.username}).data["data"]["results"] == []
    created = call(author, "post", {**base, "assignee_id": reviewer.pk})
    assert created.status_code == 201
    pk = created.data["data"]["id"]

    def update(user, **data):
        request = APIRequestFactory().patch(f"/requirements/{pk}/progress/", data, format="json")
        force_authenticate(request, user)
        return InfluencerRequirementProgressView.as_view()(request, pk=pk)

    assert update(author, assignee_id=assignee.pk).status_code == 403
    assert list(call(assignee).data["data"]["results"][0]["available_statuses"]) == []
    assert update(assignee, status="accepted").status_code == 403
    assert update(assignee, assignee_id=assignee.pk).status_code == 200
    assert update(reviewer, status="accepted").status_code == 403
    assert update(assignee, status="accepted").status_code == 200
    assert update(assignee, assignee_id=reviewer.pk).status_code == 400
    assert update(assignee, status="completed").status_code == 200
    row = InfluencerRequirement.objects.get(pk=pk)
    assert row.assignee_id == row.accepted_by_id == assignee.pk
    assert row.dispatcher_id is None


def test_feedback_uses_existing_issue_lifecycle_and_reminds_only_the_assignee(sample_records):
    author, reviewer, outsider = (sample_records[key] for key in ("executor", "user", "other_user"))
    grant(author, "submit")
    grant(reviewer, "review")
    grant(outsider, "review")
    collaborator = get_user_model().objects.create_user(
        tenant=author.tenant, username="feedback-tracking-collaborator", user_type="internal",
    )
    role = UserRole.objects.get(user=reviewer, role__code="review").role
    UserRole.objects.create(tenant=author.tenant, user=collaborator, role=role)
    department = Department.objects.create(tenant=author.tenant, name="Feedback")
    menu = "/influencers/requirements"
    created = call(author, "post", {"title": "Linked requirement", "description": "Details", "assignee_id": reviewer.pk})
    pk = created.data["data"]["id"]
    api = APIClient()
    issue_url = "/api/internal/issue-tracking/issues/"
    center_url = "/api/internal/issue-tracking/notification-center/"
    summary_url = "/api/internal/issue-tracking/summary/"
    payload = {
        "title": "Linked requirement", "description": "Selected, redacted context",
        "menu_key": menu, "page_path": menu, "record_type": "influencer_requirement", "record_id": str(pk),
        "record_number": "not the canonical label", "department": department.pk,
        "due_at": (timezone.now() + timedelta(days=1)).isoformat(), "assignee": reviewer.pk,
        "collaborators": [collaborator.pk],
    }
    api.force_authenticate(author)
    assert api.post(issue_url, payload, format="json").status_code == 400
    rule = MenuRule.objects.create(tenant=author.tenant, menu_key=menu, scope="record")
    assert call(author, payload={"requirement_id": pk}).data["data"]["results"][0]["can_start_tracking"]
    rule.enabled = False
    rule.save(update_fields=["enabled"])
    assert api.post(issue_url, payload, format="json").status_code == 400
    rule.enabled = True
    rule.save(update_fields=["enabled"])
    assert api.post(issue_url, {**payload, "assignee": collaborator.pk}, format="json").status_code == 400
    assert api.post(issue_url, {**payload, "collaborators": [author.pk]}, format="json").status_code == 403
    response = api.post(issue_url, payload, format="json")
    assert response.status_code == 201, response.data
    issue_id = response.data["data"]["id"]
    assert response.data["data"]["record_number"] == f"需求 #{pk}"
    assert api.post(issue_url, payload, format="json").status_code == 409
    assert Issue.objects.filter(record_type="influencer_requirement", record_id=str(pk)).count() == 1
    assert Notification.objects.filter(issue_id=issue_id, action="assigned").get().recipient_id == reviewer.pk
    api.force_authenticate(outsider)
    assert api.get(f"{issue_url}{issue_id}/").status_code == 404
    assert call(outsider, payload={"requirement_id": pk}).data["data"]["count"] == 0
    api.force_authenticate(collaborator)
    assert api.get(center_url).data["data"]["unread_count"] == 0
    assert api.post(f"{issue_url}{issue_id}/actions/", {"action": "submit", "content": "Done"}, format="json").status_code == 403
    assert api.post(f"{issue_url}{issue_id}/actions/", {"action": "feedback", "content": "Helped"}, format="json").status_code == 200
    api.force_authenticate(reviewer)
    assert api.get(center_url).data["data"]["unread_count"] == 2
    assert api.get(summary_url).data["data"]["processing"] == 1
    assert api.patch(f"/api/internal/influencers/requirements/{pk}/progress/", {"status": "accepted"}, format="json").status_code == 409
    assert api.post(f"{issue_url}{issue_id}/actions/", {"action": "submit", "content": "Done"}, format="json").status_code == 200
    listing = api.get(issue_url).data["data"]["results"][0]
    assert listing["events"] == [] and listing["first_feedback_at"]
    assert api.get(f"{issue_url}{issue_id}/").data["data"]["events"]
    api.force_authenticate(author)
    assert api.post(f"{issue_url}{issue_id}/actions/", {"action": "close", "content": "Confirmed"}, format="json").status_code == 200
    linked = call(author, payload={"requirement_id": pk}).data["data"]["results"][0]
    assert linked["tracking"]["status"] == "closed" and linked["tracking"]["close_reason"] == "completed"
    assert linked["available_statuses"] == ()
    assert not linked["can_start_tracking"]


def test_requirement_visibility_preserves_additional_existing_issue_scope(sample_records):
    actor, reviewer = (sample_records[key] for key in ("executor", "user"))
    grant(actor, "submit")
    department = Department.objects.create(tenant=actor.tenant, name="Support")
    other_request = InfluencerRequirement.objects.create(
        tenant=actor.tenant, author=reviewer, title="Different requirement", description="Details",
    )
    common = {
        "tenant": actor.tenant, "creator": reviewer, "assignee": reviewer, "department": department,
        "due_at": timezone.now() + timedelta(days=1),
    }
    inventory = Issue.objects.create(title="Existing inventory notification", **common)
    private = Issue.objects.create(
        title="Unauthorised feedback", record_type="influencer_requirement", record_id=str(other_request.pk), **common,
    )
    with patch("apps.issue_tracking.access.visible", return_value=Issue.objects.filter(pk__in=[inventory.pk, private.pk])):
        assert list(visible_tracking_issues(actor).values_list("pk", flat=True)) == [inventory.pk]


@pytest.mark.django_db(transaction=True)
def test_requirement_migrations_preserve_existing_feedback(sample_records):
    previous = ("influencers", "0053_tiktok_video_evidence_oss")
    target = ("influencers", "0054_requirement_progress")
    with override_settings(MIGRATION_MODULES={}):
        loader = MigrationLoader(connection)
    state = loader.project_state([previous])
    migration = loader.get_migration(*target)
    evaluation = loader.get_migration("influencers", "0055_requirement_evaluation")
    dispatch = loader.get_migration("influencers", "0056_requirement_dispatch")
    progress_state = migration.mutate_state(state)
    evaluation_state = evaluation.mutate_state(progress_state)
    assignee = loader.get_migration("influencers", "0059_requirement_assignee")
    documents_state = loader.project_state([("influencers", "0058_requirement_documents")])
    author = sample_records["executor"]
    with connection.schema_editor() as editor:
        assignee.unapply(documents_state.clone(), editor)
        dispatch.unapply(evaluation_state.clone(), editor)
        evaluation.unapply(progress_state.clone(), editor)
        migration.unapply(state.clone(), editor)
    try:
        OldRequirement = state.apps.get_model("influencers", "InfluencerRequirement")
        pk = OldRequirement.objects.create(
            tenant_id=author.tenant_id, author_id=author.pk, title="Before migration", description="Existing text",
        ).pk
    finally:
        with connection.schema_editor() as editor:
            migration.apply(state.clone(), editor)
            evaluation.apply(progress_state.clone(), editor)
            dispatch.apply(evaluation_state.clone(), editor)
            assignee.apply(documents_state.clone(), editor)
    row = InfluencerRequirement.objects.get(pk=pk)
    assert row.title == "Before migration"
    assert row.description == "Existing text"
    assert row.author_id == author.pk
    assert row.status == "pending"
    assert row.accepted_by_id is None
    assert row.accepted_at is None
    assert row.rating == "" and row.problem_solved == "" and row.estimated_minutes_saved is None
    assert row.priority == "normal" and row.dispatcher_id is None and row.assignee_id is None


def upload(user, files):
    request = APIRequestFactory().post('/requirements/', {"title": "Example", "description": "Example", "images": files}, format="multipart")
    force_authenticate(request, user)
    return InfluencerRequirementView.as_view()(request)


def picture():
    output = BytesIO()
    Image.new("RGB", (20, 20), "white").save(output, "PNG")
    return SimpleUploadedFile("screenshot.png", output.getvalue(), content_type="image/png")


def test_requirement_images_are_private_and_atomic(sample_records):
    author, reviewer, outsider = (sample_records[key] for key in ["executor", "user", "other_user"])
    grant(author, "submit")
    grant(reviewer, "review")
    grant(outsider, "review")
    result = upload(author, [picture()])
    assert result.status_code == 201
    row = InfluencerRequirement.objects.get(pk=result.data["data"]["id"])
    image = row.images.get()
    assert bytes(image.content).startswith(b'\xff\xd8')
    assert call(author).data["data"]["results"][0]["image_ids"] == [image.id]
    for actor, expected in [(author, 200), (reviewer, 200), (outsider, 404)]:
        request = APIRequestFactory().get('/images/')
        force_authenticate(request, actor)
        response = InfluencerRequirementImageView.as_view()(request, pk=row.pk, image_id=image.pk)
        assert response.status_code == expected
        if expected == 200:
            assert response["Cache-Control"] == "private, no-store"
    # A submit-only account cannot read another author's image in the same tenant.
    other_row = InfluencerRequirement.objects.create(tenant=reviewer.tenant, author=reviewer, title="Other", description="Other")
    other_image = InfluencerRequirementImage.objects.create(requirement=other_row, content=image.content)
    author_rows = {item["id"]: item for item in call(author).data["data"]["results"]}
    assert author_rows[other_row.pk]["title"] == "Other"
    assert author_rows[other_row.pk]["image_ids"] == []
    reviewer_rows = {item["id"]: item for item in call(reviewer).data["data"]["results"]}
    assert reviewer_rows[other_row.pk]["image_ids"] == [other_image.pk]
    request = APIRequestFactory().get('/images/')
    force_authenticate(request, author)
    assert InfluencerRequirementImageView.as_view()(request, pk=other_row.pk, image_id=other_image.pk).status_code == 404


def test_requirement_image_preview_is_small_and_keeps_original_private(sample_records):
    author, outsider = (sample_records[key] for key in ("executor", "other_user"))
    grant(author, "submit")
    grant(outsider, "review")
    row = InfluencerRequirement.objects.create(tenant=author.tenant, author=author, title="A", description="Details")
    source = BytesIO()
    Image.effect_noise((1600, 1000), 72).convert("RGB").save(source, "JPEG", quality=90)
    raw = source.getvalue()
    image = row.images.create(content=raw)

    def load(actor, preview=False):
        request = APIRequestFactory().get("/images/", {"variant": "preview"} if preview else {})
        force_authenticate(request, actor)
        return InfluencerRequirementImageView.as_view()(request, pk=row.pk, image_id=image.pk)

    assert load(outsider, True).status_code == 404
    assert load(author).content == raw
    preview = load(author, True)
    assert preview.status_code == 200
    assert preview["Cache-Control"] == "private, no-store"
    assert len(preview.content) <= 32 * 1024
    assert max(Image.open(BytesIO(preview.content)).size) <= 480
    assert bytes(row.images.get().content) == raw


@pytest.mark.parametrize('kind', ['corrupt', 'too_many', 'too_large'])
def test_invalid_images_do_not_create_requirements(sample_records, kind):
    author = sample_records['executor']
    grant(author, "submit")
    files = {
        'corrupt': lambda: [SimpleUploadedFile('fake.png', b'not an image', content_type='image/png')],
        'too_many': lambda: [picture() for _ in range(4)],
        'too_large': lambda: [SimpleUploadedFile('large.png', b'x' * (2 * 1024 * 1024 + 1), content_type='image/png')],
    }[kind]()
    assert upload(author, files).status_code == 400
    assert not InfluencerRequirement.objects.exists()
    assert not InfluencerRequirementImage.objects.exists()
