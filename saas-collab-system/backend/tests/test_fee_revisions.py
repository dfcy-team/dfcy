from unittest.mock import patch

import pytest

from apps.finance.warehouse_bill_uploads import process_job
from apps.finance.warehouse_fee_models import WarehouseFee
from tests.test_warehouse_bill_uploads import context, URL
from tests.test_warehouse_file_registration import upload

pytestmark = pytest.mark.django_db


def candidate(client, job):
    endpoint = URL + str(job.pk) + '/'
    with patch('apps.finance.warehouse_bill_uploads.enqueue'):
        result = client.post(endpoint, dict(operation='parse', version=job.version, options=job.overrides), format='json')
    assert result.status_code == 202, result.data
    job.refresh_from_db()
    process_job(str(job.pk), job.version, 'parse')
    job.refresh_from_db()
    return endpoint


@pytest.mark.parametrize('operation', ['adopt_revision', 'reject_revision'])
def test_candidate_is_separate_until_decided(context, operation):
    client, user, _, wh = context
    job = upload(context, '2')
    original = job.rows.get(number=1)
    old_version = job.version
    from apps.finance.warehouse_bill_uploads import normalize_rows

    def altered(*args):
        for row in normalize_rows(*args):
            if getattr(row, 'number', None) == 1:
                row.error = '新增风险'
                row.status = 'error'
            yield row

    with patch('apps.finance.warehouse_bill_uploads.normalize_rows', side_effect=altered):
        url = candidate(client, job)
    assert job.status == 'review'
    assert job.rows.get(number=1).pk == original.pk
    revision = job.summary['candidate']['id']
    diff = client.get(url, {'revision': revision}).data['data']
    assert diff['counts'] == {'changed': 1, 'unchanged': 1}
    assert diff['results'][0]['after']['error'] == '新增风险'
    assert client.post(url, dict(operation='register', rows=[1], version=job.version,
                                 coverage_confirmed=True), format='json').status_code == 400
    decision = dict(operation=operation, version=job.version, revision=revision)
    assert client.post(url, decision, format='json').status_code == 400
    result = client.post(url, {**decision, 'reason': '核对出库证据'}, format='json')
    assert result.status_code == 200, result.data
    job.refresh_from_db()
    assert job.status == 'ready'
    assert job.rows.get(number=1).status == ('error' if operation == 'adopt_revision' else 'valid')
    assert client.get(url, {'revision': revision}).data['data']['results'][0]['before']['status'] == 'valid'
    assert client.post(url, dict(operation='register', rows=[1], version=old_version,
                                 coverage_confirmed=True), format='json').status_code == 400
    assert not WarehouseFee.objects.exists()


def test_reparse_failure_keeps_rows_and_summary(context):
    job = upload(context)
    rows = list(job.rows.order_by('number').values())
    with patch('apps.finance.warehouse_bill_uploads.normalize_rows', side_effect=ValueError):
        candidate(context[0], job)
    assert job.status == 'failed'
    assert job.summary['file_total'] == '10.000000'
    assert list(job.rows.order_by('number').values()) == rows


def test_draft_or_manual_correction_blocks_reparse(context):
    client, user, _, _ = context
    job = upload(context)
    url = URL + str(job.pk) + '/'
    job.overrides['_row_edits'] = {'old': {'reason': '人工决定'}}
    job.save(update_fields=['overrides'])
    body = dict(operation='parse', version=job.version)
    assert client.post(url, body, format='json').status_code == 400
    job.overrides.pop('_row_edits')
    job.save(update_fields=['overrides'])
    assert client.post(url, dict(operation='save_drafts', version=job.version, rows=[2]), format='json').status_code == 200
    job.refresh_from_db()
    body['version'] = job.version
    assert client.post(url, body, format='json').status_code == 400
    assert not job.revisions.exists()


def test_revision_integrity_error_rolls_back_replacement(context):
    job = upload(context)
    client = context[0]
    url = candidate(client, job)
    old = list(job.rows.values_list('pk', flat=True))
    rev = job.revisions.get()
    rev.pages.all().delete()
    result = client.post(url, dict(operation='adopt_revision', version=job.version,
                                  revision=rev.pk, reason='核对'), format='json')
    assert result.status_code == 400
    assert list(job.rows.values_list('pk', flat=True)) == old
    assert not WarehouseFee.objects.exists()


def test_candidate_lists_removed_and_added_and_rejects_stale_decision(context):
    from apps.finance.warehouse_bill_uploads import normalize_rows
    client = context[0]
    job = upload(context)

    def replaced(*args):
        for row in normalize_rows(*args):
            if getattr(row, 'number', None) == 1:
                row.source['row'] = 88
                row.source['source_rows'] = [88]
            yield row

    with patch('apps.finance.warehouse_bill_uploads.normalize_rows', side_effect=replaced):
        url = candidate(client, job)
    rev = job.revisions.get()
    assert rev.counts == {'removed': 1, 'added': 1, 'unchanged': 1}
    decision = dict(operation='reject_revision', revision=rev.pk, version=job.version, reason='核实移除行')
    assert client.post(url, decision, format='json').status_code == 200
    assert client.post(url, decision, format='json').status_code == 400
    assert job.rows.get(number=1).source['row'] != 88


def test_changing_original_blocks_adoption(context):
    from apps.finance.warehouse_bill_uploads import source_path
    client = context[0]
    job = upload(context)
    url = candidate(client, job)
    with source_path(job).open('ab') as stream:
        stream.write(b'test-changed')
    response = client.post(url, dict(operation='adopt_revision', revision=job.revisions.get().pk,
                                    version=job.version, reason='核准'), format='json')
    assert response.status_code == 400
    job.refresh_from_db()
    assert job.status == 'review'
    assert not WarehouseFee.objects.exists()
