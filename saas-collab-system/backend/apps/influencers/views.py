import csv
import hashlib
import re
from io import StringIO
from datetime import date, datetime, timedelta, timezone as datetime_timezone

from django.core import signing
from django.db import IntegrityError, models, transaction
from django.db.models import BooleanField, Case, Exists, OuterRef, Prefetch, Q, When
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import SAFE_METHODS
from rest_framework.views import APIView

from apps.audit.services import write_operation_log
from apps.accounts.models import CustomUser
from apps.common.responses import paginated_data, success_response
from apps.development.permissions import any_permission_class
from apps.masterdata.models import StatusChoices, StoreMaster, WarehouseMaster
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p2_scopes import require_all_scope, filter_master_data
from apps.tenants.models import Tenant
from .product_resolution import resolve_outreach_products
from .scopes import (require_scope, filter_queryset, filter_any_permission, validate_market, validate_relations, require_object, allowed_countries)

from .attribution import (
    build_bd_performance,
    default_performance_dates,
    parse_performance_date,
)
from .models import (
    AffiliateOrderSnapshot,
    Influencer,
    InfluencerContact,
    InfluencerPlatformAccount,
    InfluencerRestrictEvent,
    InfluencerRestriction,
    InfluencerUsernameAlias,
    OutreachTarget,
    OutreachTask,
    SampleCostShareStore,
    SampleFulfillment,
    SampleItem,
    SkuPriceSnapshot,
    StoreProductListing,
    VideoResult,
    active_influencer_restriction_subquery,
    influencer_has_active_restriction,
    is_valid_tiktok_username,
    lock_influencer_identity_change,
    normalize_tiktok_username,
)
from .serializers import (
    InfluencerSerializer,
    InfluencerPublicSerializer,
    InfluencerNicknameSerializer,
    InfluencerFormSerializer,
    InfluencerContactSerializer,
    InfluencerRestrictEventSerializer,
    OutreachTargetSerializer,
    OutreachTaskSerializer,
    OutreachTaskUpdateSerializer,
    SampleFulfillmentSerializer,
    SampleFulfillmentUpdateSerializer,
    SkuPriceSnapshotSerializer,
)
from .services import (
    create_outreach_task,
    create_sample_fulfillment,
    add_outreach_target,
    outreach_task_progress,
    reassign_sample_influencer,
    restore_outreach_task,
    restore_sample_fulfillment,
    soft_delete_outreach_target,
    soft_delete_outreach_task,
    soft_delete_sample_fulfillment,
    transition_outreach_task,
    transition_sample_fulfillment,
    set_influencer_blacklist,
    update_sample_fulfillment,
    update_outreach_task,
    update_outreach_target,
)
from .bd_config import bd_performance_settings
from .sample_nickname import allocate_sample_nickname_draft
from .archive_associations import create_related_archive, get_related_archives
from .platform_accounts import get_influencer_form, platform_account_prefetch, save_influencer_aggregate, require_influencer_nickname_access
from .verified_market import filter_display_market, with_verified_market
from .tiktok_creator_lookup import available_tiktok_lookup_stores, creator_snapshots_for_influencer, lookup_tiktok_creator
from .username_rename import apply_verified_rename


class Conflict(ValidationError):
    status_code = 409
    # Keep field details in the unified validation envelope without changing HTTP/code.
    error_code = "STATE_CONFLICT"
    default_detail = "The resource changed or the idempotency key conflicts."
    default_code = "conflict"


CanResolveInfluencerRead = any_permission_class(
    "influencers.outreach.manage",
    "influencers.fulfillment.manage",
)
RESOLVE_READ_PERMISSION_CODES = (
    "influencers.outreach.manage",
    "influencers.fulfillment.manage",
)
BLACKLIST_PERMISSION_CODES = (
    "influencers.manage",
    "influencers.fulfillment.manage",
)


def _lock_influencer_write_tenant(user):
    return Tenant.objects.select_for_update().get(pk=user.tenant_id)


def _require_resolve_read_scope(user):
    permitted = []
    for permission_code in RESOLVE_READ_PERMISSION_CODES:
        try:
            require_scope(user, permission_code)
        except PermissionDenied:
            continue
        permitted.append(permission_code)
    if permitted:
        return permitted
    raise PermissionDenied(
        "当前账号没有可用的达人选择国家范围。"
    )


def _require_blacklist_scope(user):
    for permission_code in BLACKLIST_PERMISSION_CODES:
        if not check_user_permission(user, permission_code):
            raise PermissionDenied(
                "Blacklist changes require profile and fulfillment manage permissions."
            )
        require_all_scope(user, permission_code)


def _pagination(request, max_page_size=100):
    try:
        page = int(request.query_params.get("page", 1))
        page_size = int(request.query_params.get("page_size", 20))
    except ValueError as exc:
        raise ValidationError("Pagination values must be integers.") from exc
    if page < 1 or page_size < 1 or page_size > max_page_size:
        raise ValidationError("Invalid pagination range.")
    return page, page_size


def _expected_version(request):
    raw = request.headers.get("If-Match", "").strip().strip('"')
    if not raw.isdigit():
        raise ValidationError({"If-Match": "A numeric resource version is required."})
    return int(raw)


def _optional_expected_version(request):
    return _expected_version(request) if request.headers.get("If-Match") else None


def _assert_influencer_version(request, influencer):
    expected_updated_at = _expected_influencer_updated_at(request)
    if expected_updated_at != influencer.updated_at:
        raise Conflict({"If-Match": "Influencer was changed by another request."})


def _expected_influencer_updated_at(request):
    raw_version = request.headers.get("If-Match", "").strip().strip('"')
    expected_updated_at = parse_datetime(raw_version)
    if expected_updated_at is None:
        raise ValidationError({"If-Match": "The current updated_at timestamp is required."})
    return expected_updated_at


def _advance_influencer_version(influencer):
    updated_at = timezone.now()
    models.QuerySet.update(
        Influencer.objects.filter(pk=influencer.pk, tenant_id=influencer.tenant_id),
        updated_at=updated_at,
    )
    influencer.updated_at = updated_at


def _query_bool(value, *, field):
    normalized = str(value or "").strip().lower()
    if normalized in {"1", "true", "yes"}:
        return True
    if normalized in {"0", "false", "no"}:
        return False
    raise ValidationError({field: "Expected true or false."})


def _aggregate_form_requested(request):
    if request.method not in SAFE_METHODS and not isinstance(request.data, dict):
        raise ValidationError("Expected an influencer object.")
    return _query_bool(request.query_params.get("include_form", "false"), field="include_form") or (
        request.method not in SAFE_METHODS and bool({"platform_accounts", "nickname_id", "account_nickname"}.intersection(request.data))
    )


def _nickname_read_requested(request, *, cache=None):
    requested = _query_bool(request.query_params.get("include_nickname_id", "false"), field="include_nickname_id")
    if requested:
        require_influencer_nickname_access(request.user, cache=cache)
    return requested


def _with_open_sample_statuses(queryset, *, tenant, user=None, permission_code="influencers.fulfillment.view", permission_codes=None):
    """Annotate candidate profiles without leaking or scanning other tenants."""
    direct_samples = SampleFulfillment.objects.filter(
        tenant=tenant,
        is_deleted=False,
        influencer_id=OuterRef("pk"),
    )
    tiktok_identity_samples = SampleFulfillment.objects.filter(
        tenant=tenant,
        is_deleted=False,
        influencer__platform__iexact="TikTok",
        influencer__handle__iexact=OuterRef("handle"),
    )

    if user is not None:
        if permission_codes is not None:
            direct_samples = filter_any_permission(user, direct_samples, permission_codes)
            tiktok_identity_samples = filter_any_permission(user, tiktok_identity_samples, permission_codes)
        else:
            direct_samples = filter_queryset(user, direct_samples, permission_code)
            tiktok_identity_samples = filter_queryset(user, tiktok_identity_samples, permission_code)

    def status_exists(status):
        return Case(
            When(
                Q(platform__iexact="TikTok") & ~Q(handle=""),
                then=Exists(tiktok_identity_samples.filter(status=status)),
            ),
            default=Exists(direct_samples.filter(status=status)),
            output_field=BooleanField(),
        )

    return queryset.annotate(
        has_pending_sample=status_exists(SampleFulfillment.Status.PENDING),
        has_shipped_sample=status_exists(SampleFulfillment.Status.SHIPPED),
        has_overdue_sample=status_exists(SampleFulfillment.Status.OVERDUE),
    )


def _open_sample_statuses(influencer):
    return [
        status
        for status, attribute in (
            (SampleFulfillment.Status.PENDING, "has_pending_sample"),
            (SampleFulfillment.Status.SHIPPED, "has_shipped_sample"),
            (SampleFulfillment.Status.OVERDUE, "has_overdue_sample"),
        )
        if bool(getattr(influencer, attribute, False))
    ]


def _influencer_candidates(queryset, *, limit, include_handle=False):
    rows = []
    seen = set()
    for influencer in queryset.select_related("profile").order_by(
        "-is_blacklisted", "id"
    ).iterator(chunk_size=max(100, int(limit))):
        handle = str(influencer.handle or "").strip().lstrip("@").strip()
        key = (
            f"tiktok:{normalize_tiktok_username(handle)}"
            if str(influencer.platform or "").lower() == "tiktok" and handle
            else f"id:{influencer.pk}"
        )
        if key in seen:
            continue
        seen.add(key)
        profile = getattr(influencer, "profile", None)
        row = {
            "id": influencer.id, "code": influencer.code, "name": influencer.name,
            "display_name": getattr(profile, "display_name", "") or influencer.name,
            "platform": influencer.platform, "status": influencer.status,
            "is_blacklisted": bool(influencer.is_blacklisted),
            "open_sample_statuses": _open_sample_statuses(influencer),
        }
        if include_handle:
            row["handle"] = handle
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _resolve_existing_influencer(*, tenant, account, blacklist_subquery):
    """Find one tenant-scoped TikTok profile using normalized account text."""
    direct_blacklist_subquery = InfluencerRestriction.objects.filter(
        tenant=tenant,
        influencer_id=OuterRef("pk"),
        is_blacklisted=True,
    )
    candidates = list(
        Influencer.objects.select_for_update()
        .filter(
            tenant=tenant,
            platform__iexact="TikTok",
            handle__iexact=account,
        )
        .annotate(
            is_blacklisted=Exists(blacklist_subquery),
            direct_is_blacklisted=Exists(direct_blacklist_subquery),
        )
        .order_by("-direct_is_blacklisted", "-is_blacklisted", "id")
    )
    return candidates[0] if candidates else None


class ScopedInfluencerView(APIView):
    def scoped_object(self, request, klass, *args, **kwargs):
        queryset = klass._default_manager.all() if hasattr(klass, "_default_manager") else klass.all()
        code = self.read_permission_code if request.method in SAFE_METHODS else self.write_permission_code
        obj = get_object_or_404(filter_queryset(request.user, queryset, code), *args, **kwargs)
        if isinstance(obj, Influencer) and obj.is_deleted and request.method not in SAFE_METHODS:
            raise ValidationError({'is_deleted': '该档案已删除，请先恢复档案。'})
        return obj


class InfluencerCollectionView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def get(self, request):
        return self._list(request)

    def _list(self, request, contact_result_ids=None):
        permission_cache = getattr(request, "_permission_resolution_cache", None)
        require_scope(request.user, self.read_permission_code, cache=permission_cache)
        include_nickname_id = _nickname_read_requested(request, cache=permission_cache)
        blacklist_subquery = active_influencer_restriction_subquery(request.user.tenant)
        # Collection rows do not need contacts or audit history. Loading those
        # relations for every page made the 24k-profile library exceed the UI timeout.
        queryset = Influencer.objects.filter(tenant=request.user.tenant).select_related(
            "profile"
        ).annotate(_is_blacklisted=Exists(blacklist_subquery)).prefetch_related(
            platform_account_prefetch(request.user.tenant_id, active_only=True, summaries_only=True),
        )
        search = request.query_params.get("search", "").strip()
        status = request.query_params.get("status", "").strip()
        deleted_only = _query_bool(request.query_params.get('deleted_only', 'false'), field='deleted_only')
        queryset = queryset.filter(is_deleted=deleted_only)
        if contact_result_ids is not None:
            queryset = queryset.filter(pk__in=contact_result_ids)
        if search:
            search_filter = (
                Q(code__icontains=search)
                | Q(name__icontains=search)
                | Q(profile__tenant=request.user.tenant, profile__display_name__icontains=search)
                | Q(profile__tenant=request.user.tenant, profile__external_influencer_id__icontains=search)
                | Q(profile__tenant=request.user.tenant, profile__profile_notes__icontains=search)
            )
            if include_nickname_id:
                search_filter |= Q(handle__icontains=search)
                search_filter |= Q(pk__in=InfluencerUsernameAlias.objects.filter(
                    tenant_id=request.user.tenant_id, username=normalize_tiktok_username(search),
                ).values("influencer_id"))
                search_filter |= Q(pk__in=InfluencerPlatformAccount.objects.filter(
                    tenant_id=request.user.tenant_id, is_active=True, handle__icontains=search,
                ).values("influencer_id"))
                if not _query_bool(request.query_params.get("deleted_only", "false"), field="deleted_only"):
                    from .models import InfluenceArchiveMembership

                    # Keep the soft-delete boundary on deployments with single-archive deletion.
                    live_archive = Q(is_deleted=False) if hasattr(Influencer, "is_deleted") else Q()
                    direct_hits = filter_queryset(
                        request.user, queryset.filter(search_filter & live_archive), self.read_permission_code,
                        cache=permission_cache,
                    ).order_by().values("pk")
                    memberships = InfluenceArchiveMembership.objects.filter(
                        tenant_id=request.user.tenant_id, group__tenant_id=request.user.tenant_id,
                    ).order_by()
                    group_ids = memberships.filter(influencer_id__in=direct_hits).values("group_id")
                    related_ids = memberships.filter(group_id__in=group_ids).values("influencer_id")
                    search_filter |= Q(pk__in=related_ids) & live_archive
            queryset = queryset.filter(search_filter)
        profile_notes = request.query_params.get("profile_notes", "").strip()
        if profile_notes:
            queryset = queryset.filter(
                profile__tenant=request.user.tenant, profile__profile_notes__icontains=profile_notes,
            )
        if status:
            queryset = queryset.filter(status=status)
        platform = request.query_params.get("platform", "").strip()
        if platform:
            active_accounts = InfluencerPlatformAccount.objects.filter(
                tenant_id=request.user.tenant_id, influencer_id=OuterRef("pk"),
                platform=platform.lower(), is_active=True,
            )
            queryset = queryset.annotate(_has_platform_account=Exists(active_accounts)).filter(
                Q(platform__iexact=platform) | Q(_has_platform_account=True),
            )
        cooperation_status = request.query_params.get("cooperation_status", "").strip()
        if cooperation_status:
            queryset = queryset.filter(cooperation_status=cooperation_status)
        queryset = with_verified_market(queryset, viewer=request.user if include_nickname_id else None)
        market = request.query_params.get("market", "").strip()
        if market:
            queryset = filter_display_market(queryset, market, request.user.tenant_id)
        for field in ("level", "tier"):
            value = request.query_params.get(field, "").strip()
            if value:
                queryset = queryset.filter(**{f"profile__tenant": request.user.tenant, f"profile__{field}__iexact": value})
        is_blacklisted = request.query_params.get("is_blacklisted", "").strip()
        if is_blacklisted:
            queryset = queryset.filter(_is_blacklisted=_query_bool(is_blacklisted, field="is_blacklisted"))
        ordering = request.query_params.get("ordering", "-updated_at").strip() or "-updated_at"
        allowed_ordering = {
            "updated_at", "-updated_at", "follower_count", "-follower_count", "name", "-name",
            "profile__display_name", "-profile__display_name", "profile__level", "-profile__level",
            "profile__tier", "-profile__tier", "profile__market", "-profile__market",
            "profile__average_video_views", "-profile__average_video_views",
            "profile__historical_gmv", "-profile__historical_gmv",
        }
        if ordering not in allowed_ordering:
            raise ValidationError({"ordering": "Unsupported ordering field."})
        use_snapshot = include_nickname_id and request.query_params.get("gmv_snapshot") == "true"
        if use_snapshot:
            from .archive_gmv import can_read_gmv, with_archive_gmv
            use_snapshot = can_read_gmv(request.user)
            if use_snapshot:
                queryset = with_archive_gmv(queryset)
        if use_snapshot and ordering.lstrip("-") == "profile__historical_gmv":
            from django.db.models import F as SortField
            # Never compare legacy dollar values directly against a CNY net amount.
            net = SortField("_net_gmv")
            direction = net.desc if ordering.startswith("-") else net.asc
            queryset = queryset.order_by(direction(nulls_last=True), ordering, "-id")
        else:
            queryset = queryset.order_by(ordering, "-id")
        queryset = filter_queryset(request.user, queryset, self.read_permission_code, cache=permission_cache)
        page, page_size = _pagination(request, max_page_size=200)
        serializer = InfluencerNicknameSerializer if include_nickname_id else InfluencerPublicSerializer
        page_query, page_serializer = queryset, serializer
        if ordering.lstrip("-").startswith("profile__"):
            # Keep profile JSON and display-only subqueries out of the full filesort.
            # Both queries retain the same scope, filters and deterministic tie-breaker.
            page_query = queryset.values_list("pk", flat=True)

            def page_serializer(page_ids, **kwargs):
                return serializer(queryset.filter(pk__in=list(page_ids)), **kwargs)

        data = paginated_data(
            request,
            page_query,
            page_serializer,
            page=page,
            page_size=page_size,
            serializer_context={"request": request, "include_relations": False},
        )
        if include_nickname_id:
            from .archive_facts import enrich_archives
            enrich_archives(request.user, data["results"])
        return success_response(data)

    @transaction.atomic
    def post(self, request):
        require_scope(request.user, self.write_permission_code)
        if _aggregate_form_requested(request):
            instance = save_influencer_aggregate(user=request.user, payload=request.data)
            return success_response(InfluencerFormSerializer(instance, context={"request": request}).data, status=201)
        _lock_influencer_write_tenant(request.user)
        serializer = InfluencerSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        validate_market(request.user, request.data, self.write_permission_code)
        instance = serializer.save(tenant=request.user.tenant)
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="influencers",
            action="create",
            object_type="influencer",
            object_id=instance.pk,
            after_data={"code": instance.code, "status": instance.status},
        )
        return success_response(InfluencerPublicSerializer(instance).data, status=201)


class InfluencerContactSearchView(InfluencerCollectionView):
    """Private exact contact lookup; reuses the scoped and redacted collection."""
    http_method_names = ["post", "options"]
    method_action_overrides = {"POST": "read"}
    # POST transports the private contact value in its body but performs only a view operation.
    write_permission_code = "influencers.view"

    def post(self, request):
        from .models import InfluenceArchiveMembership, InfluencerContact

        require_scope(request.user, self.read_permission_code)
        from django.db import connection
        from django.db.models import Case, CharField, F, Q, Value, When
        from django.db.models.functions import Collate, Lower, Replace, Substr, Trim

        if not isinstance(request.data, dict):
            raise ValidationError({"contact": "Invalid contact search."})
        allowed_query_keys = {
            "search", "profile_notes", "status", "deleted_only", "platform", "cooperation_status",
            "level", "market", "tier", "is_blacklisted", "ordering", "page", "page_size",
            "include_nickname_id", "gmv_snapshot",
        }
        if set(request.query_params.keys()) - allowed_query_keys:
            raise ValidationError({"query": "Unsupported query parameter."})
        channel = request.data.get("channel")
        value = request.data.get("value", "")
        allowed = {"email", "phone", "whatsapp", "wechat", "telegram", "tiktok", "instagram", "messenger", "line", "viber", "other"}
        if not isinstance(channel, str) or channel not in allowed or not isinstance(value, str) or len(value) > 240:
            raise ValidationError({"contact": "Invalid contact search."})
        value = value.strip()
        owners = filter_queryset(request.user, Influencer.objects.filter(
            tenant=request.user.tenant, is_deleted=False,
        ), self.read_permission_code).values("pk")
        contacts = InfluencerContact.objects.filter(
            tenant_id=request.user.tenant_id, influencer_id__in=owners,
            is_active=True, channel=channel,
        ).annotate(_trimmed_contact=Trim("value")).exclude(_trimmed_contact="")
        binary_collation = {"mysql": "utf8mb4_bin", "sqlite": "BINARY", "postgresql": "C"}.get(connection.vendor)
        if binary_collation is None:
            raise ValidationError({"contact": "Unsupported contact search database."})

        def exact_normalized_match(queryset, stored_expression, requested_value):
            requested_expression = Lower(Trim(Value(requested_value)))
            return queryset.annotate(
                _contact_normalized=Collate(stored_expression, binary_collation),
                _query_normalized=Collate(requested_expression, binary_collation),
            ).filter(_contact_normalized=F("_query_normalized"))

        if value:
            if channel == "email":
                contacts = exact_normalized_match(contacts, Lower(Trim("value")), value)
            elif channel in {"phone", "whatsapp", "viber"} and all(ch.isascii() and (ch.isdigit() or ch in "+-(). /") for ch in value):
                digits = "".join(ch for ch in value if ch.isascii() and ch.isdigit())
                if not digits:
                    raise ValidationError({"contact": "Invalid contact search."})
                canonical = Trim("value")
                for char in ("+", " ", "-", "(", ")", ".", "/"):
                    canonical = Replace(canonical, Value(char), Value(""))
                contacts = contacts.annotate(
                    _canonical_phone=Collate(canonical, binary_collation),
                    _query_phone=Collate(Value(digits), binary_collation),
                ).filter(_canonical_phone=F("_query_phone"))
            else:
                canonical_handle = Case(
                    When(value__startswith="@", then=Substr("value", 2)),
                    default="value", output_field=CharField(),
                )
                contacts = exact_normalized_match(contacts, Lower(Trim(canonical_handle)), value.lstrip("@"))
        contact_owner_ids = contacts.values("influencer_id")
        shared_member_ids = InfluenceArchiveMembership.objects.filter(
            tenant_id=request.user.tenant_id, influencer_id__in=contact_owner_ids,
            influencer__tenant_id=request.user.tenant_id, group__tenant_id=request.user.tenant_id,
            group__memberships__tenant_id=request.user.tenant_id,
            group__memberships__influencer__tenant_id=request.user.tenant_id,
        ).values("group__memberships__influencer_id")
        result_queryset = Influencer.objects.filter(tenant=request.user.tenant).filter(
            Q(pk__in=contact_owner_ids) | Q(pk__in=shared_member_ids),
        )
        visible_results = filter_queryset(request.user, result_queryset, self.read_permission_code).values("pk")
        return self._list(request, contact_result_ids=visible_results)


class InfluencerRelatedArchivesView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def get(self, request, pk):
        data = get_related_archives(user=request.user, influencer_id=pk)
        data["results"] = data.pop("related_archives")
        return success_response(data)

    @transaction.atomic
    def post(self, request, pk):
        if not isinstance(request.data, dict) or set(request.data) != {"archive"}:
            raise ValidationError({"archive": "Supply only a new full archive object."})
        instance = create_related_archive(
            user=request.user, source_id=pk, archive=request.data["archive"],
            expected_updated_at=request.headers.get("If-Match"),
        )
        return success_response(InfluencerFormSerializer(instance, context={"request": request}).data, status=201)


class CreatorMarketSalesView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def creator(self, request, pk):
        for code in (self.read_permission_code, "influencers.outreach.view", "influencers.fulfillment.view"):
            if not check_user_permission(request.user, code):
                raise PermissionDenied()
            require_scope(request.user, code)
        rows = filter_queryset(request.user, Influencer.objects.filter(is_deleted=False), self.read_permission_code)
        if request.method == "PATCH":
            rows = rows.select_for_update()
        return self.scoped_object(request, rows, pk=pk)

    def get(self, request, pk):
        from .market_sales import market_sales
        return success_response(market_sales(request.user, self.creator(request, pk), request.query_params))

    @transaction.atomic
    def patch(self, request, pk):
        from .market_sales import save_style
        return success_response(save_style(request.user, self.creator(request, pk), request.data))


class InfluencerDetailView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def get_permissions(self):
        if self.request.method == "GET" and _aggregate_form_requested(self.request):
            self.read_permission_code = self.write_permission_code
        return super().get_permissions()

    def get_object(self, request, pk, *, include_relations=True, verified_market=False, display_counts=False):
        queryset = Influencer.objects.select_related("profile").prefetch_related(
            platform_account_prefetch(request.user.tenant_id, active_only=True, summaries_only=True),
        )
        if include_relations:
            queryset = queryset.prefetch_related("contacts", "restrict_events__actor")
        if verified_market:
            queryset = with_verified_market(queryset, viewer=request.user if display_counts else None)
            if display_counts and request.query_params.get("gmv_snapshot") == "true":
                from .archive_gmv import can_read_gmv, with_archive_gmv
                if can_read_gmv(request.user):
                    queryset = with_archive_gmv(queryset)
        return self.scoped_object(request, queryset, pk=pk, tenant=request.user.tenant)

    def get(self, request, pk):
        if _aggregate_form_requested(request):
            instance = get_influencer_form(user=request.user, influencer_id=pk)
            return success_response(InfluencerFormSerializer(instance, context={"request": request}).data)
        require_scope(request.user, self.read_permission_code)
        include_nickname_id = _nickname_read_requested(request)
        include_relations = _query_bool(
            request.query_params.get("include_relations", "true"),
            field="include_relations",
        )
        instance = self.get_object(request, pk, include_relations=include_relations, verified_market=True,
                                   display_counts=include_nickname_id)
        serializer_class = InfluencerNicknameSerializer if include_nickname_id else InfluencerPublicSerializer
        data = serializer_class(
            instance,
            context={"request": request, "include_relations": include_relations},
        ).data
        if include_nickname_id:
            from .archive_facts import enrich_archives
            enrich_archives(request.user, [data])
        return success_response(data)

    @transaction.atomic
    def patch(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        if _aggregate_form_requested(request):
            instance = save_influencer_aggregate(
                user=request.user, payload=request.data, influencer_id=pk,
                expected_updated_at=request.headers.get("If-Match"),
            )
            return success_response(InfluencerFormSerializer(instance, context={"request": request}).data)
        _lock_influencer_write_tenant(request.user)
        writes_identity = bool({"handle", "platform"}.intersection(request.data))
        queryset = Influencer.objects if writes_identity else Influencer.objects.select_for_update()
        instance = self.scoped_object(request, queryset, pk=pk, tenant=request.user.tenant)
        profile_data = request.data.get("profile")
        if isinstance(profile_data, dict) and "display_name" in profile_data and InfluencerPlatformAccount.objects.filter(
            tenant_id=request.user.tenant_id, influencer_id=instance.pk,
            platform=str(instance.platform or "").strip().lower(),
        ).exists():
            instance = save_influencer_aggregate(
                user=request.user, payload=request.data, influencer_id=pk,
                expected_updated_at=request.headers.get("If-Match"),
            )
            return success_response(InfluencerPublicSerializer(instance).data)
        before = {"code": instance.code, "status": instance.status}
        serializer = InfluencerSerializer(instance, data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        if writes_identity:
            instance = lock_influencer_identity_change(
                instance,
                platform=serializer.validated_data.get("platform", instance.platform),
                handle=serializer.validated_data.get("handle", instance.handle),
            )
            serializer = InfluencerSerializer(
                instance,
                data=request.data,
                partial=True,
                context={"request": request},
            )
            serializer.is_valid(raise_exception=True)
        _assert_influencer_version(request, instance)
        validate_market(request.user, request.data, self.write_permission_code, instance=instance)
        instance = serializer.save()
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="influencers",
            action="update",
            object_type="influencer",
            object_id=instance.pk,
            before_data=before,
            after_data={"code": instance.code, "status": instance.status},
        )
        return success_response(InfluencerPublicSerializer(instance).data)


class InfluencerArchiveDeletionView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = 'influencers.view'
    write_permission_code = 'influencers.manage'

    def delete(self, request, pk):
        from .archive_deletion import change_archive_deletion
        obj = change_archive_deletion(user=request.user, influencer_id=pk, version=request.headers.get('If-Match'))
        return success_response({'id': obj.pk, 'is_deleted': obj.is_deleted, 'updated_at': obj.updated_at.isoformat()})

    def post(self, request, pk):
        from .archive_deletion import change_archive_deletion
        obj = change_archive_deletion(user=request.user, influencer_id=pk, version=request.headers.get('If-Match'), restore=True)
        return success_response({'id': obj.pk, 'is_deleted': obj.is_deleted, 'updated_at': obj.updated_at.isoformat()})


class TikTokCreatorLookupView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def get(self, request, pk):
        require_all_scope(request.user, self.read_permission_code)
        self.scoped_object(request, Influencer, pk=pk, tenant=request.user.tenant)
        return success_response({
            "snapshots": creator_snapshots_for_influencer(
                tenant_id=request.user.tenant_id, influencer_id=pk,
            ),
            "stores": available_tiktok_lookup_stores(request.user),
        })

    def post(self, request, pk):
        require_all_scope(request.user, self.write_permission_code)
        if isinstance(request.data, dict) and set(request.data) == {"rename_token"}:
            return success_response(apply_verified_rename(
                user=request.user, influencer_id=pk, token=request.data["rename_token"],
            ))
        if not isinstance(request.data, dict) or set(request.data) != {"store_id"}:
            raise ValidationError({"store_id": "请选择一个已授权的试点店铺。"})
        store_id = request.data["store_id"]
        if type(store_id) is not int or store_id < 1:
            raise ValidationError({"store_id": "必须是有效的店铺 ID。"})
        return success_response(lookup_tiktok_creator(
            actor=request.user, influencer_id=pk, store_id=store_id,
        ))


class InfluencerStatusView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    @transaction.atomic
    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        _lock_influencer_write_tenant(request.user)
        instance = self.scoped_object(request, Influencer.objects.select_for_update(), pk=pk, tenant=request.user.tenant)
        _assert_influencer_version(request, instance)
        status = request.data.get("status")
        if status not in Influencer.Status.values:
            raise ValidationError({"status": "Status must be active or inactive."})
        before = instance.status
        instance.status = status
        instance.save(update_fields=["status", "updated_at"])
        write_operation_log(
            tenant=request.user.tenant,
            user=request.user,
            module="influencers",
            action="status_change",
            object_type="influencer",
            object_id=instance.pk,
            before_data={"status": before},
            after_data={"status": status},
        )
        return success_response(InfluencerPublicSerializer(instance).data)


class InfluencerContactsView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"
    write_permission_code = "influencers.manage"

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        influencer = self.scoped_object(request, Influencer, pk=pk, tenant=request.user.tenant)
        from .shared_contacts import read_shared_contacts
        rows, _ = read_shared_contacts(user=request.user, influencer=influencer, permission_code=self.read_permission_code)
        return success_response(InfluencerContactSerializer(rows, many=True).data)

    @transaction.atomic
    def patch(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        _lock_influencer_write_tenant(request.user)
        influencer = self.scoped_object(request, Influencer.objects.select_for_update(), pk=pk, tenant=request.user.tenant)
        _assert_influencer_version(request, influencer)
        payload = request.data.get("contacts")
        if not isinstance(payload, list):
            raise ValidationError({"contacts": "Must be a list."})
        instance = save_influencer_aggregate(
            user=request.user, payload={"contacts": payload}, influencer_id=pk,
            expected_updated_at=request.headers.get("If-Match"),
        )
        return success_response(InfluencerContactSerializer(instance._form_contacts, many=True).data)


class InfluencerBlacklistView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    write_permission_code = "influencers.manage"

    def post(self, request, pk):
        _require_blacklist_scope(request.user)
        influencer = self.scoped_object(request, Influencer, pk=pk, tenant=request.user.tenant)
        blacklisted = request.data.get("is_blacklisted", request.data.get("blacklisted", True))
        if not isinstance(blacklisted, bool):
            raise ValidationError({"is_blacklisted": "Expected a JSON boolean."})
        reason = str(request.data.get("reason", "")).strip()
        restriction, event = set_influencer_blacklist(
            user=request.user, influencer=influencer, blacklisted=blacklisted, reason=reason
        )
        return success_response({"is_blacklisted": restriction.is_blacklisted, "event": InfluencerRestrictEventSerializer(event).data})


class InfluencerBlacklistHistoryView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.view"

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        influencer = self.scoped_object(request, Influencer, pk=pk, tenant=request.user.tenant)
        rows = influencer.restrict_events.filter(tenant=request.user.tenant).select_related("actor").order_by("-occurred_at", "-id")[:100]
        return success_response(InfluencerRestrictEventSerializer(rows, many=True).data)


_SAMPLE_LINK_SALT = "influencers.empty-market.sample-create"


def _sample_link_claim(user, store, creator, request_key):
    # This capability only links an exact account to one authorized sample.
    if not store or not creator or not request_key:
        return None
    if (store.tenant_id != user.tenant_id or creator.tenant_id != user.tenant_id
            or store.status != StatusChoices.ACTIVE or getattr(creator, "is_deleted", False)
            or creator.status != Influencer.Status.ACTIVE or creator.platform.lower() != "tiktok"):
        return None
    profile = getattr(creator, "profile", None)
    if profile and (profile.tenant_id != user.tenant_id or (profile.market or "").strip()):
        return None
    identity = creator.handle or creator.name
    if not identity or influencer_has_active_restriction(creator):
        return None
    return [user.tenant_id, user.pk, store.pk, creator.pk, identity, request_key]


class InfluencerResolveView(ScopedInfluencerView):
    """Resolve creator accounts without exposing cross-tenant profile data."""

    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.manage"
    write_permission_code = "influencers.fulfillment.manage"

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [CanResolveInfluencerRead()]
        return super().get_permissions()

    def get(self, request):
        permission_codes = _require_resolve_read_scope(request.user)
        if "duplicate_influencer" in request.query_params:
            from .models import influencer_identity_queryset
            raw_id = str(request.query_params.get("duplicate_influencer", ""))
            if not raw_id.isascii() or not raw_id.isdecimal() or raw_id.startswith("0") or len(raw_id) > 19 or int(raw_id) > 9223372036854775807:
                raise ValidationError({"duplicate_influencer": "Expected a positive resource ID."})
            visible = filter_any_permission(request.user, Influencer.objects.filter(
                tenant=request.user.tenant, is_deleted=False), permission_codes)
            influencer = get_object_or_404(visible, pk=int(raw_id))
            identities = filter_any_permission(request.user, influencer_identity_queryset(influencer), permission_codes)
            records = filter_any_permission(request.user, SampleFulfillment.objects.filter(
                tenant=request.user.tenant, influencer_id__in=identities.values("pk"), is_deleted=False,
                status__in=("pending", "shipped", "delivered", "overdue", "blacklisted")), permission_codes)
            return success_response({"records": list(records.order_by("-created_at", "-pk").values("fulfillment_no", "status")[:3])})
        raw_query = str(
            request.query_params.get("q")
            or request.query_params.get("search")
            or request.query_params.get("handle")
            or request.query_params.get("code")
            or request.query_params.get("name")
            or ""
        ).strip()
        query = normalize_tiktok_username(raw_query)
        blacklist_subquery = active_influencer_restriction_subquery(request.user.tenant)
        queryset = _with_open_sample_statuses(Influencer.objects.filter(
            tenant=request.user.tenant,
            platform__iexact="TikTok",
            status=Influencer.Status.ACTIVE,
        ).annotate(is_blacklisted=Exists(blacklist_subquery)), tenant=request.user.tenant, user=request.user, permission_codes=permission_codes)
        if not raw_query:
            queryset = queryset.none()
        else:
            identity_filter = Q(name__iexact=raw_query) | Q(profile__display_name__iexact=raw_query)
            if raw_query.isdigit():
                identity_filter |= Q(pk=int(raw_query))
            if query and is_valid_tiktok_username(query):
                identity_filter |= Q(handle__iexact=query)
            queryset = queryset.filter(identity_filter).distinct()
        queryset = filter_any_permission(request.user, queryset, permission_codes)
        rows = _influencer_candidates(queryset, limit=20, include_handle=True)
        return success_response({"query": query, "candidates": rows, "results": rows})

    @transaction.atomic
    def post(self, request):
        """Resolve an account or create a minimal nickname-only profile for sampling."""
        require_scope(request.user, self.write_permission_code)
        _lock_influencer_write_tenant(request.user)
        scope_store = None
        store_id = request.data.get("store_id")
        # Keep sampling drafts visible to country-scoped colleagues even when
        # the creator has all-scope access. Never trust an unchecked store ID.
        if store_id not in (None, "") or allowed_countries(request.user, self.write_permission_code) is not None:
            if not str(store_id or "").isdigit():
                raise ValidationError({"store_id": "请先选择已授权店铺，再创建达人昵称。"})
            scope_store = self.scoped_object(request, StoreMaster, pk=int(store_id))
        nickname = " ".join(str(request.data.get("nickname") or "").split())
        request_key = str(request.data.get("request_key") or "").strip()
        account = normalize_tiktok_username(
            request.data.get("handle") or request.data.get("account") or ""
        )
        if nickname and len(nickname) > 120:
            raise ValidationError({"nickname": "达人昵称不能超过 120 个字符。"})
        if len(request_key) > 160:
            raise ValidationError({"request_key": "请求标识不能超过 160 个字符。"})
        if not nickname and (not account or not is_valid_tiktok_username(account)):
            raise ValidationError({
                "handle": "TikTok username may contain only letters, numbers, periods, and underscores.",
            })

        blacklist_subquery = active_influencer_restriction_subquery(request.user.tenant)
        influencer = None
        created = False
        if nickname:
            if (nickname.isascii() and nickname.isdecimal() and len(nickname) <= 19
                    and 0 < int(nickname) <= 2**63 - 1
                    and Influencer.objects.filter(tenant=request.user.tenant, pk=int(nickname)).exists()):
                raise ValidationError({"nickname": "该数字是系统达人档案 ID，请搜索并选择已有档案。"})
            identity_filter = Q(name__iexact=nickname) | Q(profile__display_name__iexact=nickname)
            nickname_as_account = normalize_tiktok_username(nickname)
            if is_valid_tiktok_username(nickname_as_account):
                identity_filter |= Q(handle__iexact=nickname_as_account)
            exact_matches = list(
                Influencer.objects.filter(
                    tenant=request.user.tenant,
                    platform__iexact="TikTok",
                    status=Influencer.Status.ACTIVE,
                )
                .filter(identity_filter)
                .annotate(is_blacklisted=Exists(blacklist_subquery))
                .order_by("-is_blacklisted", "id")[:2]
            )
            blacklisted_match = next((item for item in exact_matches if item.is_blacklisted), None)
            if len(exact_matches) > 1 and blacklisted_match is None:
                raise ValidationError({"nickname": "匹配到多个同名达人，请从下拉列表选择已有档案，不要重复创建。"})
            if blacklisted_match is not None or len(exact_matches) == 1:
                influencer = blacklisted_match or exact_matches[0]

            if influencer is None:
                if Influencer.objects.filter(
                    identity_filter, tenant=request.user.tenant, platform__iexact="TikTok",
                    status=Influencer.Status.INACTIVE, **({"is_deleted": False} if hasattr(Influencer, "is_deleted") else {}),
                ).exists():
                    raise ValidationError({"nickname": "已有同名停用档案，请先核对原档案，不能重复创建。"})
                influencer, created = allocate_sample_nickname_draft(
                    user=request.user, nickname=nickname, request_key=request_key,
                )
        else:
            influencer = _resolve_existing_influencer(
                tenant=request.user.tenant,
                account=account,
                blacklist_subquery=blacklist_subquery,
            )
            if influencer is None:
                digest = hashlib.sha256(
                    f"{request.user.tenant_id}:{account}".encode("utf-8")
                ).hexdigest()[:20]
                base_code = f"tk-{digest}"
                for suffix in range(100):
                    code = base_code if suffix == 0 else f"{base_code[:72]}-{suffix}"
                    try:
                        with transaction.atomic():
                            candidate, candidate_created = Influencer.objects.get_or_create(
                                tenant=request.user.tenant,
                                code=code,
                                defaults={
                                    "name": account,
                                    "handle": account,
                                    "platform": "TikTok",
                                    "status": Influencer.Status.ACTIVE,
                                },
                            )
                    except IntegrityError:
                        continue
                    candidate_values = normalize_tiktok_username(candidate.handle)
                    if candidate_created or (
                        candidate.platform.lower() == "tiktok" and candidate_values == account
                    ):
                        influencer, created = candidate, candidate_created
                        break
                else:
                    raise ValidationError({"handle": "Unable to allocate a tenant-scoped influencer profile."})

        if scope_store is not None:
            if created:
                from .models import InfluencerProfile
                InfluencerProfile.objects.create(tenant=request.user.tenant, influencer=influencer, market=scope_store.country_code)
            elif allowed_countries(request.user, self.write_permission_code) is not None:
                if nickname and allowed_countries(request.user, self.write_permission_code) is not None:
                    claim = _sample_link_claim(request.user, scope_store, influencer, request_key)
                    if (claim and len(exact_matches) == 1 and
                            normalize_tiktok_username(nickname) == normalize_tiktok_username(claim[4])):
                        return success_response({
                            "id": influencer.pk, "name": nickname, "platform": "TikTok",
                            "created": False, "is_blacklisted": False,
                            "sample_link": signing.dumps(claim, salt=_SAMPLE_LINK_SALT),
                        })
                require_object(request.user, influencer, self.write_permission_code)
        if created:
            write_operation_log(
                tenant=request.user.tenant,
                user=request.user,
                module="influencers",
                action="create_from_fulfillment",
                object_type="influencer",
                object_id=influencer.pk,
                after_data={
                    "code": influencer.code,
                    "name": influencer.name,
                    "handle": influencer.handle,
                    "platform": influencer.platform,
                },
            )

        is_blacklisted = influencer_has_active_restriction(influencer)
        resolved_influencer = _with_open_sample_statuses(
            Influencer.objects.filter(pk=influencer.pk, tenant=request.user.tenant),
            tenant=request.user.tenant, user=request.user, permission_code=self.write_permission_code,
        ).get()
        payload = {
            "id": influencer.id,
            "code": influencer.code,
            "name": influencer.name,
            "handle": influencer.handle,
            "platform": influencer.platform,
            "status": influencer.status,
            "is_blacklisted": is_blacklisted,
            "open_sample_statuses": _open_sample_statuses(resolved_influencer),
            "created": created,
        }
        return success_response(payload, status=201 if created else 200)


class OutreachTaskCollectionView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        if _query_bool(request.query_params.get("priority_only", "false"), field="priority_only"):
            tasks = filter_queryset(request.user, OutreachTask.objects.filter(
                tenant=request.user.tenant, is_deleted=False, priority__in=["urgent", "high"],
            ).exclude(status__in=["completed", "cancelled"]), self.read_permission_code)
            fields = ("id", "task_no", "task_name", "priority", "status")
            return success_response({"priority_tasks": {
                priority: list(tasks.filter(priority=priority).order_by("-created_at", "-id").values(*fields)[:100])
                for priority in ("urgent", "high")
            }})
        if _query_bool(request.query_params.get("recent_requirements", "false"), field="recent_requirements"):
            visible_tasks = filter_queryset(
                request.user,
                OutreachTask.objects.filter(
                    tenant=request.user.tenant, is_deleted=False, dispatch_time__isnull=False,
                ),
                self.read_permission_code,
            )
            ordered = visible_tasks.order_by("-dispatch_time", "-id")
            recent = ordered.exclude(dispatch_requirements="").values(
                "id", "task_no", "task_name", "priority", "status", "dispatch_requirements", "dispatch_time",
            )[:3]
            priority_tasks = {
                priority: list(ordered.filter(priority=priority).values("id", "task_no", "task_name")[:3])
                for priority in ("urgent", "high")
            }
            return success_response({"results": list(recent), "priority_tasks": priority_tasks})
        active_samples = Prefetch(
            "sample_fulfillments",
            queryset=filter_queryset(request.user, SampleFulfillment.objects.filter(
                tenant=request.user.tenant,
                is_deleted=False,
            ), self.read_permission_code).select_related("influencer").prefetch_related(
                Prefetch(
                    "video_results",
                    queryset=VideoResult.objects.filter(
                        tenant=request.user.tenant,
                        published_at__isnull=False,
                    ),
                    to_attr="_published_video_results",
                )
            ),
            to_attr="_active_samples",
        )
        active_targets = Prefetch(
            "targets",
            queryset=filter_queryset(request.user, OutreachTarget.objects.filter(
                tenant=request.user.tenant,
                is_deleted=False,
            ), self.read_permission_code).select_related("influencer"),
            to_attr="_active_targets",
        )
        queryset = OutreachTask.objects.filter(
            tenant=request.user.tenant,
        ).select_related("influencer", "store", "owner", "dispatcher", "spu").prefetch_related(
            "owners",
            active_samples,
            active_targets,
        )
        if "deleted_only" in request.query_params and "include_deleted" in request.query_params:
            raise ValidationError({"detail": "deleted_only and include_deleted cannot be used together."})
        deleted_only = _query_bool(request.query_params.get("deleted_only", "false"), field="deleted_only")
        include_deleted = _query_bool(request.query_params.get("include_deleted", "false"), field="include_deleted")
        if deleted_only:
            queryset = queryset.filter(is_deleted=True)
        elif not include_deleted:
            queryset = queryset.filter(is_deleted=False)
        status = request.query_params.get("status", "").strip()
        if status:
            statuses = [value.strip() for value in status.split(",")]
            if not set(statuses) <= {*OutreachTask.Status.values, "paused"}:
                raise ValidationError({"status": "无效的建联任务状态"})
            queryset = queryset.filter(status__in=statuses)
        store_id = request.query_params.get("store", "").strip()
        if store_id:
            stores = [value.strip() for value in store_id.split(",")]
            if any(not s.isascii() or not s.isdecimal() or len(s) > 19 or not 0 < int(s) < 2**63 for s in stores):
                raise ValidationError({"store": "无效的店铺 ID"})
            queryset = queryset.filter(store_id__in=stores)
        dispatcher = request.query_params.get("dispatcher", "").strip()
        if dispatcher:
            dispatcher_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1).run_validation(dispatcher)
            queryset = queryset.filter(dispatcher_id=dispatcher_id)
        if _query_bool(request.query_params.get("normal_only", "false"), field="normal_only"):
            queryset = queryset.filter(priority="normal")
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(task_no__icontains=search)
                | Q(task_name__icontains=search)
                | Q(store__name__icontains=search)
                | Q(external_product_id__icontains=search)
                | Q(sku_prefix__icontains=search)
                | Q(owner__full_name__icontains=search)
                | Q(owner__username__icontains=search)
                | Q(owners__full_name__icontains=search)
                | Q(owners__username__icontains=search)
            )
            queryset = queryset.distinct()
        ordering = request.query_params.get("ordering", "-created_at").strip() or "-created_at"
        field = ordering.removeprefix("-")
        if field not in {
            "created_at", "task_no", "task_name", "priority", "store_name",
            "external_product_id", "progress", "dispatch_requirements", "status",
            "dispatcher_name", "notes", "started_at", "dispatch_time", "finalized_at",
        }:
            raise ValidationError({"ordering": "Unsupported ordering field."})
        queryset = filter_queryset(request.user, queryset, self.read_permission_code)
        key = models.F(field)
        if field == "priority":
            key = Case(
                When(priority="low", then=1),
                When(priority="normal", then=2),
                When(priority="high", then=3),
                When(priority="urgent", then=4),
                default=0,
                output_field=models.IntegerField(),
            )
        elif field == "progress":
            from .models import influencer_identity_key

            # Match the serializer's identity deduplication and sample visibility.
            identities = {}
            samples = active_samples.queryset.filter(outreach_task_id__in=queryset.order_by().values("pk"))
            for task_id, pk, platform, handle in samples.order_by().values_list(
                "outreach_task_id", "influencer_id", "influencer__platform", "influencer__handle",
            ).iterator(chunk_size=1000):
                identities.setdefault(task_id, set()).add(
                    influencer_identity_key(influencer_id=pk, platform=platform, handle=handle)
                )
            counts = Case(
                *(When(pk=pk, then=models.Value(float(len(group)))) for pk, group in identities.items()),
                default=models.Value(0.0), output_field=models.FloatField(),
            )
            key = Case(When(target_count__gt=0, then=counts / models.F("target_count")),
                       output_field=models.FloatField())
        elif field in {"store_name", "dispatcher_name", "dispatch_requirements", "notes", "external_product_id", "task_name"}:
            from django.db.models.functions import Coalesce, NullIf

            if field == "store_name":
                key = models.F("store__name")
            elif field == "dispatcher_name":
                key = Coalesce(NullIf("dispatcher__full_name", models.Value("")), "dispatcher__username")
            key = NullIf(key, models.Value(""))
        sort = key.desc if ordering.startswith("-") else key.asc
        queryset = queryset.order_by(sort(nulls_last=True), "-id")
        page, page_size = _pagination(request, max_page_size=200)
        return success_response(paginated_data(request, queryset, OutreachTaskSerializer, page=page, page_size=page_size, serializer_context={"request": request}))

    def post(self, request):
        require_scope(request.user, self.write_permission_code)
        serializer = OutreachTaskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        try:
            task = create_outreach_task(user=request.user, validated_data=serializer.validated_data)
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTaskSerializer(task, context={"request": request}).data, status=201)


class OutreachTaskOptionsView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        include_influencers = _query_bool(
            request.query_params.get("include_influencers", "false"),
            field="include_influencers",
        )
        stores = StoreMaster.objects.filter(
            tenant=request.user.tenant,
            status=StatusChoices.ACTIVE,
        ).select_related("platform").order_by("name", "code")
        bd_users = CustomUser.objects.filter(
            tenant=request.user.tenant,
            user_type=CustomUser.UserType.INTERNAL,
            is_active=True,
            user_roles__tenant=request.user.tenant,
            user_roles__role__tenant=request.user.tenant,
            user_roles__role__code="bd",
            user_roles__role__status="active",
        ).distinct().order_by("full_name", "username")[:200]
        stores = filter_queryset(request.user, stores, self.read_permission_code)[:200]
        scoped_tasks = filter_queryset(request.user, OutreachTask.objects.all(), self.read_permission_code)
        dispatchers = CustomUser.objects.filter(
            Exists(scoped_tasks.filter(dispatcher_id=OuterRef("pk"))),
            tenant=request.user.tenant,
        ).order_by("full_name", "username", "id")
        payload = {
            "stores": [
                {
                    "id": store.id,
                    "name": store.name,
                    "code": store.code,
                    "country_code": store.country_code,
                    "platform_name": store.platform.name,
                }
                for store in stores
            ],
            "bd_users": [
                {"id": user.id, "username": user.username, "full_name": user.full_name}
                for user in bd_users
            ],
            "dispatchers": [
                {"id": user.id, "name": user.full_name or user.username}
                for user in dispatchers
            ],
        }
        if include_influencers:
            blacklist_subquery = active_influencer_restriction_subquery(request.user.tenant)
            influencers = _with_open_sample_statuses(Influencer.objects.filter(
                tenant=request.user.tenant,
                status=Influencer.Status.ACTIVE,
            ).annotate(is_blacklisted=Exists(blacklist_subquery)), tenant=request.user.tenant, user=request.user, permission_code=self.read_permission_code)
            influencers = filter_queryset(request.user, influencers, self.read_permission_code)
            candidates = _influencer_candidates(
                influencers,
                limit=500,
                include_handle=check_user_permission(
                    request.user,
                    "influencers.fulfillment.manage",
                ),
            )
            if not check_user_permission(request.user, "influencers.fulfillment.manage"):
                candidates = [
                    {
                        key: candidate[key]
                        for key in ("id", "code", "name", "platform")
                    }
                    for candidate in candidates
                ]
            payload["influencers"] = candidates
        return success_response(payload)


class SampleWarehouseOptionsView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.manage"

    def get(self, request):
        warehouses = filter_master_data(
            request.user,
            WarehouseMaster.objects.filter(tenant=request.user.tenant, status=StatusChoices.ACTIVE).order_by("code"),
            self.read_permission_code, "warehouses",
        )
        warehouses = filter_queryset(request.user, warehouses, self.read_permission_code)
        data = {"warehouses": [
            {"id": row.id, "code": row.code, "name": row.name, "country_code": row.country_code}
            for row in warehouses
        ]}
        store_id = request.query_params.get("store")
        product_id = request.query_params.get("product_id", "").strip()
        if store_id or product_id:
            stores = filter_master_data(
                request.user,
                StoreMaster.objects.filter(tenant=request.user.tenant, status=StatusChoices.ACTIVE).select_related("platform_site"),
                self.read_permission_code, "stores",
            )
            stores = filter_queryset(request.user, stores, self.read_permission_code)
            if store_id:
                if not store_id.isdigit():
                    raise ValidationError({"store": "请选择有效店铺"})
                store = self.scoped_object(request, stores, pk=int(store_id))
            else:
                result = resolve_outreach_products(
                    tenant=request.user.tenant, product_id=product_id,
                    allowed_store_ids=stores.values("pk"),
                )
                candidates = [{key: value for key, value in row.items() if key != "source"}
                              for row in result["candidates"]]
                unique = len(candidates) == 1 and not result["truncated"]
                data.update(candidates=candidates, unique=unique, truncated=result["truncated"])
                if not unique:
                    data["warehouses"] = []
                    return success_response(data)
                store = self.scoped_object(request, stores, pk=candidates[0]["store_id"])
            country = store.country_code.strip().upper()
            data["warehouses"] = [row for row in data["warehouses"] if country and row["country_code"].strip().upper() == country]
            data["store"] = {"id": store.id, "country_code": country,
                             "site_code": store.platform_site.site_code if store.platform_site_id else ""}
            result = resolve_outreach_products(tenant=request.user.tenant, product_id=product_id, store_id=store.id) if product_id else {"candidates": []}
            data["product"] = next(({key: value for key, value in row.items() if key != "source"}
                                    for row in result["candidates"]), None)
        return success_response(data)


class SampleFulfillmentOptionsView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.view"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        owners = CustomUser.objects.filter(tenant=request.user.tenant)
        owners = owners.filter(Exists(SampleFulfillment.objects.filter(
            owner_id=OuterRef("pk"),
            tenant=request.user.tenant,
            is_deleted=False,
        )))
        visible_samples = filter_queryset(request.user, SampleFulfillment.objects.all(), self.read_permission_code)
        owners = owners.filter(Exists(visible_samples.filter(owner_id=OuterRef("pk"))))
        owners = owners.order_by("full_name", "username")
        owner_payload = [
            {
                "id": owner.id,
                "username": owner.username,
                "full_name": owner.full_name,
            }
            for owner in owners
        ]
        if _query_bool(request.query_params.get("owners_only", "false"), field="owners_only"):
            return success_response({"owners": owner_payload})
        if _query_bool(request.query_params.get("filters_only", "false"), field="filters_only"):
            # Keep historical stores filterable, including when showing deleted samples.
            filter_stores = StoreMaster.objects.filter(
                tenant=request.user.tenant,
            ).filter(
                Exists(visible_samples.filter(store_id=OuterRef("pk")))
            ).order_by("name", "id")
            return success_response({
                "owners": owner_payload,
                "stores": list(filter_stores.values("id", "name", "country_code")),
            })
        tasks = OutreachTask.objects.filter(
            tenant=request.user.tenant,
            is_deleted=False,
            status__in=(OutreachTask.Status.PENDING, OutreachTask.Status.IN_PROGRESS),
        ).select_related("store").order_by("-dispatch_time", "-id")
        tasks = filter_queryset(request.user, tasks, self.read_permission_code)[:200]
        stores = StoreMaster.objects.filter(
            tenant=request.user.tenant, status=StatusChoices.ACTIVE,
        ).order_by("code")
        warehouses = WarehouseMaster.objects.filter(
            tenant=request.user.tenant, status=StatusChoices.ACTIVE,
        ).order_by("code")
        stores = filter_queryset(request.user, stores, self.read_permission_code)
        warehouses = filter_queryset(request.user, warehouses, "influencers.fulfillment.manage")
        warehouses = filter_queryset(request.user, warehouses, self.read_permission_code)
        extra = {}
        if request.query_params.get("include_cost_share_stores") == "true":
            choices = filter_queryset(request.user, stores, "influencers.fulfillment.manage")
            extra["cost_share_stores"] = [
                {"id": store.pk, "name": store.name, "platform_name": store.platform.name}
                for store in choices.select_related("platform")
            ]
        return success_response({
            **extra,
            "tasks": [
                {
                    "id": task.id,
                    "task_no": task.task_no,
                    "task_name": task.task_name,
                    "store": task.store_id,
                    "store_name": task.store.name,
                    "store_country_code": task.store.country_code,
                    "product_name_snapshot": task.product_name_snapshot,
                    "external_product_id": task.external_product_id,
                    "sku_prefix": task.sku_prefix,
                    "status": task.status,
                }
                for task in tasks
            ],
            "owners": owner_payload,
            "stores": [
                {"id": store.id, "code": store.code, "name": store.name, "country_code": store.country_code}
                for store in stores
            ],
            "warehouses": [
                {"id": warehouse.id, "code": warehouse.code, "name": warehouse.name, "country_code": warehouse.country_code}
                for warehouse in warehouses
            ],
        })


class OutreachProductMatchView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        product_id = request.query_params.get("product_id", "").strip()
        if not product_id:
            raise ValidationError({"product_id": "Product ID is required."})
        stores = filter_queryset(request.user, StoreMaster.objects.all(), self.read_permission_code)
        result = resolve_outreach_products(tenant=request.user.tenant, product_id=product_id, allowed_store_ids=stores.values("pk"))
        truncated = result["truncated"]
        # Preserve the outreach contract; actual SKU choices belong to sample options.
        candidates = [{key: value for key, value in item.items() if key not in {"source", "skus"}}
                      for item in result["candidates"]]
        return success_response({
            "product_id": product_id,
            "matched": bool(candidates),
            "unique": len(candidates) == 1 and not truncated,
            "truncated": truncated,
            "reason": "" if candidates else "data_source_not_imported",
            "candidates": candidates,
        })


class OutreachTaskDetailView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        filters = {"tenant": request.user.tenant, "pk": pk}
        if request.query_params.get("include_deleted", "").lower() not in {"1", "true", "yes"}:
            filters["is_deleted"] = False
        task = self.scoped_object(request, OutreachTask, **filters)
        from .outreach_cycle_storage import outreach_cycle_detail
        from .outreach_sends import send_counts
        from .target_invites import combined_counts
        from .outreach_core import outreach_core_detail

        data = OutreachTaskSerializer(task, context={"request": request}).data
        data["marketplace_available"] = bool(
            task.store.platform.platform_type == "tiktok" and not task.is_deleted
            and task.external_product_id and task.external_product_id.isdigit()
            and task.status in ("pending", "in_progress")
        )
        data["outreach_cycle"] = (
            outreach_cycle_detail(task)
            if task.store.platform.platform_type == "tiktok" and task.external_product_id else None
        )
        data["outreach_core"] = (
            outreach_core_detail(task, user=request.user)
            if task.store.platform.platform_type == "tiktok" and task.external_product_id else None
        )
        if task.external_product_id and task.store.platform.platform_type == "tiktok":
            data["send_counts"] = combined_counts(task, send_counts(task))
        return success_response(data)

    def patch(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        task = self.scoped_object(request,
            OutreachTask,
            tenant=request.user.tenant,
            pk=pk,
            is_deleted=False,
        )
        serializer = OutreachTaskUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        try:
            task = update_outreach_task(
                user=request.user,
                task=task,
                validated_data=serializer.validated_data,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                if isinstance(exc.detail, dict) and "task_no" in exc.detail:
                    raise Conflict("任务编号已被占用，请使用其他编号。") from exc
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTaskSerializer(task, context={"request": request}).data)

    def delete(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        task = self.scoped_object(request,
            OutreachTask, tenant=request.user.tenant, pk=pk, is_deleted=False
        )
        try:
            task = soft_delete_outreach_task(
                user=request.user,
                task=task,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        payload = dict(OutreachTaskSerializer(task, context={"request": request}).data)
        payload["deleted_sample_count"] = task._cascade_deleted_sample_count
        return success_response(payload)


class OutreachTaskRestoreView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        task = self.scoped_object(request,
            OutreachTask, tenant=request.user.tenant, pk=pk, is_deleted=True
        )
        try:
            task = restore_outreach_task(
                user=request.user,
                task=task,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTaskSerializer(task, context={"request": request}).data)


class OutreachTaskProgressView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        return success_response(
            outreach_task_progress(
                user=request.user, scope_permission=self.read_permission_code,
                task=self.scoped_object(request,
                    OutreachTask,
                    tenant=request.user.tenant,
                    pk=pk,
                    is_deleted=False,
                ),
            )
        )


class OutreachTargetCollectionView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def _task(self, request, pk):
        return self.scoped_object(request,
            OutreachTask,
            tenant=request.user.tenant,
            pk=pk,
            is_deleted=False,
        )

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        task = self._task(request, pk)
        queryset = OutreachTarget.objects.filter(
            tenant=request.user.tenant,
            task=task,
            is_deleted=False,
        ).select_related("influencer", "influencer__profile")
        queryset = filter_queryset(request.user, queryset, self.read_permission_code)
        page, page_size = _pagination(request)
        return success_response(
            paginated_data(
                request,
                queryset,
                OutreachTargetSerializer,
                page=page,
                page_size=page_size,
            )
        )

    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        task = self._task(request, pk)
        serializer = OutreachTargetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        try:
            target, created = add_outreach_target(
                user=request.user,
                task=task,
                influencer=serializer.validated_data["influencer"],
                notes=serializer.validated_data.get("notes", ""),
                expected_version=_optional_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTargetSerializer(target).data, status=201 if created else 200)


class OutreachTargetDetailView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def _target(self, request, task_pk, target_pk):
        return self.scoped_object(request,
            OutreachTarget,
            tenant=request.user.tenant,
            task_id=task_pk,
            pk=target_pk,
            task__is_deleted=False,
            is_deleted=False,
        )

    def patch(self, request, task_pk, target_pk):
        require_scope(request.user, self.write_permission_code)
        target = self._target(request, task_pk, target_pk)
        serializer = OutreachTargetSerializer(target, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        try:
            target = update_outreach_target(
                user=request.user,
                task=task_pk,
                target=target,
                expected_version=_expected_version(request),
                outreach_result=serializer.validated_data.get("outreach_result"),
                notes=serializer.validated_data.get("notes"),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTargetSerializer(target).data)

    def delete(self, request, task_pk, target_pk):
        require_scope(request.user, self.write_permission_code)
        target = self._target(request, task_pk, target_pk)
        try:
            target = soft_delete_outreach_target(
                user=request.user,
                task=task_pk,
                target=target,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTargetSerializer(target).data)


class OutreachTaskStatusView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        task = self.scoped_object(request,
            OutreachTask, tenant=request.user.tenant, pk=pk, is_deleted=False
        )
        try:
            task = transition_outreach_task(
                user=request.user,
                task=task,
                status=request.data.get("status", ""),
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if exc.get_codes() == {"version": "conflict"}:
                raise Conflict(exc.detail) from exc
            raise
        return success_response(OutreachTaskSerializer(task, context={"request": request}).data)


def _cost_share_links(user):
    stores = filter_queryset(user, StoreMaster.objects.all(), "influencers.fulfillment.view")
    return Prefetch(
        "cost_share_links",
        queryset=SampleCostShareStore.objects.filter(
            tenant=user.tenant, store_id__in=stores.values("pk"),
        ).select_related("store__platform").order_by("store_id"),
        to_attr="_visible_cost_share_links",
    )


class SampleFulfillmentCollectionView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.view"
    write_permission_code = "influencers.fulfillment.manage"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        order_numbers = []
        handles = []
        if "creator_handles" in request.query_params:
            raw = request.query_params.getlist("creator_handles")
            if "sample_order_nos" in request.query_params or len(raw) != 1 or len(raw[0]) > 3500:
                raise ValidationError({"creator_handles": "请单独提交一个达人账号列表。"})
            handles = list(dict.fromkeys(normalize_tiktok_username(v) for v in raw[0].split(",")))
            if len(handles) > 100 or any(not re.fullmatch(r"[a-z0-9._-]{1,255}", h) for h in handles):
                raise ValidationError({"creator_handles": "请提供最多 100 个完整的 TikTok 用户名。"})
        if "sample_order_nos" in request.query_params:
            raw = request.query_params.getlist("sample_order_nos")
            if len(raw) != 1 or len(raw[0]) > 3500:
                raise ValidationError({"sample_order_nos": "订单号列表过长或参数重复。"})
            order_numbers = list(dict.fromkeys(raw[0].split(",")))
            if len(order_numbers) > 100 or any(
                not re.fullmatch(r"[A-Za-z0-9_./-]{1,120}", number)
                or re.fullmatch(r"\d+(?:\.\d+)?[eE][+-]?\d+", number)
                for number in order_numbers
            ):
                raise ValidationError({"sample_order_nos": "请提供最多 100 个完整样品订单号。"})
        queryset = SampleFulfillment.objects.filter(tenant=request.user.tenant).select_related(
            "outreach_task", "influencer", "influencer__profile", "store", "owner", "deleted_by"
        ).prefetch_related(
            "items",
            _cost_share_links(request.user),
            Prefetch(
                "video_results",
                queryset=VideoResult.objects.filter(
                    tenant=request.user.tenant,
                    published_at__isnull=False,
                ).order_by("-published_at", "-id"),
                to_attr="_published_video_results",
            ),
        )
        if "deleted_only" in request.query_params and "include_deleted" in request.query_params:
            raise ValidationError({"detail": "deleted_only and include_deleted cannot be used together."})
        deleted_only = _query_bool(request.query_params.get("deleted_only", "false"), field="deleted_only")
        include_deleted = _query_bool(request.query_params.get("include_deleted", "false"), field="include_deleted")
        if deleted_only:
            queryset = queryset.filter(is_deleted=True)
        elif not include_deleted:
            queryset = queryset.filter(is_deleted=False)
        created_date_from = request.query_params.get("created_date_from", "").strip()
        created_date_to = request.query_params.get("created_date_to", "").strip()
        parsed_created_dates = {}
        for field, value in (("created_date_from", created_date_from), ("created_date_to", created_date_to)):
            if not value:
                continue
            try:
                parsed_created_dates[field] = date.fromisoformat(value)
            except ValueError as exc:
                raise ValidationError({field: "Use a valid YYYY-MM-DD date."}) from exc
            if parsed_created_dates[field].isoformat() != value:
                raise ValidationError({field: "Use a valid YYYY-MM-DD date."})
        date_from = parsed_created_dates.get("created_date_from")
        date_to = parsed_created_dates.get("created_date_to")
        if date_from and date_to and date_from > date_to:
            raise ValidationError({"created_date_to": "Must be on or after created_date_from."})
        if date_from == date.min:
            raise ValidationError({"created_date_from": "Date is too small for a Beijing time range."})
        beijing_tz = datetime_timezone(timedelta(hours=8))
        if date_from:
            queryset = queryset.filter(created_at__gte=datetime.combine(date_from, datetime.min.time(), tzinfo=beijing_tz))
        if date_to == date.max:
            raise ValidationError({"created_date_to": "Date is too large for an inclusive range."})
        if date_to:
            queryset = queryset.filter(created_at__lt=datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=beijing_tz))
        status = request.query_params.get("status", "").strip()
        if status:
            statuses = {value.strip() for value in status.split(",")}
            if not statuses.issubset(SampleFulfillment.Status.values):
                raise ValidationError({"status": "Unsupported fulfillment status."})
            queryset = queryset.filter(status__in=statuses)
        outreach_task_id = request.query_params.get("outreach_task", "").strip()
        if outreach_task_id:
            if not outreach_task_id.isdigit() or int(outreach_task_id) < 1:
                raise ValidationError({"outreach_task": "outreach_task must be a positive integer."})
            queryset = queryset.filter(
                outreach_task_id=int(outreach_task_id),
                outreach_task__tenant=request.user.tenant,
            )
        store_id = request.query_params.get("store", "").strip()
        if store_id:
            stores = {value.strip() for value in store_id.split(",")}
            if any(not value.isascii() or not value.isdecimal() or len(value) > 19
                   or not 0 < int(value) < 2**63 for value in stores):
                raise ValidationError({"store": "Expected positive store IDs."})
            queryset = queryset.filter(store_id__in=stores)
        owner_filter = request.query_params.get("owner", "").strip()
        if owner_filter:
            owner_ids = list(dict.fromkeys(value.strip() for value in owner_filter.split(",")))
            if any(
                not value or not value.isascii() or not value.isdecimal()
                or len(value) > 19 or not 0 < int(value) < 2**63
                for value in owner_ids
            ):
                raise ValidationError({"owner": "Expected positive owner IDs."})
            queryset = queryset.filter(
                owner_id__in=owner_ids,
                owner__tenant=request.user.tenant,
            )
        search = request.query_params.get("search", "").strip()
        if search:
            search_filter = (
                Q(fulfillment_no__icontains=search)
                | Q(type_no__icontains=search)
                | Q(outreach_task__task_no__icontains=search)
                | Q(outreach_task__task_name__icontains=search)
                | Q(influencer__name__icontains=search)
                | Q(store__name__icontains=search)
                | Q(product_name_snapshot__icontains=search)
                | Q(external_product_id__icontains=search)
                | Q(sample_order_no__icontains=search)
                | Q(Exists(SampleItem.objects.filter(
                    tenant_id=request.user.tenant_id,
                    fulfillment_id=OuterRef("pk"),
                    external_product_id=search,
                )))
            )
            normalized_handle = normalize_tiktok_username(search)
            if is_valid_tiktok_username(normalized_handle):
                search_filter |= Q(influencer__handle__icontains=normalized_handle)
            queryset = queryset.filter(search_filter)
        ordering = request.query_params.get("ordering", "-created_at").strip() or "-created_at"
        from django.db.models.functions import Coalesce, NullIf

        field = ordering.removeprefix("-")
        text_fields = {
            "fulfillment_no": "fulfillment_no", "type_no": "type_no", "store_name": "store__name",
            "outreach_task_no": "outreach_task__task_no", "sample_order_no": "sample_order_no",
            "external_product_id": "external_product_id", "status": "status", "notes": "notes",
        }
        queryset = queryset.annotate(_sample_outreach_at=Coalesce(
            "outreach_task__outreach_at", "outreach_target__first_linked_at",
        ))
        if field in text_fields:
            key = NullIf(text_fields[field], models.Value(""), output_field=models.CharField())
        elif field in {"created_at", "finalized_at", "sku_quantity", "video_deadline_at", "calculated_cost"}:
            key = models.F(field)
        elif field == "outreach_at":
            key = models.F("_sample_outreach_at")
        elif field in {"owner_name", "influencer_name"}:
            primary, fallback = ("owner__full_name", "owner__username") if field == "owner_name" else (
                "influencer__handle", "influencer__name",
            )
            key = Coalesce(NullIf(primary, models.Value("")), NullIf(fallback, models.Value("")))
        elif field == "sku":
            first_item = SampleItem.objects.filter(
                tenant=request.user.tenant, fulfillment_id=models.OuterRef("pk"),
            ).order_by("pk").annotate(_code=Coalesce(
                NullIf("requested_sku", models.Value("")), NullIf("matched_sku_code", models.Value("")),
            ))
            key = models.Subquery(first_item.values("_code")[:1])
        elif field == "video_match_count":
            key = models.Count("video_results", distinct=True, filter=Q(
                video_results__tenant=request.user.tenant, video_results__published_at__isnull=False,
            ))
        elif field not in {"priority", "outreach_task__task_name"}:
            raise ValidationError({"ordering": "Unsupported ordering field."})
        if ordering.lstrip("-") in {"priority", "outreach_task__task_name"}:
            queryset = queryset.annotate(
                _without_task=Case(
                    When(outreach_task__isnull=True, then=1),
                    default=0,
                    output_field=models.IntegerField(),
                ),
            )
        if ordering.lstrip("-") == "priority":
            queryset = queryset.annotate(
                _priority_rank=Case(
                    When(outreach_task__priority="low", then=1),
                    When(outreach_task__priority="normal", then=2),
                    When(outreach_task__priority="high", then=3),
                    When(outreach_task__priority="urgent", then=4),
                    default=0,
                    output_field=models.IntegerField(),
                ),
            )
            rank_order = "-_priority_rank" if ordering.startswith("-") else "_priority_rank"
            queryset = queryset.order_by("_without_task", rank_order, "-id")
        elif field == "outreach_task__task_name":
            queryset = queryset.order_by("_without_task", ordering, "-id")
        else:
            queryset = queryset.annotate(_sample_sort_key=key)
            sort = models.F("_sample_sort_key")
            queryset = queryset.order_by(
                sort.desc(nulls_last=True) if ordering.startswith("-") else sort.asc(nulls_last=True), "-id",
            )
        queryset = filter_queryset(request.user, queryset, self.read_permission_code)
        page, page_size = _pagination(request, max_page_size=200)
        if order_numbers:
            queryset = queryset.filter(sample_order_no__in=order_numbers)
        if handles:
            from django.db.models.functions import Lower, Trim
            queryset = queryset.alias(_handle=Lower(Trim("influencer__handle"))).filter(
                influencer__tenant=request.user.tenant, influencer__platform__iexact="tiktok",
                _handle__in=handles + ["@" + h for h in handles],
            )
        data = paginated_data(request, queryset, SampleFulfillmentSerializer, page=page, page_size=page_size)
        if handles:
            matched = {normalize_tiktok_username(h) for h in
                       queryset.order_by().values_list("influencer__handle", flat=True).distinct()}
            data["unmatched_creator_handles"] = [h for h in handles if h not in matched]
        if order_numbers:
            matched = set(queryset.order_by().values_list("sample_order_no", flat=True).distinct())
            data["unmatched_order_nos"] = [number for number in order_numbers if number not in matched]
        return success_response(data)

    def post(self, request):
        require_scope(request.user, self.write_permission_code)
        request_key = request.headers.get("Idempotency-Key", "").strip()
        if not request_key:
            raise ValidationError({"Idempotency-Key": "This header is required."})
        serializer = SampleFulfillmentSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        validated_data = dict(serializer.validated_data)
        relations = validated_data.copy()
        token = request.data.get("sample_link")
        if token:
            try:
                claim = signing.loads(str(token), salt=_SAMPLE_LINK_SALT, max_age=3600)
            except signing.BadSignature:
                raise ValidationError({"influencer": "请重新选择达人后保存。"}) from None
            expected = _sample_link_claim(request.user, relations.get("store"), relations.get("influencer"), request_key)
            if not expected or expected != claim:
                raise PermissionDenied("达人或店铺信息已变化，请重新选择达人。")
            relations.pop("influencer")
        validate_relations(request.user, relations, self.write_permission_code)
        items = validated_data.pop("items", [])
        try:
            fulfillment, created = create_sample_fulfillment(
                user=request.user,
                request_key=request_key,
                validated_data=validated_data,
                item_payloads=items,
            )
        except ValidationError as exc:
            owner_errors = exc.detail.get("owner", []) if isinstance(exc.detail, dict) else []
            if not isinstance(owner_errors, (list, tuple)):
                owner_errors = [owner_errors]
            if any("需要该建联任务负责人创建送样" in str(item) for item in owner_errors):
                raise Conflict("需要该建联任务负责人创建送样。") from exc
            if (
                {"idempotency_key", "fulfillment_no"}.intersection(exc.detail)
                or "conflict" in str(exc.get_codes())
            ):
                raise Conflict(exc.detail) from exc
            raise
        require_object(request.user, fulfillment, self.write_permission_code)
        fulfillment = SampleFulfillment.objects.prefetch_related("items").get(pk=fulfillment.pk)
        return success_response(
            SampleFulfillmentSerializer(fulfillment).data,
            status=201 if created else 200,
        )


class SampleFulfillmentDetailView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.view"
    write_permission_code = "influencers.fulfillment.manage"

    def _get(self, request, pk, *, include_deleted=False):
        filters = {"tenant": request.user.tenant, "pk": pk}
        if not include_deleted:
            filters["is_deleted"] = False
        return self.scoped_object(request,
            SampleFulfillment.objects.select_related(
                "outreach_task", "influencer", "store", "owner", "deleted_by"
            ).prefetch_related(
                "items",
                _cost_share_links(request.user),
                Prefetch(
                    "video_results",
                    queryset=VideoResult.objects.filter(
                        tenant=request.user.tenant,
                        published_at__isnull=False,
                    ).order_by("-published_at", "-id"),
                    to_attr="_published_video_results",
                ),
            ),
            **filters,
        )

    def get(self, request, pk):
        require_scope(request.user, self.read_permission_code)
        include_deleted = request.query_params.get("include_deleted", "").lower() in {
            "1", "true", "yes"
        }
        fulfillment = self._get(request, pk, include_deleted=include_deleted)
        # Detail reads use the redacted contract; pricing snapshots are only
        # returned from an explicitly authorized write response.
        return success_response(SampleFulfillmentSerializer(fulfillment).data)

    def patch(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        fulfillment = self._get(request, pk)
        if "replacement_influencer_id" in request.data:
            if set(request.data) != {"replacement_influencer_id"}:
                raise ValidationError({"influencer": "更换达人请单独保存。"})
            field = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
            influencer_id = field.run_validation(request.data["replacement_influencer_id"])
            try:
                reassign_sample_influencer(
                    user=request.user,
                    fulfillment=fulfillment,
                    influencer_id=influencer_id,
                    expected_version=_expected_version(request),
                )
            except ValidationError as exc:
                if "conflict" in str(exc.get_codes()):
                    raise Conflict(exc.detail) from exc
                raise
            return success_response(SampleFulfillmentSerializer(self._get(request, pk)).data)
        initial_status = fulfillment.status
        serializer = SampleFulfillmentUpdateSerializer(data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        validate_relations(request.user, serializer.validated_data, self.write_permission_code)
        validated = dict(serializer.validated_data)
        requested_status = validated.pop("status", None)
        if requested_status == SampleFulfillment.Status.BLACKLISTED:
            _require_blacklist_scope(request.user)
        confirm_terminal = validated.pop("confirm_terminal", False)
        item_payloads = validated.pop("items", None)
        append_item_payloads = validated.pop("append_items", None)
        items_mode = validated.pop("items_mode", "replace")
        expected_version = _expected_version(request)
        has_fact_changes = bool(validated) or item_payloads is not None or append_item_payloads is not None
        try:
            with transaction.atomic():
                if has_fact_changes:
                    fulfillment = update_sample_fulfillment(
                        user=request.user,
                        fulfillment=fulfillment,
                        expected_version=expected_version,
                        validated_data=validated,
                        item_payloads=item_payloads,
                        append_item_payloads=append_item_payloads,
                        items_mode=items_mode,
                    )
                if requested_status and (requested_status != initial_status or requested_status == SampleFulfillment.Status.BLACKLISTED):
                    fulfillment = transition_sample_fulfillment(
                        user=request.user,
                        fulfillment=fulfillment,
                        status=requested_status,
                        expected_version=fulfillment.version if has_fact_changes else expected_version,
                        reason=(f"manual_completion:{request.user.pk}"[:240]
                                if requested_status == SampleFulfillment.Status.COMPLETED
                                and initial_status != SampleFulfillment.Status.COMPLETED
                                else "manual_edit"),
                        confirm_terminal=confirm_terminal,
                    )
                elif not has_fact_changes and not requested_status:
                    raise ValidationError(
                        {"detail": "At least one editable fulfillment field is required."}
                    )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                if isinstance(exc.detail, dict) and {"fulfillment_no", "type_no"}.intersection(exc.detail):
                    raise Conflict("送样编号或类型流水号已被占用（含历史旧号），请使用其他编号。") from exc
                raise Conflict(exc.detail) from exc
            raise
        fulfillment = self._get(request, pk)
        return success_response(SampleFulfillmentSerializer(fulfillment).data)

    def delete(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        fulfillment = self._get(request, pk)
        try:
            fulfillment = soft_delete_sample_fulfillment(
                user=request.user,
                fulfillment=fulfillment,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        return success_response(SampleFulfillmentSerializer(fulfillment).data)


class SampleFulfillmentRestoreView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.view"
    write_permission_code = "influencers.fulfillment.manage"

    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        fulfillment = self.scoped_object(request,
            SampleFulfillment,
            tenant=request.user.tenant,
            pk=pk,
            is_deleted=True,
        )
        try:
            fulfillment = restore_sample_fulfillment(
                user=request.user,
                fulfillment=fulfillment,
                expected_version=_expected_version(request),
            )
        except ValidationError as exc:
            if "conflict" in str(exc.get_codes()):
                raise Conflict(exc.detail) from exc
            raise
        fulfillment = SampleFulfillment.objects.select_related(
            "outreach_task", "influencer", "store", "owner", "deleted_by"
        ).prefetch_related(
            "items",
            Prefetch(
                "video_results",
                queryset=VideoResult.objects.filter(
                    tenant=request.user.tenant,
                    published_at__isnull=False,
                ).order_by("-published_at", "-id"),
                to_attr="_published_video_results",
            ),
        ).get(pk=fulfillment.pk, tenant=request.user.tenant)
        return success_response(SampleFulfillmentSerializer(fulfillment).data)


class SampleFulfillmentStatusView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.fulfillment.view"
    write_permission_code = "influencers.fulfillment.manage"

    def post(self, request, pk):
        require_scope(request.user, self.write_permission_code)
        requested_status = request.data.get("status", "")
        if requested_status not in {
            SampleFulfillment.Status.COMPLETED,
            SampleFulfillment.Status.CANCELLED,
            SampleFulfillment.Status.BLACKLISTED,
        }:
            raise ValidationError(
                {"status": "手动状态仅支持已完成、已取消或已拉黑。"}
            )
        fulfillment = self.scoped_object(request,
            SampleFulfillment, tenant=request.user.tenant, pk=pk, is_deleted=False
        )
        confirm_terminal = request.data.get("confirm_terminal", False)
        if not isinstance(confirm_terminal, bool):
            raise ValidationError({"confirm_terminal": "confirm_terminal must be a boolean."})
        reason = request.data.get("reason", "")
        if not isinstance(reason, str):
            raise ValidationError({"reason": "Expected text."})
        if requested_status == SampleFulfillment.Status.COMPLETED:
            # Preserve the human audit note without trusting it as provenance.
            reason = (f"manual_completion:{request.user.pk}:" + reason)[:240]
        try:
            fulfillment = transition_sample_fulfillment(
                user=request.user,
                fulfillment=fulfillment,
                status=requested_status,
                expected_version=_expected_version(request),
                reason=reason,
                confirm_terminal=confirm_terminal,
            )
        except ValidationError as exc:
            if exc.get_codes() == {"version": "conflict"}:
                raise Conflict(exc.detail) from exc
            raise
        return success_response(SampleFulfillmentSerializer(fulfillment).data)


class ProductPriceLookupView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.catalog.view"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        store_id = request.query_params.get("store_id", "").strip()
        site_code = request.query_params.get("site_code", "").strip()
        sku = request.query_params.get("sku", "").strip()
        product_id = request.query_params.get("product_id", "").strip()
        if not store_id.isdigit() or not site_code or not (sku or product_id):
            raise ValidationError("store_id, site_code and either sku or product_id are required.")
        queryset = SkuPriceSnapshot.objects.select_related("listing", "listing__store").filter(
            tenant=request.user.tenant,
            listing__store_id=int(store_id),
            listing__site_code=site_code,
        )
        if sku:
            queryset = queryset.filter(external_sku__iexact=sku)
        if product_id:
            queryset = queryset.filter(listing__external_product_id=product_id)
        queryset = filter_queryset(request.user, queryset, self.read_permission_code)
        rows = list(queryset.order_by("external_sku", "variant_id", "-source_updated_at", "-id"))
        if not rows:
            return success_response({"matched": False, "reason": "data_source_not_imported", "results": []})
        return success_response({"matched": True, "reason": "", "results": SkuPriceSnapshotSerializer(rows, many=True).data})


class BdPerformanceView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request):
        require_scope(request.user, self.read_permission_code)
        fulfillment_permission = "influencers.fulfillment.view"
        if not check_user_permission(request.user, fulfillment_permission):
            raise PermissionDenied("Both outreach and fulfillment view permissions are required.")
        require_scope(request.user, fulfillment_permission)

        report_settings = bd_performance_settings(request.user.tenant_id)
        default_start, default_end = default_performance_dates(tenant=request.user.tenant, user=request.user)
        start_date = parse_performance_date(
            request.query_params.get("start_date") or default_start.isoformat(),
            field="start_date",
        )
        end_date = parse_performance_date(
            request.query_params.get("end_date") or default_end.isoformat(),
            field="end_date",
        )
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        # Imported order feeds can lag behind the calendar. Allow a completed
        # date range to render its available facts instead of returning 400;
        # the response exposes data_as_of so the UI can disclose the cutoff.
        if end_date > yesterday:
            raise ValidationError({"end_date": "end_date must not exceed yesterday."})
        if start_date > end_date:
            raise ValidationError({"date": "start_date must not be after end_date."})
        payload = build_bd_performance(
            user=request.user, tenant=request.user.tenant,
            start_date=start_date,
            end_date=end_date,
            attribution=(request.query_params.get("attribution") or "strict").strip().lower(),
            currency=(request.query_params.get("currency") or "CNY").strip().upper(),
        )
        payload["settings"] = report_settings
        return success_response(payload)


class BdPerformanceExportView(ScopedInfluencerView):
    """Export only the already-authorized aggregate, never raw affiliate facts."""

    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request):
        response = BdPerformanceView().get(request)
        payload = response.data["data"]
        output = StringIO(newline="")
        writer = csv.writer(output)
        columns = (
            "owner_id", "owner", "username",
            "samples", "shipped_samples", "investment", "valid_orders",
            "quantity", "gmv", "commission", "roi", "amount_basis", "estimated_commission_base",
            "missing_estimated_commission_base_count", "missing_cost_count",
            "currency", "cost_basis", "amount_complete", "eligibility_complete",
            "known_estimated_commission_base", "missing_amount_exchange_rate_count",
            "sample_cost", "known_sample_cost", "sample_cost_complete", "missing_sample_cost_count",
            "missing_sample_cost_exchange_rate_count",
            "actual_standard_commission", "known_actual_standard_commission", "actual_standard_commission_complete",
            "missing_actual_standard_commission_count", "missing_actual_standard_commission_exchange_rate_count",
            "actual_ads_commission", "known_actual_ads_commission", "actual_ads_commission_complete",
            "missing_actual_ads_commission_count", "missing_actual_ads_commission_exchange_rate_count",
            "total_cost", "known_total_cost", "cost_complete", "missing_commission_count",
        )
        writer.writerow(columns)
        total_row = {**payload.get("totals", {}), "owner_id": "TOTAL", "owner": "", "username": ""}
        for row in [*payload.get("rows", []), total_row]:
            values = []
            for column in columns:
                value = row.get(column, "")
                value = "" if value is None else str(value)
                if value[:1] in {"=", "+", "-", "@"}:
                    value = "'" + value
                values.append(value)
            writer.writerow(values)
        response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="bd-performance.csv"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "no-store"
        return response


class BdPerformanceDiagnosticView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"

    def get(self, request):
        response = BdPerformanceView().get(request)
        payload = response.data["data"]
        return success_response(payload.get("zero_gmv_diagnostic", {
            "is_zero_gmv": payload.get("totals", {}).get("gmv") == "0.0000",
            "reason_codes": [],
            "missing_exchange_rates": payload.get("missing_exchange_rates", []),
        }))
