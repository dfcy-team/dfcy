"""Keep the active upload intact while parsing and reviewing an alternative."""
import hashlib
import json
import zlib
from collections import Counter
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .warehouse_bill_edits import source_key
from .warehouse_fee_models import WarehouseBillUpload, WarehouseBillRow, WarehouseBillFormatRule, WarehouseFee


def ensure_unposted(job):
    if job.summary.get('actual_v15'):
        if any(r.get('decision') not in {'keep', 'check', 'incorrect'}
               for r in job.summary.get('difference_reviews', [])):
            raise ValidationError('已有差额复核记录，请先核对版本和凭证。')
        linked = job.rows.filter(fee__isnull=False)
        edits = job.overrides.get('_row_edits') or {}
        if edits and (any(set(e['changes']) != {'warehouse_id'} for e in edits.values())
                      or job.rows.filter(source__correction__isnull=False, fee__isnull=True).exists()):
            raise ValidationError('仍有未办理的人工修正或非补仓修正，请先核对。')
        if (linked.exclude(fee__status='registered').exists()
                or job.summary.get('difference_allocation') or job.summary.get('correction_warning')
                or WarehouseFee.objects.filter(tenant_id=job.tenant_id, source__sha256=job.file_hash)
                .exclude(pk__in=linked.values('fee_id')).exists()):
            raise ValidationError('存在草稿、其他版本费用、已处理差额或修正冲突，请先核对。')
        return
    if (job.rows.filter(fee__isnull=False).exists() or job.overrides.get('_row_edits')
            or job.summary.get('correction_warning') or job.summary.get('difference_allocation')
            or WarehouseFee.objects.filter(tenant_id=job.tenant_id, source__sha256=job.file_hash).exists()):
        raise ValidationError('存在草稿、已登记费用或人工修正，请先核对关联记录。')


def snapshot(row):
    return {k: getattr(row, k) for k in ('number', 'data', 'source', 'error', 'status', 'fee_id')}


def encode(value):
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode(), 1)


def decode(value):
    return json.loads(zlib.decompress(value))


def brief(row):
    if not row:
        return None
    data, source = row['data'], row['source']
    return dict(sheet=source.get('sheet'), row=source.get('row'), status=row['status'], error=row['error'],
                order=data.get('external_order_id'), store=data.get('store_id'), warehouse=data.get('warehouse_id'),
                amount=data.get('amount'), currency=data.get('currency'), rule=source.get('applied_rule'),
                risk=source.get('review_hold'), evidence=source.get('matching', {}).get('warehouse_basis'))


def compare_replacement(job, summary):
    """Only compare within the uploader's tenant and the same billing period."""
    from .warehouse_bill_parser import BillError
    previous_id = job.overrides.get('previous_upload')
    earlier = WarehouseBillUpload.objects.filter(
        tenant=job.tenant, uploaded_by=job.uploaded_by, summary__actual_v15=True,
        summary__country=summary['country'], summary__bill_month=summary['bill_month']
    ).exclude(pk=job.pk)
    if previous_id:
        previous = earlier.filter(pk=previous_id).first()
    else:
        # A changed digest under the same bill name must not bypass version review.
        hits = list(earlier.filter(file_name=job.file_name).exclude(
            status__in=['superseded','rejected','failed']).order_by('pk')[:2])
        if not hits:
            return None
        if len(hits) != 1:
            raise BillError('有多份同名历史账单，请指定要更新的版本。')
        previous = hits[0]
    if not previous or previous.status not in {'ready','completed'} or not previous.rows.exists():
        raise BillError('原账单版本不可用，请检查权限、账期和国家。')
    ensure_unposted(previous)
    previous_file = dict(id=str(previous.pk), version=previous.version, sha256=previous.file_hash,
                         name=previous.file_name)
    options = {k:v for k,v in job.overrides.items() if k != 'previous_upload'}
    revision = job.revisions.create(version=job.version, options=options, baseline=dict(
        previous.summary, previous_file=previous_file))
    return Comparison(revision, previous)


def billed_identity(row):
    # Physical cell coordinates can move. A repeated order without unique document evidence
    # cannot safely be paired by amount or position.
    data = (dict(kind=row.kind, warehouse_id=row.warehouse_id, fee_item=row.fee_item)
            if isinstance(row, WarehouseFee) else row.data)
    source = row.source
    evidence = source.get('billing_evidence') or {}
    return (data['kind'], data.get('warehouse_id'), data['fee_item'], source.get('original_order_id'),
            source.get('voucher') or source.get('billing_document') or evidence.get('document')
            or evidence.get('tracking') or (evidence.get('shipment') or {}).get('parcel'),
            bool(source.get('refund_pending') or source.get('refund_binding')))


def prior_other_charges(user, job, rows):
    """For revised workbooks require shared order evidence, not merely equal rent."""
    others = [r for r in rows if r.data['kind'] == 'other']
    if not others or not job.summary.get('charge_digest'):
        return set()
    previous = WarehouseBillRow.objects.filter(upload__tenant=user.tenant, fee__tenant=user.tenant,
        fee__bill_month=others[0].data['bill_month'], fee__country=others[0].data['country'],
        fee__warehouse_id__in={r.data.get('warehouse_id') for r in others}, fee__kind='other',
        fee__fee_item__in={r.data['fee_item'] for r in others}).exclude(upload=job)
    candidates = {}
    for prior in previous.only('upload_id', 'data', 'source').iterator(chunk_size=500):
        candidates.setdefault(prior.upload_id, set()).add(billed_identity(prior))
    if not candidates:
        return set()

    def order_keys(upload):
        for row in upload.rows.filter(data__kind='order').only('data', 'source').iterator(chunk_size=500):
            if row.source.get('original_order_id'):
                yield billed_identity(row)

    current = None
    billed = set()
    for old in WarehouseBillUpload.objects.filter(pk__in=candidates, tenant=user.tenant):
        if old.summary.get('charge_digest') != job.summary['charge_digest'] or old.processed != job.processed:
            if current is None:
                current = set(order_keys(job))
            if not current or not any(key in current for key in order_keys(old)):
                continue
        billed.update(candidates[old.pk])
    return {r.number for r in others if billed_identity(r) in billed}


def prior_charges(user, job, rows):
    """Check adopted source aliases as well as charges from renamed or reordered workbooks."""
    aliases = WarehouseBillRow.objects.filter(
        upload__tenant=user.tenant, upload__file_hash=job.file_hash, fee__tenant=user.tenant
    ).exclude(upload=job)
    if len(rows) <= 500:
        aliases = aliases.filter(number__in=[r.number for r in rows])
    blocked = set(aliases.values_list('number', flat=True))
    blocked.update(prior_other_charges(user, job, rows))
    # Without an independent voucher a second copy of the same order charge
    # must go through version comparison, even if the bytes changed.
    orders = [r for r in rows if r.data.get('kind') == 'order' and not r.source.get('refund_binding')
              and not r.source.get('refund_pending') and r.source.get('original_order_id')]
    if not orders:
        return blocked
    documents = {r.source.get('billing_document') for r in orders} - {None, ''}
    if documents:
        used = set(WarehouseFee.objects.filter(tenant=user.tenant, kind='order', reference__in=documents,
            bill_month=orders[0].data['bill_month']).exclude(status='void').values_list('warehouse_id', 'reference'))
        blocked.update(r.number for r in orders
                       if (r.data['warehouse_id'], r.source.get('billing_document')) in used)
    ids = sorted({r.source['original_order_id'] for r in orders})
    prior = set()
    fees = WarehouseFee.objects.filter(tenant=user.tenant, kind='order',
        bill_month=orders[0].data['bill_month'], source__type='warehouse_original_xlsx',
        warehouse_id__in={r.data.get('warehouse_id') for r in orders}).exclude(status='void')
    for start in range(0, len(ids), 500):
        for fee in fees.filter(source__original_order_id__in=ids[start:start+500]).only(
                'warehouse_id', 'kind', 'fee_item', 'source').iterator(chunk_size=500):
            prior.add(billed_identity(fee))
    return blocked | {r.number for r in orders if billed_identity(r) in prior}


def revision_identity(row):
    # Pair manually filled warehouse rows by the workbook's original evidence.
    key = billed_identity(row)
    if row.source.get('correction', {}).get('changes', {}).get('warehouse_id'):
        return (key[0], row.source['original_data']['warehouse_id'], *key[2:])
    return key


class Comparison:
    def __init__(self, revision, previous=None):
        self.cross_file = previous is not None
        self.revision = revision
        self.old = {}
        self.seen = set()
        self.counts = Counter()
        self.page = []
        self.number = 0
        for row in (previous or revision.upload).rows.select_related('fee').only('number', 'data', 'source', 'error', 'status', 'fee__amount', 'fee__version').order_by('number').iterator(chunk_size=500):
            key = revision_identity(row) if self.cross_file else source_key(row.source, row.data)
            if key in self.old:
                raise ValidationError('原行身份不唯一，拆并行须人工核对。')
            old = snapshot(row)
            if row.fee_id:
                old.update(registered_amount=str(row.fee.amount), fee_version=row.fee.version)
            self.old[key] = encode(old)

    def append(self, before, after):
        change = ('added' if not before else 'removed' if not after else
                  'unchanged' if brief(before) == brief(after) else 'changed')
        if before and after and (before['fee_id'] or before['source'].get('assignment')):
            original, updated = before['source'], after['source']
            correction = original.get('correction') or {}
            if (before['fee_id'] and set(correction.get('changes', {})) == {'warehouse_id'}
                    and not after['data'].get('warehouse_id')
                    and original.get('raw_warehouse') == updated.get('raw_warehouse')
                    and original.get('original_order_id') == updated.get('original_order_id')
                    and after['error'] == '仓库未唯一匹配或多仓归属冲突，请核对本账单映射'):
                after['data']['warehouse_id'] = before['data']['warehouse_id']
                updated['correction'] = correction
                after.update(status='valid', error='')
            def evidence(src):
                return {k:v for k,v in (src.get('billing_evidence') or {}).items() if k not in {'sheet','row'}}
            same = (original.get('original_order_id') == updated.get('original_order_id')
                    and all(before['data'].get(k) == after['data'].get(k) for k in
                            ['kind','country','warehouse_id','bill_month','currency','fee_item'])
                    and original.get('billing_document') == updated.get('billing_document')
                    and original.get('raw_platform') == updated.get('raw_platform')
                    and original.get('tracking_numbers') == updated.get('tracking_numbers')
                    and evidence(original) == evidence(updated))
            if original.get('assignment') and same and updated.get('attribution') == 'pending' and (
                    updated.get('matching', {}).get('status') in {'manual_pending','missing_order','missing_tracking',
                    'tracking_unmatched','booking_order_missing','temu_unintegrated'} and not updated.get('possible_duplicate')):
                for key in ('assignment','attribution','order_unlinked','flags','matching','platform'):
                    updated[key] = original.get(key)
                for key in ('store_id','external_order_id'):
                    after['data'][key] = before['data'][key]
                if not updated.get('parser_issues'):
                    after['status'], after['error'] = 'valid', ''
            if original.get('assignment') and same and before['data'].get('store_id') == after['data'].get('store_id'):
                updated['assignment'] = original['assignment']
            if (not same or before['data'].get('store_id') != after['data'].get('store_id')
                    or after['status'] == 'error'):
                change = 'review'
                after.update(status='error', error='来源或归属证据变化，请重新复核。')
            elif before['fee_id'] and Decimal(before['registered_amount']) != Decimal(after['data']['amount']):
                change = 'correction'
                after.update(status='error', error='已登记费用改额，请单独更正。')
            elif before['fee_id']:
                change = 'unchanged'
                after.update(status='existing')
            after['fee_id'] = before['fee_id']
        self.counts[change] += 1
        self.page.append([change, before, after])
        if len(self.page) == 100:
            self.flush()

    def flush(self):
        if self.page:
            self.number += 1
            self.revision.pages.create(number=self.number, payload=encode(self.page))
            self.page.clear()

    def add(self, rows):
        for row in rows:
            key = billed_identity(row) if self.cross_file else source_key(row.source, row.data)
            if key in self.seen:
                raise ValidationError('新行身份不唯一，拆并行须人工核对。')
            self.seen.add(key)
            prior = self.old.pop(key, None)
            before = decode(prior) if prior else None
            if before and before['source'].get('cell_reference') and not self.cross_file:
                row.source['cell_reference'] = before['source']['cell_reference']
                row.data['reference'] = before['data']['reference']
                row.source['original_data']['reference'] = row.data['reference']
            if not before and self.cross_file and row.data['reference'] == f"{row.source['sheet']}!{row.source['row']}":
                # The new workbook can insert a different charge at an occupied coordinate.
                row.source['cell_reference'] = row.data['reference']
                row.data['reference'] = f"{row.source['sha256']}:{row.data['reference']}"
                row.source['original_data']['reference'] = row.data['reference']
            self.append(before, snapshot(row))

    def finish(self, job, summary):
        if self.cross_file and set(self.revision.baseline.get('warehouse_ids', [])) != set(summary.get('warehouse_ids', [])):
            from .warehouse_bill_parser import BillError
            raise BillError('修订账单的收费仓库范围有变，请先核对仓库和原文件。')
        for prior in self.old.values():
            self.append(decode(prior), None)
        self.flush()
        rev = self.revision
        rev.summary, rev.counts, rev.state = summary, dict(self.counts), 'review'
        rev.save(update_fields=['summary', 'counts', 'state'])
        job.summary = dict(rev.baseline, candidate={'id': rev.pk, 'counts': rev.counts})
        job.status = 'review'
        job.save(update_fields=['status', 'summary', 'updated_at'])


def version_info(rev):
    return dict(id=rev.pk, version=rev.version, state=rev.state, counts=rev.counts,
                created_at=rev.created_at, decided_at=rev.decided_at, actor=rev.decided_by_id, reason=rev.reason)


def comparison_page(job, pk, page):
    rev = job.revisions.filter(pk=pk, state__in=['review', 'adopted', 'rejected']).first()
    if not rev:
        raise ValidationError('未找到可查看的解析版本。')
    part = rev.pages.filter(number=page).first()
    fields = ['counts', 'file_total', 'totals', 'processing_difference', 'applied_rule', 'review_digest']
    results = [dict(change=change, before=brief(old), after=brief(new)) for change, old, new in
               (decode(part.payload) if part else [])]
    return {**version_info(rev), 'results': results, 'pages': rev.pages.count(),
            'before': {k: rev.baseline.get(k) for k in fields}, 'after': {k: rev.summary.get(k) for k in fields}}


@transaction.atomic
def decide(user, job, payload):
    from apps.tenants.models import Tenant
    from .warehouse_bill_uploads import source_path, check_review_version
    Tenant.objects.select_for_update().get(pk=user.tenant_id)
    job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk, tenant=user.tenant, uploaded_by=user)
    if (set(payload) != {'operation', 'version', 'revision', 'reason'} or job.status != 'review'
            or type(payload.get('version')) is not int or type(payload.get('revision')) is not int
            or payload['version'] != job.version or payload['revision'] != job.summary['candidate']['id']):
        raise ValidationError('解析版本已变化，请刷新核对。')
    reason = payload['reason']
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValidationError('请填写500字以内的版本决定原因。')
    rev = job.revisions.select_for_update().get(pk=payload['revision'], version=job.version, state='review')
    previous = rev.baseline.get('previous_file')
    if payload['operation'] == 'adopt_revision':
        if previous:
            prior = WarehouseBillUpload.objects.select_for_update().filter(
                tenant=user.tenant, uploaded_by=user, pk=previous['id'], file_hash=previous['sha256'],
                version=previous['version'],status__in=['ready','completed']).first()
            if not prior:
                raise ValidationError('原版本已变化，请重新核对。')
            ensure_unposted(prior)
            prior.status = 'superseded'
            prior.version += 1
            prior.summary['replaced_by'] = str(job.pk)
            prior.save(update_fields=['status','version','summary','updated_at'])
            rev.summary['previous_version'] = previous
        ensure_unposted(job)
        try:
            with source_path(job).open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != job.file_hash:
                    raise ValidationError('原始文件已变化。')
        except OSError as exc:
            raise ValidationError('原始文件无法核验。') from exc
        rule = rev.summary.get('applied_rule') or {}
        if rule.get('id') and not WarehouseBillFormatRule.objects.filter(
                tenant=user.tenant, pk=rule['id'], version=rule['record_version'], is_active=True).exists():
            raise ValidationError('解析规则已变化，请重新生成候选。')
        if rev.baseline.get('difference_reviews'):
            rev.summary['difference_reviews'] = rev.baseline['difference_reviews']
        job.summary, job.overrides = rev.summary, rev.options
        check_review_version(user, job)
        job.rows.all().delete()
        job.processed = 0
        counts = Counter()
        retained = []
        for page in rev.pages.order_by('number').iterator(chunk_size=10):
            rows = []
            entries = decode(page.payload)
            expected = {old['fee_id']: old['fee_version'] for _, old, _ in entries if old and old.get('fee_id')}
            if expected and expected != dict(WarehouseFee.objects.select_for_update().filter(
                    tenant=user.tenant, pk__in=expected, status='registered').values_list('pk', 'version')):
                raise ValidationError('原费用已变化，请重新生成候选。')
            for _, old, new in entries:
                if new:
                    rows.append(WarehouseBillRow(upload=job, **new))
                    counts[new['status']] += 1
                elif old.get('fee_id'):
                    old.pop('registered_amount')
                    old.pop('fee_version')
                    retained.append(old)
            WarehouseBillRow.objects.bulk_create(rows)
            job.processed += len(rows)
        if not job.processed or job.processed != sum(rev.counts.values()) - rev.counts.get('removed', 0):
            raise ValidationError('候选明细不完整，保留原版。')
        for old in retained:
            job.processed += 1
            old.update(number=job.processed, status='error', error='新版缺失，保留已登记原费，请查漏。')
            WarehouseBillRow.objects.create(upload=job, **old)
            counts['error'] += 1
        for state in ['valid', 'error', 'existing']:
            job.summary.setdefault('counts', {})[state] = counts[state]
        rev.state = 'adopted'
    else:
        job.summary = {'previous_file': previous, 'actual_v15': True} if previous else rev.baseline
        rev.state = 'rejected'
    rev.decided_by, rev.reason, rev.decided_at = user, reason.strip(), timezone.now()
    rev.save(update_fields=['state', 'decided_by', 'reason', 'decided_at'])
    job.status = 'rejected' if previous and rev.state == 'rejected' else 'ready'
    job.version += 1
    job.save()
    return job
