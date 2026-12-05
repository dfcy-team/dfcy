import csv
import io
import re
import zipfile
from xml.etree import ElementTree

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Value
from django.db.models.functions import Coalesce, Trim, Upper
from django.db.models.deletion import ProtectedError, RestrictedError
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import MethodNotAllowed, NotFound, ValidationError
from rest_framework.views import APIView

from apps.audit.services import write_operation_log
from apps.common.exceptions import StateConflict
from apps.common.responses import paginated_data, success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.ui_p2_scopes import filter_master_data, require_all_scope
from apps.suppliers.models import SupplierTask

from .models import PlatformMaster, PlatformSiteMaster, StatusChoices, StoreMaster, SupplierMaster
from .platform_catalog import PLATFORM_CATALOG
from .platform_site_mapping import apply_exact_mappings, mapping_preview
from apps.accounts.models import CustomUser
from apps.accounts.models import InternalUserProfile
from apps.tenants.models import Department
from apps.permissions.role_catalog import user_is_tenant_administrator
from apps.products.models import ProductCategory
from .serializers import MODEL_BY_RESOURCE, SERIALIZER_BY_RESOURCE


def positive_int(value, default, maximum=100):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValidationError("Pagination values must be integers.")
    if parsed < 1 or parsed > maximum:
        raise ValidationError(f"Pagination value must be between 1 and {maximum}.")
    return parsed


def resource_contract(resource):
    if resource not in MODEL_BY_RESOURCE:
        raise NotFound("Unknown master-data resource.")
    return MODEL_BY_RESOURCE[resource], SERIALIZER_BY_RESOURCE[resource]


def _instance_code(instance):
    return getattr(instance, "code", None) or getattr(instance, "site_code", "")


def _store_country(queryset):
    # Older imported archives may contain mixed case or whitespace. Keep the
    # navigation counts and the country filter on the same canonical value.
    return queryset.annotate(
        _store_country_code=Coalesce(Upper(Trim("country_code")), Value(""))
    )


def _store_facets(queryset):
    rows = (
        _store_country(queryset).order_by()
        .values("platform_id", "platform__name", "_store_country_code")
        .annotate(count=Count("pk"))
        .order_by("platform__name", "platform_id", "_store_country_code")
    )
    platforms = []
    by_platform = {}
    total = 0
    for row in rows:
        platform_id = row["platform_id"]
        platform = by_platform.get(platform_id)
        if platform is None:
            platform = {
                "platform_id": platform_id,
                "platform_name": row["platform__name"],
                "count": 0,
                "countries": [],
            }
            by_platform[platform_id] = platform
            platforms.append(platform)
        count = row["count"]
        platform["count"] += count
        total += count
        platform["countries"].append({
            "country_code": row["_store_country_code"] or "__unset__",
            "count": count,
        })
    return {"total": total, "platforms": platforms}


class PlatformCatalogView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"

    def get(self, request):
        return success_response({"count": len(PLATFORM_CATALOG), "results": list(PLATFORM_CATALOG)})


class StorePersonOptionsView(APIView):
    """Small, tenant-safe directory used only by store assignment controls."""
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"

    def get(self, request):
        user = request.user
        users = CustomUser.objects.filter(
            tenant_id=user.tenant_id, user_type=CustomUser.UserType.INTERNAL,
            is_active=True,
        )
        # Only holders of the protected tenant-admin role keep the tenant-wide
        # assignment experience. An ordinary all-scope viewer remains scoped to
        # their own department tree.
        if not (user.is_superuser or user_is_tenant_administrator(user)):
            try:
                profile = user.internal_profile
            except InternalUserProfile.DoesNotExist:
                return success_response({"count": 0, "results": []})
            seeds = set(profile.departments.filter(tenant_id=user.tenant_id).values_list("id", flat=True))
            if profile.department_id:
                seeds.add(profile.department_id)
            departments = list(Department.objects.filter(tenant_id=user.tenant_id).values("id", "parent_id"))
            parents = {row["id"]: row["parent_id"] for row in departments}
            roots = set()
            for department_id in seeds:
                current = department_id
                visited = set()
                while current in parents and current not in visited:
                    visited.add(current)
                    parent_id = parents[current]
                    if parent_id is None:
                        roots.add(current)
                        break
                    current = parent_id
            allowed = set(roots)
            changed = True
            while changed:
                descendants = {row["id"] for row in departments if row["parent_id"] in allowed}
                expanded = allowed | descendants
                changed = expanded != allowed
                allowed = expanded
            users = users.filter(internal_profile__tenant_id=user.tenant_id).filter(
                Q(internal_profile__department_id__in=allowed)
                | Q(internal_profile__departments__id__in=allowed)
            )
        rows = list(users.order_by("full_name", "username").values("id", "full_name", "username").distinct())
        return success_response({"count": len(rows), "results": rows})


class PlatformSiteMigrationView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"
    write_permission_code = "masterdata.manage"

    def get(self, request):
        return success_response(mapping_preview(request.user.tenant))

    def post(self, request):
        require_all_scope(request.user, self.write_permission_code)
        if not isinstance(request.data, dict) or set(request.data) != {"confirmed", "store_ids", "idempotency_key"}:
            raise ValidationError("confirmed, store_ids and idempotency_key are required; no other fields are accepted.")
        if request.data.get("confirmed") is not True:
            raise ValidationError({"confirmed": "Explicit confirmation is required."})
        store_ids = request.data.get("store_ids")
        if not isinstance(store_ids, list) or not store_ids or any(not isinstance(value, int) or value < 1 for value in store_ids):
            raise ValidationError({"store_ids": "A non-empty list of positive integer store IDs is required."})
        if len(store_ids) != len(set(store_ids)):
            raise ValidationError({"store_ids": "Store IDs must be unique."})
        idempotency_key = str(request.data.get("idempotency_key") or "").strip()
        if len(idempotency_key) < 8 or len(idempotency_key) > 100:
            raise ValidationError({"idempotency_key": "Idempotency key must be 8 to 100 characters."})
        return success_response(apply_exact_mappings(
            tenant=request.user.tenant, user=request.user, store_ids=store_ids, idempotency_key=idempotency_key,
        ))


STORE_IMPORT_ALIASES = {
    "店铺档案编码": "code", "店铺编码": "code", "code": "code",
    "店铺名称": "name", "店铺档案名称": "name", "name": "name",
    "平台": "platform", "平台编码": "platform", "platform": "platform",
    "平台店铺名": "platform_store_name", "平台店铺名称": "platform_store_name",
    "platform_store_name": "platform_store_name",
    "外部店铺ID": "external_store_id", "外部店铺编号": "external_store_id",
    "平台店铺ID": "external_store_id", "external_store_id": "external_store_id",
    "国家代码": "country_code", "国家": "country_code", "country_code": "country_code",
    "币种": "currency", "currency": "currency", "时区": "timezone", "timezone": "timezone",
    "类目": "category", "分类": "category", "category": "category",
    "负责运营": "operator", "运营": "operator", "operator": "operator",
    "BD": "bd", "bd": "bd", "组长": "leader", "leader": "leader",
    "是否建联": "is_connected", "is_connected": "is_connected",
    "战斧客户端": "tactical_client", "tactical_client": "tactical_client",
    "状态": "status", "status": "status",
}


def _import_text(value):
    return "" if value is None else str(value).strip()


def _import_key(value):
    return re.sub(r"[\s_\-()（）]+", "", _import_text(value)).casefold()


def _xlsx_rows(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            shared = ["".join(node.itertext()) for node in root.findall("x:si", ns)]
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        rel_ns = {"r": "http://schemas.openxmlformats.org/package/2006/relationships"}
        rel_map = {item.attrib["Id"]: item.attrib["Target"] for item in rels.findall("r:Relationship", rel_ns)}
        ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
        for sheet in workbook.findall("x:sheets/x:sheet", ns):
            target = rel_map.get(sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "")
            path = target if target.startswith("xl/") else "xl/" + target.lstrip("/")
            if path not in archive.namelist():
                continue
            root = ElementTree.fromstring(archive.read(path)); rows = []
            for row in root.findall(".//x:sheetData/x:row", ns):
                cells = {}
                for cell in row.findall("x:c", ns):
                    ref = cell.attrib.get("r", "A1"); match = re.match(r"[A-Z]+", ref)
                    if not match: continue
                    value = cell.find("x:v", ns); text = "" if value is None else value.text or ""
                    if cell.attrib.get("t") == "s" and text.isdigit() and int(text) < len(shared): text = shared[int(text)]
                    inline = cell.find("x:is", ns)
                    if inline is not None: text = "".join(inline.itertext())
                    cells[match.group(0)] = text
                rows.append(cells)
            if rows:
                columns = sorted({c for row in rows for c in row}, key=lambda c: (len(c), c))
                yield sheet.attrib.get("name", ""), [[row.get(c, "") for c in columns] for row in rows]


def _store_import_rows(raw, filename=""):
    if filename.lower().endswith(".xlsx") or raw[:2] == b"PK":
        for sheet, rows in _xlsx_rows(raw):
            if rows: yield sheet, _map_store_rows(rows)
        return
    text = raw.decode("utf-8-sig", errors="replace")
    try: dialect = csv.Sniffer().sniff(text[:4096])
    except csv.Error: dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if rows: yield "", _map_store_rows(rows)


def _map_store_rows(rows):
    headers = rows[0]
    mapped = [next((value for key, value in STORE_IMPORT_ALIASES.items() if _import_key(key) == _import_key(header)), _import_key(header)) for header in headers]
    return [{mapped[i]: _import_text(row[i]) if i < len(row) else "" for i in range(len(mapped))} for row in rows[1:] if any(_import_text(v) for v in row)]


def import_stores(*, request, raw, filename="", dry_run=False):
    tenant = request.user.tenant; errors = []; plans = []; rows_seen = 0
    for sheet, rows in _store_import_rows(raw, filename):
        for line, row in enumerate(rows, start=2):
            rows_seen += 1
            try:
                code, name = _import_text(row.get("code")), _import_text(row.get("name"))
                platform_value = _import_text(row.get("platform"));
                if not code or not name or not platform_value: raise ValueError("店铺编码、店铺名称、平台为必填项")
                platform = PlatformMaster.objects.filter(tenant=tenant).filter(Q(code__iexact=platform_value) | Q(name__iexact=platform_value)).first()
                if not platform: raise ValueError(f"平台不存在: {platform_value}")
                category = None; category_value = _import_text(row.get("category"))
                if category_value:
                    category = ProductCategory.objects.filter(tenant=tenant, is_active=True).filter(Q(pk=category_value) if category_value.isdigit() else Q(code__iexact=category_value) | Q(name__iexact=category_value)).first()
                    if not category or category.level != ProductCategory.Level.L1: raise ValueError(f"一级类目不存在: {category_value}")
                refs = {}
                for field, label in (("operator", "负责运营"), ("bd", "BD"), ("leader", "组长")):
                    value = _import_text(row.get(field)); refs[field] = None
                    if value:
                        query = Q(username__iexact=value) | Q(full_name__iexact=value)
                        if value.isdigit(): query |= Q(pk=int(value))
                        refs[field] = CustomUser.objects.filter(tenant=tenant, is_active=True).filter(query).first()
                        if not refs[field]: raise ValueError(f"{label}用户不存在: {value}")
                connected = _import_text(row.get("is_connected")).casefold() in {"1", "true", "yes", "y", "是", "已建联", "active"}
                plan = {"tenant": tenant, "platform": platform, "code": code, "name": name, "platform_store_name": _import_text(row.get("platform_store_name")), "category": category, **refs, "is_connected": connected, "tactical_client": _import_text(row.get("tactical_client")), "country_code": _import_text(row.get("country_code")).upper(), "currency": _import_text(row.get("currency")).upper(), "timezone": _import_text(row.get("timezone")) or "UTC", "status": _import_text(row.get("status")) or StatusChoices.ACTIVE}
                # Older templates do not carry the upstream identity column.
                # Omit the field entirely in that case so updating an archive
                # cannot silently clear an existing OAuth/API identity.
                if "external_store_id" in row:
                    plan["external_store_id"] = _import_text(row.get("external_store_id"))
                plans.append(plan)
            except (ValueError, TypeError, KeyError) as exc: errors.append({"row": line, "sheet": sheet, "message": str(exc)})
    # Validate platform identity uniqueness before entering the write
    # transaction.  The database constraint remains the race-safe backstop,
    # while imports get a row-level remediation message instead of a 500.
    identity_rows = {}
    for index, values in enumerate(plans):
        external_id = str(values.get("external_store_id") or "").strip()
        if not external_id:
            continue
        key = (values["platform"].id, str(values.get("country_code") or "").strip().upper(), external_id)
        if key in identity_rows:
            errors.append({
                "row": index + 2,
                "sheet": "",
                "message": "外部店铺 ID 在导入文件中重复，请保留一个店铺档案。",
            })
            continue
        identity_rows[key] = values["code"]
        if StoreMaster.objects.filter(
            tenant=tenant,
            platform__platform_type=values["platform"].platform_type,
            country_code__iexact=key[1],
            external_store_id=external_id,
        ).exclude(code=values["code"]).exists():
            errors.append({
                "row": index + 2,
                "sheet": "",
                "message": "外部店铺 ID 已绑定其他店铺档案，请复用原档案或先处理重复数据。",
            })
    created = updated = 0
    if not dry_run and not errors:
        with transaction.atomic():
            for values in plans:
                lookup = {"tenant": tenant, "code": values["code"]}; defaults = {k: v for k, v in values.items() if k not in lookup}
                _, made = StoreMaster.objects.update_or_create(defaults=defaults, **lookup); created += int(made); updated += int(not made)
    return {"dry_run": dry_run, "total": rows_seen, "valid": len(plans), "created": created, "updated": updated, "errors": errors}


class MasterDataCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"
    write_permission_code = "masterdata.manage"

    def get(self, request, resource):
        model, serializer = resource_contract(resource)
        queryset = model.objects.filter(tenant=request.user.tenant)
        queryset = filter_master_data(request.user, queryset, self.read_permission_code, resource)
        if resource == "stores":
            store_facets = _store_facets(queryset)
            queryset = queryset.select_related("platform", "platform_site", "category", "operator", "bd", "leader")
        if resource == "warehouses":
            queryset = queryset.select_related("service_platform", "owner_store")
        if resource == "platform-warehouse-locations":
            queryset = queryset.select_related("warehouse", "warehouse__owner_store")
            warehouse_id = request.query_params.get("warehouse_id", "").strip()
            if warehouse_id:
                if not warehouse_id.isdecimal() or len(warehouse_id) > 19 or not 0 < int(warehouse_id) <= 9223372036854775807:
                    raise ValidationError({"warehouse_id": "Warehouse ID must be a positive integer."})
                queryset = queryset.filter(warehouse_id=int(warehouse_id))
        if resource == "platform-sites":
            queryset = queryset.select_related("platform")
        search = request.query_params.get("search", "").strip()
        status = request.query_params.get("status", "").strip()
        if search:
            search_filter = (
                Q(site_code__icontains=search) | Q(name__icontains=search)
                if resource == "platform-sites"
                else Q(code__icontains=search) | Q(name__icontains=search)
            )
            if resource == "stores":
                search_filter |= Q(platform_store_name__icontains=search) | Q(category__name__icontains=search)
            if resource == "sites":
                search_filter |= Q(country_code__icontains=search) | Q(currency__icontains=search) | Q(timezone__icontains=search)
            queryset = queryset.filter(search_filter)
        if status:
            queryset = queryset.filter(status=status)
        if resource == "stores":
            platform_id = request.query_params.get("platform_id", "").strip()
            if platform_id:
                if not platform_id.isdecimal() or len(platform_id) > 19 or not 0 < int(platform_id) <= 9223372036854775807:
                    raise ValidationError({"platform_id": "Platform ID must be a positive integer."})
                queryset = queryset.filter(platform_id=int(platform_id))
            country_code = request.query_params.get("country_code", "").strip()
            if country_code:
                if len(country_code) > 8 and country_code != "__unset__":
                    raise ValidationError({"country_code": "Country code must be 8 characters or less."})
                queryset = _store_country(queryset).filter(
                    _store_country_code="" if country_code == "__unset__" else country_code.upper()
                )
        page = positive_int(request.query_params.get("page", 1), 1)
        page_size = positive_int(request.query_params.get("page_size", 20), 20)
        data = paginated_data(
            request,
            queryset,
            serializer,
            page=page,
            page_size=page_size,
            serializer_context={"request": request},
        )
        if resource == "stores":
            data["store_facets"] = store_facets
        return success_response(data)

    def post(self, request, resource):
        require_all_scope(request.user, self.write_permission_code)
        if resource == "stores" and (request.FILES.get("file") or request.data.get("csv_text") is not None):
            upload = request.FILES.get("file")
            raw = upload.read() if upload else str(request.data.get("csv_text", "")).encode("utf-8-sig")
            if not raw:
                raise ValidationError({"file": "店铺档案导入文件不能为空。"})
            result = import_stores(
                request=request,
                raw=raw,
                filename=getattr(upload, "name", ""),
                dry_run=str(request.data.get("dry_run", "")).lower() in {"1", "true", "yes", "on"},
            )
            return success_response(result)
        _, serializer_class = resource_contract(resource)
        serializer = serializer_class(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            instance = serializer.save(tenant=request.user.tenant)
        except IntegrityError as exc:
            if resource == "stores":
                raise ValidationError(
                    {"external_store_id": "店铺外部身份已被其他请求占用，请刷新后重新选择或复用原店铺档案。"}
                ) from exc
            raise
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="masterdata",
            action="create",
            object_type=resource,
            object_id=instance.pk,
            after_data={"code": _instance_code(instance), "status": instance.status},
        )
        return success_response(serializer_class(instance, context={"request": request}).data, status=201)


class MasterDataDetailView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"
    write_permission_code = "masterdata.manage"

    def get_object(self, request, resource, pk):
        model, _ = resource_contract(resource)
        queryset = model.objects.filter(tenant=request.user.tenant)
        permission_code = self.read_permission_code if request.method == "GET" else self.write_permission_code
        return get_object_or_404(filter_master_data(request.user, queryset, permission_code, resource), pk=pk)

    def get(self, request, resource, pk):
        instance = self.get_object(request, resource, pk)
        _, serializer_class = resource_contract(resource)
        return success_response(serializer_class(instance, context={"request": request}).data)

    @transaction.atomic
    def patch(self, request, resource, pk):
        instance = self.get_object(request, resource, pk)
        if resource == "platforms":
            instance = PlatformMaster.objects.select_for_update().get(pk=instance.pk, tenant=request.user.tenant)
            if {"warehouse_connector_state", "warehouse_connector_key"} & set(request.data):
                if type(request.data.get("version")) is not int or request.data["version"] != instance.version:
                    raise StateConflict("平台档案已更新，请刷新后重新选择连接器。")
        before = {"code": _instance_code(instance), "status": instance.status}
        if resource == "platforms":
            before.update(warehouse_connector_state=instance.warehouse_connector_state,
                          warehouse_connector_key=instance.warehouse_connector_key, version=instance.version)
        _, serializer_class = resource_contract(resource)
        serializer = serializer_class(
            instance, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        try:
            instance = serializer.save(**({"version": instance.version + 1} if resource == "platforms" else {}))
        except IntegrityError as exc:
            if resource == "stores":
                raise ValidationError(
                    {"external_store_id": "店铺外部身份已被其他请求占用，请刷新后重新选择或复用原店铺档案。"}
                ) from exc
            raise
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="masterdata",
            action="update",
            object_type=resource,
            object_id=instance.pk,
            before_data=before,
            after_data={"code": _instance_code(instance), "status": instance.status,
                **({"warehouse_connector_state": instance.warehouse_connector_state,
                    "warehouse_connector_key": instance.warehouse_connector_key, "version": instance.version}
                   if resource == "platforms" else {})},
        )
        return success_response(serializer.data)

    @transaction.atomic
    def delete(self, request, resource, pk):
        if resource not in {"platforms", "suppliers"}:
            raise MethodNotAllowed("DELETE")
        instance = self.get_object(request, resource, pk)
        model = PlatformMaster if resource == "platforms" else SupplierMaster
        instance = model.objects.select_for_update().get(pk=instance.pk, tenant=request.user.tenant)
        # Also protect nullable/cascading references, not only PROTECT FKs.
        for relation in instance._meta.related_objects:
            if relation.related_model._base_manager.filter(**{relation.field.name: instance}).exists():
                label = "平台" if resource == "platforms" else "供应商"
                raise StateConflict(f"{label}存在关联数据，请保留档案并停用。")
        if isinstance(instance, SupplierMaster):
            # These historical records keep supplier IDs without a foreign key.
            from apps.accounts.models import ExternalUserProfile
            from apps.purchasing.models import PurchaseOrder as LegacyPurchaseOrder
            from apps.suppliers.models import SupplierPerformanceSnapshot, SupplierShipment

            legacy_references = (
                SupplierShipment.objects.filter(tenant=request.user.tenant, supplier_id=instance.pk),
                SupplierPerformanceSnapshot.objects.filter(tenant=request.user.tenant, supplier_id=instance.pk),
                LegacyPurchaseOrder.objects.filter(tenant=request.user.tenant, supplier_id=instance.pk),
                ExternalUserProfile.objects.filter(tenant=request.user.tenant, supplier_id=instance.pk),
            )
            if SupplierTask.objects.filter(tenant=request.user.tenant, supplier_id=instance.pk).exists() or any(
                references.exists() for references in legacy_references
            ):
                raise StateConflict("供应商存在关联业务数据，请保留档案并停用。")
        before = {"code": _instance_code(instance), "status": instance.status}
        try:
            instance.delete()
        except (ProtectedError, RestrictedError) as exc:
            label = "平台" if resource == "platforms" else "供应商"
            raise StateConflict(f"{label}存在关联数据，请保留档案并停用。") from exc
        write_operation_log(
            tenant=request.user.tenant, user=request.user, module="masterdata",
            action="delete", object_type=resource, object_id=pk, before_data=before,
        )
        return success_response({"id": pk, "deleted": True})


class MasterDataStatusView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "masterdata.view"
    write_permission_code = "masterdata.manage"

    def post(self, request, resource, pk):
        model, serializer_class = resource_contract(resource)
        queryset = model.objects.filter(tenant=request.user.tenant)
        instance = get_object_or_404(
            filter_master_data(request.user, queryset, self.write_permission_code, resource),
            pk=pk,
        )
        status = request.data.get("status")
        if status not in StatusChoices.values:
            raise ValidationError({"status": "Status must be active or inactive."})
        if status == StatusChoices.INACTIVE and isinstance(instance, PlatformMaster) and instance.stores.filter(
            status=StatusChoices.ACTIVE
        ).exists():
            raise StateConflict("An active store still references this platform.")
        if status == StatusChoices.INACTIVE and isinstance(instance, PlatformSiteMaster) and instance.stores.filter(
            status=StatusChoices.ACTIVE
        ).exists():
            raise StateConflict("An active store still references this platform site.")
        if status == StatusChoices.INACTIVE and isinstance(instance, SupplierMaster) and SupplierTask.objects.filter(
            tenant=request.user.tenant,
            supplier_id=instance.pk,
            status__in=["pending", "in_progress", "partial"],
        ).exists():
            raise StateConflict("An active supplier task still references this supplier.")
        before = instance.status
        instance.status = status
        instance.save(update_fields=["status", "updated_at"])
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="masterdata",
            action="status_change",
            object_type=resource,
            object_id=instance.pk,
            before_data={"status": before},
            after_data={"status": status},
        )
        return success_response(serializer_class(instance, context={"request": request}).data)
