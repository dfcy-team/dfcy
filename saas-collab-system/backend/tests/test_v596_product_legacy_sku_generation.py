import hashlib

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.products.coding_services import allocate_legacy_sku_code, allocate_spu_code
from apps.products.models import ProductCategory, ProductColor, ProductLegacyItem, ProductSKU, ProductSPU
from apps.tenants.models import Tenant


def _manager(tenant, username):
    user = CustomUser.objects.create_user(
        username=username,
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    role = Role.objects.create(tenant=tenant, code=f"{username}-role", name="Product manager")
    for code in ["products.master.view", "products.master.manage"]:
        Permission.objects.get_or_create(code=code, defaults={"name":code,"module":"products"})
    role.permissions.add(*Permission.objects.filter(code__in=["products.master.view", "products.master.manage"]))
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type=DataScope.ScopeType.ALL, config={})
    return user


def _leaf_category(tenant):
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="1", name="Home")
    l2 = ProductCategory.objects.create(tenant=tenant, parent=l1, level=2, code="01", name="Bedding")
    return ProductCategory.objects.create(
        tenant=tenant,
        parent=l2,
        level=3,
        code="08",
        name="Mattress",
        spec_dimensions=[{"code": "spec", "name": "Specification", "values": ["150cm"]}],
    )


def _legacy_item(tenant, category, legacy_sku_code):
    return ProductLegacyItem.objects.create(
        tenant=tenant,
        legacy_spu_code="OLD-SPU-115",
        legacy_sku_code=legacy_sku_code,
        product_name="Imported mattress",
        category_node=category,
        attribute_code="1",
        color_code="noc",
        specification="150cm",
    )


@pytest.mark.django_db
def test_legacy_variants_with_same_color_and_spec_get_distinct_codes():
    tenant = Tenant.objects.create(name="Legacy SKU tenant", code="legacy-sku")
    user = _manager(tenant, "legacy-sku-manager")
    category = _leaf_category(tenant)
    ProductColor.objects.create(tenant=tenant, code="noc", name="No color")
    first = _legacy_item(tenant, category, "OLD-SKU-001")
    second = _legacy_item(tenant, category, "OLD-SKU-002")
    client = APIClient()
    client.force_authenticate(user=user)

    first_response = client.post(f"/api/internal/products/legacy-items/{first.id}/generate/", format="json")
    second_response = client.post(f"/api/internal/products/legacy-items/{second.id}/generate/", format="json")

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    first.refresh_from_db()
    second.refresh_from_db()
    first_sku = ProductSKU.objects.get(pk=first.generated_sku_id)
    second_sku = ProductSKU.objects.get(pk=second.generated_sku_id)
    assert first_sku.sku_code != second_sku.sku_code
    assert first_sku.sku_code == f"{first_sku.spu.spu_code}-noc-150cm"
    assert second_sku.sku_code.endswith("-L" + hashlib.sha256(b"OLD-SKU-002").hexdigest()[:10].upper())
    assert len(first_sku.sku_code) <= 80
    assert len(second_sku.sku_code) <= 80
    assert {first_sku.legacy_sku_code, second_sku.legacy_sku_code} == {"OLD-SKU-001", "OLD-SKU-002"}


@pytest.mark.django_db
def test_retrying_one_legacy_item_reuses_the_generated_sku():
    tenant = Tenant.objects.create(name="Legacy retry tenant", code="legacy-retry")
    user = _manager(tenant, "legacy-retry-manager")
    category = _leaf_category(tenant)
    ProductColor.objects.create(tenant=tenant, code="noc", name="No color")
    item = _legacy_item(tenant, category, "OLD-SKU-RETRY")
    client = APIClient()
    client.force_authenticate(user=user)

    first_response = client.post(f"/api/internal/products/legacy-items/{item.id}/generate/", format="json")
    item.refresh_from_db()
    generated_id = item.generated_sku_id
    generated_code = item.generated_sku.sku_code
    second_response = client.post(f"/api/internal/products/legacy-items/{item.id}/generate/", format="json")

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    item.refresh_from_db()
    assert item.generated_sku_id == generated_id
    assert item.generated_sku.sku_code == generated_code
    assert ProductSKU.objects.filter(tenant=tenant, legacy_sku_code="OLD-SKU-RETRY").count() == 1


@pytest.mark.django_db
def test_color_variants_use_shared_base_spu_name_and_keep_sku_titles():
    tenant = Tenant.objects.create(name="Legacy naming", code="legacy-naming")
    user = _manager(tenant, "legacy-naming-manager")
    category = _leaf_category(tenant)
    for code, name in (("pink", "粉色"), ("purple", "紫色"), ("blue", "蓝色"), ("green", "绿色"), ("yellow", "黄色")):
        ProductColor.objects.create(tenant=tenant, code=code, name=name)
    batch = "00000000-0000-0000-0000-000000000002"
    items = [ProductLegacyItem.objects.create(
        tenant=tenant, import_batch_id=batch, legacy_spu_code="HY701",
        legacy_sku_code=f"HY701-{code}", product_name=f"杨木花卉匹克球拍{name}",
        category_node=category, attribute_code="1", color_code=code, specification="",
    ) for code, name in (("pink", "粉色"), ("purple", "紫色"), ("blue", "蓝色"), ("green", "绿色"), ("yellow", "黄色"))]
    client = APIClient()
    client.force_authenticate(user=user)

    for item in items:
        response = client.post(f"/api/internal/products/legacy-items/{item.pk}/generate/", format="json")
        assert response.status_code == 200, response.data
    for item in items:
        item.refresh_from_db()
    spu = ProductSPU.objects.get(pk=items[0].generated_spu_id)
    assert spu.product_name == "杨木花卉匹克球拍"
    assert all(item.generated_spu_id == spu.pk for item in items)
    assert {ProductSKU.objects.get(pk=item.generated_sku_id).product_name for item in items} == {item.product_name for item in items}


@pytest.mark.django_db
def test_l2_import_generates_numeric_spu_and_reuses_it_for_color_variants():
    tenant = Tenant.objects.create(name="L2 import tenant", code="l2-import")
    user = _manager(tenant, "l2-import-manager")
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="2", name="Home")
    l2 = ProductCategory.objects.create(tenant=tenant, parent=l1, level=2, code="07", name="New leaf")
    ProductColor.objects.create(tenant=tenant, code="red", name="Red")
    ProductColor.objects.create(tenant=tenant, code="blue", name="Blue")
    items = [
        ProductLegacyItem.objects.create(
            tenant=tenant, legacy_sku_code=f"L2-{color}", product_name="Imported",
            category_node=l2, attribute_code="0", color_code=color, specification="150cm",
            import_batch_id="00000000-0000-0000-0000-000000000001", spu_group="l2-family",
        ) for color in ("red", "blue")
    ]
    client = APIClient()
    client.force_authenticate(user=user)

    for item in items:
        response = client.post(f"/api/internal/products/legacy-items/{item.pk}/generate/", format="json")
        assert response.status_code == 200, response.data
    for item in items:
        item.refresh_from_db()
    assert items[0].generated_spu_id == items[1].generated_spu_id
    assert items[0].generated_spu.spu_code == "2070001"
    assert not items[0].generated_spu.spu_code.startswith("LEGACY-")


@pytest.mark.django_db
def test_spu_allocator_l2_leaf_collision_retry_and_l3_code_remain_scoped():
    tenant = Tenant.objects.create(name="Code sequence tenant", code="code-sequence")
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="2", name="Home")
    l2 = ProductCategory.objects.create(tenant=tenant, parent=l1, level=2, code="06", name="Bedding")
    existing = ProductSPU.objects.create(
        tenant=tenant, spu_code="2060001", product_name="Imported existing", category_node=l2,
        l1_code="2", l2_code="06", l3_code="", season_code="0",
    )

    assert allocate_spu_code(tenant=tenant, category=l2, season_code="0", allow_l2_leaf=True)[0] == "2060002"
    l3 = ProductCategory.objects.create(tenant=tenant, parent=l2, level=3, code="08", name="Mattress")
    assert allocate_spu_code(tenant=tenant, category=l3, season_code="0")[0] == "206080001"
    child = ProductCategory.objects.create(tenant=tenant, parent=l2, level=3, code="09", name="Child")
    with pytest.raises(Exception):
        allocate_spu_code(tenant=tenant, category=l2, season_code="0", allow_l2_leaf=True)


@pytest.mark.django_db
def test_legacy_code_fallback_is_length_safe_and_deterministic():
    tenant = Tenant.objects.create(name="Legacy length tenant", code="legacy-length")
    base_code = "SPU-" + "x" * 120
    legacy_sku_code = "OLD-SKU-LONG"

    candidate = allocate_legacy_sku_code(
        tenant=tenant,
        base_code=base_code,
        legacy_sku_code=legacy_sku_code,
    )
    expected_suffix = "-L" + hashlib.sha256(legacy_sku_code.encode("utf-8")).hexdigest()[:10].upper()

    assert len(candidate) <= 80
    assert candidate.endswith(expected_suffix)
    assert allocate_legacy_sku_code(
        tenant=tenant,
        base_code=base_code,
        legacy_sku_code=legacy_sku_code,
    ) == candidate




@pytest.mark.django_db
def test_spu_base_name_suffix_safety_and_ambiguous_group():
    from types import SimpleNamespace
    from apps.products.views import _legacy_spu_name
    tenant = Tenant.objects.create(name="Name rules", code="name-rules")
    user = _manager(tenant, "name-rules-manager")
    category = _leaf_category(tenant)
    ProductColor.objects.create(tenant=tenant, code="red", name="红色")
    request = SimpleNamespace(user=user)
    for index, (title, expected) in enumerate([
        ("花卉桌布-红色-120*170cm", "花卉桌布"),
        ("花卉桌布120X170CM红色", "花卉桌布"),
        ("tired", "tired"),
        ("红色主题桌布", "红色主题桌布"),
    ]):
        item = ProductLegacyItem.objects.create(
            tenant=tenant, category_node=category, legacy_sku_code=f"NAME-{index}",
            product_name=title, color_code="red", specification="120X170CM",
        )
        assert _legacy_spu_name(item, request) == expected
    first = ProductLegacyItem.objects.create(
        tenant=tenant, category_node=category, legacy_spu_code="AMBIG",
        legacy_sku_code="AMBIG-1", product_name="花卉桌布红色", color_code="red",
    )
    ProductLegacyItem.objects.create(
        tenant=tenant, category_node=category, legacy_spu_code="AMBIG",
        legacy_sku_code="AMBIG-2", product_name="条纹桌布红色", color_code="red",
    )
    assert _legacy_spu_name(first, request) == first.product_name
