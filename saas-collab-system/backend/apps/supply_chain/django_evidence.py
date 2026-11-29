"""Django factory for the candidate bridge; authorization remains at call sites."""
from .job_evidence import JobEvidence
import os


def for_job(actor, job, *, settings=None, storages=None):
    if settings is None:
        from django.conf import settings
    enabled = getattr(settings, 'REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED', None)
    if enabled is None:
        flag = os.environ.get('REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED', 'false').lower()
        if flag not in {'true', 'false', '1', '0'}:
            raise ValueError('Invalid evidence write environment flag')
        enabled = flag in {'true', '1'}
    if type(enabled) is not bool:
        raise ValueError('Evidence write setting must be boolean')
    # Reads must remain available after disabling new object writes.
    alias = getattr(settings, 'REPLENISHMENT_EVIDENCE_STORAGE_ALIAS', 'raw_oss')
    if alias != 'raw_oss':
        raise ValueError('Unsupported evidence storage alias')
    if type(actor.tenant_id) is not int or actor.tenant_id != job.tenant_id:
        raise ValueError('Job tenant access mismatch')
    def resolve_storage():
        configured = storages
        if configured is None:
            from django.core.files.storage import storages as configured
        return configured[alias]
    return JobEvidence(resolve_storage,
        namespace=getattr(settings, 'RAW_PAYLOAD_STORAGE_NAMESPACE', ''),
        actor_tenant_id=actor.tenant_id, job_tenant_id=job.tenant_id,
        job_country_id=job.country_id, write_enabled=enabled)
