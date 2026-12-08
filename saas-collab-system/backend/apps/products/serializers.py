import re
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db import transaction

from .models import (
    ProductBundleComponent,
    ProductCategory,
    ProductColor,
    ProductCostVersion,
    ProductAttribute,
    ProductResearch,
    ProductLifecycleDecision,
    ProductLifecycleReview,
    ProductLifecycleStage,
    ProductLegacyItem,
    ProductSKU,
    ProductSKUAlias,
    ProductSPU,
    ProductStatusRecommendation,
    ProductStatusSnapshot,
    ProductStatusTransition,
)
from .coding_services import (
    ATTRIBUTE_CODES,
    allocate_legacy_sku_code,
    allocate_spu_code,
    build_legacy_sku_code,
    build_sku_code,
    category_path,
)
from .category_metadata import category_metadata_from_spu


class ProductCostVersionSerializer(serializers.ModelSerializer):
    sku_code = serializers.CharField(source="sku.sku_code", read_only=True)
    legacy_sku_code = serializers.CharField(source="sku.legacy_sku_code", read_only=True)
    spu_code = serializers.CharField(source="sku.spu.spu_code", read_only=True)
    legacy_spu_code = serializers.CharField(source="sku.spu.legacy_spu_code", read_only=True)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True, allow_null=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True, allow_null=True)
    warehouse_country_code = serializers.CharField(source="warehouse.country_code", read_only=True, allow_null=True)
    product_name = serializers.CharField(source="sku.product_name", read_only=True)
    created_by_name = serializers.CharField(source="created_by.username", read_only=True)

    class Meta:
        model = ProductCostVersion
        fields = (
            "id", "sku", "sku_code", "legacy_sku_code", "spu_code", "legacy_spu_code", "product_name", "warehouse", "warehouse_code", "warehouse_name", "warehouse_country_code",
            "version_no", "status", "source", "currency",
            "purchase_cost", "freight_cost", "duty_cost", "packaging_cost", "other_cost",
            "system_cost", "confirmed_cost", "effective_from", "effective_to", "reason",
            "created_by_name", "created_at",
        )
        read_only_fields = ("id", "version_no", "created_by_name", "created_at")

    def validate(self, attrs):
        if attrs.get("status") == ProductCostVersion.Status.CONFIRMED and attrs.get("confirmed_cost") is None:
            raise serializers.ValidationError({"confirmed_cost": "Confirmed cost is required for a confirmed version."})
        if attrs.get("effective_to") and attrs.get("effective_from") and attrs["effective_to"] <= attrs["effective_from"]:
            raise serializers.ValidationError({"effective_to": "Must be later than effective_from."})
        return attrs


class ProductCategorySerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)

    class Meta:
        model = ProductCategory
        fields = (
            "id", "tenant_id", "parent", "level", "code", "name", "english_name",
            "platform_category_id", "spec_dimensions", "row_background_color", "is_active", "created_at", "updated_at",
        )
        # Row colours are managed through the dedicated foundation-settings
        # endpoint, so ordinary category CRUD cannot bypass its permission
        # boundary.
        read_only_fields = ("id", "tenant_id", "row_background_color", "created_at", "updated_at")

    def validate_parent(self, value):
        tenant_id = self._tenant_id()
        if value and tenant_id is not None and value.tenant_id != tenant_id:
            raise serializers.ValidationError("Parent category does not belong to current tenant.")
        return value

    def _tenant_id(self):
        """Resolve the tenant boundary for both API and direct serializer use.

        Category serializers are also used directly by a few management/test
        callers, where DRF has no request in the serializer context.  The
        instance still provides a reliable boundary for updates; API creates
        use the authenticated request.
        """
        request = self.context.get("request")
        user = getattr(request, "user", None)
        tenant_id = getattr(user, "tenant_id", None)
        if tenant_id is not None:
            return tenant_id
        return getattr(self.instance, "tenant_id", None)

    def validate_spec_dimensions(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Specification dimensions must be a list.")
        codes = []
        for item in value:
            if not isinstance(item, dict) or not item.get("code") or not item.get("name"):
                raise serializers.ValidationError("Each dimension requires code and name.")
            codes.append(item["code"])
        if len(codes) != len(set(codes)):
            raise serializers.ValidationError("Specification dimension codes must be unique.")
        return value

    def validate_row_background_color(self, value):
        if value and not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            raise serializers.ValidationError("Row background color must use #RRGGBB format.")
        return value

    def validate(self, attrs):
        level = attrs.get("level", getattr(self.instance, "level", None))
        parent = attrs.get("parent", getattr(self.instance, "parent", None))
        row_background_color = attrs.get(
            "row_background_color",
            getattr(self.instance, "row_background_color", ""),
        )
        if row_background_color and level != ProductCategory.Level.L2:
            raise serializers.ValidationError(
                {"row_background_color": "Row background color can only be configured on an L2 product category."}
            )

        # ``parent`` is the one hierarchy field that may change after a
        # category is created.  Keep level/code stable so a move only changes
        # the ownership path; this preserves existing SPU/SKU identifiers.
        tenant_id = self._tenant_id()
        if parent is None:
            if level != ProductCategory.Level.L1:
                raise serializers.ValidationError(
                    {"parent": f"L{level} category must belong to an L{level - 1} category."}
                )
        else:
            if tenant_id is not None and parent.tenant_id != tenant_id:
                raise serializers.ValidationError({"parent": "Parent category does not belong to current tenant."})
            if level == ProductCategory.Level.L1:
                raise serializers.ValidationError({"parent": "L1 category cannot have a parent."})
            if parent.level != level - 1:
                raise serializers.ValidationError(
                    {"parent": f"L{level} category must belong to an L{level - 1} category."}
                )

        if self.instance:
            immutable = ("level", "code")
            changed = [field for field in immutable if field in attrs and attrs[field] != getattr(self.instance, field)]
            if changed:
                raise serializers.ValidationError({field: "Category hierarchy codes are immutable." for field in changed})

            if "parent" in attrs and parent != self.instance.parent:
                if parent is not None:
                    # The level check above makes this impossible for a
                    # well-formed tree, but the explicit ancestor walk also
                    # protects against malformed historical rows and keeps a
                    # future hierarchy extension from introducing cycles.
                    ancestor = parent
                    visited = set()
                    while ancestor is not None:
                        if ancestor.pk == self.instance.pk:
                            raise serializers.ValidationError({"parent": "A category cannot be moved below itself or its descendants."})
                        if ancestor.pk in visited:
                            raise serializers.ValidationError({"parent": "Category hierarchy contains a cycle."})
                        visited.add(ancestor.pk)
                        ancestor = ancestor.parent

                duplicate = ProductCategory.objects.filter(
                    tenant_id=self.instance.tenant_id,
                    parent_id=getattr(parent, "pk", None),
                    code=self.instance.code,
                ).exclude(pk=self.instance.pk)
                if duplicate.exists():
                    raise serializers.ValidationError({"parent": "A category with this code already exists under the target parent."})

            if (
                "spec_dimensions" in attrs
                and attrs["spec_dimensions"] != self.instance.spec_dimensions
                and self.instance.products.exists()
            ):
                old_codes = [item.get("code") for item in (self.instance.spec_dimensions or [])]
                new_codes = [item.get("code") for item in attrs["spec_dimensions"]]
                has_skus = ProductSKU.objects.filter(spu__category_node=self.instance).exists()
                # Existing SKU codes and their spec_values are immutable. New
                # dimensions can be appended without changing either; deleting,
                # replacing or reordering old codes would reinterpret them.
                if has_skus and new_codes[:len(old_codes)] != old_codes:
                    raise serializers.ValidationError({
                        "spec_dimensions": "已有 SKU 的规格维度不能删除、修改编码或调整顺序；可在末尾新增维度。"
                    })
        return attrs


class ProductColorSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)

    class Meta:
        model = ProductColor
        fields = ("id", "tenant_id", "code", "name", "is_active", "created_at", "updated_at")
        read_only_fields = ("id", "tenant_id", "created_at", "updated_at")

    def validate(self, attrs):
        if self.instance and "code" in attrs and attrs["code"] != self.instance.code:
            if ProductSKU.objects.filter(tenant=self.instance.tenant, color_code=self.instance.code).exists():
                raise serializers.ValidationError({"code": "Color code cannot change after it is used by an SKU."})
        return attrs


class ProductAttributeSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)

    class Meta:
        model = ProductAttribute
        fields = ("id", "tenant_id", "code", "name", "is_active", "created_at", "updated_at")
        read_only_fields = ("id", "tenant_id", "code", "created_at", "updated_at")


class ProductResearchSerializer(serializers.ModelSerializer):
    CONTROLLED_UPDATE_FIELDS = {"approval_status"}

    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    created_by_id = serializers.IntegerField(source="created_by.id", read_only=True)

    class Meta:
        model = ProductResearch
        fields = (
            "id",
            "tenant_id",
            "research_no",
            "product_name",
            "platform",
            "competitor_url",
            "estimated_sales",
            "estimated_gross_margin",
            "risk_points",
            "approval_status",
            "created_by_id",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "tenant_id",
            "approval_status",
            "created_by_id",
            "created_at",
            "updated_at",
        )

    def validate(self, attrs):
        if self.instance is not None:
            attempted = self.CONTROLLED_UPDATE_FIELDS.intersection(self.initial_data)
            if attempted:
                raise serializers.ValidationError(
                    {field: "This status can only be changed through an authorized workflow action." for field in attempted}
                )
        return attrs


class ProductSPUSerializer(serializers.ModelSerializer):
    first_sale_date = serializers.DateField(read_only=True)
    CONTROLLED_UPDATE_FIELDS = {"lifecycle_status", "sales_status"}

    tenant_id = serializers.IntegerField(read_only=True)
    # Keep the wire key ``product_name`` for compatibility while making API
    # schema/forms distinguish the SPU base name from a legacy item name.
    product_name = serializers.CharField(label="SPU商品名称")
    owner_names = serializers.SerializerMethodField()
    leader_name = serializers.SerializerMethodField()

    def get_owner_names(self, obj):
        assignment = getattr(obj, "assignment", None)
        return [user.full_name or user.username for user in assignment.owners.all()] if assignment else []

    def get_leader_name(self, obj):
        assignment = getattr(obj, "assignment", None)
        leader = assignment.leader if assignment else None
        return (leader.full_name or leader.username) if leader else ""

    sku_codes = serializers.SerializerMethodField()
    sku_count = serializers.SerializerMethodField()
    sales_status_display = serializers.SerializerMethodField()
    category_node_id = serializers.IntegerField(read_only=True)
    category_l2_id = serializers.SerializerMethodField()
    category_l2_code = serializers.SerializerMethodField()
    category_l2_name = serializers.SerializerMethodField()

    SALES_STATUS_LABELS = {
        ProductSPU.SalesStatus.NOT_LISTED: "未刊登",
        ProductSPU.SalesStatus.ON_SALE: "销售中",
        ProductSPU.SalesStatus.PAUSED: "已暂停",
        ProductSPU.SalesStatus.STOPPED: "已停止",
    }

    def get_sku_codes(self, obj):
        return [sku.sku_code for sku in obj.skus.all()]

    def get_sku_count(self, obj):
        return len(obj.skus.all())

    def get_sales_status_display(self, obj):
        return self.SALES_STATUS_LABELS.get(obj.sales_status, obj.sales_status)

    def _category_metadata(self, obj):
        # The list view selects category_node and category_node__parent.  The
        # helper also handles detail/create responses when the relation is not
        # already cached.
        return category_metadata_from_spu(obj)

    def get_category_l2_id(self, obj):
        return self._category_metadata(obj)["category_l2_id"]

    def get_category_l2_code(self, obj):
        return self._category_metadata(obj)["category_l2_code"]

    def get_category_l2_name(self, obj):
        return self._category_metadata(obj)["category_l2_name"]

    class Meta:
        model = ProductSPU
        fields = (
            "owner_names", "leader_name",
            "first_sale_date",
            "id",
            "tenant_id",
            "spu_code",
            "legacy_spu_code",
            "sku_codes",
            "sku_count",
            "product_name",
            "brand",
            "category",
            "category_node",
            "category_node_id",
            "category_l2_id",
            "category_l2_code",
            "category_l2_name",
            "product_type",
            "l1_code",
            "l2_code",
            "l3_code",
            "season_code",
            "lifecycle_status",
            "sales_status",
            "sales_status_display",
            "is_code_frozen",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "tenant_id",
            "lifecycle_status",
            "sales_status",
            "is_code_frozen",
            "is_active",
            "l1_code",
            "l2_code",
            "l3_code",
            "created_at",
            "updated_at",
        )
        extra_kwargs = {"spu_code": {"required": False, "allow_blank": False}}

    def validate_category_node(self, value):
        if value and value.tenant_id != self.context["request"].user.tenant_id:
            raise serializers.ValidationError("Category does not belong to current tenant.")
        if value and not value.is_active:
            raise serializers.ValidationError("An active product category is required.")
        if value:
            try:
                category_path(value, allow_l2_leaf=self.context.get("allow_l2_leaf_spu_code", False))
            except DjangoValidationError as exc:
                raise serializers.ValidationError(exc.messages) from exc
        return value

    def validate(self, attrs):
        instance = self.instance
        if instance is not None:
            if "legacy_spu_code" in self.initial_data:
                requested = str(self.initial_data.get("legacy_spu_code") or "").strip()
                if requested != (instance.legacy_spu_code or ""):
                    from apps.permissions.role_catalog import user_is_tenant_administrator

                    user = self.context["request"].user
                    if not (user.is_superuser or user_is_tenant_administrator(user, instance.tenant)):
                        raise PermissionDenied("只有平台超级管理员或租户管理员可以修改旧 SPU 编码。")
            attempted = self.CONTROLLED_UPDATE_FIELDS.intersection(self.initial_data)
            if attempted:
                raise serializers.ValidationError(
                    {field: "This status can only be changed through an authorized workflow action." for field in attempted}
                )
        if instance and instance.is_code_frozen and "spu_code" in attrs and attrs["spu_code"] != instance.spu_code:
            raise serializers.ValidationError({"spu_code": "Code is frozen and cannot be changed."})
        if instance and "season_code" in attrs and attrs["season_code"] != instance.season_code:
            raise serializers.ValidationError("Attribute code is immutable after SPU creation.")
        if instance is None and not self.initial_data.get("spu_code"):
            attrs["season_code"] = str(attrs.get("season_code") or "0").strip().upper()
            if not attrs.get("category_node"):
                raise serializers.ValidationError({"category_node": "Category is required for automatic coding."})
            if str(attrs.get("season_code") or "") not in ATTRIBUTE_CODES:
                raise serializers.ValidationError({"season_code": "Attribute code must be one uppercase letter or digit."})
            try:
                category_path(attrs["category_node"], allow_l2_leaf=self.context.get("allow_l2_leaf_spu_code", False))
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"category_node": exc.messages}) from exc
        return attrs

    def update(self, instance, validated_data):
        category = validated_data.get("category_node")
        if category and category.pk != instance.category_node_id:
            # Reclassification changes business ownership only; generated identifiers remain stable.
            validated_data["category"] = category.name
        return super().update(instance, validated_data)

    def create(self, validated_data):
        if not validated_data.get("spu_code"):
            tenant = validated_data["tenant"]
            try:
                code, segments = allocate_spu_code(
                    tenant=tenant,
                    category=validated_data["category_node"],
                    season_code=validated_data["season_code"],
                    allow_l2_leaf=self.context.get("allow_l2_leaf_spu_code", False),
                )
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"spu_code": exc.messages}) from exc
            validated_data["spu_code"] = code
            validated_data["l1_code"], validated_data["l2_code"], validated_data["l3_code"] = segments
            validated_data["category"] = validated_data["category_node"].name
        return super().create(validated_data)


class ProductSPURecodeRowSerializer(serializers.Serializer):
    row_number = serializers.IntegerField(required=False, min_value=1)
    source_spu_code = serializers.CharField(required=False, allow_blank=True, max_length=120)
    spu_code = serializers.CharField(required=False, allow_blank=True, max_length=120)
    product_name = serializers.CharField(required=False, allow_blank=False, max_length=200, trim_whitespace=True)
    attribute_code = serializers.CharField(required=False, allow_blank=True, max_length=1)
    serial_number = serializers.CharField(required=False, allow_blank=True, max_length=3)


class ProductSPURecodeSerializer(serializers.Serializer):
    rows = ProductSPURecodeRowSerializer(many=True, allow_empty=False)
    dry_run = serializers.BooleanField(default=False)
    atomic = serializers.BooleanField(default=True)


DETAIL_EDIT_CLEARABLE_FIELDS = {
    "purchase_price",
    "package_weight",
    "package_volume",
    "package_length_cm",
    "package_width_cm",
    "package_height_cm",
    "origin_country",
    "hs_code",
    "inventory_type",
    "unit",
    "image_url",
    "product_description",
}
DETAIL_EDIT_FIELD_ALIASES = {
    "sku_product_name": "product_name",
    "sku_status": "is_active",
}


class ProductDetailEditMixin:
    """Shared safe update semantics for the legacy/SKU detail endpoints.

    Empty strings and nulls are intentionally treated as no-ops for nullable
    detail fields.  A caller that really wants to remove a value must include
    its canonical name in ``clear_fields``.  This keeps a partially populated
    form or CSV follow-up from erasing audited source data by accident.
    """

    clear_fields = serializers.ListField(
        child=serializers.CharField(max_length=80),
        required=False,
        allow_empty=True,
        write_only=True,
    )

    def _clear_field_names(self, data):
        raw = data.get("clear_fields") if hasattr(data, "get") else None
        if raw in (None, ""):
            return set()
        if not isinstance(raw, (list, tuple, set)):
            return set()
        names = set()
        for value in raw:
            name = DETAIL_EDIT_FIELD_ALIASES.get(str(value).strip(), str(value).strip())
            names.add(name)
        return names

    def to_internal_value(self, data):
        # Do not mutate request.data (it can be a QueryDict shared by other
        # middleware).  ``dict`` also preserves JSON key order for predictable
        # audit output.
        incoming = data.copy() if hasattr(data, "copy") else dict(data)
        clear_names = self._clear_field_names(incoming)
        for field in DETAIL_EDIT_CLEARABLE_FIELDS:
            if field in incoming and field not in clear_names:
                value = incoming[field]
                if value is None or (isinstance(value, str) and not value.strip()):
                    incoming.pop(field, None)
        return super().to_internal_value(incoming)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        clear_names = {
            DETAIL_EDIT_FIELD_ALIASES.get(str(value).strip(), str(value).strip())
            for value in attrs.pop("clear_fields", [])
        }
        unknown = clear_names - DETAIL_EDIT_CLEARABLE_FIELDS
        if unknown:
            raise serializers.ValidationError(
                {"clear_fields": f"Unsupported clear fields: {', '.join(sorted(unknown))}."}
            )
        overlap = clear_names.intersection(attrs)
        if overlap:
            raise serializers.ValidationError(
                {"clear_fields": f"A field cannot be updated and cleared together: {', '.join(sorted(overlap))}."}
            )
        for field in clear_names:
            attrs[field] = None
        return attrs


class ProductCategoryBackgroundColorItemSerializer(serializers.Serializer):
    category_id = serializers.IntegerField(min_value=1)
    row_background_color = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$", allow_blank=True)


class ProductCategoryBackgroundColorBulkSerializer(serializers.Serializer):
    items = ProductCategoryBackgroundColorItemSerializer(many=True, allow_empty=True)

    def validate_items(self, value):
        ids = [item["category_id"] for item in value]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Category IDs must be unique.")
        return value


class ProductSKUSerializer(ProductDetailEditMixin, serializers.ModelSerializer):
    first_sale_date = serializers.DateField(read_only=True)
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    spu_code = serializers.CharField(source="spu.spu_code", read_only=True)
    legacy_spu_code = serializers.CharField(source="spu.legacy_spu_code", read_only=True)
    product_type = serializers.ChoiceField(choices=ProductSKU.ProductType.choices, required=False)
    # Declared on the concrete serializer because DRF does not collect fields
    # declared only on a plain mixin into ModelSerializer._declared_fields.
    clear_fields = serializers.ListField(
        child=serializers.CharField(max_length=80),
        required=False,
        allow_empty=True,
        write_only=True,
    )
    # This is the SKU/variant display name, independent from the SPU base name.
    product_name = serializers.CharField(label="SKU商品名称", required=False, allow_blank=True)
    status_name = serializers.SerializerMethodField()
    purchase_price = serializers.DecimalField(max_digits=14, decimal_places=4, required=False, allow_null=True, min_value=Decimal("0"))
    package_weight = serializers.DecimalField(
        max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"),
        help_text="包装重量，单位 g（历史 package_weight 字段，不对存量值换算）",
    )
    package_volume = serializers.DecimalField(
        max_digits=12, decimal_places=6, required=False, allow_null=True, min_value=Decimal("0"),
        help_text="包装体积，单位 m³（历史 package_volume 字段，不对存量值换算）",
    )
    package_length_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    package_width_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    package_height_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    origin_country = serializers.CharField(max_length=80, required=False, allow_blank=True, allow_null=True)
    image_url = serializers.CharField(max_length=500, required=False, allow_blank=True, allow_null=True)

    class Meta:
        model = ProductSKU
        fields = (
            "first_sale_date",
            "id",
            "tenant_id",
            "spu",
            "spu_code",
            "legacy_spu_code",
            "product_type",
            "sku_code",
            "product_name",
            "product_name_source",
            "status_name",
            "legacy_sku_code",
            "color_code",
            "specification",
            "spec_values",
            "size",
            "material",
            "selling_points",
            "package_weight",
            "package_volume",
            "purchase_price",
            "unit",
            "image_url",
            "package_length_cm",
            "package_width_cm",
            "package_height_cm",
            "origin_country",
            "hs_code",
            "inventory_type",
            "product_description",
            "clear_fields",
            "is_code_frozen",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "tenant_id", "is_code_frozen", "created_at", "updated_at")
        extra_kwargs = {
            "sku_code": {"required": False, "allow_blank": False},
            "specification": {"read_only": True},
        }

    def get_status_name(self, obj):
        return "在售" if obj.is_active else "下架"

    def validate_spu(self, value):
        request = self.context["request"]
        if value.tenant_id != request.user.tenant_id:
            raise serializers.ValidationError("SPU does not belong to current tenant.")
        return value

    def validate_image_url(self, value):
        """Allow external HTTP(S) image URLs and our own relative media URL."""
        if value in (None, ""):
            return value
        value = str(value).strip()
        if value.startswith("/media/") and value.startswith("/media/product-images/") and ".." not in value.split("/"):
            return value
        if not re.match(r"^https?://[^\s]+$", value, flags=re.IGNORECASE):
            raise serializers.ValidationError("Image URL must be an http(s) URL or an uploaded /media/ URL.")
        return value

    def validate_origin_country(self, value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if len(value) > 80:
            raise serializers.ValidationError("Origin country must be at most 80 characters.")
        return value

    def validate_hs_code(self, value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if len(value) < 2 or len(value) > 20 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\- ]*", value):
            raise serializers.ValidationError("HS code must be 2-20 letters/digits (dots, hyphens and spaces allowed).")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        requested_code = str(attrs.get("sku_code") or "").strip()
        tenant = instance.tenant if instance else getattr(self.context.get("request").user, "tenant", None)
        if requested_code and tenant:
            from .sku_aliases import code_key
            alias_qs = ProductSKUAlias.objects.filter(tenant=tenant, code_key=code_key(requested_code), source="identity_correction")
            if instance:
                alias_qs = alias_qs.exclude(sku=instance)
            if alias_qs.exists():
                raise serializers.ValidationError({"sku_code": "该编码已作为商品身份历史别名保留，不能重新占用。"})
        if instance and instance.is_code_frozen and "sku_code" in attrs and attrs["sku_code"] != instance.sku_code:
            raise serializers.ValidationError({"sku_code": "Code is frozen and cannot be changed."})
        if instance and any(field in attrs for field in ("spu", "color_code", "spec_values")):
            raise serializers.ValidationError("SPU, color and specification are immutable after SKU creation.")
        if instance and "product_type" in attrs and attrs["product_type"] != instance.product_type:
            raise serializers.ValidationError({"product_type": "SKU类型创建后不可直接修改。"})
        if instance is None and not self.initial_data.get("sku_code"):
            if not attrs.get("spu") or not attrs.get("color_code"):
                raise serializers.ValidationError("SPU and color are required for automatic coding.")
            color_exists = ProductColor.objects.filter(
                tenant=self.context["request"].user.tenant,
                code=attrs["color_code"],
                is_active=True,
            ).exists()
            if not color_exists:
                raise serializers.ValidationError({"color_code": "Select an active color from the current tenant dictionary."})
            spec_values = attrs.get("spec_values", {})
            if not isinstance(spec_values, dict):
                raise serializers.ValidationError({"spec_values": "Specifications must be keyed by dimension code."})
            dimensions = attrs["spu"].category_node.spec_dimensions or []
            expected = {item.get("code") for item in dimensions if item.get("code")}
            extra = set(spec_values) - expected if expected else set(spec_values) - {"spec"}
            if extra:
                raise serializers.ValidationError(
                    {"spec_values": f"Unknown specification dimensions: {', '.join(sorted(extra))}."}
                )
            # Prior versions included optional sentinel values in generated
            # codes (for example ``SPU-red-0``).  Do not create a second
            # logical SKU when a direct create retries one of those rows; the
            # old code remains untouched and the caller receives the normal
            # validation/conflict response.  Legacy imports carry an explicit
            # legacy_sku_code and intentionally use the allocator below to
            # keep distinct source rows separate.
            if not str(attrs.get("legacy_sku_code") or "").strip():
                legacy_code = build_legacy_sku_code(
                    spu=attrs["spu"],
                    color_code=attrs["color_code"],
                    spec_values=spec_values,
                )
                if legacy_code and ProductSKU.objects.filter(
                    tenant=self.context["request"].user.tenant,
                    spu=attrs["spu"],
                    sku_code=legacy_code,
                ).exists():
                    raise serializers.ValidationError(
                        {"sku_code": f"SKU 已存在（旧编码兼容）：{legacy_code}。"}
                    )
        return attrs

    @transaction.atomic
    def update(self, instance, validated_data):
        from apps.tenants.models import Tenant
        from .sku_aliases import code_key
        Tenant.objects.select_for_update().get(pk=instance.tenant_id)
        instance = ProductSKU.objects.select_for_update().get(pk=instance.pk, tenant_id=instance.tenant_id)
        requested_code = validated_data.get("sku_code", instance.sku_code)
        if ProductSKUAlias.objects.filter(tenant_id=instance.tenant_id,
                code_key=code_key(requested_code), source="identity_correction").exclude(sku=instance).exists():
            raise serializers.ValidationError({"sku_code": "该编码已作为商品身份历史别名保留，不能重新占用。"})
        return super().update(instance, validated_data)

    @transaction.atomic
    def create(self, validated_data):
        from apps.tenants.models import Tenant
        tenant = validated_data["tenant"]
        validated_data.setdefault("product_type", validated_data["spu"].product_type)
        Tenant.objects.select_for_update().get(pk=tenant.pk)
        # A unit is a new-record convenience only.  Existing rows stay NULL
        # unless explicitly edited, avoiding an unsafe backfill of legacy data.
        if "unit" not in validated_data:
            validated_data["unit"] = "件"
        # Existing callers that create a SKU directly predate the independent
        # name field.  Seed those new rows from the SPU once; subsequent SPU
        # edits never flow back into this SKU.
        if not validated_data.get("product_name"):
            validated_data["product_name"] = validated_data["spu"].product_name
        if not validated_data.get("sku_code"):
            spu = validated_data["spu"]
            spec_values = {
                str(code): str(value or "").strip()
                for code, value in (validated_data.get("spec_values") or {}).items()
                if str(value or "").strip() not in ("", "0")
            }
            if spec_values:
                category = spu.category_node
                category.refresh_from_db(fields=["spec_dimensions", "updated_at"])
                dimensions = [dict(item) for item in (category.spec_dimensions or [])]
                if not dimensions:
                    dimensions = [
                        {"code": code, "name": "规格" if index == 0 else code, "values": []}
                        for index, code in enumerate(spec_values)
                    ]
                by_code = {item.get("code"): item for item in dimensions}
                for code, value in spec_values.items():
                    if code not in by_code:
                        raise serializers.ValidationError({"spec_values": f"Unknown specification dimension: {code}."})
                    values = list(by_code[code].get("values") or [])
                    if value not in values:
                        values.append(value)
                        by_code[code]["values"] = values
                category.spec_dimensions = dimensions
                category.save(update_fields=["spec_dimensions", "updated_at"])
                spu.category_node = category
            sku_code, specification, normalized = build_sku_code(
                spu=spu,
                color_code=validated_data["color_code"],
                spec_values=spec_values,
            )
            legacy_sku_code = str(validated_data.get("legacy_sku_code") or "").strip()
            if legacy_sku_code and not self.context.get("preserve_batch_sku_code"):
                # Legacy imports may share the same colour/specification.  A
                # deterministic suffix keeps the generated SKU unique while
                # preserving retries and the old-code mapping.
                sku_code = allocate_legacy_sku_code(
                    tenant=validated_data["tenant"],
                    base_code=sku_code,
                    legacy_sku_code=legacy_sku_code,
                )
            validated_data["sku_code"] = sku_code
            validated_data["specification"] = specification
            validated_data["spec_values"] = normalized
            validated_data["size"] = specification
        from .sku_aliases import code_key
        if ProductSKUAlias.objects.filter(tenant=tenant, code_key=code_key(validated_data["sku_code"]), source="identity_correction").exists():
            raise serializers.ValidationError({"sku_code": "该编码已作为商品身份历史别名保留，不能重新占用。"})
        return super().create(validated_data)


class ProductLegacyItemSerializer(ProductDetailEditMixin, serializers.ModelSerializer):
    # This is deliberately the complete imported 商品名称, unlike the SPU
    # field above which is normalized to a family/base name.
    product_name = serializers.CharField(label="商品名称")
    clear_fields = serializers.ListField(
        child=serializers.CharField(max_length=80),
        required=False,
        allow_empty=True,
        write_only=True,
    )
    category_name = serializers.CharField(source="category_node.name", read_only=True)
    generated_spu_code = serializers.CharField(source="generated_spu.spu_code", read_only=True)
    generated_sku_code = serializers.CharField(source="generated_sku.sku_code", read_only=True)
    target_spu_code = serializers.CharField(source="target_spu.spu_code", read_only=True, allow_null=True)
    spu_product_name = serializers.SerializerMethodField()
    sku_product_name = serializers.SerializerMethodField()
    sku_is_active = serializers.SerializerMethodField()
    sku_status_name = serializers.SerializerMethodField()
    conversion_status_name = serializers.SerializerMethodField()
    purchase_price = serializers.DecimalField(max_digits=14, decimal_places=4, required=False, allow_null=True, min_value=Decimal("0"))
    package_weight = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    package_volume = serializers.DecimalField(max_digits=12, decimal_places=6, required=False, allow_null=True, min_value=Decimal("0"))
    package_length_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    package_width_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    package_height_cm = serializers.DecimalField(max_digits=10, decimal_places=3, required=False, allow_null=True, min_value=Decimal("0"))
    origin_country = serializers.CharField(max_length=80, required=False, allow_blank=True, allow_null=True)
    image_url = serializers.CharField(max_length=500, required=False, allow_blank=True, allow_null=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["legacy_sku_code"] = data.get("legacy_sku_code") or ""
        return data

    class Meta:
        model = ProductLegacyItem
        fields = ("id", "legacy_spu_code", "legacy_sku_code", "target_spu_code", "product_name", "spu_product_name",
                  "sku_product_name", "sku_is_active", "sku_status_name", "conversion_status_name",
                  "category_node", "category_name",
                  "attribute_code", "color_code", "specification", "purchase_price", "unit", "image_url",
                  "package_weight", "package_volume", "package_length_cm", "package_width_cm", "package_height_cm",
                  "origin_country", "hs_code", "inventory_type", "product_description", "clear_fields", "status", "generated_spu_code",
                  "generated_sku_code", "error_message", "created_at", "updated_at")
        read_only_fields = ("id", "status", "generated_spu_code", "generated_sku_code", "error_message", "created_at", "updated_at")

    def get_sku_status_name(self, obj):
        sku = getattr(obj, "generated_sku", None)
        if sku is None:
            return "未生成"
        return "在售" if sku.is_active else "下架"

    def get_spu_product_name(self, obj):
        spu = getattr(obj, "generated_spu", None) or getattr(obj, "target_spu", None)
        return spu.product_name if spu is not None else ""

    def get_sku_product_name(self, obj):
        sku = getattr(obj, "generated_sku", None)
        return sku.product_name if sku is not None and sku.product_name else obj.product_name

    def get_sku_is_active(self, obj):
        sku = getattr(obj, "generated_sku", None)
        return sku.is_active if sku is not None else None

    def get_conversion_status_name(self, obj):
        return {
            ProductLegacyItem.Status.PENDING: "待调整",
            ProductLegacyItem.Status.GENERATED: "已生成",
            ProductLegacyItem.Status.ERROR: "生成失败",
        }.get(obj.status, obj.status)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance and self.instance.status == ProductLegacyItem.Status.GENERATED:
            immutable = {"category_node", "attribute_code", "color_code", "specification"}
            attempted = immutable.intersection(self.initial_data)
            if attempted:
                raise serializers.ValidationError(
                    {
                        field: "Variant category, color and specification cannot be changed after generation."
                        for field in sorted(attempted)
                    }
                )
        return attrs

    def validate_image_url(self, value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if (value.startswith("/media/product-images/") and ".." not in value.split("/")) or re.match(r"^https?://[^\s]+$", value, flags=re.IGNORECASE):
            return value
        raise serializers.ValidationError("Image URL must be an http(s) URL or an uploaded /media/ URL.")

    def validate_category_node(self, value):
        request = self.context.get("request")
        if value is not None and request is not None and value.tenant_id != request.user.tenant_id:
            raise serializers.ValidationError("Category does not belong to current tenant.")
        return value

    def validate_origin_country(self, value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if len(value) > 80:
            raise serializers.ValidationError("Origin country must be at most 80 characters.")
        return value

    def validate_hs_code(self, value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if len(value) < 2 or len(value) > 20 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\- ]*", value):
            raise serializers.ValidationError("HS code must be 2-20 letters/digits (dots, hyphens and spaces allowed).")
        return value

    def create(self, validated_data):
        if "unit" not in validated_data:
            validated_data["unit"] = "件"
        return super().create(validated_data)


class ProductSPUBulkUpdateSerializer(serializers.Serializer):
    """Validate a tenant-scoped bulk edit for SPU master data.

    Codes and generated SKU relationships are deliberately excluded.  Moving an
    SPU changes its catalog placement/labels only; it does not silently rewrite
    an existing product code or any generated SKU.
    """

    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        required=True,
    )
    fields = serializers.DictField(required=False, default=dict)
    preview = serializers.BooleanField(required=False, default=False)

    SAFE_FIELDS = {
        "product_name",
        "brand",
        "category_node",
    }

    def _validate_field(self, field, value):
        if field == "product_name":
            return serializers.CharField(max_length=200, allow_blank=False).run_validation(value).strip()
        if field == "brand":
            return serializers.CharField(max_length=120, allow_blank=True).run_validation(value).strip()
        if field == "category_node":
            return serializers.IntegerField(min_value=1).run_validation(value)
        raise serializers.ValidationError({field: "Unsupported SPU bulk update field."})

    def validate_fields(self, value):
        unknown = set(value) - self.SAFE_FIELDS
        if unknown:
            raise serializers.ValidationError({field: "该字段不支持批量修改。" for field in sorted(unknown)})
        cleaned = {}
        for field, raw_value in value.items():
            # Empty strings are no-ops for optional batch forms.  Boolean/zero
            # values are not relevant to this allow-list and are not discarded.
            if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
                continue
            cleaned[field] = self._validate_field(field, raw_value)
        return cleaned

    def validate(self, attrs):
        ids = list(dict.fromkeys(attrs.get("ids") or []))
        if not ids:
            raise serializers.ValidationError({"ids": "至少选择一条商品记录。"})
        attrs["ids"] = ids
        attrs["fields"] = attrs.get("fields") or {}
        return attrs


class ProductDetailBulkUpdateSerializer(serializers.Serializer):
    """Validate a tenant-scoped bulk update for the product-detail bridge.

    The endpoint deliberately accepts a small allow-list of SKU business
    fields.  Identifiers, generated codes and legacy mappings never pass
    through this serializer, so a bulk edit cannot break an existing relation.
    """

    match_type = serializers.ChoiceField(choices=("old_spu", "new_spu", "legacy_spu", "spu"))
    spu_code = serializers.CharField(max_length=120, allow_blank=False, trim_whitespace=True)
    ids = serializers.ListField(child=serializers.JSONField(), required=False, allow_empty=True)
    fields = serializers.DictField(required=False, default=dict)
    preview = serializers.BooleanField(required=False, default=False)

    SAFE_FIELDS = {
        "product_name", "sku_product_name", "purchase_price", "is_active", "sku_status", "category_node",
        "package_weight", "package_volume", "package_length_cm", "package_width_cm", "package_height_cm",
        "origin_country", "hs_code", "unit", "image_url", "product_description",
    }
    CLEARABLE_FIELDS = DETAIL_EDIT_CLEARABLE_FIELDS
    FIELD_ALIASES = DETAIL_EDIT_FIELD_ALIASES
    clear_fields = serializers.ListField(
        child=serializers.CharField(max_length=80), required=False, allow_empty=True, default=list,
    )

    @staticmethod
    def _validate_image_url(value):
        if value in (None, ""):
            return value
        value = str(value).strip()
        if value.startswith("/media/product-images/") and ".." not in value.split("/"):
            return value
        if re.match(r"^https?://[^\s]+$", value, flags=re.IGNORECASE):
            return value
        raise serializers.ValidationError("Image URL must be an http(s) URL or an uploaded /media/ URL.")

    @staticmethod
    def _validate_hs(value):
        value = str(value).strip()
        if len(value) < 2 or len(value) > 20 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\- ]*", value):
            raise serializers.ValidationError("HS code must be 2-20 letters/digits (dots, hyphens and spaces allowed).")
        return value

    def _validate_field(self, field, value):
        if field == "purchase_price":
            return serializers.DecimalField(max_digits=14, decimal_places=4, min_value=Decimal("0")).run_validation(value)
        if field == "package_weight":
            return serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal("0")).run_validation(value)
        if field == "package_volume":
            return serializers.DecimalField(max_digits=12, decimal_places=6, min_value=Decimal("0")).run_validation(value)
        if field in {"package_length_cm", "package_width_cm", "package_height_cm"}:
            return serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal("0")).run_validation(value)
        if field == "product_name":
            return serializers.CharField(max_length=200, allow_blank=False).run_validation(value).strip()
        if field == "category_node":
            return serializers.IntegerField(min_value=1).run_validation(value)
        if field == "is_active":
            return serializers.BooleanField().run_validation(value)
        if field == "origin_country":
            return serializers.CharField(max_length=80, allow_blank=False).run_validation(value).strip()
        if field == "hs_code":
            return self._validate_hs(serializers.CharField(max_length=20, allow_blank=False).run_validation(value))
        if field == "unit":
            return serializers.CharField(max_length=30, allow_blank=False).run_validation(value).strip()
        if field == "image_url":
            return self._validate_image_url(value)
        if field == "product_description":
            return serializers.CharField(max_length=10000, allow_blank=False).run_validation(value).strip()
        raise serializers.ValidationError({field: "Unsupported bulk update field."})

    def validate_fields(self, value):
        unknown = set(value) - self.SAFE_FIELDS
        if unknown:
            raise serializers.ValidationError(
                {field: "该字段不支持批量修改。" for field in sorted(unknown)}
            )
        cleaned = {}
        for raw_field, raw_value in value.items():
            field = self.FIELD_ALIASES.get(raw_field, raw_field)
            if field in cleaned:
                raise serializers.ValidationError({raw_field: "Duplicate field alias in bulk update."})
            if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
                continue
            cleaned[field] = self._validate_field(field, raw_value)
        return cleaned

    def validate_clear_fields(self, value):
        names = []
        for raw_field in value or []:
            names.append(self.FIELD_ALIASES.get(str(raw_field).strip(), str(raw_field).strip()))
        names = list(dict.fromkeys(names))
        unknown = set(names) - self.CLEARABLE_FIELDS
        if unknown:
            raise serializers.ValidationError(f"Unsupported clear fields: {', '.join(sorted(unknown))}.")
        return names

    def validate(self, attrs):
        # An empty string/None means "leave unchanged".  Boolean false and
        # numeric zero remain valid updates and are intentionally preserved.
        cleaned = attrs.get("fields") or {}
        clear_fields = attrs.get("clear_fields") or []
        overlap = set(clear_fields).intersection(cleaned)
        if overlap:
            raise serializers.ValidationError(
                {"clear_fields": f"A field cannot be updated and cleared together: {', '.join(sorted(overlap))}."}
            )
        attrs["fields"] = cleaned
        attrs["clear_fields"] = clear_fields
        attrs["match_type"] = {"legacy_spu": "old_spu", "spu": "new_spu"}.get(attrs["match_type"], attrs["match_type"])
        return attrs


class ProductBundleCreateComponentInputSerializer(serializers.Serializer):
    component_sku = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1)
    cost_allocation_ratio = serializers.DecimalField(max_digits=10, decimal_places=4, min_value=Decimal("0.0001"), default=Decimal("1"))


class ProductBundleCreateInputSerializer(serializers.Serializer):
    spu_mode = serializers.ChoiceField(choices=("new", "existing"), default="new")
    existing_spu = serializers.IntegerField(min_value=1, required=False)
    product_name = serializers.CharField(max_length=200, required=False)
    category_node = serializers.IntegerField(min_value=1, required=False)
    season_code = serializers.RegexField(r"^[A-Za-z0-9]$", required=False)
    legacy_spu_code = serializers.CharField(max_length=120, required=False, allow_blank=True, trim_whitespace=True)
    legacy_sku_code = serializers.CharField(max_length=160, required=False, allow_blank=True, trim_whitespace=True)
    color_code = serializers.CharField(max_length=40)
    spec_values = serializers.DictField(child=serializers.CharField(allow_blank=False), required=False, default=dict)
    components = ProductBundleCreateComponentInputSerializer(many=True, allow_empty=False, max_length=20)

    def validate_components(self, value):
        component_ids = [item["component_sku"] for item in value]
        if len(component_ids) != len(set(component_ids)):
            raise serializers.ValidationError("The same component SKU cannot be added twice.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs["spu_mode"] == "new":
            missing = [
                field for field in ("product_name", "category_node", "season_code")
                if field not in attrs
            ]
            if missing:
                raise serializers.ValidationError({field: "This field is required." for field in missing})
        elif "existing_spu" not in attrs:
            raise serializers.ValidationError({"existing_spu": "This field is required when spu_mode is existing."})
        if attrs["spu_mode"] == "existing" and attrs.get("legacy_spu_code"):
            raise serializers.ValidationError({"legacy_spu_code": "旧 SPU 编码仅可在新建组合 SPU 时导入。"})
        return attrs


class ProductBundleComponentSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    component_sku_code = serializers.CharField(source="component_sku.sku_code", read_only=True)
    component_product_name = serializers.CharField(source="component_sku.spu.product_name", read_only=True)
    cost_allocation_ratio = serializers.DecimalField(max_digits=10, decimal_places=4, min_value=Decimal("0.0001"), required=False)

    class Meta:
        model = ProductBundleComponent
        fields = (
            "id", "tenant_id", "bundle_sku", "component_sku", "component_sku_code",
            "component_product_name", "quantity", "cost_allocation_ratio", "created_at", "updated_at",
        )
        read_only_fields = ("id", "tenant_id", "created_at", "updated_at")

    def validate(self, attrs):
        tenant_id = self.context["request"].user.tenant_id
        bundle_sku = attrs.get("bundle_sku", getattr(self.instance, "bundle_sku", None))
        component_sku = attrs.get("component_sku", getattr(self.instance, "component_sku", None))
        if bundle_sku and bundle_sku.tenant_id != tenant_id:
            raise serializers.ValidationError({"bundle_sku": "Bundle SKU does not belong to current tenant."})
        if component_sku and component_sku.tenant_id != tenant_id:
            raise serializers.ValidationError({"component_sku": "Component SKU does not belong to current tenant."})
        if bundle_sku and bundle_sku.product_type != ProductSKU.ProductType.BUNDLE:
            raise serializers.ValidationError({"bundle_sku": "SKU must belong to a bundle product."})
        if component_sku and component_sku.product_type == ProductSKU.ProductType.BUNDLE:
            raise serializers.ValidationError({"component_sku": "Nested bundles are not supported."})
        if bundle_sku and component_sku and bundle_sku.id == component_sku.id:
            raise serializers.ValidationError({"component_sku": "A bundle cannot contain itself."})
        return attrs


class ProductStatusSnapshotSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)

    class Meta:
        model = ProductStatusSnapshot
        fields = (
            "id",
            "tenant_id",
            "spu",
            "sku",
            "source",
            "source_reference",
            "metrics_payload",
            "calculated_status",
            "calculated_at",
        )
        read_only_fields = fields


class ProductStatusRecommendationSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    source_snapshot = ProductStatusSnapshotSerializer(read_only=True)
    confirmed_by_id = serializers.IntegerField(source="confirmed_by.id", read_only=True)

    class Meta:
        model = ProductStatusRecommendation
        fields = (
            "id",
            "tenant_id",
            "spu",
            "sku",
            "recommended_status",
            "reason_code",
            "reason_detail",
            "confidence",
            "source_snapshot",
            "status",
            "created_at",
            "confirmed_by_id",
            "confirmed_at",
        )
        read_only_fields = fields


class ProductStatusTransitionSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    approved_by_id = serializers.IntegerField(source="approved_by.id", read_only=True)

    class Meta:
        model = ProductStatusTransition
        fields = (
            "id",
            "tenant_id",
            "spu",
            "sku",
            "from_status",
            "to_status",
            "trigger_type",
            "recommendation",
            "approved_by_id",
            "reason",
            "created_at",
        )
        read_only_fields = fields


class ProductLifecycleReviewSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    reviewed_by_id = serializers.IntegerField(source="reviewed_by.id", read_only=True)

    class Meta:
        model = ProductLifecycleReview
        fields = (
            "id", "tenant_id", "spu", "sku", "current_stage", "recommended_stage",
            "review_period_start", "review_period_end", "reason_code", "reason_detail",
            "confidence", "source_metrics", "source_type", "rule_version", "status",
            "reviewed_by_id", "reviewed_at", "created_at", "updated_at",
        )
        read_only_fields = fields


class ProductLifecycleDecisionSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(source="tenant.id", read_only=True)
    actor_id = serializers.IntegerField(source="actor.id", read_only=True)

    class Meta:
        model = ProductLifecycleDecision
        fields = ("id", "tenant_id", "review", "decision", "from_stage", "to_stage", "actor_id", "reason", "created_at")
        read_only_fields = fields


class ProductLifecycleEvaluationSerializer(serializers.Serializer):
    spu_id = serializers.IntegerField(min_value=1, required=False)
    sku_id = serializers.IntegerField(min_value=1, required=False)
    current_stage = serializers.ChoiceField(choices=ProductLifecycleStage.choices)
    recommended_stage = serializers.ChoiceField(choices=ProductLifecycleStage.choices)
    review_period_start = serializers.DateField()
    review_period_end = serializers.DateField()
    reason_code = serializers.CharField(max_length=80)
    reason_detail = serializers.CharField(max_length=2000)
    confidence = serializers.DecimalField(max_digits=5, decimal_places=4, min_value=0, max_value=1)
    source_metrics = serializers.JSONField()

    def validate(self, attrs):
        if not attrs.get("spu_id") and not attrs.get("sku_id"):
            raise serializers.ValidationError("spu_id or sku_id is required.")
        if attrs["review_period_start"] > attrs["review_period_end"]:
            raise serializers.ValidationError({"review_period_end": "Must not be earlier than review_period_start."})
        return attrs


class ProductLifecycleDecisionRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True)


class ProductLifecycleQuerySerializer(serializers.Serializer):
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=100, default=50)
    status = serializers.ChoiceField(choices=ProductLifecycleReview.Status.choices, required=False)
    recommended_stage = serializers.ChoiceField(choices=ProductLifecycleStage.choices, required=False)
