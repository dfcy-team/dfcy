import csv
import hashlib
import io
import json
import zipfile
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.commerce.models import SalesOrderItem
from apps.reports import sales_archive_exports as archives
from apps.reports.models import ReportAnalysisJob, ReportExportRequest
from apps.reports.object_storage import open_verified_export
from tests.test_order_warehouse_lookup import setup_order
from tests.test_sales_management import create_order, user_for

pytestmark = pytest.mark.django_db


def prepare(order, actor, settings, tmp_path, monkeypatch):
    settings.REPORT_EXPORT_ROOT = tmp_path
    settings.REPORT_EXPORT_WRITE_STORAGE_ALIAS = ''
    monkeypatch.setattr(archives, 'BATCH_ORDERS', 2)
    monkeypatch.setattr(archives, 'READ_ORDERS', 1)
    filters = {'store_ids': [order.store_id], 'region': 'PH', 'unified_status': 'true'}
    result = archives.create_job(actor, filters)
    return ReportAnalysisJob.objects.get(pk=result['job_id']), filters


def test_zip_parts_preserve_orders_lines_counts_hashes_and_csv_safety(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    others = [create_order(order.tenant, order.store, 'archive-' + str(i)) for i in range(4)]
    original = order.items.first()
    original.pk = None
    original.external_line_id += '-second'
    original.save()
    SalesOrderItem.objects.filter(pk=original.pk).update(seller_sku='=1+1')
    job, _ = prepare(order, actor, settings, tmp_path, monkeypatch)
    archives.run_sales_archive(job.pk)
    job.refresh_from_db()
    assert job.status == 'completed', job.error
    assert job.worker_active is False
    export = ReportExportRequest.objects.get(pk=job.result['export']['id'])
    assert export.file_format == 'zip' and export.content_type == 'application/zip'
    assert export.row_count == 5
    with open_verified_export(export) as stored, zipfile.ZipFile(stored) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert [part['orders'] for part in manifest['parts']] == [2, 2, 1]
        assert manifest['orders'] == 5 and manifest['rows'] == 6
        found, containing = [], []
        for part in manifest['parts']:
            raw = archive.read(part['file'])
            assert hashlib.sha256(raw).hexdigest() == part['sha256']
            rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
            assert len(rows) == part['rows']
            found.extend(rows)
            if any(r['external_order_id'] == order.external_order_id for r in rows):
                containing.append(rows)
        assert len(containing) == 1
        assert len([r for r in containing[0] if r['external_order_id'] == order.external_order_id]) == 2
        assert any(r['seller_sku'] == "'=1+1" for r in found)
        assert {r['external_order_id'] for r in found} == {r.external_order_id for r in [order, *others]}
        assert all(r['country_code'] == 'PH' and r['currency'] == 'PHP' for r in found)
        assert all(r['unified_order_status'] == 'completed' for r in found)


def test_archive_submission_is_deduplicated_and_owner_scoped(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    job, filters = prepare(order, actor, settings, tmp_path, monkeypatch)
    assert archives.create_job(actor, filters)['job_id'] == job.pk
    other = user_for(order.tenant, 'other-archive-owner')
    other.is_superuser = True
    other.save(update_fields=['is_superuser'])
    with pytest.raises(Http404):
        archives.get_job(other, job.pk)
    job.expires_at = timezone.now() - timedelta(seconds=1)
    job.save(update_fields=['expires_at'])
    assert archives.get_job(actor, job.pk)['status'] == 'expired'


def test_revoked_permission_never_generates_file(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    job, _ = prepare(order, actor, settings, tmp_path, monkeypatch)
    actor.is_superuser = False
    actor.save(update_fields=['is_superuser'])
    archives.run_sales_archive(job.pk)
    job.refresh_from_db()
    assert job.status == 'failed' and job.worker_active is False
    assert not ReportExportRequest.objects.exists()


def test_failed_upload_never_publishes_completed_export(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    job, _ = prepare(order, actor, settings, tmp_path, monkeypatch)
    with patch.object(archives, 'write_export', side_effect=ValidationError('文件保存失败')):
        archives.run_sales_archive(job.pk)
    job.refresh_from_db()
    assert job.status == 'failed' and job.worker_active is False
    assert not ReportExportRequest.objects.exists()


def test_archive_size_cap_remains_bounded(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    job, _ = prepare(order, actor, settings, tmp_path, monkeypatch)
    monkeypatch.setattr(archives, 'MAX_BYTES', 1)
    archives.run_sales_archive(job.pk)
    job.refresh_from_db()
    assert job.status == 'failed' and '32MiB' in job.error
    assert not ReportExportRequest.objects.exists()


def test_cancelled_job_cannot_publish_result(setup_order, settings, tmp_path, monkeypatch):
    order, actor, _ = setup_order
    job, _ = prepare(order, actor, settings, tmp_path, monkeypatch)
    original = archives._archive_rows
    def cancel_after_read(queryset):
        for row in original(queryset):
            yield row
        ReportAnalysisJob.objects.filter(pk=job.pk).update(status='cancelled')
    monkeypatch.setattr(archives, '_archive_rows', cancel_after_read)
    archives.run_sales_archive(job.pk)
    job.refresh_from_db()
    assert job.status == 'cancelled' and job.worker_active is False
    assert not ReportExportRequest.objects.exists()
