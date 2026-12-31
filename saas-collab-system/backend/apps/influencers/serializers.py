from django.db.models import Prefetch
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from types import SimpleNamespace

from apps.masterdata.models import StoreMaster, WarehouseMaster
from apps.permissions.ui_p2_scopes import filter_master_data

from .models import (
    Influencer,
    InfluencerContact,
    InfluencerPlatformAccount,
    InfluencerProfile,
    InfluencerRestrictEvent,
    OutreachTarget,
    OutreachTask,
    SampleFulfillment,
    SampleItem,
    SkuPriceSnapshot,
    VideoResult,
    influencer_identity_key,
    influencer_identity_queryset,
    influencer_has_active_restriction,
    is_valid_tiktok_username,
    normalize_tiktok_username,
    assert_primary_child_identity_available,
)


def _safe_display_name(value):
    if not value:
        return ""
    profile = getattr(value, "profile", None)
    return (
        getattr(profile, "display_name", "")
        or getattr(value, "name", "")
        or getattr(value, "full_name", "")
        or getattr(value, "username", "")
        or getattr(value, "code", "")
    )


class InfluencerProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = InfluencerProfile
        exclude = ("tenant", "influencer", "canonical_external_id_digest")
        read_only_fields = ("created_at", "updated_at")


class InfluencerContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = InfluencerContact
        fields = ("id", "channel", "value", "label", "is_primary", "is_active", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")


class InfluencerRestrictEventSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = InfluencerRestrictEvent
        fields = ("id", "action", "reason", "actor_id", "actor_name", "occurred_at", "source")

    def get_actor_name(self, obj):
        return obj.actor.full_name or obj.actor.username


class InfluencerSerializer(serializers.ModelSerializer):
    handle = serializers.CharField(required=False, allow_blank=True)
    display_name = serializers.SerializerMethodField()
    tenant_id = serializers.IntegerField(read_only=True)
    is_blacklisted = serializers.SerializerMethodField()
    video_metrics = serializers.SerializerMethodField()
    profile = InfluencerProfileSerializer(required=False)
    contacts = serializers.SerializerMethodField()
    blacklist_history = InfluencerRestrictEventSerializer(source="restrict_events", many=True, read_only=True)
    registered_platforms = serializers.SerializerMethodField()

    def get_fields(self):
        fields = super().get_fields()
        if not self.context.get("include_relations", True):
            fields.pop("contacts", None)
            fields.pop("blacklist_history", None)
        return fields

    def get_contacts(self, obj):
        request = self.context.get("request")
        if request is not None:
            from .shared_contacts import read_shared_contacts
            rows, _ = read_shared_contacts(user=request.user, influencer=obj, permission_code="influencers.view")
        else:
            rows = obj.contacts.filter(tenant_id=obj.tenant_id, is_active=True)
        return InfluencerContactSerializer(rows, many=True).data

    class Meta:
        model = Influencer
        fields = (
            "id", "tenant_id", "code", "name", "display_name", "platform", "handle", "category",
            "follower_count", "cooperation_status", "status", "is_blacklisted", "video_metrics",
            "profile", "contacts", "blacklist_history", "registered_platforms",
            "created_at", "updated_at", "is_deleted", "deleted_at",
        )
        read_only_fields = (
            "id", "tenant_id", "status", "created_at", "updated_at", "is_blacklisted", "is_deleted", "deleted_at",
        )

    def get_display_name(self, obj):
        return _safe_display_name(obj)

    def get_registered_platforms(self, obj):
        rows = getattr(obj, "_platform_account_rows", None)
        if rows is None:
            rows = obj.platform_accounts.filter(tenant_id=obj.tenant_id).only("platform", "is_active")
        platforms = {row.platform for row in rows if row.is_active}
        legacy_platform = str(obj.platform or "").strip().lower()
        if legacy_platform:
            platforms.add(legacy_platform)
        return sorted(platforms)

    def validate_code(self, value):
        request = self.context["request"]
        queryset = Influencer.objects.filter(tenant=request.user.tenant, code=value)
        if self.instance:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Code must be unique within the current tenant.")
        return value

    def validate_handle(self, value):
        return str(value or "").strip()

    def validate(self, attrs):
        attrs = super().validate(attrs)
        platform = attrs.get("platform", getattr(self.instance, "platform", ""))
        if str(platform or "").strip().lower() == "tiktok":
            raw_handle = attrs["handle"] if "handle" in attrs else getattr(self.instance, "handle", "")
            handle = normalize_tiktok_username(raw_handle)
            if ("handle" in attrs and not handle) or (handle and not is_valid_tiktok_username(handle)):
                raise serializers.ValidationError({
                    "handle": "TikTok username may contain only letters, numbers, periods, and underscores.",
                })
            if "handle" in attrs:
                attrs["handle"] = handle
        if self.instance is not None and any(
            field in attrs and getattr(self.instance, field) != attrs[field]
            for field in ("handle", "platform")
        ) and influencer_has_active_restriction(self.instance):
            raise serializers.ValidationError({
                "handle": "Blacklisted influencer identities cannot change handle or platform.",
            })
        if self.instance is not None:
            identity_changed = (
                "handle" in attrs and normalize_tiktok_username(attrs["handle"]) != normalize_tiktok_username(self.instance.handle)
            ) or (
                "platform" in attrs and str(attrs["platform"]).strip().lower() != str(self.instance.platform).strip().lower()
            )
            profile = getattr(self.instance, "profile", None)
            profile_data = attrs.get("profile") or {}
            external_changed = "external_influencer_id" in profile_data and (
                profile_data["external_influencer_id"] != str(getattr(profile, "external_influencer_id", "") or "").strip()
            )
            reserved = InfluencerPlatformAccount.objects.filter(tenant_id=self.instance.tenant_id)
            if identity_changed:
                reserved = reserved.filter(influencer_id__in=influencer_identity_queryset(self.instance).values("pk"))
            else:
                reserved = reserved.filter(influencer_id=self.instance.pk)
            if (identity_changed or external_changed) and reserved.exists():
                raise serializers.ValidationError({"handle": "Use the aggregate form; registered primary identities cannot be rewritten."})
        profile = getattr(self.instance, "profile", None) if self.instance is not None else None
        external_id = (attrs.get("profile") or {}).get("external_influencer_id", getattr(profile, "external_influencer_id", ""))
        if self.instance is None or identity_changed or external_changed:
            try:
                assert_primary_child_identity_available(
                    tenant_id=self.context["request"].user.tenant_id,
                    influencer_id=getattr(self.instance, "pk", None), platform=platform,
                    handle=attrs.get("handle", getattr(self.instance, "handle", "")), external_id=external_id,
                )
            except DjangoValidationError as exc:
                raise serializers.ValidationError(exc.message_dict) from exc
        return attrs

    def get_is_blacklisted(self, obj):
        annotated = getattr(obj, "_is_blacklisted", None)
        if annotated is not None:
            return bool(annotated)
        return influencer_has_active_restriction(obj)

    def get_video_metrics(self, obj):
        # Raw video results can contain millions of rows. Online list/detail
        # requests must use the future daily aggregate rather than scan them.
        return {"status": "pending_precompute", "views": None, "live_views": None, "orders": None, "gmv": None}

    def create(self, validated_data):
        profile_data = validated_data.pop("profile", None)
        instance = super().create(validated_data)
        if profile_data is not None:
            InfluencerProfile.objects.create(tenant=instance.tenant, influencer=instance, **profile_data)
        return instance

    def update(self, instance, validated_data):
        profile_data = validated_data.pop("profile", None)
        instance = super().update(instance, validated_data)
        if profile_data is not None:
            profile, _ = InfluencerProfile.objects.get_or_create(tenant=instance.tenant, influencer=instance)
            for field, value in profile_data.items():
                setattr(profile, field, value)
            profile.full_clean()
            profile.save()
        return instance


class InfluencerPublicSerializer(InfluencerSerializer):
    """Redacted profile representation used by API read endpoints.

    The base serializer remains useful for controlled internal writes and
    service-level contracts, but a TikTok handle is an account identifier and
    must not be emitted by ordinary list/detail responses.  Keeping the
    redaction in a dedicated serializer avoids accidentally reintroducing the
    field when the write allow-list changes.
    """

    def to_representation(self, instance):
        from .verified_market import apply_verified_counts, market_label

        data = super().to_representation(instance)
        region = getattr(instance, "_verified_market", None)
        if hasattr(instance, "_net_gmv"):
            data["archive_gmv"] = None if instance._net_gmv is None else {
                "amount_cny": format(instance._net_gmv, ".4f"),
                "orders": instance._net_orders,
                "updated_at": instance._gmv_updated.isoformat(),
            }
        if data.get("profile") is not None:
            data["profile"]["market_source"] = "tiktok_verified" if region else "archive"
            if region:
                data["profile"]["market"] = market_label(region)
                apply_verified_counts(instance, data)
        return data

    def get_fields(self):
        fields = super().get_fields()
        fields.pop("handle", None)
        return fields


class InfluencerNicknameSerializer(InfluencerPublicSerializer):
    """Only selected by the permission-checked internal nickname read purpose."""

    nickname_id = serializers.SerializerMethodField()
    account_nickname = serializers.SerializerMethodField()

    class Meta(InfluencerPublicSerializer.Meta):
        fields = InfluencerPublicSerializer.Meta.fields + ("nickname_id", "account_nickname")

    def get_nickname_id(self, obj):
        return normalize_tiktok_username(obj.handle)

    def get_account_nickname(self, obj):
        profile = getattr(obj, "profile", None)
        # A legacy compatibility name may be a username, not a platform display name.
        return getattr(profile, "display_name", "") if profile is not None and profile.tenant_id == obj.tenant_id else ""


class InfluencerPlatformAccountSerializer(serializers.ModelSerializer):
    platform = serializers.CharField()
    handle = serializers.CharField(required=False, allow_blank=True)
    follower_count = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    is_primary = serializers.SerializerMethodField()
    nickname_id = serializers.CharField(source="handle", read_only=True)
    account_nickname = serializers.CharField(source="display_name", read_only=True)

    class Meta:
        model = InfluencerPlatformAccount
        fields = (
            "id", "platform", "handle", "external_account_id", "display_name", "profile_url",
            "follower_count", "is_active", "is_primary", "source", "created_at", "updated_at",
            "nickname_id", "account_nickname",
        )
        read_only_fields = ("id", "is_primary", "source", "created_at", "updated_at")
        validators = []

    def to_internal_value(self, data):
        from .platform_accounts import map_identity_alias

        data = dict(data)
        map_identity_alias(data, "nickname_id", "handle", normalize=normalize_tiktok_username, max_length=255)
        map_identity_alias(data, "account_nickname", "display_name", max_length=160)
        return super().to_internal_value(data)

    def validate_platform(self, value):
        value = str(value).strip().lower()
        if value not in InfluencerPlatformAccount.Platform.values:
            raise serializers.ValidationError("Unsupported account platform.")
        return value

    def validate_handle(self, value):
        value = normalize_tiktok_username(value)
        if len(value) > 255:
            raise serializers.ValidationError("Handle must have at most 255 characters.")
        return value

    def validate(self, attrs):
        if attrs.get("platform") == "tiktok" and attrs.get("handle") and not is_valid_tiktok_username(attrs["handle"]):
            raise serializers.ValidationError({"handle": "Invalid TikTok username."})
        return attrs

    def get_is_primary(self, obj):
        return obj.platform == str(obj.influencer.platform or "").strip().lower()


class InfluencerArchiveSummarySerializer(InfluencerNicknameSerializer):
    class Meta:
        model = Influencer
        fields = ("id", "code", "platform", "nickname_id", "account_nickname", "updated_at")
        read_only_fields = fields


class InfluencerFormSerializer(InfluencerSerializer):
    nickname_id = serializers.SerializerMethodField()
    account_nickname = serializers.SerializerMethodField()
    profile = serializers.SerializerMethodField()
    contacts = serializers.SerializerMethodField()
    platform_accounts = serializers.SerializerMethodField()
    archive_group_id = serializers.SerializerMethodField()
    group_version = serializers.SerializerMethodField()
    related_archives = serializers.SerializerMethodField()
    contact_sharing = serializers.SerializerMethodField()

    class Meta(InfluencerSerializer.Meta):
        fields = InfluencerSerializer.Meta.fields + (
            "platform_accounts", "nickname_id", "account_nickname",
            "archive_group_id", "group_version", "related_archives", "contact_sharing",
        )

    def _group_data(self, obj):
        if not hasattr(obj, "_archive_group_data"):
            from .archive_associations import get_related_archives

            obj._archive_group_data = get_related_archives(
                user=self.context["request"].user, influencer_id=obj.pk, for_form=True,
            )
        return obj._archive_group_data

    def get_archive_group_id(self, obj):
        return self._group_data(obj)["archive_group_id"]

    def get_group_version(self, obj):
        return self._group_data(obj)["group_version"]

    def get_related_archives(self, obj):
        return self._group_data(obj)["related_archives"]

    def get_nickname_id(self, obj):
        return normalize_tiktok_username(obj.handle)

    def get_account_nickname(self, obj):
        profile = getattr(obj, "profile", None)
        return getattr(profile, "display_name", "") if profile is not None and profile.tenant_id == obj.tenant_id else ""

    def get_profile(self, obj):
        profile = getattr(obj, "profile", None)
        return InfluencerProfileSerializer(profile).data if profile is not None and profile.tenant_id == obj.tenant_id else None

    def get_contacts(self, obj):
        return InfluencerContactSerializer(obj._form_contacts, many=True).data

    def get_contact_sharing(self, obj):
        return getattr(obj, "_contact_sharing", {"shared": False, "conflicts": []})

    def get_platform_accounts(self, obj):
        from .platform_accounts import legacy_primary_account_values

        rows = list(obj._platform_account_rows)
        result = list(InfluencerPlatformAccountSerializer(rows, many=True).data)
        primary = str(obj.platform or "").strip().lower()
        if primary in InfluencerPlatformAccount.Platform.values and not any(row.platform == primary for row in rows):
            virtual = SimpleNamespace(
                **legacy_primary_account_values(obj), id=None, influencer=obj,
                source="legacy", created_at=obj.created_at, updated_at=obj.updated_at,
            )
            result.insert(0, InfluencerPlatformAccountSerializer(virtual).data)
        return result


class OutreachTaskSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    dispatcher_id = serializers.IntegerField(read_only=True)
    linked_count = serializers.SerializerMethodField()
    sample_status_summary = serializers.SerializerMethodField()
    sample_fulfillment_status_summary = serializers.SerializerMethodField()
    sample_fulfillment_count = serializers.SerializerMethodField()
    sample_fulfillment_influencer_count = serializers.SerializerMethodField()
    sample_fulfillment_completed_count = serializers.SerializerMethodField()
    sample_fulfillment_video_match_count = serializers.SerializerMethodField()
    video_match_count = serializers.SerializerMethodField()
    completion_validation = serializers.SerializerMethodField()
    store_name = serializers.CharField(source="store.name", read_only=True)
    owner_name = serializers.SerializerMethodField()
    owner_names = serializers.SerializerMethodField()
    dispatcher_name = serializers.SerializerMethodField()

    @staticmethod
    def _user_name(user):
        return (getattr(user, "full_name", "") or getattr(user, "username", "")) if user else ""

    def get_owner_name(self, obj):
        return self._user_name(obj.owner)

    def get_owner_names(self, obj):
        return [self._user_name(owner) for owner in obj.owners.all()]

    def get_dispatcher_name(self, obj):
        return self._user_name(obj.dispatcher)

    def get_linked_count(self, obj):
        request = self.context.get("request")
        if request is not None and getattr(obj, "_active_targets", None) is None:
            from .services import _logical_outreach_target_results
            code = "influencers.outreach.view" if request.method in ("GET", "HEAD", "OPTIONS") else "influencers.outreach.manage"
            return len(_logical_outreach_target_results(user=request.user, task=obj, scope_permission=code))
        return obj.linked_count

    def _sample_summary(self, obj):
        cached = getattr(obj, "_sample_status_summary", None)
        if cached is not None:
            return cached
        counts = {status: 0 for status, _ in SampleFulfillment.Status.choices}
        prefetched_samples = getattr(obj, "_active_samples", None)
        request = self.context.get("request")
        if request is not None and prefetched_samples is None:
            from .scopes import filter_queryset
            code = "influencers.outreach.view" if request.method in ("GET", "HEAD", "OPTIONS") else "influencers.outreach.manage"
            prefetched_samples = list(filter_queryset(request.user, obj.sample_fulfillments.filter(is_deleted=False), code).select_related("influencer").prefetch_related(
                Prefetch("video_results", queryset=VideoResult.objects.filter(tenant_id=obj.tenant_id, published_at__isnull=False), to_attr="_published_video_results")
            ))
        if prefetched_samples is None:
            sample_rows = list(
                obj.sample_fulfillments.filter(
                    tenant_id=obj.tenant_id,
                    is_deleted=False,
                ).order_by("id").values_list(
                    "id",
                    "status",
                    "influencer_id",
                    "influencer__platform",
                    "influencer__handle",
                )
            )
            sample_ids = [sample_id for sample_id, *_ in sample_rows]
            published_video_rows = VideoResult.objects.filter(
                tenant_id=obj.tenant_id,
                sample_fulfillment_id__in=sample_ids,
                published_at__isnull=False,
            )
            matched_videos = published_video_rows.count()
        else:
            sample_rows = [
                (
                    sample.id,
                    sample.status,
                    sample.influencer_id,
                    sample.influencer.platform,
                    sample.influencer.handle,
                )
                for sample in prefetched_samples
            ]
            sample_ids = [sample_id for sample_id, *_ in sample_rows]
            matched_videos = sum(
                len(getattr(sample, "_published_video_results", []))
                for sample in prefetched_samples
            )
        completion_statuses = {
            SampleFulfillment.Status.PUBLISHED,
            SampleFulfillment.Status.COMPLETED,
            SampleFulfillment.Status.LIVE_CREATOR,
        }
        statuses = [status for _, status, _, _, _ in sample_rows]
        for status in statuses:
            counts[status] = counts.get(status, 0) + 1
        completed_identities = {
            influencer_identity_key(
                influencer_id=influencer_id,
                platform=platform,
                handle=handle,
            )
            for _, status, influencer_id, platform, handle in sample_rows
            if status in completion_statuses
        }
        sampled_identities = {
            influencer_identity_key(
                influencer_id=influencer_id,
                platform=platform,
                handle=handle,
            )
            for _, _, influencer_id, platform, handle in sample_rows
        }
        completed = len(completed_identities)
        summary = {
            "counts": counts,
            "status_counts": counts,
            "total": len(statuses),
            "influencer_count": len(sampled_identities),
            "completed": completed,
            "video_match_count": matched_videos,
        }
        setattr(obj, "_sample_status_summary", summary)
        return summary

    def get_sample_status_summary(self, obj):
        return self._sample_summary(obj)

    def get_sample_fulfillment_status_summary(self, obj):
        return self._sample_summary(obj)["status_counts"]

    def get_sample_fulfillment_count(self, obj):
        return self._sample_summary(obj)["total"]

    def get_sample_fulfillment_influencer_count(self, obj):
        return self._sample_summary(obj)["influencer_count"]

    def get_sample_fulfillment_completed_count(self, obj):
        return self._sample_summary(obj)["completed"]

    def get_sample_fulfillment_video_match_count(self, obj):
        return self._sample_summary(obj)["video_match_count"]

    def get_video_match_count(self, obj):
        return self._sample_summary(obj)["video_match_count"]

    def get_completion_validation(self, obj):
        summary = self._sample_summary(obj)
        target_count = obj.target_count
        target_reached = target_count > 0 and summary["influencer_count"] >= target_count
        return {
            "target_count": target_count,
            "completed_count": summary["completed"],
            "sample_count": summary["total"],
            "sampled_influencer_count": summary["influencer_count"],
            "target_positive": target_count > 0,
            "target_reached": target_reached,
            "task_completed": obj.status == OutreachTask.Status.COMPLETED,
            "status_consistent": (
                not target_reached
                or obj.status in {OutreachTask.Status.COMPLETED, OutreachTask.Status.CANCELLED, OutreachTask.Status.PAUSED}
            ),
        }

    class Meta:
        model = OutreachTask
        fields = (
            "id", "tenant_id", "task_no", "task_name", "influencer", "store", "store_name", "spu",
            "external_product_id", "sku_prefix", "product_name_snapshot", "product_match_status",
            "product_match_source", "product_matched_at", "priority", "target_count", "linked_count", "dispatcher_id",
            "owner", "owner_name", "owners", "owner_names", "dispatcher_name", "source_owner_name_snapshot", "source_dispatcher_name_snapshot",
            "dispatch_time", "outreach_at", "status", "started_at", "finalized_at",
            "paused_from_pending",
            "is_deleted", "deleted_at", "source", "external_id", "version", "notes", "dispatch_requirements",
            "sample_status_summary", "sample_fulfillment_status_summary", "sample_fulfillment_count",
            "sample_fulfillment_influencer_count",
            "sample_fulfillment_completed_count", "sample_fulfillment_video_match_count", "video_match_count",
            "completion_validation", "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "tenant_id", "task_no", "dispatcher_id", "linked_count", "status", "dispatch_time", "outreach_at",
            "started_at", "finalized_at", "product_matched_at", "is_deleted", "deleted_at", "version", "paused_from_pending",
            "source_owner_name_snapshot", "source_dispatcher_name_snapshot", "created_at", "updated_at",
        )

        extra_kwargs = {
            "influencer": {"required": False, "allow_null": True},
            "task_name": {"required": False, "allow_blank": True},
            "external_product_id": {"required": False, "allow_blank": True},
            "sku_prefix": {"required": False, "allow_blank": True},
            "target_count": {"required": False, "min_value": 0},
            "notes": {"required": False, "allow_blank": True},
            "owner": {"required": False},
            "owners": {"required": False, "allow_empty": False},
        }

    def validate_external_id(self, value):
        return value or None

    def validate_priority(self, value):
        allowed = {"low", "normal", "high", "urgent"}
        if value not in allowed:
            raise serializers.ValidationError("Priority must be low, normal, high, or urgent.")
        return value


class OutreachTaskUpdateSerializer(serializers.ModelSerializer):
    """Allow-list for task detail edits; workflow state is service-owned."""

    task_no = serializers.CharField(max_length=80, required=False)
    status = serializers.ChoiceField(choices=OutreachTask.Status.choices, required=False)

    class Meta:
        model = OutreachTask
        fields = (
            "task_no",
            "status",
            "task_name",
            "priority",
            "store",
            "external_product_id",
            "sku_prefix",
            "target_count",
            "owner",
            "owners",
            "dispatch_requirements",
        )
        extra_kwargs = {
            "task_name": {"required": False, "allow_blank": True},
            "external_product_id": {"required": False, "allow_blank": True},
            "sku_prefix": {"required": False, "allow_blank": True},
            "target_count": {"required": False, "min_value": 0},
            "owners": {"required": False, "allow_empty": False},
        }

    def validate_priority(self, value):
        allowed = {"low", "normal", "high", "urgent"}
        if value not in allowed:
            raise serializers.ValidationError("Priority must be low, normal, high, or urgent.")
        return value


class OutreachTargetSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    influencer_code = serializers.CharField(source="influencer.code", read_only=True)
    influencer_name = serializers.CharField(source="influencer.name", read_only=True)
    influencer_display_name = serializers.SerializerMethodField()
    influencer_handle = serializers.CharField(source="influencer.handle", read_only=True)
    influencer_platform = serializers.CharField(source="influencer.platform", read_only=True)

    def get_influencer_display_name(self, obj):
        return _safe_display_name(obj.influencer)

    class Meta:
        model = OutreachTarget
        fields = (
            "id", "tenant_id", "task", "influencer", "influencer_code", "influencer_name",
            "influencer_display_name", "influencer_handle",
            "influencer_platform", "first_linked_at", "outreach_result",
            "version", "notes", "is_deleted", "deleted_at", "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "tenant_id", "task", "first_linked_at", "version", "is_deleted", "deleted_at",
            "created_at", "updated_at",
        )

        extra_kwargs = {
            "influencer": {"required": True},
            "notes": {"required": False, "allow_blank": True},
            "outreach_result": {"required": False},
        }


class SampleItemSerializer(serializers.ModelSerializer):
    warehouse = serializers.PrimaryKeyRelatedField(queryset=WarehouseMaster.objects.all(), required=False, allow_null=True)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True)
    warehouse_country_code = serializers.CharField(source="warehouse.country_code", read_only=True)

    def validate_warehouse(self, value):
        request = self.context.get("request")
        if value is not None and request is not None:
            allowed = filter_master_data(
                request.user,
                WarehouseMaster.objects.filter(tenant=request.user.tenant, status="active"),
                "influencers.fulfillment.manage", "warehouses",
            )
            if not allowed.filter(pk=value.pk).exists():
                raise serializers.ValidationError("请选择有权限且启用的发货仓库")
        return value

    class Meta:
        model = SampleItem
        fields = (
            "id", "sku", "warehouse", "warehouse_code", "warehouse_name", "warehouse_country_code", "cost_version", "external_product_id", "site_code", "requested_sku", "normalized_sku",
            "matched_sku_code", "matched_legacy_sku_code", "product_name", "quantity", "cost_amount",
            "unit_cost", "cost_match_status", "cost_source", "cost_snapshot_at", "match_notes",
            "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "cost_version", "normalized_sku", "matched_sku_code", "matched_legacy_sku_code",
            "unit_cost", "cost_amount",
            "cost_match_status", "cost_source", "cost_snapshot_at", "match_notes", "created_at", "updated_at",
        )

    def validate_requested_sku(self, value):
        return value.strip() or None if value is not None else None


class SampleCompletionListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        from django.db.models.manager import BaseManager
        from .sample_completion_evidence import attach_completion_evidence
        rows = list(data.all() if isinstance(data, BaseManager) else data)
        attach_completion_evidence(rows)
        return super().to_representation(rows)


class SampleFulfillmentSerializer(serializers.ModelSerializer):
    tenant_id = serializers.IntegerField(read_only=True)
    outreach_task = serializers.PrimaryKeyRelatedField(
        queryset=OutreachTask.objects.all(), required=False, allow_null=True
    )
    outreach_target = serializers.PrimaryKeyRelatedField(
        queryset=OutreachTarget.objects.all(), required=False, allow_null=True
    )
    influencer = serializers.PrimaryKeyRelatedField(
        queryset=Influencer.objects.all(), required=False, allow_null=True
    )
    store = serializers.PrimaryKeyRelatedField(
        queryset=StoreMaster.objects.all(),
        required=False,
        allow_null=True,
    )
    owner = serializers.PrimaryKeyRelatedField(
        queryset=get_user_model().objects.all(),
        required=False,
        allow_null=True,
    )
    items = SampleItemSerializer(many=True, required=False)
    outreach_task_no = serializers.CharField(source="outreach_task.task_no", read_only=True)
    outreach_task_name = serializers.CharField(source="outreach_task.task_name", read_only=True)
    outreach_task_priority = serializers.CharField(source="outreach_task.priority", read_only=True)
    outreach_at = serializers.DateTimeField(source="_sample_outreach_at", read_only=True)
    store_name = serializers.CharField(source="store.name", read_only=True)
    cost_share_stores = serializers.SerializerMethodField()
    influencer_name = serializers.SerializerMethodField()
    influencer_display_name = serializers.SerializerMethodField()
    influencer_code = serializers.CharField(source="influencer.code", read_only=True)
    influencer_handle = serializers.CharField(source="influencer.handle", read_only=True)
    influencer_platform = serializers.CharField(source="influencer.platform", read_only=True)
    owner_name = serializers.SerializerMethodField()
    deleted_by_name = serializers.SerializerMethodField()
    video_match_count = serializers.SerializerMethodField()
    video_matches = serializers.SerializerMethodField()
    completion_evidence = serializers.SerializerMethodField()

    def get_cost_share_stores(self, obj):
        return [
            {"id": link.store_id, "name": link.store.name, "platform_name": link.store.platform.name}
            for link in getattr(obj, "_visible_cost_share_links", ())
        ]

    def get_completion_evidence(self, obj):
        if obj.status != 'completed':
            return None
        if getattr(obj, '_completion_evidence_version', None) != obj.version:
            from .sample_completion_evidence import attach_completion_evidence
            attach_completion_evidence([obj])
        return obj._completion_evidence


    @staticmethod
    def _display_name(value):
        return _safe_display_name(value)

    def get_influencer_name(self, obj):
        return self._display_name(obj.influencer)

    def get_influencer_display_name(self, obj):
        return self._display_name(obj.influencer)

    def get_owner_name(self, obj):
        return self._display_name(obj.owner)

    def get_deleted_by_name(self, obj):
        return self._display_name(obj.deleted_by)

    @staticmethod
    def _published_videos(obj):
        cached = getattr(obj, "_published_video_results", None)
        if cached is not None:
            return cached
        cached = list(
            obj.video_results.filter(
                tenant_id=obj.tenant_id,
                published_at__isnull=False,
            ).order_by(
                "-published_at", "-id"
            )[:50]
        )
        setattr(obj, "_published_video_results", cached)
        return cached

    def get_video_match_count(self, obj):
        return len(self._published_videos(obj))

    def get_video_matches(self, obj):
        return [
            {
                "id": video.id,
                "content_type": video.content_type,
                "platform": video.platform,
                "external_content_id": video.external_content_id,
                "url": video.url,
                "title": video.title,
                "published_at": video.published_at,
                "metric_date": video.metric_date,
            }
            for video in self._published_videos(obj)
        ]

    def validate(self, attrs):
        # Creation payloads must include these relations, while partial
        # updates may intentionally omit them.  Fall back to the instance so
        # validation does not reinterpret omitted fields as null.
        outreach_target = attrs.get(
            "outreach_target", getattr(self.instance, "outreach_target", None)
        )
        influencer = attrs.get("influencer", getattr(self.instance, "influencer", None))
        outreach_task = attrs.get(
            "outreach_task", getattr(self.instance, "outreach_task", None)
        )
        link_type = attrs.get("link_type", getattr(self.instance, "link_type", None))
        external_product_id = attrs.get(
            "external_product_id", getattr(self.instance, "external_product_id", "")
        )
        if link_type == "direct" and outreach_task is not None:
            raise serializers.ValidationError(
                {"link_type": "Direct samples must be standalone and cannot link to outreach tasks."}
            )
        if link_type == "direct" and outreach_target is not None:
            raise serializers.ValidationError(
                {"link_type": "Direct samples must be standalone and cannot link to outreach targets."}
            )
        # Legacy target payloads may derive influencer from the target; targetless creates cannot.
        if outreach_target is None and influencer is None:
            raise serializers.ValidationError(
                {"influencer": "This field is required when outreach_target is omitted."}
            )
        if (
            outreach_task is None
            and link_type != "direct"
            and not str(external_product_id or "").strip()
        ):
            raise serializers.ValidationError(
                {"external_product_id": "Standalone samples require an external product ID."}
            )
        return attrs

    class Meta:
        list_serializer_class = SampleCompletionListSerializer
        model = SampleFulfillment
        fields = (
            "id", "tenant_id", "fulfillment_no", "type_no", "outreach_task", "outreach_task_no", "outreach_task_name", "outreach_task_priority", "outreach_at",
            "outreach_target", "influencer", "influencer_name", "influencer_display_name", "influencer_code",
            "influencer_handle", "influencer_platform", "store", "store_name", "cost_share_stores", "owner", "owner_name",
            "source_owner_name_snapshot",
            "product_name_snapshot", "external_product_id", "sample_order_no",
            "link_type", "quick_tags", "sample_sent_at", "shipped_at", "video_deadline_at", "status", "source", "external_id", "version",
            "notes", "finalized_at", "sku_quantity", "calculated_cost",
            "is_deleted", "deleted_at", "deleted_by", "deleted_by_name", "video_match_count", "video_matches", "completion_evidence",
            "items", "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "tenant_id", "type_no", "sample_sent_at", "shipped_at", "status",
            "version", "finalized_at", "sku_quantity", "calculated_cost", "video_deadline_at", "is_deleted", "deleted_at", "deleted_by", "deleted_by_name",
            "source_owner_name_snapshot",
            "video_match_count", "video_matches", "created_at", "updated_at",
        )

        extra_kwargs = {
            "fulfillment_no": {"required": False, "allow_blank": True},
            "external_product_id": {"required": False, "allow_blank": True},
            "sample_order_no": {"required": False, "allow_blank": True},
            "source": {"required": False},
            "external_id": {"required": False, "allow_null": True, "allow_blank": True},
            "notes": {"required": False, "allow_blank": True},
        }

    def validate_external_id(self, value):
        return value or None

    def validate_quick_tags(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Quick tags must be a list.")
        normalized = []
        for raw_tag in value:
            tag = str(raw_tag or "").strip()
            if not tag:
                raise serializers.ValidationError("Quick tags cannot be empty.")
            if len(tag) > 80:
                raise serializers.ValidationError("Each quick tag must be at most 80 characters.")
            if tag not in normalized:
                normalized.append(tag)
        if len(normalized) > 20:
            raise serializers.ValidationError("At most 20 quick tags are allowed.")
        return normalized


class SampleFulfillmentUpdateSerializer(serializers.ModelSerializer):
    """Allow-list for fact edits; lifecycle metadata remains service-owned."""

    cost_share_store_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=9223372036854775807),
        required=False, write_only=True,
    )
    items = SampleItemSerializer(many=True, required=False)
    fulfillment_no = serializers.CharField(max_length=80, required=False)
    sample_sent_at = serializers.DateTimeField(
        required=False, input_formats=["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"],
        error_messages={"invalid": "请填写带时区的送样时间，精确到秒。"},
    )
    type_no = serializers.CharField(max_length=80, required=False)
    external_product_id = serializers.CharField(max_length=120, required=False)
    append_items = SampleItemSerializer(many=True, required=False, write_only=True)
    items_mode = serializers.ChoiceField(
        choices=("replace", "append"), required=False, write_only=True
    )
    confirm_terminal = serializers.BooleanField(required=False, write_only=True)
    status = serializers.ChoiceField(
        choices=(SampleFulfillment.Status.COMPLETED, SampleFulfillment.Status.CANCELLED,
                 SampleFulfillment.Status.BLACKLISTED, "blacklist_selected"),
        required=False,
    )

    def validate_status(self, value):
        # Older servers reject this command rather than cascading to other samples.
        return SampleFulfillment.Status.BLACKLISTED if value == "blacklist_selected" else value

    class Meta:
        model = SampleFulfillment
        fields = (
            "sample_order_no",
            "sample_sent_at",
            "fulfillment_no",
            "type_no",
            "external_product_id",
            "notes",
            "link_type",
            "quick_tags",
            "cost_share_store_ids",
            "status",
            "confirm_terminal",
            "items",
            "append_items",
            "items_mode",
        )
        extra_kwargs = {
            "sample_order_no": {"required": False, "allow_blank": True},
            "notes": {"required": False, "allow_blank": True},
            "quick_tags": {"required": False},
        }

    def validate_quick_tags(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Quick tags must be a list.")
        normalized = []
        for raw_tag in value:
            tag = str(raw_tag or "").strip()
            if not tag:
                raise serializers.ValidationError("Quick tags cannot be empty.")
            if len(tag) > 80:
                raise serializers.ValidationError("Each quick tag must be at most 80 characters.")
            if tag not in normalized:
                normalized.append(tag)
        if len(normalized) > 20:
            raise serializers.ValidationError("At most 20 quick tags are allowed.")
        return normalized

    def validate(self, attrs):
        if "items" in attrs and "append_items" in attrs:
            raise serializers.ValidationError(
                {"items": "Use either items replacement or append_items, not both."}
            )
        return attrs


class SkuPriceSnapshotSerializer(serializers.ModelSerializer):
    store_id = serializers.IntegerField(source="listing.store_id", read_only=True)
    store_name = serializers.CharField(source="listing.store.name", read_only=True)
    site_code = serializers.CharField(source="listing.site_code", read_only=True)
    product_id = serializers.CharField(source="listing.external_product_id", read_only=True)
    product_name = serializers.CharField(source="listing.product_name", read_only=True)
    parent_sku = serializers.CharField(source="listing.parent_sku", read_only=True)

    class Meta:
        model = SkuPriceSnapshot
        fields = (
            "id", "store_id", "store_name", "site_code", "product_id", "product_name",
            "parent_sku", "external_sku", "variant_id", "variant_name", "original_price",
            "promotion_price", "effective_price", "currency", "source_updated_at", "imported_at",
        )
