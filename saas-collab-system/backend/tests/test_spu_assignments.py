import pytest
from django.contrib.auth import get_user_model
from apps.products.models import ProductSPUAssignment
from tests.test_sales_management import client_for
from tests.test_sku_alias_reports import sample

pytestmark = pytest.mark.django_db

def test_assignment_roundtrip_and_atomic_import(sample):
    tenant, _, _, sku, actor = sample
    path = f"/api/internal/products/spus/{sku.spu_id}/assignment/"
    client = client_for(actor)
    response = client.patch(path, {"owner_ids": [actor.pk], "leader_id": actor.pk}, format="json")
    assert response.status_code == 200
    assert client.get(path).json()["data"]["owner_ids"] == [actor.pk]
    other = get_user_model().objects.create_user(username="inactive-assignment", tenant=tenant, is_active=False)
    assert client.patch(path, {"owner_ids": [other.pk]}, format="json").status_code == 400
    rows = [{"spu_code": sku.spu.spu_code, "owner_names": "", "leader_name": ""}, {"spu_code": "missing"}]
    assert client.post("/api/internal/products/spu-assignments/import/", {"rows": rows}, format="json").status_code == 400
    assert list(ProductSPUAssignment.objects.get(spu=sku.spu).owners.values_list("pk", flat=True)) == [actor.pk]
    response = client.post("/api/internal/products/spu-assignments/import/", {"rows": rows[:1]}, format="json")
    assert response.status_code == 200
    assert client.get(path).json()["data"]["owner_ids"] == []

def test_assignment_rejects_cross_tenant_and_unprivileged(sample):
    from tests.test_sales_management import create_scope, user_for
    tenant, _, _, sku, actor = sample
    other_tenant, *_ = create_scope("assignment-other")
    foreign = user_for(other_tenant, "foreign-assignee")
    path = f"/api/internal/products/spus/{sku.spu_id}/assignment/"
    assert client_for(actor).patch(path, {"owner_ids": [foreign.pk]}, format="json").status_code == 400
    assert client_for(actor).patch(path, {"leader_id": foreign.pk}, format="json").status_code == 400
    viewer = user_for(tenant, "assignment-no-grant")
    assert client_for(viewer).get(path).status_code == 403
    assert client_for(viewer).patch(path, {"owner_ids": []}, format="json").status_code == 403


def test_assignment_custom_scope_hides_other_spu(sample):
    from apps.products.models import ProductSPU
    from tests.test_sku_alias_permission_integration import policy
    tenant, _, _, sku, actor = sample
    other = ProductSPU.objects.create(tenant=tenant, spu_code="ASSIGN-HIDDEN")
    policy(actor, "products.master.manage", "products.master", {"spu_ids": [sku.spu_id]})
    client = client_for(actor)
    assert client.get(f"/api/internal/products/spus/{sku.spu_id}/assignment/").status_code == 200
    assert client.patch(f"/api/internal/products/spus/{other.pk}/assignment/", {"owner_ids": []}, format="json").status_code == 404
    response = client.post("/api/internal/products/spu-assignments/import-preview/", {"rows": [{"spu_code": other.spu_code}]}, format="json")
    assert response.json()["data"]["valid"] is False


def test_assignment_excel_preview_and_confirm(sample):
    from io import BytesIO
    from openpyxl import load_workbook
    from django.core.files.uploadedfile import SimpleUploadedFile
    _, _, _, sku, actor = sample
    client = client_for(actor)
    template = client.get("/api/internal/products/spu-assignments/template/")
    assert template.status_code == 200
    book = load_workbook(BytesIO(template.content))
    book.worksheets[0].append([sku.spu.spu_code, "", actor.username, actor.username])
    output = BytesIO()
    book.save(output)
    upload = SimpleUploadedFile("assign.xlsx", output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response = client.post("/api/internal/products/spu-assignments/import-preview/", {"file": upload}, format="multipart")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["valid"] and data["error_count"] == 0
    assert data["results"][0]["owner_ids"] == [actor.pk]
    assert client.post("/api/internal/products/spu-assignments/import/", {"rows": data["rows"]}, format="json").status_code == 200
    assignment = ProductSPUAssignment.objects.get(spu=sku.spu)
    assert assignment.leader_id == actor.pk
    assert list(assignment.owners.values_list("pk", flat=True)) == [actor.pk]


def test_assignment_import_conflict_and_ambiguous_name(sample):
    from apps.products.models import ProductSPU
    from tests.test_sales_management import user_for
    tenant, _, _, sku, actor = sample
    ProductSPU.objects.create(tenant=tenant, spu_code="ASSIGN-OTHER", legacy_spu_code="OLD-CONFLICT")
    first = user_for(tenant, "same-one")
    second = user_for(tenant, "same-two")
    for person in (first, second):
        person.full_name = "同名人员"
        person.save(update_fields=["full_name"])
    rows = [{"spu_code": sku.spu.spu_code, "legacy_spu_code": "OLD-CONFLICT"}, {"spu_code": sku.spu.spu_code, "owner_names": "同名人员"}]
    response = client_for(actor).post("/api/internal/products/spu-assignments/import-preview/", {"rows": rows}, format="json")
    data = response.json()["data"]
    assert not data["valid"] and data["error_count"] == 2
    assert "不一致" in data["results"][0]["errors"][0]
    assert "重名" in data["results"][1]["errors"][0]
