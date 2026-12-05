import hashlib

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction

from apps.tenants.models import Tenant


class StatusChoices(models.TextChoices):
    ACTIVE = "active", "Active"
    INACTIVE = "inactive", "Inactive"


class SupplierStatusChoices(models.TextChoices):
    ACTIVE = "active", "Active"
    TRIAL = "trial", "Trial cooperation"
    INACTIVE = "inactive", "Inactive"


class PlatformMaster(models.Model):
    class WarehouseConnectorState(models.TextChoices):
        PENDING = "pending", "待确认"
        SELECTED = "selected", "已选择"
        NONE = "none", "暂不接入"

    class PlatformType(models.TextChoices):
        BIGSELLER = "bigseller", "BigSeller"
        SHOPEE = "shopee", "Shopee"
        TIKTOK = "tiktok", "TikTok Shop"
        LAZADA = "lazada", "LAZADA"
        TEMU = "temu", "TEMU"
        WAREHOUSE_OWNED = "warehouse_owned", "自营仓服务"
        WAREHOUSE_THIRD_PARTY = "warehouse_third_party", "三方仓服务"
        WAREHOUSE_PLATFORM = "warehouse_platform", "平台仓服务"
        AMAZON = "amazon", "Amazon"
        WILDBERRIES = "wildberries", "Wildberries"
        OZON = "ozon", "Ozon"
        ALIEXPRESS = "aliexpress", "AliExpress"
        EBAY = "ebay", "eBay"
        WALMART = "walmart", "Walmart Marketplace"
        SHEIN = "shein", "SHEIN Marketplace"
        MERCADO_LIBRE = "mercado_libre", "Mercado Libre"
        YANDEX_MARKET = "yandex_market", "Yandex Market"
        ALLEGRO = "allegro", "Allegro"
        KAUFLAND = "kaufland", "Kaufland Global Marketplace"
        ZALANDO = "zalando", "Zalando"
        NOON = "noon", "noon"
        COUPANG = "coupang", "Coupang"
        SHOPIFY = "shopify", "Shopify"
        ETSY = "etsy", "Etsy"
        ZALORA = "zalora", "Zalora"
        DARAZ = "daraz", "Daraz"
        CDISCOUNT = "cdiscount", "Cdiscount"
        OTTO = "otto", "OTTO"
        BOL = "bol", "bol."
        ONBUY = "onbuy", "OnBuy"
        TRENDYOL = "trendyol", "Trendyol"
        NAMSHI = "namshi", "Namshi"
        FLIPKART = "flipkart", "Flipkart"
        MYNTRA = "myntra", "Myntra"
        RAKUTEN_JP = "rakuten_jp", "Rakuten Japan"
        YAHOO_JP = "yahoo_jp", "Yahoo! Japan"
        WOOCOMMERCE = "woocommerce", "WooCommerce"
        SHOPLINE = "shopline", "SHOPLINE"
        SHOPLAZZA = "shoplazza", "SHOPLAZZA"
        TARGET_PLUS = "target_plus", "Target Plus"
        WAYFAIR = "wayfair", "Wayfair"
        FNAC_DARTY = "fnac_darty", "Fnac Darty"
        MANOMANO = "manomano", "ManoMano"
        MEGAMARKET = "megamarket", "MegaMarket"
        MEESHO = "meesho", "Meesho"
        JUMIA = "jumia", "Jumia"
        MAGALU = "magalu", "Magalu"
        AMERICANAS = "americanas", "Americanas"
        BIGCOMMERCE = "bigcommerce", "BigCommerce"
        MAGENTO = "magento", "Magento"
        WIX = "wix", "Wix"
        CUSTOM_STORE = "custom_store", "Custom Store"
        REGIONAL_OTHER = "regional_other", "Regional Other"
        OTHER = "other", "Other"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="platform_masters")
    code = models.SlugField(max_length=60)
    name = models.CharField(max_length=120)
    platform_type = models.CharField(max_length=30, choices=PlatformType.choices)
    warehouse_connector_state = models.CharField(max_length=16, choices=WarehouseConnectorState.choices, null=True, blank=True)
    warehouse_connector_key = models.CharField(max_length=32, blank=True, default="")
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="uniq_platform_master_code")]

    def _identity_type_change_blocked(self, previous_type):
        """Whether changing platform type would invalidate bound identities."""

        if not self.pk or not previous_type or previous_type == self.platform_type:
            return False
        # Store identity keys include platform_type, while active OAuth rows
        # carry the same platform identity.  Refuse a type mutation while
        # either identity is in use; operators must migrate/rebind explicitly
        # instead of leaving stale keys behind.
        if self.stores.exclude(external_store_id="").exists():
            return True
        return self.stores.filter(marketplace_authorizations__status="active").exists()

    def clean(self):
        if self.pk:
            previous_type = type(self).objects.filter(pk=self.pk).values_list("platform_type", flat=True).first()
            if self._identity_type_change_blocked(previous_type):
                raise ValidationError(
                    {"platform_type": "已有店铺外部身份或有效平台授权绑定该平台，不能直接修改平台类型。"}
                )

    def save(self, *args, **kwargs):
        if self.pk:
            previous_type = type(self).objects.filter(pk=self.pk).values_list("platform_type", flat=True).first()
            if self._identity_type_change_blocked(previous_type):
                raise ValidationError("已有店铺外部身份或有效平台授权绑定该平台，不能直接修改平台类型。")
        return super().save(*args, **kwargs)


class PlatformSiteMaster(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="platform_site_masters")
    platform = models.ForeignKey(PlatformMaster, on_delete=models.PROTECT, related_name="platform_sites")
    site_code = models.SlugField(max_length=60)
    name = models.CharField(max_length=120)
    country_code = models.CharField(max_length=8)
    region_code = models.CharField(max_length=32, blank=True, default="")
    currency_code = models.CharField(max_length=8, blank=True, default="")
    timezone = models.CharField(max_length=60, default="UTC")
    language_codes = models.JSONField(default=list, blank=True)
    api_region = models.CharField(max_length=60, blank=True, default="")
    api_base_url = models.URLField(max_length=500, blank=True, default="")
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "platform_id", "site_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "platform", "site_code"], name="uniq_platform_site_code"
            )
        ]

    def clean(self):
        if self.platform_id and self.tenant_id != self.platform.tenant_id:
            raise ValidationError({"platform": "Platform site tenant must match platform tenant."})


class StoreMaster(models.Model):
    class BusinessModel(models.TextChoices):
        LOCAL = "local", "Local"
        CROSS_BORDER = "cross_border", "Cross border"
        FULL_MANAGED = "full_managed", "Full managed"
        SEMI_MANAGED = "semi_managed", "Semi managed"
        OTHER = "other", "Other"

    FULFILLMENT_MODES = {
        "platform_fulfillment", "third_party_warehouse", "local_self_fulfillment",
        "cross_border_direct", "hybrid",
    }

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="store_masters")
    platform = models.ForeignKey(PlatformMaster, on_delete=models.PROTECT, related_name="stores")
    platform_site = models.ForeignKey(
        PlatformSiteMaster, on_delete=models.PROTECT, related_name="stores", null=True, blank=True,
    )
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=120)
    external_store_id = models.CharField(max_length=160, blank=True, default="")
    external_store_identity_key = models.CharField(max_length=64, null=True, blank=True, default=None)
    seller_entity_id = models.CharField(max_length=160, blank=True, default="")
    business_model = models.CharField(
        max_length=30, choices=BusinessModel.choices, default=BusinessModel.OTHER,
    )
    fulfillment_modes = models.JSONField(default=list, blank=True)
    settlement_currency = models.CharField(max_length=8, blank=True, default="")
    # Platform-facing archive metadata. All references are tenant-scoped by
    # serializer validation; nullable keeps existing records deployable.
    platform_store_name = models.CharField(max_length=160, blank=True, default="")
    category = models.ForeignKey(
        "products.ProductCategory", on_delete=models.PROTECT,
        related_name="store_masters", null=True, blank=True,
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        related_name="operated_store_masters", null=True, blank=True,
    )
    bd = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        related_name="bd_store_masters", null=True, blank=True,
    )
    leader = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        related_name="led_store_masters", null=True, blank=True,
    )
    is_connected = models.BooleanField(default=False)
    # The 战斧客户端 value is a text/account reference supplied by operations;
    # it is intentionally not an integration enum or credential field.
    tactical_client = models.CharField(max_length=160, blank=True, default="")
    country_code = models.CharField(max_length=8)
    currency = models.CharField(max_length=8)
    timezone = models.CharField(max_length=60, default="UTC")
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_store_master_code"),
            # The canonical key is nullable so manual archives with no
            # upstream identity can coexist.  A concrete key is unique per
            # tenant and already contains the platform + region dimensions.
            models.UniqueConstraint(
                fields=["tenant", "external_store_identity_key"],
                name="uniq_store_external_identity",
            ),
        ]

    def clean(self):
        errors = {}
        # Store external ids are copied from the platform identity contract.
        # Canonicalise values at the model boundary as well as in the API
        # serializer so service/import callers cannot create whitespace or
        # lowercase-region aliases around the database constraint.
        self.external_store_id = str(self.external_store_id or "").strip()
        self.country_code = str(self.country_code or "").strip().upper()
        if self.external_store_id:
            platform_type = (
                type(self).platform.field.remote_field.model.objects.filter(pk=self.platform_id)
                .values_list("platform_type", flat=True)
                .first()
            )
            duplicate = StoreMaster.objects.filter(
                tenant_id=self.tenant_id,
                platform__platform_type=platform_type,
                country_code__iexact=self.country_code,
                external_store_id=self.external_store_id,
            ).exclude(pk=self.pk)
            if duplicate.exists():
                errors["external_store_id"] = (
                    "该平台和站点的外部店铺 ID 已绑定其他店铺档案，请复用原档案或先处理重复数据。"
                )
        if self.platform_site_id:
            if self.platform_site.tenant_id != self.tenant_id:
                errors["platform_site"] = "Platform site tenant must match store tenant."
            elif self.platform_site.platform_id != self.platform_id:
                errors["platform_site"] = "Platform site must belong to the store platform."
        modes = self.fulfillment_modes or []
        if not isinstance(modes, list) or any(mode not in self.FULFILLMENT_MODES for mode in modes):
            errors["fulfillment_modes"] = "Unsupported fulfillment mode."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.external_store_id = str(self.external_store_id or "").strip()
        self.country_code = str(self.country_code or "").strip().upper()
        if self.external_store_id and self.tenant_id and self.platform_id:
            platform_type = (
                type(self).platform.field.remote_field.model.objects.filter(pk=self.platform_id)
                .values_list("platform_type", flat=True)
                .first()
            )
            canonical = f"{str(platform_type or '').strip().lower()}:{self.country_code}:{self.external_store_id}"
            self.external_store_identity_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        else:
            self.external_store_identity_key = None
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).values(
                "platform_id", "country_code", "external_store_id"
            ).first()
            identity_changed = previous and (
                previous["platform_id"] != self.platform_id
                or str(previous["country_code"] or "").strip().upper() != self.country_code
                or str(previous["external_store_id"] or "").strip() != self.external_store_id
            )
            if identity_changed:
                active_authorizations = getattr(self, "marketplace_authorizations", None)
                if active_authorizations is not None:
                    platform_type = type(self).platform.field.remote_field.model.objects.filter(
                        pk=self.platform_id
                    ).values_list("platform_type", flat=True).first()
                    for authorization in active_authorizations.filter(status="active").only(
                        "platform", "region", "platform_store_id"
                    ):
                        if (
                            authorization.platform_store_id != self.external_store_id
                            or str(authorization.region or "").strip().upper() != self.country_code
                            or authorization.platform != platform_type
                        ):
                            raise ValidationError(
                                "已有有效平台授权绑定该店铺，不能修改与外部平台身份冲突的店铺档案字段。"
                            )
        if kwargs.get("update_fields") is not None:
            # Keep the canonical key in sync when a narrow write explicitly
            # changes one of its source columns.  Do not force the source
            # columns into unrelated status-only updates: doing so could let
            # a stale in-memory archive overwrite a concurrent identity edit.
            update_fields = set(kwargs["update_fields"])
            if update_fields & {
                "tenant",
                "tenant_id",
                "platform",
                "platform_id",
                "country_code",
                "external_store_id",
            }:
                update_fields.add("external_store_identity_key")
            kwargs["update_fields"] = update_fields
        return super().save(*args, **kwargs)


class DailyExchangeRateSnapshot(models.Model):
    """Tenant-owned CNY daily evidence used to calculate complete-month averages."""
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    rate_date = models.DateField()
    rates = models.JSONField()
    source_url = models.URLField(max_length=500)
    source_hash = models.CharField(max_length=64)
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['tenant', 'rate_date'], name='uniq_daily_fx_tenant_date')]


class CountrySiteMaster(models.Model):
    """Tenant-owned country information archive.

    ``sites`` is the stable resource name kept for API compatibility with the
    original country/platform records.  ``platform`` remains a nullable legacy
    hint for existing product-development and listing imports; new consumers
    should use the country name, code, currency and timezone fields.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="country_site_masters")
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=120)
    country_code = models.CharField(max_length=8)
    platform = models.CharField(max_length=60, blank=True, null=True, default=None)
    currency = models.CharField(max_length=8, blank=True, default="")
    timezone = models.CharField(max_length=60, blank=True, default="UTC")
    cny_exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    exchange_rate_date = models.DateField(null=True, blank=True)
    exchange_rate_source = models.CharField(max_length=40, blank=True, default="")
    exchange_rate_updated_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="uniq_country_site_master_code")]

    def __str__(self):
        return f"{self.code} ({self.name})"


WAREHOUSE_SERVICE_PLATFORM_TYPES = frozenset(
    {
        PlatformMaster.PlatformType.WAREHOUSE_OWNED,
        PlatformMaster.PlatformType.WAREHOUSE_THIRD_PARTY,
        PlatformMaster.PlatformType.WAREHOUSE_PLATFORM,
    }
)

WAREHOUSE_TYPE_TO_PLATFORM_TYPE = {
    "owned": PlatformMaster.PlatformType.WAREHOUSE_OWNED,
    "third_party": PlatformMaster.PlatformType.WAREHOUSE_THIRD_PARTY,
    "platform": PlatformMaster.PlatformType.WAREHOUSE_PLATFORM,
}


class WarehouseMaster(models.Model):
    class WarehouseType(models.TextChoices):
        OWNED = "owned", "Owned"
        THIRD_PARTY = "third_party", "Third party"
        PLATFORM = "platform", "Platform"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="warehouse_masters")
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=120)
    country_code = models.CharField(max_length=8)
    warehouse_type = models.CharField(max_length=30, choices=WarehouseType.choices)
    service_platform = models.ForeignKey(
        PlatformMaster,
        on_delete=models.PROTECT,
        related_name="service_warehouses",
        null=True,
        blank=True,
    )
    owner_store = models.ForeignKey(
        StoreMaster, on_delete=models.PROTECT, related_name="platform_warehouses",
        null=True, blank=True,
    )
    address = models.CharField(max_length=500, blank=True)
    region = models.CharField(max_length=80, blank=True)
    legacy_codes = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)
    supply_version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="uniq_warehouse_master_code")]

    def save(self, *args, **kwargs):
        # The legacy master-data editor and procurement archive share one version.
        with transaction.atomic():
            previous = None
            if self.pk:
                previous = type(self).objects.select_for_update().get(pk=self.pk)
                if self.supply_version != previous.supply_version:
                    raise ValidationError("仓库资料已改变，请刷新后再编辑。")
            if self.warehouse_type == self.WarehouseType.PLATFORM:
                if self.owner_store_id is None and (previous is None or previous.warehouse_type != self.WarehouseType.PLATFORM or previous.owner_store_id is not None):
                    raise ValidationError({"owner_store": "平台仓必须绑定所属店铺。"})
            elif self.owner_store_id is not None:
                raise ValidationError({"owner_store": "仅平台仓可以绑定所属店铺。"})
            if self.owner_store_id:
                owner = self.owner_store
                if owner.tenant_id != self.tenant_id or owner.country_code.strip().upper() != self.country_code.strip().upper():
                    raise ValidationError({"owner_store": "所属店铺必须与仓库属于同一租户和国家。"})
            if previous and self.regional_locations.exists() and (
                    previous.owner_store_id != self.owner_store_id
                    or previous.warehouse_type != self.warehouse_type
                    or previous.country_code.upper() != self.country_code.upper()):
                raise ValidationError("已有区域仓位的平台仓不能变更所属店铺、类型或国家。")
            if previous:
                self.supply_version += 1
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"] = set(kwargs["update_fields"]) | {"supply_version"}
            return super().save(*args, **kwargs)


class SupplierMaster(models.Model):
    class PaymentTermStart(models.TextChoices):
        UNSPECIFIED = "unspecified", "未约定"
        SHIPMENT_DATE = "shipment_date", "供应商发货日"
        COLLECTION_ARRIVAL = "collection_arrival", "集货到仓日"
        WAREHOUSE_ARRIVAL = "warehouse_arrival", "目的仓到仓日"
        RECONCILIATION_DATE = "reconciliation_date", "对账确认日"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="supplier_masters")
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=160)
    contact_alias = models.CharField(max_length=80, blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=32, blank=True)
    province = models.CharField(max_length=80, blank=True)
    city = models.CharField(max_length=80, blank=True)
    factory_address = models.CharField(max_length=500, blank=True)
    loading_address = models.CharField(max_length=500, blank=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    default_tax_rate = models.DecimalField(max_digits=6, decimal_places=3, null=True, blank=True, default=None)
    first_cooperation_date = models.DateField(null=True, blank=True, default=None)
    payment_term_days = models.PositiveSmallIntegerField(null=True, blank=True, default=None)
    payment_term_start = models.CharField(max_length=32, choices=PaymentTermStart.choices, default=PaymentTermStart.UNSPECIFIED)
    payment_reminder_days = models.PositiveSmallIntegerField(default=7)
    notes = models.TextField(blank=True)
    supply_version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=SupplierStatusChoices.choices, default=SupplierStatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_supplier_master_code"),
            models.CheckConstraint(condition=models.Q(tax_percent__gte=0, tax_percent__lte=100), name="supplier_tax_percent_range"),
            models.CheckConstraint(condition=models.Q(default_tax_rate__isnull=True) | models.Q(default_tax_rate__gte=0, default_tax_rate__lte=100), name="supplier_default_tax_rate_range"),
            models.CheckConstraint(condition=models.Q(payment_term_days__isnull=True) | models.Q(payment_term_days__gte=0, payment_term_days__lte=3650), name="supplier_payment_term_days_range"),
            models.CheckConstraint(condition=models.Q(payment_reminder_days__gte=0, payment_reminder_days__lte=365), name="supplier_payment_reminder_range"),
        ]

    def clean(self):
        super().clean()
        if self.payment_term_days is not None and not 0 <= self.payment_term_days <= 3650:
            raise ValidationError({"payment_term_days": "账期天数须为 0 至 3650 的整数。"})
        if self.default_tax_rate is not None and not 0 <= self.default_tax_rate <= 100:
            raise ValidationError({"default_tax_rate": "默认对公税点须为 0 至 100。"})
        if not 0 <= self.payment_reminder_days <= 365:
            raise ValidationError({"payment_reminder_days": "提前提醒天数须为 0 至 365 的整数。"})

    def save(self, *args, **kwargs):
        # Both the existing masterdata editor and the procurement editor share a version.
        with transaction.atomic():
            if self.pk:
                previous = type(self).objects.select_for_update().get(pk=self.pk)
                if self.supply_version != previous.supply_version:
                    raise ValidationError("供应商资料已改变，请刷新后再编辑。")
                self.supply_version += 1
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"] = set(kwargs["update_fields"]) | {"supply_version"}
            return super().save(*args, **kwargs)


class ArchiveCodeRule(models.Model):
    """Tenant-specific sequence for newly created supplier/freight archives."""

    class Kind(models.TextChoices):
        SUPPLIER = "supplier", "供应商档案"
        FREIGHT = "freight", "货运公司"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="archive_code_rules")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    is_enabled = models.BooleanField(default=False)
    prefix = models.CharField(max_length=16)
    separator = models.CharField(max_length=1, blank=True, default="")
    sequence_width = models.PositiveSmallIntegerField(default=3)
    next_sequence = models.PositiveBigIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "kind"], name="uniq_archive_code_rule_tenant_kind")]


class InventoryObservationSettings(models.Model):
    tenant = models.OneToOneField(Tenant, on_delete=models.CASCADE, related_name="inventory_observation_settings")
    new_product_observation_days = models.PositiveSmallIntegerField(default=30)
    abc_enabled = models.BooleanField(default=True)
    abc_window_days = models.PositiveSmallIntegerField(default=90)
    abc_a_percent = models.DecimalField(max_digits=5, decimal_places=2, default=80)
    abc_b_percent = models.DecimalField(max_digits=5, decimal_places=2, default=95)
    abc_stability_days = models.PositiveSmallIntegerField(default=3)
    updated_at = models.DateTimeField(auto_now=True)


class InventoryABCRun(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    country = models.ForeignKey(CountrySiteMaster, on_delete=models.PROTECT)
    cutoff_date = models.DateField()
    window_days = models.PositiveSmallIntegerField(default=90)
    currency = models.CharField(max_length=8, blank=True)
    status = models.CharField(max_length=16, default="queued")
    config = models.JSONField(default=dict)
    issues = models.JSONField(default=list)
    net_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["tenant", "country", "status", "cutoff_date"], name="abc_run_latest_idx")]


class InventoryABCEntry(models.Model):
    run = models.ForeignKey(InventoryABCRun, on_delete=models.CASCADE, related_name="entries")
    entity_type = models.CharField(max_length=3)
    entity_id = models.PositiveBigIntegerField()
    grade = models.CharField(max_length=16)
    candidate_grade = models.CharField(max_length=16, blank=True)
    candidate_streak = models.PositiveSmallIntegerField(default=1)
    revenue = models.DecimalField(max_digits=24, decimal_places=4, null=True)
    share = models.DecimalField(max_digits=18, decimal_places=10, null=True)
    cumulative_share = models.DecimalField(max_digits=18, decimal_places=10, null=True)
    first_sale_date = models.DateField(null=True, blank=True)
    changed_at = models.DateField(null=True, blank=True)
    evidence = models.JSONField(blank=True, default=dict, db_default={})

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "entity_type", "entity_id"], name="abc_entry_run_entity_uniq")]


class PlatformWarehouseLocation(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="platform_warehouse_locations")
    warehouse = models.ForeignKey(WarehouseMaster, on_delete=models.CASCADE, related_name="regional_locations")
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=120)
    country_code = models.CharField(max_length=8)
    external_warehouse_id = models.CharField(max_length=160, null=True, blank=True, default=None)
    external_warehouse_code = models.CharField(max_length=160, null=True, blank=True, default=None)
    provider_location_type = models.CharField(max_length=40, blank=True, default="")
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["warehouse_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["warehouse", "code"], name="uniq_platform_wh_location_code"),
            models.UniqueConstraint(fields=["warehouse", "external_warehouse_id"], name="uniq_platform_wh_location_external_id"),
            models.UniqueConstraint(fields=["warehouse", "external_warehouse_code"], name="uniq_platform_wh_location_external_code"),
        ]

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exclude(warehouse_id=self.warehouse_id).exists():
            raise ValidationError("区域仓位不能移至其他店铺仓。")
        if (self.warehouse.tenant_id != self.tenant_id or self.warehouse.warehouse_type != WarehouseMaster.WarehouseType.PLATFORM or
                self.warehouse.owner_store_id is None or self.country_code.strip().upper() != self.warehouse.country_code.strip().upper() or
                self.warehouse.owner_store.country_code.strip().upper() != self.country_code.strip().upper()):
            raise ValidationError("区域库位必须属于已绑定同国家店铺的平台仓。")
        return super().save(*args, **kwargs)
