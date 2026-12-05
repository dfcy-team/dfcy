"""Background-only business classification over persisted daily job rows."""
from django.utils import timezone
CATEGORIES=('purchase','expedite','no_sales','sufficient')


def classify_decisions(decisions):
    counts=dict.fromkeys(CATEGORIES,0);missing=0;rows=0
    for decision in decisions:
        rows+=1
        if not isinstance(decision,dict) or decision.get('category') not in {'purchase','expedite','no_sales','sufficient','inactive','hidden','unavailable'} or type(decision.get('requires_expedite')) is not bool:
            missing+=1;continue
        category=decision['category']
        if category in ('purchase','no_sales','sufficient'):counts[category]+=1
        if decision['requires_expedite']:counts['expedite']+=1
    return counts,rows,missing


def business_counts_for(actor,country_id,daily_id,params=None):
    """Called by background precompute only, never the HTTP reader."""
    import uuid,hashlib,json
    from .inventory_dashboard_precompute_enrichment import _dashboard_cache
    from apps.supply_chain.models import ReplenishmentCalculationJob,ReplenishmentCalculationRow
    from apps.commerce.country_decisions import skus_for
    result={'business_counts':dict.fromkeys(CATEGORIES,None),'business_counts_meta':dict(status='unavailable',scope='country',unit='SKU',job_id=daily_id,generated_at=timezone.now().isoformat(),basis='persisted_business_decision_v1',coverage={'rows':0,'classified_rows':0,'missing_category_rows':None},filters_applied={'warehouse':False,'category':False},reason=None)}
    meta=result['business_counts_meta']
    stage='job_metadata'
    try:
        identifier=uuid.UUID(str(daily_id).removeprefix('daily:'))
        job=ReplenishmentCalculationJob.objects.filter(pk=identifier,tenant_id=actor.tenant_id,country_id=country_id,status='completed').first()
        if job is None or job.processed!=job.total:
            meta['reason']='completed_same_country_job_missing';return result
        # Exactly the DailyRows candidate/current-permission intersection.
        stage='visible_sku_scope'
        visible=set(skus_for(actor,job.country).values_list('pk',flat=True)) & set(job.candidate_ids)
        stage='cache_lookup'
        fingerprint=hashlib.sha256(json.dumps(sorted(visible)).encode()).hexdigest()
        cache=_dashboard_cache()
        cache_key=f'business-counts-v1:{actor.tenant_id}:{country_id}:{job.pk}:{job.updated_at.isoformat()}:{fingerprint}'
        previous=cache.get(cache_key)
        if previous is not None:
            previous['business_counts_meta']['cache_hit']=True
            return previous
        rows=ReplenishmentCalculationRow.objects.filter(job_id=job.pk) # job tenant/country validated above
        counts=dict.fromkeys(CATEGORIES,0);total=missing=0;last=0
        while True:
            stage='job_rows_page'
            page=list(rows.filter(sku_id__gt=last).order_by('sku_id').values_list('pk','sku_id','payload__business_decision')[:250])
            if not page:break
            current,n,unknown=classify_decisions(x[2] for x in page if x[1] in visible)
            for key in counts:counts[key]+=current[key]
            total+=n;missing+=unknown;last=page[-1][1]
        missing_result_rows=max(0,len(visible)-total)
        complete_counts,known_counts=covered_counts(counts,total,missing,len(visible))
        incomplete=complete_counts is None
        meta.update(status='partial' if incomplete else 'ready',job_id='daily:'+str(job.pk),source_generated_at=job.updated_at.isoformat(),coverage=dict(rows=total,classified_rows=total-missing,missing_category_rows=missing,expected_rows=len(visible),missing_result_rows=missing_result_rows),reason='missing_business_classification_or_rows' if incomplete else None)
        if complete_counts is not None:result['business_counts']=complete_counts
        elif known_counts is not None:meta['known_counts']=known_counts
        meta.update(cache_hit=False,scope_fingerprint=fingerprint,immutable_job_basis='completed job rows; invalidate by job.updated_at and visible candidate fingerprint')
        cache.set(cache_key,result,timeout=86400)
        return result
    except Exception as exc:
        # Failure preserves unknown, never fabricated zeros. No error payload/data exposure.
        meta.update(status='failed',reason=type(exc).__name__,failed_stage=stage)
        return result


def covered_counts(counts,read_rows,missing_categories,expected_rows):
    if missing_categories or read_rows!=expected_rows:
        return None,counts if read_rows>missing_categories else None
    return counts,None
