from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.influencers.management.commands import capture_outreach_cycle_samples as capture_command
from apps.influencers.models import Influencer, OutreachCycleSnapshot, SampleFulfillment
from apps.influencers.management.commands.capture_daily_pending_outreach import eligible_entries
from apps.influencers.outreach_core import count_system_sample_creators
from apps.influencers.outreach_cycle_scheduler import run_one_due_capture
from apps.influencers.outreach_cycle_sent import record_sent_evidence
from apps.influencers.services import _cas_state_update, create_outreach_task, transition_outreach_task
from apps.integrations.models import (
    ConnectionCapability,
    MarketplaceStoreAuthorization,
    PlatformIntegrationConfig,
    authorization_service_write,
    marketplace_active_identity_key,
    marketplace_identity_key,
    marketplace_store_binding_key,
)
from apps.tenants.models import Tenant
from tests.test_influencer_fulfillment import make_bd_owner, store_for, user_with_permissions


@pytest.mark.django_db
def test_outreach_cycle_workflow_from_baseline_to_final_card(monkeypatch):
    tenant = Tenant.objects.create(name="Funnel Workflow", code="funnel-workflow")
    user, api = user_with_permissions(
        tenant, "funnel-operator", "influencers.outreach.view",
        "influencers.outreach.manage", "integrations.run_live_readonly",
    )
    make_bd_owner(tenant, user)
    user.is_superuser = True
    user.save(update_fields=["is_superuser"])
    store = store_for(tenant, "funnel-tiktok")
    config = PlatformIntegrationConfig.objects.create(
        tenant=tenant, platform="tiktok", account_alias="Funnel fixture", environment="production", created_by=user,
    )
    with authorization_service_write():
        auth = MarketplaceStoreAuthorization.objects.create(
            tenant=tenant, store=store, integration_config=config, platform="tiktok", region="PH",
            platform_store_id="fixture-shop", merchant_subject_id="fixture-merchant",
            shop_cipher="fixture-shop-cipher", token_id="fixture-token", credential_id="placeholder-reference",
            scopes=["seller.affiliate_collaboration.read"], status="active", created_by=user, updated_by=user,
            platform_identity_key=marketplace_identity_key("tiktok", "PH", "fixture-shop"),
            active_platform_identity_key=marketplace_active_identity_key("tiktok", "PH", "fixture-shop"),
            active_store_binding_key=marketplace_store_binding_key(tenant.pk, "tiktok", store.pk),
        )
    ConnectionCapability.objects.create(authorization=auth, capability_code="AFFILIATE", read_enabled=True, status="active")
    task = create_outreach_task(user=user, validated_data={
        "task_no": "CYCLE-WORKFLOW", "store": store, "owner": user, "external_product_id": "demo-product",
    })
    now = datetime(2026, 11, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    client = Mock()
    monkeypatch.setattr(capture_command, "TikTokReadonlyClient", Mock(return_value=client))

    def item(i, status="PENDING"):
        return {
            "id": f"application-{i}", "creator": {"creator_open_id": f"creator-{i}"},
            "product": {"id": "demo-product"}, "status": status,
        }

    def returns(rows):
        client._request.return_value = {"data": {"total_count": len(rows), "sample_applications": rows}}

    client._request.return_value = {"data": None}
    with pytest.raises(CommandError, match="without storing a snapshot"):
        call_command("capture_outreach_cycle_samples", tenant_id=tenant.pk, task_id=task.pk, actor_id=user.pk,
                     commit=True, stdout=StringIO())
    assert not OutreachCycleSnapshot.objects.filter(task=task).exists()
    client._request.reset_mock()

    returns([item(999, "SHIPPED")])
    call_command("capture_outreach_cycle_samples", tenant_id=tenant.pk, task_id=task.pk, actor_id=user.pk,
                 commit=True, stdout=StringIO())
    now += timedelta(seconds=10)
    task = transition_outreach_task(user=user, task=task, status="in_progress", expected_version=task.version)
    entries = ((tenant.pk, task.pk, user.pk),)
    cache = Mock()
    cache.exists.return_value = False
    now += timedelta(days=6)
    assert run_one_due_capture(entries, redis_client=cache, now=now)["status"] == "no_due_capture"
    assert client._request.call_count == 1
    now += timedelta(days=1)
    returns([item(999, "SHIPPED"), *[item(i) for i in range(30)]])
    assert run_one_due_capture(entries, redis_client=cache, now=now)["status"] == "processed"
    assert run_one_due_capture(entries, redis_client=cache, now=now)["status"] == "no_due_capture"
    now += timedelta(days=3)
    task = transition_outreach_task(user=user, task=task, status="completed", expected_version=task.version)
    now += timedelta(minutes=1)
    returns([item(999, "SHIPPED"), *[item(i, "SHIPPED" if i < 18 else "PENDING") for i in range(36)]])
    assert run_one_due_capture(entries, redis_client=cache, now=now)["status"] == "processed"
    assert run_one_due_capture(entries, redis_client=cache, now=now)["status"] == "no_due_capture"
    assert client._request.call_count == 3
    assert sorted(OutreachCycleSnapshot.objects.filter(task=task).values_list("kind", flat=True)) == ["baseline", "final", "periodic"]
    route = f"/api/internal/influencers/outreach-tasks/{task.pk}/"
    data = api.get(route).data["data"]["outreach_cycle"]
    assert (data["applications"], data["approved"], data["invited"], data["sample_approval_rate"]) == (36, 18, None, "50.00%")
    assert data["creator_response_rate"] is None

    sent_at = task.outreach_at.isoformat()
    send_export = {
        "version": 1, "tenant_id": tenant.pk, "task_id": task.pk, "store_id": store.pk,
        "product_id": task.external_product_id, "starts_at": sent_at,
        "ends_at": task.finalized_at.isoformat(), "channels": ["target_invitation", "affiliate_im"], "complete": True,
        "events": [{"event_id": f"sent-{i}", "creator_open_id": f"creator-{i}", "sent_at": sent_at,
                    "channel": "target_invitation", "outcome": "sent"} for i in range(240)],
    }
    send_export["events"].extend([
        {"event_id": "duplicate-creator", "creator_open_id": "creator-0", "sent_at": sent_at,
         "channel": "affiliate_im", "outcome": "sent"},
        {"event_id": "failed-send", "creator_open_id": "creator-new", "sent_at": sent_at,
         "channel": "affiliate_im", "outcome": "failed"},
    ])
    record_sent_evidence(task=task, actor=user, commit=True, document=send_export)
    data = api.get(route).data["data"]["outreach_cycle"]
    assert (data["invited"], data["applications"], data["approved"]) == (240, 36, 18)
    assert (data["creator_response_rate"], data["sample_approval_rate"], data["outreach_conversion_rate"]) == (
        "15.00%", "50.00%", "7.50%",
    )

    start = int(task.started_at.timestamp())
    end = int(task.finalized_at.timestamp())
    returns([
        {**item(1000, "SHIPPED"), "create_time": start - 1},
        {**item(1001, "WITHDRAW_CANCELLED"), "create_time": start + 1},
        {**item(1002, "AWAITING_SHIPMENT"), "create_time": end},
        {**item(1003, "COMPLETED"), "create_time": end + 1},
    ])
    assert run_one_due_capture(entries, redis_client=cache, now=now, use_completed_window=True)["status"] == "processed"
    assert run_one_due_capture(entries, redis_client=cache, now=now, use_completed_window=True)["status"] == "no_due_capture"
    observed = api.get(route).data["data"]["outreach_cycle"]
    assert observed["source"] == "application_create_time"
    assert (observed["applications"], observed["approved"], observed["reviewed"]) == (2, 1, False)

    first_start = task.started_at.isoformat()
    exact_send_export = {
        **send_export, "starts_at": first_start,
        "events": [{**event, "sent_at": first_start} for event in send_export["events"]],
    }
    with pytest.raises(ValueError, match="cover through"):
        record_sent_evidence(task=task, actor=user, use_completed_window=True, document={
            **exact_send_export, "ends_at": (task.finalized_at - timedelta(seconds=1)).isoformat(),
        })
    result, _ = record_sent_evidence(
        task=task, actor=user, commit=True, use_completed_window=True, document=exact_send_export,
    )
    assert len(result.creator_digests) == 240
    observed = api.get(route).data["data"]["outreach_cycle"]
    assert (observed["invited"], observed["creator_response_rate"], observed["outreach_conversion_rate"]) == (
        240, "0.83%", "0.42%",
    )

    preview = StringIO()
    now += timedelta(days=7)
    call_command("capture_outreach_cycle_samples", tenant_id=tenant.pk, task_id=task.pk, actor_id=user.pk,
                 preview_task_window=True, stdout=preview)
    assert "applicants=2 confirmed_approved=1 unverified_approval=0" in preview.getvalue()
    assert OutreachCycleSnapshot.objects.filter(task=task).count() == 4
    assert run_one_due_capture(entries, redis_client=cache, now=now, use_completed_window=True)["status"] == "processed"
    observed = api.get(route).data["data"]["outreach_cycle"]
    assert (observed["applications"], observed["approved"], observed["reviewed"]) == (2, 1, True)

    daily = create_outreach_task(user=user, validated_data={
        "task_no": "DAILY-WORKFLOW", "store": store, "owner": user, "external_product_id": "demo-product",
    })
    daily = transition_outreach_task(user=user, task=daily, status="in_progress", expected_version=daily.version)
    now += timedelta(minutes=1)
    _cas_state_update(daily, tenant=tenant, expected_status=daily.status, expected_version=daily.version,
                      outreach_at=daily.started_at + timedelta(seconds=30))
    daily.refresh_from_db()
    created = int(daily.started_at.timestamp())
    returns([{**item(2003, "SHIPPED"), "create_time": created}])
    with pytest.raises(CommandError, match="Pending-only query returned a different application status"):
        call_command("capture_outreach_cycle_samples", tenant_id=tenant.pk, task_id=daily.pk, actor_id=user.pk,
                     commit=True, pending_daily=True, stdout=StringIO())
    assert not OutreachCycleSnapshot.objects.filter(task=daily).exists()
    returns([
        {**item(2001), "create_time": created},
        {**item(2002), "create_time": created, "creator": {"creator_open_id": "creator-2001"}},
        {**item(2004), "create_time": created - 2},
    ])
    daily_entries = ((tenant.pk, daily.pk, user.pk),)
    preview = StringIO()
    call_command("capture_daily_pending_outreach", tenant_id=tenant.pk, actor_id=user.pk, stdout=preview)
    assert '"scoped_tasks": 1' in preview.getvalue()
    assert tuple(eligible_entries(user, now)) == daily_entries
    assert run_one_due_capture(daily_entries, redis_client=cache, now=now, pending_daily=True)["status"] == "processed"
    assert client._request.call_args.kwargs["body"] == {"product_id": "demo-product", "status": "PENDING"}
    calls = client._request.call_count
    assert run_one_due_capture(daily_entries, redis_client=cache, now=now, pending_daily=True)["status"] == "no_due_capture"
    assert client._request.call_count == calls
    assert OutreachCycleSnapshot.objects.get(task=daily).kind == "pending_day"
    assert OutreachCycleSnapshot.objects.get(task=daily).cycle_started_at == daily.started_at

    route = f"/api/internal/influencers/outreach-tasks/{daily.pk}/"
    first_core = api.get(route).data["data"]["outreach_core"]
    assert (first_core["pending_review"], first_core["total"], first_core["approved"]) == (1, 0, 0)
    for idx, status in enumerate(["shipped", "shipped", "cancelled", "shipped", "blacklisted"]):
        code = f"fixture_{0 if idx == 1 else idx}"
        creator, _ = Influencer.objects.get_or_create(
            tenant=tenant, code=code, defaults={"name": code, "platform": "tiktok", "handle": code},
        )
        sample = SampleFulfillment.objects.create(
            tenant=tenant, store=store, outreach_task=daily, owner=user, influencer=creator,
            fulfillment_no=f"SAMPLE-{idx}", request_key=f"key-{idx}",
            request_hash="a" * 64, external_product_id=daily.external_product_id,
        )
        _cas_state_update(
            sample, tenant=tenant, expected_status=sample.status, expected_version=sample.version,
            status=status, is_deleted=idx == 3, version=sample.version + 1,
        )
    core = api.get(route).data["data"]["outreach_core"]
    assert (core["pending_review"], core["total"], core["approved"], core["sent"]) == (1, 2, 2, None)
    assert core["conversion_rate"] is None

    now += timedelta(days=1)
    returns([])
    assert api.get(route).data["data"]["outreach_core"]["pending_is_today"] is False
    assert run_one_due_capture(daily_entries, redis_client=cache, now=now, pending_daily=True)["status"] == "processed"
    assert OutreachCycleSnapshot.objects.filter(task=daily, kind="pending_day").count() == 2
    assert api.get(route).data["data"]["outreach_core"]["pending_review"] == 0
    transition_outreach_task(user=user, task=daily, status="completed", expected_version=daily.version)
    now += timedelta(days=1)
    assert tuple(eligible_entries(user, now)) == ()
    assert run_one_due_capture(daily_entries, redis_client=cache, now=now, pending_daily=True)["status"] == "no_due_capture"


def test_system_sample_identity_prefers_platform_id_over_renamed_handle():
    assert count_system_sample_creators([
        (1, "tiktok", "old.handle", "6801234567890123456"),
        (2, "tiktok", "new.handle", "6801234567890123456"),
        (3, "tiktok", "@NEW.HANDLE", ""),
        (4, "tiktok", "another.handle", ""),
    ]) == 2
