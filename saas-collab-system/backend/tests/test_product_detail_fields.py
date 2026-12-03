import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.audit.models import OperationLog
from apps.files.models import AttachmentFile
from apps.products.models import ProductCategory, ProductLegacyItem, ProductSKU, ProductSPU
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.tenants.models import Tenant


def _user(tenant, username):
    user = CustomUser.objects.create_user(username=username, tenant=tenant, user_type=CustomUser.UserType.INTERNAL)
    role = Role.objects.create(tenant=tenant, code=f"{username}-role", name="Product role")
    for code in ["products.master.view", "products.master.manage"]:
        permission, _ = Permission.objects.get_or_create(code=code, defaults={"name": code})
        role.permissions.add(permission)
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type=DataScope.ScopeType.ALL, config={})
    return user


def _category(tenant):
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="1", name="Home")
    return ProductCategory.objects.create(tenant=tenant, parent=l1, level=2, code="01", name="Storage")


@pytest.mark.django_db
def test_sku_detail_fields_are_nullable_and_patchable_without_changing_name():
    tenant = Tenant.objects.create(name="Detail tenant", code="detail")
    user = _user(tenant, "detail-user")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU-DETAIL", product_name="完整商品名称")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU-DETAIL")
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.patch(
        f"/api/internal/products/skus/{sku.id}/",
        {
            "product_name": "SKU detail name",
            "unit": "件",
            "package_weight": "12.500",
            "package_volume": "0.020",
            "package_length_cm": "20",
            "package_width_cm": "10",
            "package_height_cm": "5",
            "origin_country": "CN",
            "hs_code": "940360",
            "product_description": "商品描述",
            "image_url": "https://cdn.example.test/product.png",
        },
        format="json",
    )
    assert response.status_code == 200
    sku.refresh_from_db()
    assert sku.package_weight == 12.5
    assert sku.hs_code == "940360"
    assert sku.product_name == "SKU detail name"
    assert sku.spu.product_name == "完整商品名称"
    audit = OperationLog.objects.get(object_type="ProductSKU", object_id=str(sku.id), action="product_sku.update")
    assert audit.before_data["product_name"] == ""
    assert audit.after_data["product_name"] == "SKU detail name"
    assert "sku_code" not in audit.after_data


@pytest.mark.django_db
def test_sku_api_exposes_product_type_and_filters_standard_from_bundles():
    tenant = Tenant.objects.create(name="SKU type tenant", code="sku-type")
    user = _user(tenant, "sku-type-user")
    standard_spu = ProductSPU.objects.create(
        tenant=tenant, spu_code="SPU-STANDARD", product_name="Standard", product_type=ProductSPU.ProductType.STANDARD,
    )
    bundle_spu = ProductSPU.objects.create(
        tenant=tenant, spu_code="SPU-BUNDLE", product_name="Bundle", product_type=ProductSPU.ProductType.BUNDLE,
    )
    standard_sku = ProductSKU.objects.create(tenant=tenant, spu=standard_spu, sku_code="SKU-STANDARD", legacy_sku_code="OLD-STANDARD")
    ProductSKU.objects.create(tenant=tenant, spu=bundle_spu, sku_code="SKU-BUNDLE")
    client = APIClient()
    client.force_authenticate(user=user)

    detail = client.get(f"/api/internal/products/skus/{standard_sku.id}/").json()["data"]
    assert detail["spu_code"] == "SPU-STANDARD"
    assert detail["product_type"] == ProductSPU.ProductType.STANDARD

    response = client.get("/api/internal/products/skus/", {"product_type": "standard", "active_status": "all"})
    assert response.status_code == 200
    assert [row["sku_code"] for row in response.json()["data"]["results"]] == ["SKU-STANDARD"]
    selected = client.get("/api/internal/products/skus/", {"sku_codes": "SKU-STANDARD,SKU-BUNDLE", "product_type": "standard"})
    assert selected.status_code == 200
    assert [row["sku_code"] for row in selected.json()["data"]["results"]] == ["SKU-STANDARD"]
    old_code = client.get("/api/internal/products/skus/", {"sku_codes": "OLD-STANDARD", "product_type": "standard"})
    assert [row["sku_code"] for row in old_code.json()["data"]["results"]] == ["SKU-STANDARD"]


@pytest.mark.django_db
def test_authorized_regular_user_can_edit_legacy_sku_code():
    tenant = Tenant.objects.create(name="Legacy code tenant", code="legacy-code-admin")
    regular = _user(tenant, "legacy-code-regular")
    administrator = _user(tenant, "legacy-code-administrator")
    administrator_role = Role.objects.create(
        tenant=tenant,
        code="administrator",
        name="租户管理员",
        status=Role.Status.ACTIVE,
    )
    UserRole.objects.create(tenant=tenant, user=administrator, role=administrator_role)
    spu = ProductSPU.objects.create(
        tenant=tenant,
        spu_code="SPU-LEGACY-ADMIN",
        legacy_spu_code="OLD-SPU-1",
        product_name="Legacy codes",
    )
    sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SKU-LEGACY-ADMIN",
        legacy_sku_code="OLD-SKU-1",
    )

    client = APIClient()
    client.force_authenticate(user=regular)
    spu_denied = client.patch(
        f"/api/internal/products/spus/{spu.id}/",
        {"legacy_spu_code": "OLD-SPU-2"},
        format="json",
    )
    sku_denied = client.patch(
        f"/api/internal/products/skus/{sku.id}/",
        {"legacy_sku_code": "OLD-SKU-2"},
        format="json",
    )
    assert spu_denied.status_code == 403
    assert sku_denied.status_code == 200
    spu.refresh_from_db()
    sku.refresh_from_db()
    assert spu.legacy_spu_code == "OLD-SPU-1"
    assert sku.legacy_sku_code == "OLD-SKU-2"
    assert sku.sku_code == "SKU-LEGACY-ADMIN"

    client.force_authenticate(user=administrator)
    assert client.patch(
        f"/api/internal/products/spus/{spu.id}/",
        {"legacy_spu_code": "OLD-SPU-2"},
        format="json",
    ).status_code == 200
    assert client.patch(
        f"/api/internal/products/skus/{sku.id}/",
        {"legacy_sku_code": "OLD-SKU-2"},
        format="json",
    ).status_code == 200
    spu.refresh_from_db()
    sku.refresh_from_db()
    assert spu.legacy_spu_code == "OLD-SPU-2"
    assert sku.legacy_sku_code == "OLD-SKU-2"
    assert OperationLog.objects.filter(
        object_type="ProductSPU",
        object_id=str(spu.id),
        action="product_spu.update",
        after_data__legacy_spu_code="OLD-SPU-2",
    ).exists()
    assert OperationLog.objects.filter(
        object_type="ProductSKU",
        object_id=str(sku.id),
        action="product_sku.update",
        after_data__legacy_sku_code="OLD-SKU-2",
    ).exists()


@pytest.mark.django_db
def test_product_sales_status_has_chinese_display_and_api_value_is_preserved():
    tenant = Tenant.objects.create(name="Status tenant", code="status")
    user = _user(tenant, "status-user")
    ProductSPU.objects.create(tenant=tenant, spu_code="SPU-STATUS", product_name="Status", sales_status=ProductSPU.SalesStatus.PAUSED)
    client = APIClient()
    client.force_authenticate(user=user)
    payload = client.get("/api/internal/products/spus/").json()["data"]["results"][0]
    assert payload["sales_status"] == "paused"
    assert payload["sales_status_display"] == "已暂停"


@pytest.mark.django_db
def test_spu_list_includes_all_tenant_sku_links_in_spu_payload():
    tenant = Tenant.objects.create(name="SPU links tenant", code="spu-links")
    user = _user(tenant, "spu-links-user")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU-LINKS", product_name="Linked product")
    ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU-LINK-001")
    ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU-LINK-002")
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get("/api/internal/products/spus/", {"page": 1, "page_size": 1})

    assert response.status_code == 200
    payload = response.json()["data"]["results"][0]
    assert payload["sku_codes"] == ["SKU-LINK-001", "SKU-LINK-002"]
    assert payload["sku_count"] == 2


@pytest.mark.django_db
def test_sku_image_upload_validates_content_and_is_tenant_scoped(tmp_path):
    tenant = Tenant.objects.create(name="Image tenant", code="image")
    other_tenant = Tenant.objects.create(name="Other image tenant", code="image-other")
    user = _user(tenant, "image-user")
    other_user = _user(other_tenant, "other-image-user")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU-IMAGE", product_name="Image")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU-IMAGE")
    hidden = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU-HIDDEN")
    DataScope.objects.filter(role_id__in=UserRole.objects.filter(user=user).values("role_id")).update(scope_type=DataScope.ScopeType.CUSTOM, config={"sku_ids": [sku.pk]})
    client = APIClient()
    client.force_authenticate(user=user)
    # Minimal valid PNG signature plus IHDR bytes is sufficient for the
    # service's extension/MIME/magic validation.
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    with override_settings(MEDIA_ROOT=tmp_path):
        response = client.post(
            f"/api/internal/products/skus/{sku.id}/image/",
            {"file": SimpleUploadedFile("product.png", png, content_type="image/png")},
            format="multipart",
        )
        assert response.status_code == 200
        sku.refresh_from_db()
        assert sku.image_url.startswith("/media/product-images/tenant-")
        assert AttachmentFile.objects.filter(tenant=tenant, business_id=str(sku.id)).exists()
        invalid = client.post(
            f"/api/internal/products/skus/{sku.id}/image/",
            {"file": SimpleUploadedFile("product.exe", b"MZ", content_type="application/octet-stream")},
            format="multipart",
        )
        assert invalid.status_code == 400
        assert client.delete(f"/api/internal/products/skus/{hidden.id}/image/").status_code == 404
        assert client.patch(f"/api/internal/products/skus/{hidden.id}/", {"legacy_sku_code": "HIDDEN"}, format="json").status_code == 404
        assert client.patch(f"/api/internal/products/skus/{sku.id}/", {"legacy_sku_code": "SCOPED-OLD"}, format="json").status_code == 200
        cross = APIClient()
        cross.force_authenticate(user=other_user)
        assert cross.delete(f"/api/internal/products/skus/{sku.id}/image/").status_code == 404


@pytest.mark.django_db
def test_legacy_item_extended_values_copy_to_generated_sku():
    tenant = Tenant.objects.create(name="Legacy detail tenant", code="legacy-detail")
    user = _user(tenant, "legacy-detail-user")
    category = _category(tenant)
    item = ProductLegacyItem.objects.create(
        tenant=tenant,
        legacy_spu_code="OLD-SPU",
        legacy_sku_code="OLD-SKU",
        product_name="完整商品名称 红色",
        category_node=category,
        attribute_code="0",
        color_code="red",
        unit="件",
        package_weight="10.000",
        package_volume="0.010",
        package_length_cm="20",
        package_width_cm="10",
        package_height_cm="5",
        origin_country="CN",
        hs_code="940360",
        image_url="https://cdn.example.test/item.png",
        product_description="legacy detail",
    )
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.post(f"/api/internal/products/legacy-items/{item.id}/generate/", format="json")
    assert response.status_code == 200
    item.refresh_from_db()
    sku = ProductSKU.objects.get(pk=item.generated_sku_id)
    assert sku.package_weight == 10
    assert sku.package_length_cm == 20
    assert sku.image_url == "https://cdn.example.test/item.png"
    assert sku.product_name == "完整商品名称 红色"
    # New SPU names omit the explicit color variant; the generated SKU keeps its full name.
    assert sku.spu.product_name == "完整商品名称"


@pytest.mark.django_db
def test_spu_name_patch_does_not_overwrite_independent_sku_or_legacy_names():
    tenant = Tenant.objects.create(name="Independent name tenant", code="independent-name")
    user = _user(tenant, "independent-name-user")
    spu = ProductSPU.objects.create(
        tenant=tenant,
        spu_code="SPU-INDEPENDENT-NAME",
        product_name="SPU base name",
    )
    sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SKU-INDEPENDENT-NAME",
        legacy_sku_code="OLD-INDEPENDENT-NAME",
        product_name="SKU variant name",
    )
    legacy = ProductLegacyItem.objects.create(
        tenant=tenant,
        legacy_spu_code="OLD-SPU-INDEPENDENT-NAME",
        legacy_sku_code="OLD-INDEPENDENT-NAME",
        product_name="Legacy imported variant name",
        generated_spu=spu,
        generated_sku=sku,
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.patch(
        f"/api/internal/products/spus/{spu.id}/",
        {"product_name": "Renamed SPU base"},
        format="json",
    )

    assert response.status_code == 200
    spu.refresh_from_db()
    sku.refresh_from_db()
    legacy.refresh_from_db()
    assert spu.product_name == "Renamed SPU base"
    assert sku.product_name == "SKU variant name"
    assert legacy.product_name == "Legacy imported variant name"


@pytest.mark.django_db
def test_generated_legacy_patch_updates_existing_sku_without_allocating_new_code():
    tenant = Tenant.objects.create(name="Generated patch tenant", code="generated-patch")
    user = _user(tenant, "generated-patch-user")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU-GENERATED-PATCH", product_name="SPU")
    sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SKU-GENERATED-PATCH",
        legacy_sku_code="OLD-GENERATED-PATCH",
        product_name="SKU old name",
    )
    legacy = ProductLegacyItem.objects.create(
        tenant=tenant,
        legacy_spu_code="OLD-SPU-GENERATED-PATCH",
        legacy_sku_code="OLD-GENERATED-PATCH",
        product_name="Legacy old name",
        purchase_price="1.0000",
        generated_spu=spu,
        generated_sku=sku,
        status=ProductLegacyItem.Status.GENERATED,
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.patch(
        f"/api/internal/products/legacy-items/{legacy.id}/",
        {
            "legacy_sku_code": "OLD-GENERATED-PATCH-EDITED",
            "product_name": "Legacy edited name",
            "purchase_price": "2.5000",
            "product_description": "edited detail",
        },
        format="json",
    )

    assert response.status_code == 200
    legacy.refresh_from_db()
    sku.refresh_from_db()
    assert legacy.status == ProductLegacyItem.Status.GENERATED
    assert legacy.generated_sku_id == sku.id
    assert sku.sku_code == "SKU-GENERATED-PATCH"
    assert sku.legacy_sku_code == "OLD-GENERATED-PATCH-EDITED"
    assert sku.product_name == "Legacy edited name"
    assert sku.purchase_price == 2.5
    assert sku.product_description == "edited detail"
