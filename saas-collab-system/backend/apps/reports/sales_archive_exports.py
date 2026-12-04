"""Owner-scoped sales ZIP jobs, one bounded batch at a time."""
import csv
import hashlib
import json
import time
import zipfile
from datetime import timedelta
from tempfile import TemporaryFile

from celery import shared_task
from django.conf import settings
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import connection, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError

from apps.common.security import sanitize_sensitive_data
from apps.tenants.models import Tenant
from .export_services import (REPORT_FILTERS, SALES_EXPORT_COLUMNS, _apply_filters, _safe_csv_value,
    _scope_snapshot, _source_queryset, _write_audit, validate_export_access)
from .models import ReportAnalysisJob, ReportExportAuditLog, ReportExportRequest
from .object_storage import MAX_BYTES, write_export

BATCH_ORDERS = 10000
READ_ORDERS = 1000
JOB_KIND = 'sales_archive_export'
QUEUE = 'sales-exports'


def _fingerprint(user, filters):
    validate_export_access(user, 'sales_details', 'sales_management.export')
    scopes = _scope_snapshot(user, 'sales_management.export', 'sales_management.sales')
    payload = [JOB_KIND, user.tenant_id, user.pk, filters, scopes]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def job_data(job):
    result = job.result or {}
    expired = job.expires_at <= timezone.now() and job.status not in ('completed', 'failed', 'cancelled')
    return {'job_id': job.pk, 'status': 'expired' if expired else job.status,
        'progress': result.get('progress', {}), 'export': result.get('export') if job.status == 'completed' else None,
        'error': '导出任务已过期，请重新申请。' if expired else job.error}


def get_job(user, job_id):
    job = get_object_or_404(ReportAnalysisJob, pk=job_id, tenant_id=user.tenant_id,
        requested_by=user, config__kind=JOB_KIND)
    if _fingerprint(user, job.config['filters']) != job.fingerprint:
        raise PermissionDenied('导出权限或范围已变化，请重新申请。')
    return job_data(job)


def create_job(user, filters):
    if not isinstance(filters, dict) or sanitize_sensitive_data(filters) != filters:
        raise ValidationError('导出筛选条件无效。')
    if set(filters) - set(REPORT_FILTERS['sales_details']):
        raise ValidationError('导出包含不支持的筛选条件。')
    fingerprint = _fingerprint(user, filters)
    now = timezone.now()
    with transaction.atomic():
        Tenant.objects.select_for_update().get(pk=user.tenant_id)
        active = ReportAnalysisJob.objects.filter(config__kind=JOB_KIND,
            expires_at__gt=now, status__in=('queued', 'running'))
        existing = active.filter(tenant_id=user.tenant_id, requested_by=user,
            fingerprint=fingerprint).order_by('-pk').first()
        if existing:
            return job_data(existing)
        if active.filter(tenant_id=user.tenant_id).exists() or active.count() >= 5:
            raise Throttled(detail='已有分批导出正在排队或生成，请完成后再提交。')
        job = ReportAnalysisJob.objects.create(tenant_id=user.tenant_id, requested_by=user,
            fingerprint=fingerprint, config={'kind': JOB_KIND, 'filters': filters},
            expires_at=now + timedelta(minutes=15))

        def enqueue():
            try:
                run_sales_archive.apply_async(args=[job.pk], queue=QUEUE, retry=False)
            except Exception:
                ReportAnalysisJob.objects.filter(pk=job.pk, status='queued').update(
                    status='failed', error='导出队列暂不可用，请稍后重新申请。')
        transaction.on_commit(enqueue)
    job.refresh_from_db()
    return job_data(job)


def _archive_rows(queryset):
    from apps.sales_management.order_status import ORDER_STATES, annotate_order_states
    fields = {'platform': 'platform__platform_type', 'store_code': 'store__code',
        'external_order_id': 'external_order_id', 'created_at_utc': 'created_at_utc',
        'updated_at_utc': 'updated_at_utc', 'normalized_status': 'normalized_status',
        'currency': 'currency', 'order_total_amount': 'order_total_amount',
        'external_line_id': 'items__external_line_id', 'seller_sku': 'items__seller_sku',
        'item_name': 'items__item_name_snapshot', 'quantity': 'items__quantity',
        'sale_unit_price': 'items__sale_unit_price', 'line_total_amount': 'items__line_total_amount'}
    rows = annotate_order_states(queryset).order_by('pk', 'items__pk').values(
        'pk', 'region', 'store__country_code', 'order_state', *fields.values())
    for row in rows.iterator(chunk_size=250):
        value = {key: row[source] for key, source in fields.items()}
        for key in ('created_at_utc', 'updated_at_utc'):
            value[key] = value[key].isoformat() if value[key] else ''
        value.update(country_code=row['region'] or row['store__country_code'],
            unified_order_status=row['order_state'], unified_order_status_label=ORDER_STATES[row['order_state']])
        yield row['pk'], value


class _CSVHashWriter:
    def __init__(self, target):
        self.target, self.digest = target, hashlib.sha256()

    def write(self, text):
        data = text.encode('utf-8')
        self.digest.update(data)
        self.target.write(data)
        return len(text)


def _build_archive(job, target, selected, scoped, guard, progress):
    # Freeze only IDs on disk; keep request-size data out of RAM and the job table.
    with TemporaryFile(mode='w+t', encoding='ascii') as identities:
        upper = selected.order_by('-pk').values_list('pk', flat=True).first() or 0
        cursor, total = 0, 0
        while True:
            guard()
            ids = list(selected.filter(pk__gt=cursor, pk__lte=upper).order_by('pk').values_list('pk', flat=True)[:READ_ORDERS])
            if not ids:
                break
            identities.writelines(str(pk) + '\n' for pk in ids)
            total += len(ids)
            cursor = ids[-1]
            progress({'phase': 'selecting', 'orders_selected': total})
        identities.seek(0)
        parts, exported, rows_total = [], 0, 0
        total_batches = max(1, (total + BATCH_ORDERS - 1) // BATCH_ORDERS)
        with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for number in range(1, total_batches + 1):
                name, rows_count, order_count = f'orders-{number:04d}.csv', 0, 0
                with archive.open(name, 'w') as entry:
                    output = _CSVHashWriter(entry)
                    output.write('\ufeff')
                    writer = csv.DictWriter(output, fieldnames=[*SALES_EXPORT_COLUMNS,
                        'country_code', 'unified_order_status', 'unified_order_status_label'], lineterminator='\r\n')
                    writer.writeheader()
                    for _ in range(BATCH_ORDERS // READ_ORDERS):
                        guard()
                        ids = [int(line) for _, line in zip(range(READ_ORDERS), identities)]
                        if not ids:
                            break
                        seen = set()
                        for pk, row in _archive_rows(scoped.filter(pk__in=ids)):
                            seen.add(pk)
                            writer.writerow({key: _safe_csv_value(value) for key, value in row.items()})
                            rows_count += 1
                        if seen != set(ids):
                            raise ValidationError('选中订单在生成期间不可用，请按当前数据重新导出。')
                        order_count += len(ids)
                        exported += len(ids)
                        progress({'phase': 'writing', 'orders_done': exported, 'orders_total': total,
                            'batches_done': number - 1, 'batches_total': total_batches})
                        if target.tell() > MAX_BYTES:
                            raise ValidationError('压缩包超过32MiB上限，请缩小日期或店铺范围后重试。')
                parts.append({'file': name, 'orders': order_count, 'rows': rows_count,
                    'sha256': output.digest.hexdigest()})
                rows_total += rows_count
            manifest = {'orders': total, 'rows': rows_total, 'parts': parts,
                'generated_at': timezone.now().isoformat(), 'filters': job.config['filters'],
                'amount_basis': '每行保留来源币种；normalized_status为来源状态，unified_order_status为统一订单状态。',
                'selection': '按生成时保存数据选取；新增订单不进入已选取的批次。'}
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        if target.tell() > MAX_BYTES:
            raise ValidationError('压缩包超过32MiB上限，请缩小日期或店铺范围后重试。')
    return manifest


@shared_task(ignore_result=True, acks_late=True, reject_on_worker_lost=False,
             soft_time_limit=320, time_limit=360)
def run_sales_archive(job_id):
    claimed = ReportAnalysisJob.objects.filter(pk=job_id, config__kind=JOB_KIND,
        status='queued', expires_at__gt=timezone.now()).update(status='running', worker_active=True)
    if not claimed:
        return
    job = ReportAnalysisJob.objects.select_related('requested_by', 'tenant').get(pk=job_id)
    started, original_limit = time.monotonic(), None
    try:
        if connection.vendor == 'mysql':
            with connection.cursor() as cursor:
                cursor.execute('SELECT @@SESSION.max_execution_time')
                original_limit = cursor.fetchone()[0]
                cursor.execute('SET SESSION MAX_EXECUTION_TIME=8000')

        def guard():
            if time.monotonic() - started > 300:
                raise ValidationError('导出超过5分钟处理时限，请缩小范围后重试。')
            current = ReportAnalysisJob.objects.only('status', 'expires_at').get(pk=job.pk)
            if current.status != 'running' or current.expires_at <= timezone.now():
                raise ValidationError('导出已取消或过期。')
            job.requested_by = type(job.requested_by).objects.get(pk=job.requested_by_id,
                tenant_id=job.tenant_id)
            if _fingerprint(job.requested_by, job.config['filters']) != job.fingerprint:
                raise PermissionDenied('导出权限或范围已变化，请重新申请。')

        def progress(value):
            ReportAnalysisJob.objects.filter(pk=job.pk, status='running').update(result={'progress': value})

        guard()
        scoped = _source_queryset(job.requested_by, 'sales_details')
        selected = _apply_filters(scoped, 'sales_details', job.config['filters'], user=job.requested_by)
        with TemporaryFile(mode='w+b') as target:
            manifest = _build_archive(job, target, selected, scoped, guard, progress)
            guard()
            target.seek(0)
            content = target.read(MAX_BYTES + 1)
            export = ReportExportRequest(tenant_id=job.tenant_id, requested_by=job.requested_by,
                report_type='sales_details', filters=job.config['filters'], status='completed',
                row_count=manifest['orders'], file_format='zip', finished_at=timezone.now(),
                data_scope=_scope_snapshot(job.requested_by, 'sales_management.export'),
                source_scope={'sales_management.export': _scope_snapshot(job.requested_by,
                    'sales_management.export', 'sales_management.sales')})
            write_export(export, content)
            guard()
            export.expires_at = timezone.now() + timedelta(seconds=settings.REPORT_EXPORT_TTL_SECONDS)
            with transaction.atomic():
                locked = ReportAnalysisJob.objects.select_for_update().get(pk=job.pk)
                if locked.status != 'running':
                    raise ValidationError('导出已取消。')
                export._export_service_write = True
                export.save()
                _write_audit(export, job.requested_by, ReportExportAuditLog.Action.REQUEST, 'file_completed')
                from apps.sales_management.serializers import SalesExportRequestSerializer
                value = SalesExportRequestSerializer(export).data
                # Serializer timestamps are strings; use its normal JSON-safe representation.
                ReportAnalysisJob.objects.filter(pk=job.pk, status='running').update(status='completed',
                    result={'export': dict(value), 'progress': {'phase': 'completed',
                        'orders_done': manifest['orders'], 'orders_total': manifest['orders'],
                        'batches_done': len(manifest['parts']), 'batches_total': len(manifest['parts'])}})
    except Exception as exc:
        message = '分批导出未完成，请稍后重试。'
        if isinstance(exc, (ValidationError, PermissionDenied, ModelValidationError)):
            message = str(getattr(exc, 'detail', None) or exc)[:240]
        ReportAnalysisJob.objects.filter(pk=job.pk, status='running').update(status='failed', error=message)
    finally:
        ReportAnalysisJob.objects.filter(pk=job.pk).update(worker_active=False)
        if original_limit is not None:
            with connection.cursor() as cursor:
                cursor.execute('SET SESSION MAX_EXECUTION_TIME=%s', [original_limit])
