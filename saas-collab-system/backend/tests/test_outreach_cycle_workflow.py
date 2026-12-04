from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.influencers.management.commands import capture_outreach_cycle_samples as capture_command
from apps.influencers.models import OutreachCycleSnapshot
from apps.influencers.outreach_cycle_scheduler import run_one_due_capture
from apps.influencers.outreach_cycle_sent import record_sent_evidence
from apps.influencers.services import create_outreach_task, transition_outreach_task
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
