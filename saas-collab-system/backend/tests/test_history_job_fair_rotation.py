from datetime import timedelta
import importlib.util
from pathlib import Path

import pytest
from django.utils import timezone

from apps.integrations.models import SyncJob, SyncSchedulerHeartbeat
from tests.test_shopee_tiktok_finance_ingestion import _finance_scope


pytestmark = pytest.mark.django_db
from apps.integrations import sync_dispatch_policy as policy


@pytest.fixture
def jobs():
    tenant, _store, config, authorization, first, run = _finance_scope("shopee")
    run.delete()
    first.resource_type = SyncJob.ResourceType.SALES_ORDER
    first.save(update_fields=["resource_type"])
    # Fairness operates on scheduler IDs; nullable subjects avoid violating the
    # VM single-job-per-store/resource constraint. No provider execution occurs.
    created = [first]
    for _ in range(100):
        created.append(SyncJob.objects.create(
            tenant=tenant, integration_config=config, store_authorization=None,
            resource_type=SyncJob.ResourceType.SALES_ORDER,
        ))
    return created


def test_history_global_job_fairness_sees_past_first_hundred(jobs):
    now = timezone.now()
    # Oldest served job sits beyond the 100-job baseline window.
    SyncSchedulerHeartbeat.objects.create(key=f"fairjob:history:{jobs[0].pk}", last_seen_at=now)
    SyncSchedulerHeartbeat.objects.create(
        key=f"fairjob:history:{jobs[100].pk}", last_seen_at=now - timedelta(minutes=5)
    )
    ids = policy.fair_job_ids(SyncJob.objects.filter(pk__in=[j.pk for j in jobs]), "history", 1)
    assert ids[0] == jobs[1].pk  # never served outranks served jobs
    assert jobs[100].pk in ids  # a later ID is considered despite >100 same-resource jobs
    served_ids = policy.fair_job_ids(
        SyncJob.objects.filter(pk__in=[jobs[0].pk, jobs[100].pk]), "history", 1
    )
    assert served_ids[0] == jobs[100].pk  # older service timestamp wins among served jobs


def test_history_job_service_is_lane_specific_and_daily_compatibility(jobs):
    now = timezone.now()
    policy.mark_served(jobs[0], "history", now)
    assert SyncSchedulerHeartbeat.objects.filter(key=f"fairjob:history:{jobs[0].pk}").exists()
    assert SyncSchedulerHeartbeat.objects.filter(key="fair:history:sales_order").exists()
    policy.mark_served(jobs[0], "daily", now)
    assert SyncSchedulerHeartbeat.objects.filter(key="fair:daily:sales_order").exists()
    assert SyncSchedulerHeartbeat.objects.filter(key=f"fairjob:history:{jobs[0].pk}").exists()
