import pytest
from rest_framework import serializers
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.products.models import ProductCategory, ProductColor, ProductSKU, ProductSPU
from apps.products.serializers import ProductSKUSerializer
from apps.tenants.models import Tenant


def _user(tenant, suffix, *, scope=DataScope.ScopeType.ALL):
    user = CustomUser.objects.create_user(
        username=f"batch-{suffix}",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    role = Role.objects.create(tenant=tenant, code=f"batch-role-{suffix}", name="Batch product role")
    for code in ["products.master.view", "products.master.manage"]:
        permission, _ = Permission.objects.get_or_create(code=code, defaults={"name": code, "module": "products", "action": code.rsplit(".", 1)[-1]})
        role.permissions.add(permission)
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type=scope, config={})
    return user


def _category(tenant, *, dimensions):
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="1", name="家居")
    l2 = ProductCategory.objects.create(tenant=tenant, level=2, code="01", name="床上用品", parent=l1)
    return ProductCategory.objects.create(
        tenant=tenant,
        level=3,
        code="01",
        name="床笠",
        parent=l2,
        spec_dimensions=dimensions,
    )


def _client_and_spu(*, suffix="one", dimensions=None):
    tenant = Tenant.objects.create(name=f"Batch tenant {suffix}", code=f"batch-{suffix}")
    user = _user(tenant, suffix)
    category = _category(tenant, dimensions=dimensions or [])
    spu = ProductSPU.objects.create(
        tenant=tenant,
        spu_code=f"SPU-{suffix}",
        product_name="批量商品",
        category_node=category,
    )
    return APIClient(), user, tenant, category, spu


def _post(client, user, payload):
    client.force_authenticate(user=user)
    return client.post("/api/internal/products/skus/batch/", payload, format="json")


@pytest.mark.django_db
def test_batch_creates_cartesian_product_and_is_idempotent():
    client, user, tenant, category, spu = _client_and_spu(
        dimensions=[{"code": "size", "name": "尺寸", "values": []}]
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    ProductColor.objects.create(tenant=tenant, code="blue", name="蓝")

    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["red", "blue", "red"],
            "spec_values": {"size": ["180cm", "200cm", "180cm"]},
        },
    )

    assert response.status_code == 201
    assert response.json()["data"]["created"] == 4
    assert response.json()["data"]["skipped"] == 0
    assert response.json()["data"]["total"] == 4
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 4
    assert set(ProductSKU.objects.filter(spu=spu).values_list("sku_code", flat=True)) == {
        "SPU-one-red-180cm",
        "SPU-one-red-200cm",
        "SPU-one-blue-180cm",
        "SPU-one-blue-200cm",
    }

    retry = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["blue", "red"],
            "spec_values": {"size": ["200cm", "180cm"]},
        },
    )
    assert retry.status_code == 200
    assert retry.json()["data"] == {"created": 0, "skipped": 4, "total": 4, "results": []}


@pytest.mark.django_db
def test_batch_supports_multiple_dimensions_and_no_specification_categories():
    client, user, tenant, _category_with_specs, spu = _client_and_spu(
        suffix="multi",
        dimensions=[
            {"code": "length", "name": "长度", "values": []},
            {"code": "width", "name": "宽度", "values": []},
        ],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["red"],
            "spec_values": {"length": ["180cm", "200cm"], "width": ["80cm", "100cm"]},
        },
    )
    assert response.status_code == 201
    assert response.json()["data"]["total"] == 4
    assert ProductSKU.objects.filter(spu=spu).count() == 4
    assert {sku.spec_values["length"] for sku in ProductSKU.objects.filter(spu=spu)} == {"180cm", "200cm"}

    no_spec_client, no_spec_user, no_spec_tenant, _category, no_spec_spu = _client_and_spu(
        suffix="none", dimensions=[]
    )
    ProductColor.objects.create(tenant=no_spec_tenant, code="black", name="黑")
    no_spec = _post(
        no_spec_client,
        no_spec_user,
        {"spu": no_spec_spu.id, "color_codes": ["black"], "spec_values": {}},
    )
    assert no_spec.status_code == 201
    assert no_spec.json()["data"]["results"][0]["sku_code"] == "SPU-none-black"


@pytest.mark.django_db
def test_zero_specification_sentinel_keeps_single_and_batch_codes_consistent():
    client, user, tenant, _category, spu = _client_and_spu(
        suffix="optional",
        dimensions=[
            {"code": "length", "name": "长度", "values": ["180cm"]},
            {"code": "width", "name": "宽度", "values": ["80cm"]},
        ],
    )
    for code in ("red", "blue", "green", "black"):
        ProductColor.objects.create(tenant=tenant, code=code, name=code)
    client.force_authenticate(user=user)

    full = client.post(
        "/api/internal/products/skus/",
        {
            "spu": spu.id,
            "color_code": "red",
            "spec_values": {"length": "180cm", "width": "80cm"},
        },
        format="json",
    )
    assert full.status_code == 201, full.json()
    assert full.json()["data"]["sku_code"] == "SPU-optional-red-180cm×80cm"

    partial = client.post(
        "/api/internal/products/skus/",
        {
            "spu": spu.id,
            "color_code": "blue",
            "spec_values": {"length": "180cm", "width": "0"},
        },
        format="json",
    )
    assert partial.status_code == 201, partial.json()
    assert partial.json()["data"]["sku_code"] == "SPU-optional-blue-180cm"
    assert partial.json()["data"]["spec_values"] == {"length": "180cm", "width": "0"}

    empty = client.post(
        "/api/internal/products/skus/",
        {
            "spu": spu.id,
            "color_code": "green",
            "spec_values": {"length": "0", "width": "0"},
        },
        format="json",
    )
    assert empty.status_code == 201, empty.json()
    assert empty.json()["data"]["sku_code"] == "SPU-optional-green"
    assert empty.json()["data"]["spec_values"] == {"length": "0", "width": "0"}

    batch = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["black"],
            "spec_values": {"length": ["0"], "width": ["0"]},
        },
    )
    assert batch.status_code == 201, batch.json()
    assert batch.json()["data"]["results"][0]["sku_code"] == "SPU-optional-black"
    created = ProductSKU.objects.get(tenant=tenant, spu=spu, color_code="black")
    assert created.spec_values == {"length": "0", "width": "0"}


@pytest.mark.django_db
def test_batch_reuses_legacy_zero_suffix_without_rewriting_the_existing_code():
    client, user, tenant, _category, spu = _client_and_spu(
        suffix="legacy-zero",
        dimensions=[{"code": "size", "name": "尺寸", "values": ["180cm"]}],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    old = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SPU-legacy-zero-red-0",
        color_code="red",
        specification="0",
        spec_values={"size": "0"},
        size="0",
    )
    client.force_authenticate(user=user)

    direct = client.post(
        "/api/internal/products/skus/",
        {
            "spu": spu.id,
            "color_code": "red",
            "spec_values": {"size": "0"},
        },
        format="json",
    )
    assert direct.status_code == 400, direct.json()
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 1

    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["red"],
            "spec_values": {"size": ["0"]},
        },
    )
    assert response.status_code == 200, response.json()
    assert response.json()["data"]["created"] == 0
    assert response.json()["data"]["skipped"] == 1
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 1
    old.refresh_from_db()
    assert old.sku_code == "SPU-legacy-zero-red-0"


@pytest.mark.django_db
def test_batch_allows_an_enabled_leaf_l2_category_for_existing_spu():
    tenant = Tenant.objects.create(name="L2 batch tenant", code="batch-l2")
    user = _user(tenant, "l2")
    l1 = ProductCategory.objects.create(tenant=tenant, level=1, code="1", name="家居")
    l2 = ProductCategory.objects.create(
        tenant=tenant,
        level=2,
        code="01",
        name="床上用品",
        parent=l1,
    )
    spu = ProductSPU.objects.create(
        tenant=tenant,
        spu_code="SPU-L2",
        product_name="二级叶子商品",
        category_node=l2,
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")

    response = _post(
        APIClient(),
        user,
        {"spu": spu.id, "color_codes": ["red"], "spec_values": {}},
    )
    assert response.status_code == 201
    assert response.json()["data"]["results"][0]["sku_code"] == "SPU-L2-red"


@pytest.mark.django_db
def test_batch_rejects_invalid_values_scope_tenant_and_over_limit_atomically():
    client, user, tenant, _category, spu = _client_and_spu(
        suffix="invalid",
        dimensions=[{"code": "size", "name": "尺寸", "values": []}],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")

    invalid_dimension = _post(
        client,
        user,
        {"spu": spu.id, "color_codes": ["red"], "spec_values": {"unknown": ["180cm"]}},
    )
    assert invalid_dimension.status_code == 400
    assert ProductSKU.objects.filter(spu=spu).count() == 0

    invalid_color = _post(
        client,
        user,
        {"spu": spu.id, "color_codes": ["missing"], "spec_values": {}},
    )
    assert invalid_color.status_code == 400
    assert ProductSKU.objects.filter(spu=spu).count() == 0

    over_limit = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["red"],
            "spec_values": {"size": [f"{number}cm" for number in range(201)]},
        },
    )
    assert over_limit.status_code == 400
    assert ProductSKU.objects.filter(spu=spu).count() == 0

    other_tenant = Tenant.objects.create(name="Other batch tenant", code="batch-other")
    other_spu = ProductSPU.objects.create(tenant=other_tenant, spu_code="SPU-OTHER", product_name="其他")
    hidden = _post(client, user, {"spu": other_spu.id, "color_codes": ["red"], "spec_values": {}})
    assert hidden.status_code == 400

    scoped_user = _user(tenant, "custom", scope=DataScope.ScopeType.CUSTOM)
    scoped = _post(
        client,
        scoped_user,
        {"spu": spu.id, "color_codes": ["red"], "spec_values": {"size": ["180cm"]}},
    )
    assert scoped.status_code == 403


@pytest.mark.django_db
def test_batch_rejects_code_collision_owned_by_another_spu_without_partial_write():
    client, user, tenant, _category, spu = _client_and_spu(
        suffix="collision",
        dimensions=[],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    other = ProductSPU.objects.create(tenant=tenant, spu_code="SPU-OTHER", product_name="其他")
    ProductSKU.objects.create(tenant=tenant, spu=other, sku_code="SPU-collision-red")

    response = _post(
        client,
        user,
        {"spu": spu.id, "color_codes": ["red"], "spec_values": {}},
    )
    assert response.status_code == 400
    assert ProductSKU.objects.filter(spu=spu).count() == 0
    assert ProductSKU.objects.filter(spu=other, sku_code="SPU-collision-red").count() == 1


@pytest.mark.django_db
def test_batch_rolls_back_created_rows_and_dictionary_changes_on_save_failure(monkeypatch):
    client, user, tenant, category, spu = _client_and_spu(
        suffix="rollback",
        dimensions=[{"code": "size", "name": "尺寸", "values": []}],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    ProductColor.objects.create(tenant=tenant, code="blue", name="蓝")
    original_create = ProductSKUSerializer.create
    calls = {"count": 0}

    def fail_second_create(serializer, validated_data):
        calls["count"] += 1
        if calls["count"] == 2:
            raise serializers.ValidationError("模拟批次中途失败")
        return original_create(serializer, validated_data)

    monkeypatch.setattr(ProductSKUSerializer, "create", fail_second_create)
    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["red", "blue"],
            "spec_values": {"size": ["180cm"]},
        },
    )
    assert response.status_code == 400
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 0
    category.refresh_from_db()
    assert category.spec_dimensions == [{"code": "size", "name": "尺寸", "values": []}]


@pytest.mark.django_db
def test_batch_rejects_float_spu_inactive_color_invalid_unit_and_long_code():
    client, user, tenant, category, spu = _client_and_spu(
        suffix="shape",
        dimensions=[{"code": "size", "name": "尺寸", "values": []}],
    )
    ProductColor.objects.create(tenant=tenant, code="red", name="红")
    ProductColor.objects.create(tenant=tenant, code="off", name="停用", is_active=False)

    float_spu = _post(
        client,
        user,
        {"spu": spu.id + 0.5, "color_codes": ["red"], "spec_values": {}},
    )
    assert float_spu.status_code == 400

    inactive = _post(
        client,
        user,
        {"spu": spu.id, "color_codes": ["off"], "spec_values": {}},
    )
    assert inactive.status_code == 400

    invalid_unit = _post(
        client,
        user,
        {"spu": spu.id, "color_codes": ["red"], "spec_values": {"size": ["180cm", "S"]}},
    )
    assert invalid_unit.status_code in {400, 422}

    long_spu = ProductSPU.objects.create(
        tenant=tenant,
        spu_code="X" * 79,
        product_name="超长编码商品",
        category_node=category,
    )
    too_long = _post(
        client,
        user,
        {"spu": long_spu.id, "color_codes": ["red"], "spec_values": {}},
    )
    assert too_long.status_code == 400


@pytest.mark.django_db
def test_batch_accepts_production_string_dictionary_values_without_units():
    client, user, tenant, category, spu = _client_and_spu(
        suffix="101011001",
        dimensions=[
            {
                "code": "spec",
                "name": "规格",
                "values": ["90X200CM", "120X200CM", "2PCS-1"],
            }
        ],
    )
    spu.spu_code = "101011001"
    spu.save(update_fields=["spu_code"])
    for code in ("amber", "apricot", "apricotpink"):
        ProductColor.objects.create(tenant=tenant, code=code, name=code)

    invalid = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["amber"],
            "spec_values": {"spec": ["NOT-A-SPEC"]},
        },
    )
    assert invalid.status_code == 400
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 0

    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["amber", "apricot", "apricotpink"],
            "spec_values": {"spec": ["90X200CM", "2PCS-1"]},
        },
    )
    assert response.status_code == 201, response.json()
    data = response.json()["data"]
    assert data["created"] == 6
    assert data["skipped"] == 0
    assert data["total"] == 6
    assert {
        sku.sku_code
        for sku in ProductSKU.objects.filter(tenant=tenant, spu=spu)
    } == {
        f"101011001-{color}-{spec}"
        for color in ("amber", "apricot", "apricotpink")
        for spec in ("90X200CM", "2PCS-1")
    }

    retry = _post(
        client,
        user,
        {
            "spu": spu.id,
            "color_codes": ["amber", "apricot", "apricotpink"],
            "spec_values": {"spec": ["90X200CM", "2PCS-1"]},
        },
    )
    assert retry.status_code == 200, retry.json()
    assert retry.json()["data"]["created"] == 0
    assert retry.json()["data"]["skipped"] == 6
    assert retry.json()["data"]["total"] == 6
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 6


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("variant_mode", "color_codes", "spec_values", "expected_code"),
    [
        ("color_spec", ["BLUE"], {"size": ["15M"]}, "10101004-BLUE-15M"),
        ("color_only", ["BLUE"], {}, "10101004-BLUE"),
        ("spec_only", [], {"size": ["15M"]}, "10101004-15M"),
        ("single", [], {}, "10101004"),
    ],
)
def test_batch_preview_supports_four_variant_modes_without_writing(
    variant_mode, color_codes, spec_values, expected_code
):
    client, user, tenant, _category, spu = _client_and_spu(
        suffix=f"mode-{variant_mode}",
        dimensions=[{"code": "size", "name": "规格", "values": ["15M"]}],
    )
    spu.spu_code = "10101004"
    spu.product_name = "茶几桌布"
    spu.save(update_fields=["spu_code", "product_name"])
    ProductColor.objects.create(tenant=tenant, code="BLUE", name="蓝色")

    response = _post(
        client,
        user,
        {
            "spu": spu.id,
            "variant_mode": variant_mode,
            "color_codes": color_codes,
            "spec_values": spec_values,
            "preview": True,
        },
    )

    assert response.status_code == 200, response.json()
    row = response.json()["data"]["results"][0]
    assert row["sku_code"] == expected_code
    assert row["status"] == "new"
    assert row["product_name"].startswith("茶几桌布")
    assert ProductSKU.objects.filter(tenant=tenant, spu=spu).count() == 0


@pytest.mark.django_db
def test_batch_selected_items_create_only_missing_and_persist_preview_fields():
    client, user, tenant, _category, spu = _client_and_spu(
        suffix="selected-items",
        dimensions=[{"code": "size", "name": "规格", "values": ["15M", "18M"]}],
    )
    spu.spu_code = "10101004"
    spu.product_name = "茶几桌布"
    spu.save(update_fields=["spu_code", "product_name"])
    ProductColor.objects.create(tenant=tenant, code="BLUE", name="蓝色")
    ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="10101004-BLUE-18M",
        product_name="已有手动名称",
        color_code="BLUE",
        specification="18M",
        spec_values={"size": "18M"},
    )

    payload = {
        "spu": spu.id,
        "variant_mode": "color_spec",
        "color_codes": ["BLUE"],
        "spec_values": {"size": ["15M", "18M"]},
        "items": [
            {
                "sku_code": "10101004-BLUE-15M",
                "color_code": "BLUE",
                "spec_values": {"size": "15M"},
                "product_name": "自定义SKU名称",
                "package_weight": "600",
                "package_length_cm": "150",
                "package_width_cm": "200",
                "package_height_cm": "20",
                "package_volume": "99",
                "purchase_price": "35.8",
                "image_url": "https://example.com/product.jpg",
            },
            {
                "sku_code": "10101004-BLUE-18M",
                "color_code": "BLUE",
                "spec_values": {"size": "18M"},
            },
        ],
    }
    response = _post(client, user, payload)

    assert response.status_code == 201, response.json()
    assert response.json()["data"]["created"] == 1
    assert response.json()["data"]["skipped"] == 1
    created = ProductSKU.objects.get(tenant=tenant, sku_code="10101004-BLUE-15M")
    assert created.product_name == "自定义SKU名称"
    assert str(created.package_volume) == "0.600000"
    assert str(created.purchase_price) == "35.8000"
    assert created.image_url == "https://example.com/product.jpg"
    assert ProductSKU.objects.get(tenant=tenant, sku_code="10101004-BLUE-18M").product_name == "已有手动名称"

def test_preview_spec_error_preserves_actionable_detail():
    from types import SimpleNamespace
    from apps.products.batch_views import _predict_sku
    category = SimpleNamespace(spec_dimensions=[{"code": "spec", "name": "规格", "values": ["70X70CM"]}])
    spu = SimpleNamespace(category_node_id=1, category_node=category, spu_code="102030005")
    with pytest.raises(serializers.ValidationError) as error:
        _predict_sku(category, spu, "green", {"spec": "pl"})
    assert "pl" in str(error.value.detail["spec_values"])
    assert "分类设置" in str(error.value.detail["spec_values"])
    assert _predict_sku(category, spu, "green", {"spec": "70X70CM"})[0] == "102030005-green-70X70CM"

@pytest.mark.django_db
def test_batch_legacy_code_keeps_predicted_identity_and_measures():
    client, user, tenant, category, spu = _client_and_spu(dimensions=[{"code":"spec","values":["70cm"]}])
    ProductColor.objects.create(tenant=tenant,code="green",name="green")
    payload={"spu":spu.id,"variant_mode":"color_spec","color_codes":["green"],"spec_values":{"spec":["70cm"]},"items":[{"color_code":"green","spec_values":{"spec":"70cm"},"legacy_sku_code":"OLD-TEST","package_length_cm":10,"package_width_cm":20,"package_height_cm":30,"package_weight":500,"image_url":"https://example.com/test.jpg"}]}
    response=_post(client,user,payload)
    assert response.status_code==201,response.data
    sku=ProductSKU.objects.get(tenant=tenant,legacy_sku_code="OLD-TEST")
    assert sku.sku_code==f"{spu.spu_code}-green-70cm"
    assert float(sku.package_volume)==0.006
    assert float(sku.package_weight)==500
