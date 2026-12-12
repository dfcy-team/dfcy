"""Reuse a complete private preview only within its original source deadline."""
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from apps.integrations.credential_access import CredentialAccessError
from .domain import MAX_TARGETS, digest, quick_targets
from .models import Activity, Attempt, Batch, Preview, StoreLease
from .provider import authorization, get_runtime_platform_config


def source_identity(store, platform):
    try:
        auth = authorization(store, platform)
        runtime = get_runtime_platform_config(platform)
    except (ValidationError, CredentialAccessError):
        return None
    config = auth.integration_config
    if not config.network_enabled or not config.sync_read_enabled or config.status not in {'verified', 'active'}:
        return None
    # Persist only a digest, never authorization details or credentials.
    return digest({'authorization': auth.pk, 'integration': config.pk, 'shop': auth.platform_store_id,
                   'region': auth.region, 'cipher': auth.shop_cipher, 'scopes': auth.scopes,
                   'configuration': config.platform_config, 'environment': config.environment,
                   'runtime': runtime, 'business_model': store.business_model, 'country': store.country_code,
                   'currency': store.currency, 'timezone': store.timezone,
                   'live': getattr(settings, 'DISCOUNTS_LIVE_ENABLED', False),
                   'approved': getattr(settings, 'DISCOUNTS_APPROVED_PLATFORMS', ())})


def scope(request):
    return digest([{
        **{k: v for k, v in row.items() if k not in {'price', 'activity_ids'}},
        'activity_ids': sorted(row.get('activity_ids', [])),
    } for row in request.get('configs', [])])


def related_write(user, platform, store_ids, since):
    return Attempt.objects.filter(batch__tenant=user.tenant, batch__platform=platform,
        batch__source__in=['quick', 'quick_check', 'manage', 'restore'], store_id__in=store_ids).filter(
            Q(batch__created_at__gte=since) | Q(finished_at__gte=since)
            | Q(status__in=['queued', 'running', 'uncertain'])).exists()


def reusable_source(user, platform, request, stores, activities, identities):
    from .preview_read import preview_id

    if not all(identities.values()) or StoreLease.objects.filter(store_id__in=identities, batch_id__isnull=False).exists():
        return None
    now = timezone.now()
    # Sort only small batch metadata. Load at most one matching target collection.
    recent = Batch.objects.filter(tenant=user.tenant, user=user, platform=platform, source='preview_read',
        status='succeeded', finished_at__gte=now - timedelta(minutes=10)).order_by('-finished_at', '-pk').values('id', 'created_at')[:20]
    selected = {s.pk: {str(k): v for k, v in activities.items() if v['store_id'] == s.pk} for s in stores}
    for batch in recent:
        old = Preview.objects.filter(pk=preview_id(batch['id']), tenant=user.tenant, user=user, platform=platform,
            source='quick', expires_at__gt=now).only('id', 'request', 'fingerprint', 'expires_at').first()
        if not old or not old.request.get('_live_source') or scope(old.request) != scope(request):
            continue
        prior = list(Attempt.objects.filter(batch_id=batch['id']).order_by().values(
            'store_id', 'target__source_identity', 'target__source_read_at', 'target__selected'))
        if len(prior) != len(identities) or {r['store_id'] for r in prior} != set(identities):
            continue
        if any(r['target__source_identity'] != identities[r['store_id']]
               or digest(r['target__selected']) != digest(selected[r['store_id']]) for r in prior):
            continue
        started = [parse_datetime(r['target__source_read_at']) if r['target__source_read_at'] else batch['created_at'] for r in prior]
        if any(t is None or timezone.is_naive(t) or t > now for t in started):
            continue
        since = min(started)
        if related_write(user, platform, identities, since):
            continue
        targets = old.targets
        if not targets or len(targets) > MAX_TARGETS or any(t.get('status') not in {'ready', 'noop'} or not t.get('before') or t.get('children') for t in targets):
            continue
        revisions = list(Activity.objects.filter(pk__in={t.get('activity_id') for t in targets}).order_by('pk').values_list('pk', 'revision'))
        if digest({'targets': targets, 'revisions': revisions}) != old.fingerprint:
            continue
        if any(t['activity_id'] not in activities or any(
            t.get('activity_before', {}).get(k) != activities[t['activity_id']].get(k)
            for k in ('name', 'start', 'end', 'kind', 'status')) for t in targets):
            continue
        items = [{**t['before'], 'activity_id': t['activity_id']} for t in targets]
        result = quick_targets(request['configs'], activities, items, {s.pk: s for s in stores}, platform)
        for target in result:
            target['source_scope'] = 'quick'
        if old.expires_at <= timezone.now() or related_write(user, platform, identities, since):
            continue
        return old.expires_at, since, result
    return None
