import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.tenants.models import Tenant
from apps.masterdata.models import CountrySiteMaster


class ProductCategory(models.Model):
    class Level(models.IntegerChoices):
        L1 = 1, "L1"
        L2 = 2, "L2"
        L3 = 3, "L3"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_categories")
    parent = models.ForeignKey("self", on_delete=models.PROTECT, related_name="children", null=True, blank=True)
    level = models.PositiveSmallIntegerField(choices=Level.choices)
    code = models.CharField(max_length=2)
    name = models.CharField(max_length=120)
    english_name = models.CharField(max_length=160, blank=True)
    platform_category_id = models.CharField(max_length=80, blank=True)
    spec_dimensions = models.JSONField(default=list, blank=True)
    row_background_color = models.CharField(max_length=7, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "level", "code", "id"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "parent", "code"], name="uniq_product_category_sibling_code"),
        ]

    def clean(self):
        expected_length = 1 if self.level == self.Level.L1 else 2
        if not self.code.isdigit() or len(self.code) != expected_length:
            raise ValidationError({"code": f"L{self.level} category code must be {expected_length} digit(s)."})
        if self.level == self.Level.L1 and self.parent_id:
            raise ValidationError({"parent": "L1 category cannot have a parent."})
        if self.level > self.Level.L1:
            if not self.parent_id or self.parent.level != self.level - 1:
                raise ValidationError({"parent": f"L{self.level} category must belong to an L{self.level - 1} category."})
            if self.parent.tenant_id != self.tenant_id:
                raise ValidationError({"parent": "Parent category must belong to the same tenant."})
        if self.level == self.Level.L1 and self.spec_dimensions:
            raise ValidationError({"spec_dimensions": "Specification dimensions can only be configured on L2 or L3 product categories."})
        if self.row_background_color:
            if self.level != self.Level.L2:
                raise ValidationError({"row_background_color": "Row background color can only be configured on an L2 product category."})
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", self.row_background_color):
                raise ValidationError({"row_background_color": "Row background color must use #RRGGBB format."})
        duplicate = ProductCategory.objects.filter(tenant_id=self.tenant_id, parent_id=self.parent_id, code=self.code)
        if self.pk:
            duplicate = duplicate.exclude(pk=self.pk)
        if duplicate.exists():
            raise ValidationError({"code": "Category code already exists under this parent."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"L{self.level} {self.code} {self.name}"


class ProductColor(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_colors")
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="uniq_product_color_per_tenant")]

    def clean(self):
        if not self.code.strip():
            raise ValidationError({"code": "Color content cannot be empty."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductAttribute(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_attributes")
    code = models.CharField(max_length=1)
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="uniq_product_attribute_per_tenant")]

    def clean(self):
        self.code = str(self.code or "").strip().upper()
        if len(self.code) != 1 or self.code not in "123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            raise ValidationError({"code": "Attribute code must be one uppercase letter or digit from 1 to 9."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductResearch(models.Model):
    class ApprovalStatus(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_research_items")
    research_no = models.CharField(max_length=80)
    product_name = models.CharField(max_length=200)
    platform = models.CharField(max_length=50, blank=True)
    category_node = models.ForeignKey(
        ProductCategory,
        on_delete=models.PROTECT,
        related_name="research_items",
        null=True,
        blank=True,
    )
    target_sites = models.ManyToManyField(
        CountrySiteMaster,
        related_name="product_research_items",
        blank=True,
    )
    competitor_url = models.URLField(blank=True)
    estimated_sales = models.PositiveIntegerField(default=0)
    estimated_gross_margin = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    risk_points = models.JSONField(default=list, blank=True)
    approval_status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.DRAFT,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_product_research_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "research_no"], name="uniq_research_no_per_tenant"),
        ]

    def __str__(self):
        return f"{self.research_no} {self.product_name}"


class ProductSPU(models.Model):
    class ProductType(models.TextChoices):
        STANDARD = "standard", "Standard product"
        BUNDLE = "bundle", "Bundle product"

    class DevelopmentSource(models.TextChoices):
        OPERATION = "operation", "Operation submission"
        INTERNAL = "internal", "Internal development"
        SUPPLIER = "supplier", "Supplier recommendation"

    class LifecycleStatus(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        DISCONTINUED = "discontinued", "Discontinued"

    class SalesStatus(models.TextChoices):
        NOT_LISTED = "not_listed", "Not listed"
        ON_SALE = "on_sale", "On sale"
        PAUSED = "paused", "Paused"
        STOPPED = "stopped", "Stopped"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_spus")
    spu_code = models.CharField(max_length=80)
    legacy_spu_code = models.CharField(max_length=120, blank=True, db_index=True)
    product_name = models.CharField(max_length=200)
    brand = models.CharField(max_length=120, blank=True, db_index=True)
    category = models.CharField(max_length=120, blank=True)
    category_node = models.ForeignKey(
        ProductCategory,
        on_delete=models.PROTECT,
        related_name="products",
        null=True,
        blank=True,
    )
    product_type = models.CharField(max_length=20, choices=ProductType.choices, default=ProductType.STANDARD)
    l1_code = models.CharField(max_length=1, blank=True)
    l2_code = models.CharField(max_length=2, blank=True)
    l3_code = models.CharField(max_length=2, blank=True)
    season_code = models.CharField(max_length=1, blank=True)
    lifecycle_status = models.CharField(
        max_length=30,
        choices=LifecycleStatus.choices,
        default=LifecycleStatus.DRAFT,
    )
    sales_status = models.CharField(
        max_length=30,
        choices=SalesStatus.choices,
        default=SalesStatus.NOT_LISTED,
    )
    development_source = models.CharField(
        max_length=30,
        choices=DevelopmentSource.choices,
        null=True,
        blank=True,
    )
    development_project = models.ForeignKey(
        "development.DevelopmentProject",
        on_delete=models.SET_NULL,
        related_name="finalized_spus",
        null=True,
        blank=True,
    )
    erp_product_id = models.CharField(max_length=160, null=True, blank=True)
    platform_listing_url = models.URLField(max_length=500, null=True, blank=True)
    first_sale_date = models.DateField(null=True, blank=True)
    is_code_frozen = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "spu_code"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "spu_code"], name="uniq_spu_code_per_tenant"),
        ]

    def __str__(self):
        return self.spu_code


class ProductSKU(models.Model):
    class ProductType(models.TextChoices):
        STANDARD = "standard", "普通商品"
        BUNDLE = "bundle", "组合商品"
    class ProductNameSource(models.TextChoices):
        AUTO = "auto", "Auto"
        MANUAL = "manual", "Manual"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_skus")
    spu = models.ForeignKey(ProductSPU, on_delete=models.CASCADE, related_name="skus")
    product_type = models.CharField(max_length=20, choices=ProductType.choices, default="")
    first_sale_date = models.DateField(null=True, blank=True)
    sku_code = models.CharField(max_length=80)
    legacy_sku_code = models.CharField(max_length=160, blank=True, db_index=True)
    product_name = models.CharField(max_length=200, blank=True, default="")
    product_name_source = models.CharField(
        max_length=10,
        choices=ProductNameSource.choices,
        default=ProductNameSource.AUTO,
    )
    color_code = models.CharField(max_length=40, blank=True)
    specification = models.CharField(max_length=120, blank=True)
    spec_values = models.JSONField(default=dict, blank=True)
    size = models.CharField(max_length=80, blank=True)
    material = models.CharField(max_length=120, blank=True)
    selling_points = models.JSONField(default=list, blank=True)
    package_weight = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_volume = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    # Weight and volume retain their historical columns; units are documented
    # at the API/UI boundary (g and m鲁) without converting existing values.
    unit = models.CharField(max_length=30, null=True, blank=True)
    image_url = models.CharField(max_length=500, null=True, blank=True)
    package_length_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_width_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_height_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    origin_country = models.CharField(max_length=80, null=True, blank=True)
    hs_code = models.CharField(max_length=20, null=True, blank=True)
    inventory_type = models.CharField(max_length=8, choices=[('virtual', '虚拟商品'), ('physical', '实体商品')], null=True, blank=True)
    product_description = models.TextField(null=True, blank=True)
    is_code_frozen = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "sku_code"]
        indexes = [
            models.Index(fields=["tenant", "is_active", "updated_at", "id"], name="idx_sku_tenant_active_updated"),
            models.Index(fields=["tenant", "updated_at", "id"], name="idx_sku_tenant_updated"),
        ]

        constraints = [
            models.UniqueConstraint(fields=["tenant", "sku_code"], name="uniq_sku_code_per_tenant"),
            models.CheckConstraint(
                condition=(models.Q(package_weight__isnull=True) | models.Q(package_weight__gte=0)),
                name="product_sku_package_weight_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_volume__isnull=True) | models.Q(package_volume__gte=0)),
                name="product_sku_package_volume_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_length_cm__isnull=True) | models.Q(package_length_cm__gte=0)),
                name="product_sku_package_length_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_width_cm__isnull=True) | models.Q(package_width_cm__gte=0)),
                name="product_sku_package_width_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_height_cm__isnull=True) | models.Q(package_height_cm__gte=0)),
                name="product_sku_package_height_nonnegative",
            ),
        ]
    def save(self, *args, **kwargs):
        # Preserve the historical default for direct legacy callers, while
        # keeping an existing SKU's type stable when its SPU changes.
        if not self.product_type:
            self.product_type = self.spu.product_type
        return super().save(*args, **kwargs)


    def __str__(self):
        return self.sku_code


class ProductSKUAlias(models.Model):
    """Confirmed identity aliases; source document codes are never rewritten."""

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="code_aliases")
    alias_code = models.CharField(max_length=160)
    code_key = models.CharField(max_length=64, editable=False)
    scope_type = models.CharField(max_length=10, choices=[("tenant", "内部旧码"), ("store", "店铺来源码"), ("warehouse", "仓库来源码")], default="tenant")
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT, null=True, blank=True)
    warehouse = models.ForeignKey("masterdata.WarehouseMaster", on_delete=models.PROTECT, null=True, blank=True)
    effective_from = models.DateTimeField()
    effective_to = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=20, choices=[("manual", "手动映射"), ("recode", "编码重编"), ("identity_correction", "身份编码更正")], default="manual")
    reason = models.CharField(max_length=400)
    version_no = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-version_no", "-id"]
        indexes = [models.Index(fields=["tenant", "code_key", "scope_type", "effective_from"], name="idx_sku_alias_lookup")]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "sku", "version_no"], name="uniq_sku_alias_version"),
            models.CheckConstraint(condition=models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=models.F("effective_from")), name="sku_alias_positive_interval"),
            models.CheckConstraint(condition=(models.Q(scope_type="tenant", store__isnull=True, warehouse__isnull=True) | models.Q(scope_type="store", store__isnull=False, warehouse__isnull=True) | models.Q(scope_type="warehouse", store__isnull=True, warehouse__isnull=False)), name="sku_alias_valid_scope"),
        ]


class ProductCostVersion(models.Model):
    """Immutable, tenant-scoped cost fact for one SKU and effective interval."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        CONFIRMED = "confirmed", "Confirmed"

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual"
        SYSTEM = "system", "System generated"
        IMPORT = "import", "Import"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_cost_versions")
    sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="cost_versions")
    warehouse = models.ForeignKey(
        "masterdata.WarehouseMaster", on_delete=models.PROTECT, related_name="product_cost_versions",
        null=True, blank=True,
    )
    version_no = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.MANUAL)
    currency = models.CharField(max_length=3, default="CNY")
    purchase_cost = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    freight_cost = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    duty_cost = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    packaging_cost = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    other_cost = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    system_cost = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    confirmed_cost = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    effective_from = models.DateTimeField()
    effective_to = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_product_cost_versions")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tenant_id", "sku_id", "-effective_from", "-version_no"]
        indexes = [
            models.Index(fields=["tenant", "sku", "status", "effective_from"], name="idx_cost_tenant_sku_asof"),
            models.Index(fields=["tenant", "warehouse", "sku", "status", "effective_from"], name="idx_cost_warehouse_asof"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "sku", "version_no"], name="uniq_cost_version_per_sku"),
            models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=models.F("effective_from")),
                name="product_cost_valid_interval",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(purchase_cost__gte=0) & models.Q(freight_cost__gte=0)
                    & models.Q(duty_cost__gte=0) & models.Q(packaging_cost__gte=0)
                    & models.Q(other_cost__gte=0)
                    & (models.Q(system_cost__isnull=True) | models.Q(system_cost__gte=0))
                    & (models.Q(confirmed_cost__isnull=True) | models.Q(confirmed_cost__gte=0))
                ),
                name="product_cost_amounts_nonnegative",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk and ProductCostVersion.objects.filter(pk=self.pk).exists():
            raise ValidationError("Product cost versions are append-only.")
        if self.sku_id and self.tenant_id != self.sku.tenant_id:
            raise ValidationError({"sku": "SKU must belong to the same tenant."})
        if self.warehouse_id and self.tenant_id != self.warehouse.tenant_id:
            raise ValidationError({"warehouse": "Warehouse must belong to the same tenant."})
        self.currency = str(self.currency or "").upper()
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Product cost versions are append-only.")

class ProductLegacyItem(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        GENERATED = "generated", "Generated"
        ERROR = "error", "Error"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="legacy_product_items")
    import_batch_id = models.UUIDField(null=True, blank=True, db_index=True)
    spu_group = models.CharField(max_length=120, blank=True)
    legacy_spu_code = models.CharField(max_length=120, blank=True)
    legacy_sku_code = models.CharField(max_length=160, null=True, blank=True)
    target_spu = models.ForeignKey(
        ProductSPU,
        on_delete=models.PROTECT,
        related_name="pending_import_skus",
        null=True,
        blank=True,
    )
    product_name = models.CharField(max_length=200)
    category_node = models.ForeignKey(ProductCategory, on_delete=models.PROTECT, null=True, blank=True)
    attribute_code = models.CharField(max_length=1, default="0", blank=True)
    color_code = models.CharField(max_length=40, blank=True)
    specification = models.CharField(max_length=120, blank=True)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    # Import staging mirrors the SKU detail fields so legacy CSV rows can be
    # reprocessed and copied during SKU generation.
    unit = models.CharField(max_length=30, null=True, blank=True)
    image_url = models.CharField(max_length=500, null=True, blank=True)
    package_weight = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_volume = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    package_length_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_width_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    package_height_cm = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    origin_country = models.CharField(max_length=80, null=True, blank=True)
    hs_code = models.CharField(max_length=20, null=True, blank=True)
    inventory_type = models.CharField(max_length=8, choices=[('virtual', '虚拟商品'), ('physical', '实体商品')], null=True, blank=True)
    product_description = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    generated_spu = models.ForeignKey(ProductSPU, on_delete=models.SET_NULL, null=True, blank=True)
    generated_sku = models.ForeignKey(ProductSKU, on_delete=models.SET_NULL, null=True, blank=True)
    error_message = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [
            models.Index(fields=["tenant", "updated_at", "id"], name="idx_legacy_tenant_updated"),
            models.Index(fields=["tenant", "generated_sku"], name="idx_legacy_tenant_generated"),
            models.Index(fields=["tenant", "import_batch_id", "spu_group"], name="idx_legacy_import_spu_group"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "legacy_sku_code"], name="uniq_legacy_sku_per_tenant"),
            models.CheckConstraint(
                condition=(models.Q(package_weight__isnull=True) | models.Q(package_weight__gte=0)),
                name="product_legacy_package_weight_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_volume__isnull=True) | models.Q(package_volume__gte=0)),
                name="product_legacy_package_volume_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_length_cm__isnull=True) | models.Q(package_length_cm__gte=0)),
                name="product_legacy_package_length_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_width_cm__isnull=True) | models.Q(package_width_cm__gte=0)),
                name="product_legacy_package_width_nonnegative",
            ),
            models.CheckConstraint(
                condition=(models.Q(package_height_cm__isnull=True) | models.Q(package_height_cm__gte=0)),
                name="product_legacy_package_height_nonnegative",
            ),
        ]

class ProductCodeSequence(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_code_sequences")
    l1_code = models.CharField(max_length=1)
    l2_code = models.CharField(max_length=2)
    l3_code = models.CharField(max_length=2)
    season_code = models.CharField(max_length=1)
    current_value = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "l1_code", "l2_code", "l3_code", "season_code"],
                name="uniq_product_code_sequence_per_tenant",
            ),
            models.CheckConstraint(
                condition=models.Q(current_value__gte=0) & models.Q(current_value__lte=999),
                name="product_code_sequence_range",
            ),
        ]


class ProductBundleComponent(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_bundle_components")
    bundle_sku = models.ForeignKey(ProductSKU, on_delete=models.CASCADE, related_name="bundle_components")
    component_sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="used_in_bundles")
    quantity = models.PositiveIntegerField(default=1)
    cost_allocation_ratio = models.DecimalField(max_digits=10, decimal_places=4, default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["bundle_sku_id", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["bundle_sku", "component_sku"],
                name="uniq_component_per_bundle_sku",
            ),
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="bundle_component_quantity_positive"),
            models.CheckConstraint(condition=models.Q(cost_allocation_ratio__gt=0), name="bundle_component_ratio_positive"),
            models.CheckConstraint(
                condition=~models.Q(bundle_sku=models.F("component_sku")),
                name="bundle_component_not_self",
            ),
        ]

    def clean(self):
        if self.bundle_sku_id and self.bundle_sku.tenant_id != self.tenant_id:
            raise ValidationError("Bundle SKU and component relation must belong to the same tenant.")
        if self.component_sku_id and self.component_sku.tenant_id != self.tenant_id:
            raise ValidationError("Component SKU and bundle relation must belong to the same tenant.")
        if self.bundle_sku_id and self.bundle_sku.product_type != ProductSKU.ProductType.BUNDLE:
            raise ValidationError("Bundle SKU must belong to a bundle product.")
        if self.component_sku_id and self.component_sku.product_type == ProductSKU.ProductType.BUNDLE:
            raise ValidationError("Nested bundles are not supported in the initial release.")
        if self.bundle_sku_id and self.bundle_sku_id == self.component_sku_id:
            raise ValidationError("A bundle cannot contain itself.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductBundleVersion(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_bundle_versions")
    bundle_sku = models.ForeignKey(ProductSKU, on_delete=models.CASCADE, related_name="bundle_versions")
    version = models.PositiveIntegerField()
    effective_at = models.DateTimeField()
    reason = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_product_bundle_versions"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["bundle_sku_id", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["bundle_sku", "version"], name="uniq_bundle_sku_version"),
        ]


class ProductBundleVersionComponent(models.Model):
    version = models.ForeignKey(ProductBundleVersion, on_delete=models.CASCADE, related_name="components")
    component_sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="bundle_version_components")
    component_sku_code = models.CharField(max_length=80)
    component_name = models.CharField(max_length=200, blank=True)
    quantity = models.PositiveIntegerField()
    cost_allocation_ratio = models.DecimalField(max_digits=10, decimal_places=4, default=1)

    class Meta:
        ordering = ["version_id", "id"]
        constraints = [
            models.UniqueConstraint(fields=["version", "component_sku"], name="uniq_bundle_version_component"),
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="bundle_version_component_qty_positive"),
            models.CheckConstraint(condition=models.Q(cost_allocation_ratio__gt=0), name="bundle_version_component_ratio_positive"),
        ]


class ProductBundleChangeAudit(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_bundle_change_audits")
    bundle_sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="bundle_change_audits")
    version = models.ForeignKey(ProductBundleVersion, on_delete=models.PROTECT, related_name="audits")
    action = models.CharField(max_length=40, default="components_updated")
    reason = models.CharField(max_length=500, blank=True)
    before_payload = models.JSONField(default=list)
    after_payload = models.JSONField(default=list)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="product_bundle_audits")
    created_at = models.DateTimeField(auto_now_add=True)


class ProductBundleMigrationBatch(models.Model):
    class Status(models.TextChoices):
        PREVIEWED = "previewed", "Previewed"
        CONFIRMED = "confirmed", "Confirmed"
        EXPIRED = "expired", "Expired"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_bundle_migration_batches")
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PREVIEWED)
    normalized_rows = models.JSONField(default=list)
    preview_summary = models.JSONField(default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bundle_migrations")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)


class ProductStatus(models.TextChoices):
    NEW = "new", "New"
    ACTIVE = "active", "Active"
    SLOW_MOVING = "slow_moving", "Slow moving"
    CLEARANCE_CANDIDATE = "clearance_candidate", "Clearance candidate"
    CLEARANCE = "clearance", "Clearance"
    STOPPED = "stopped", "Stopped"
    ARCHIVED = "archived", "Archived"


class ProductStatusSnapshot(models.Model):
    class Source(models.TextChoices):
        API = "api", "API"
        RPA_READBACK = "rpa_readback", "RPA readback"
        MANUAL = "manual", "Manual"
        SYSTEM_RULE = "system_rule", "System rule"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_status_snapshots")
    spu = models.ForeignKey(ProductSPU, on_delete=models.CASCADE, related_name="status_snapshots", null=True, blank=True)
    sku = models.ForeignKey(ProductSKU, on_delete=models.CASCADE, related_name="status_snapshots", null=True, blank=True)
    source = models.CharField(max_length=30, choices=Source.choices)
    source_reference = models.CharField(max_length=120, blank=True)
    metrics_payload = models.JSONField(default=dict, blank=True)
    calculated_status = models.CharField(max_length=40, choices=ProductStatus.choices)
    calculated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tenant_id", "-calculated_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "source"], name="idx_product_snapshot_source"),
            models.Index(fields=["tenant", "calculated_status"], name="idx_product_snapshot_status"),
        ]

    def __str__(self):
        return f"{self.tenant_id}:{self.calculated_status}:{self.source}"


class ProductStatusRecommendation(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_status_recommendations")
    spu = models.ForeignKey(
        ProductSPU,
        on_delete=models.CASCADE,
        related_name="status_recommendations",
        null=True,
        blank=True,
    )
    sku = models.ForeignKey(
        ProductSKU,
        on_delete=models.CASCADE,
        related_name="status_recommendations",
        null=True,
        blank=True,
    )
    recommended_status = models.CharField(max_length=40, choices=ProductStatus.choices)
    reason_code = models.CharField(max_length=80)
    reason_detail = models.TextField(blank=True)
    confidence = models.DecimalField(max_digits=5, decimal_places=4, default=0)
    source_snapshot = models.ForeignKey(
        ProductStatusSnapshot,
        on_delete=models.PROTECT,
        related_name="recommendations",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="confirmed_product_status_recommendations",
        null=True,
        blank=True,
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["tenant_id", "-created_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="idx_product_reco_status"),
            models.Index(fields=["tenant", "recommended_status"], name="idx_product_reco_target"),
        ]

    def __str__(self):
        return f"{self.tenant_id}:{self.recommended_status}:{self.status}"


class ProductStatusTransition(models.Model):
    class TriggerType(models.TextChoices):
        MANUAL_CONFIRM = "manual_confirm", "Manual confirm"
        MANUAL_REJECT = "manual_reject", "Manual reject"
        SYSTEM_RULE = "system_rule", "System rule"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_status_transitions")
    spu = models.ForeignKey(ProductSPU, on_delete=models.CASCADE, related_name="status_transitions", null=True, blank=True)
    sku = models.ForeignKey(ProductSKU, on_delete=models.CASCADE, related_name="status_transitions", null=True, blank=True)
    from_status = models.CharField(max_length=40, choices=ProductStatus.choices)
    to_status = models.CharField(max_length=40, choices=ProductStatus.choices)
    trigger_type = models.CharField(max_length=30, choices=TriggerType.choices)
    recommendation = models.ForeignKey(
        ProductStatusRecommendation,
        on_delete=models.PROTECT,
        related_name="transitions",
        null=True,
        blank=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="approved_product_status_transitions",
    )
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tenant_id", "-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["recommendation"],
                name="uniq_product_status_transition_recommendation",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "from_status", "to_status"], name="idx_product_transition_status"),
        ]

    def __str__(self):
        return f"{self.from_status}->{self.to_status}"


class ProductLifecycleStage(models.TextChoices):
    NEW_OBSERVATION = "new_observation", "New observation"
    GROWTH = "growth", "Growth"
    STABLE = "stable", "Stable"
    SLOW_MOVING_OBSERVATION = "slow_moving_observation", "Slow moving observation"
    CLEARANCE_CANDIDATE = "clearance_candidate", "Clearance candidate"
    CLEARANCE = "clearance", "Clearance"
    STOPPED = "stopped", "Stopped"
    ARCHIVED = "archived", "Archived"


class ProductLifecycleReviewQuerySet(models.QuerySet):
    REVIEW_FIELDS = {"status", "reviewed_by", "reviewed_by_id", "reviewed_at"}
    IMMUTABLE_FIELDS = {
        "tenant", "tenant_id", "spu", "spu_id", "sku", "sku_id", "current_stage",
        "recommended_stage", "review_period_start", "review_period_end", "reason_code",
        "reason_detail", "confidence", "source_metrics", "source_type", "rule_version",
        "dedup_key",
    }

    def update(self, **kwargs):
        if set(kwargs) & self.REVIEW_FIELDS:
            raise ValidationError("Lifecycle decisions require the audited decision service.")
        if set(kwargs) & self.IMMUTABLE_FIELDS:
            raise ValidationError("Lifecycle review evidence is immutable.")
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        if set(fields) & self.REVIEW_FIELDS:
            raise ValidationError("Lifecycle decisions require the audited decision service.")
        if set(fields) & self.IMMUTABLE_FIELDS:
            raise ValidationError("Lifecycle review evidence is immutable.")
        return super().bulk_update(objs, fields, batch_size=batch_size)


class ProductLifecycleReview(models.Model):
    class Status(models.TextChoices):
        SUGGESTED = "suggested", "Suggested"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_lifecycle_reviews")
    spu = models.ForeignKey(ProductSPU, on_delete=models.PROTECT, related_name="lifecycle_reviews", null=True, blank=True)
    sku = models.ForeignKey(ProductSKU, on_delete=models.PROTECT, related_name="lifecycle_reviews", null=True, blank=True)
    current_stage = models.CharField(max_length=40, choices=ProductLifecycleStage.choices)
    recommended_stage = models.CharField(max_length=40, choices=ProductLifecycleStage.choices)
    review_period_start = models.DateField()
    review_period_end = models.DateField()
    reason_code = models.CharField(max_length=80)
    reason_detail = models.TextField()
    confidence = models.DecimalField(max_digits=5, decimal_places=4)
    source_metrics = models.JSONField(default=dict)
    source_type = models.CharField(
        max_length=30,
        choices=(("mock", "Mock"), ("api", "API"), ("rpa_readback", "RPA readback"), ("manual", "Manual")),
        default="mock",
    )
    rule_version = models.CharField(max_length=40, default="lifecycle-v1")
    dedup_key = models.CharField(max_length=64)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUGGESTED)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reviewed_product_lifecycle_reviews",
        null=True,
        blank=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = ProductLifecycleReviewQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "-review_period_end", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "dedup_key"], name="uniq_lifecycle_review_dedup"),
            models.CheckConstraint(condition=models.Q(spu__isnull=False) | models.Q(sku__isnull=False), name="lifecycle_review_has_product"),
            models.CheckConstraint(condition=models.Q(review_period_start__lte=models.F("review_period_end")), name="lifecycle_review_valid_period"),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "review_period_end"], name="idx_lifecycle_review_status"),
            models.Index(fields=["tenant", "sku", "recommended_stage"], name="idx_lifecycle_review_sku"),
        ]

    def clean(self):
        if self.spu_id and self.spu.tenant_id != self.tenant_id:
            raise ValidationError("Lifecycle review and SPU must belong to the same tenant.")
        if self.sku_id and self.sku.tenant_id != self.tenant_id:
            raise ValidationError("Lifecycle review and SKU must belong to the same tenant.")
        if self.sku_id and self.spu_id and self.sku.spu_id != self.spu_id:
            raise ValidationError("Lifecycle review SKU must belong to the supplied SPU.")
        if self.current_stage == self.recommended_stage:
            raise ValidationError("Lifecycle recommendation must propose a stage change.")

    def save(self, *args, **kwargs):
        if self.pk:
            evidence_fields = ProductLifecycleReviewQuerySet.IMMUTABLE_FIELDS - {"tenant", "spu", "sku"}
            current = type(self).objects.filter(pk=self.pk).values(
                "status", "reviewed_by_id", "reviewed_at", *evidence_fields
            ).first()
            if current and any(current[field] != getattr(self, field) for field in evidence_fields):
                raise ValidationError("Lifecycle review evidence is immutable.")
            if current and any(
                current[field] != getattr(self, field)
                for field in ("status", "reviewed_by_id", "reviewed_at")
            ) and not getattr(self, "_decision_service_write", False):
                raise ValidationError("Lifecycle decisions require the audited decision service.")
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._decision_service_write = False


class ProductLifecycleDecisionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Lifecycle decisions are immutable and require the audited decision service.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Lifecycle decisions are immutable and require the audited decision service.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Lifecycle decisions require the audited decision service.")


class ProductLifecycleDecision(models.Model):
    class Decision(models.TextChoices):
        CONFIRM = "confirm", "Confirm"
        REJECT = "reject", "Reject"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="product_lifecycle_decisions")
    review = models.OneToOneField(ProductLifecycleReview, on_delete=models.PROTECT, related_name="decision_record")
    decision = models.CharField(max_length=20, choices=Decision.choices)
    from_stage = models.CharField(max_length=40, choices=ProductLifecycleStage.choices)
    to_stage = models.CharField(max_length=40, choices=ProductLifecycleStage.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="product_lifecycle_decisions")
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ProductLifecycleDecisionQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "-created_at", "-id"]
        indexes = [models.Index(fields=["tenant", "to_stage", "created_at"], name="idx_lifecycle_decision_stage")]

    def clean(self):
        if self.review_id and self.review.tenant_id != self.tenant_id:
            raise ValidationError("Lifecycle decision and review must belong to the same tenant.")
        if self.actor_id and (self.actor.tenant_id != self.tenant_id or self.actor.user_type != "internal"):
            raise ValidationError("Lifecycle decision actor must be an internal user in the same tenant.")

    def save(self, *args, **kwargs):
        if not getattr(self, "_decision_service_write", False):
            raise ValidationError("Lifecycle decisions require the audited decision service.")
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._decision_service_write = False


from .monthly_cost_models import MonthlyProductCost, MonthlyProductCostEvent, MonthlyProductCostVersion  # noqa: E402,F401

class ProductSPUAssignment(models.Model):
    spu = models.OneToOneField(ProductSPU, on_delete=models.CASCADE, related_name="assignment")
    owners = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="assigned_product_spus")
    leader = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="led_product_spus")
