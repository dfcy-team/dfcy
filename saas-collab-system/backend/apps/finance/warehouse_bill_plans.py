"""Frozen per-file selections. A receipt commits in the same transaction as its rows."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.tenants.models import Tenant
from .warehouse_bill_contract import refresh_processing_difference
from .warehouse_bill_uploads import require_original
from .warehouse_fee_models import WarehouseBillBatch, WarehouseBillPlan, WarehouseBillUpload
from .warehouse_fee_services import hash_value, in_scope, scope_configs
from .warehouse_file_registration import confirm_rows


def scope(user):
    require_original(user)
    return hash_value(scope_configs(user, 'register'))


def describe_plan(plan):
    receipts = list(plan.parts.filter(completed_at__isnull=False).order_by('number').values(
        'number', 'upload_id', 'amount', 'completed_at'))
    stalled = plan.state == 'queued' and plan.updated_at < timezone.now() - timedelta(minutes=35)
    return dict(plan.snapshot, id=str(plan.pk), state='stalled' if stalled else plan.state,
                next=plan.cursor, done=plan.done, done_amount=str(plan.done_amount), receipts=receipts)


def history(user):
    scope(user)
    plans = WarehouseBillPlan.objects.filter(tenant=user.tenant, actor=user).exclude(
        state='preview').order_by('-updated_at')[:50]
    return {'results': [describe_plan(p) for p in plans]}


def check_file(job, version):
    if (not job or type(version) is not int or job.version != version
            or job.status not in {'ready', 'completed'} or not job.summary.get('actual_v15')):
        raise ValidationError('账单不可用或版本已变化，请重新预览。')
    refresh_processing_difference(job.summary)
    if (job.summary.get('validation', {}).get('blocking') or job.summary.get('correction_warning')
            or job.summary.get('difference_state') not in {'no_fee', 'confirmation_required'}):
        raise ValidationError('所选账单存在阻断项，请先核对。')


class PreviewCharges:
    def __init__(self, user):
        from apps.masterdata.models import StoreMaster
        self.configs = scope_configs(user, 'register')
        self.stores = {} if self.configs is None else {
            s.pk: s for s in StoreMaster.objects.filter(tenant=user.tenant).select_related('platform')}
        self.first = {}
        self.repeated = {}

    def include(self, file_index, number, data, order):
        if not in_scope(self.configs, data, self.stores.get(data.get('store_id'))):
            raise PermissionDenied('所选费用超出登记权限范围，请重新选择。')
        warehouse = data.get('warehouse_id')
        if not order or not warehouse or data.get('kind') != 'order' or Decimal(data['amount']) <= 0:
            return
        current = (warehouse, file_index, number)
        if order in self.first:
            self.repeated.setdefault(order, [self.first[order]]).append(current)
        else:
            self.first[order] = current

    def mark(self, files):
        for group in self.repeated.values():
            if len({wh for wh, _, _ in group}) > 1:
                for _, file_index, number in group:
                    files[file_index]['cross_rows'].append(number)
        for item in files:
            item['cross_rows'].sort()


def freeze(plan, job, item, offset, charges, file_index):
    check_file(job, item.get('version'))
    rows = job.rows.filter(status='valid', fee__isnull=True)
    if set(item) == {'id', 'version', 'rows'}:
        numbers = item['rows']
        if (not isinstance(numbers, list) or not numbers or any(type(n) is not int for n in numbers)
                or len(set(numbers)) != len(numbers) or len(numbers) > 500):
            raise ValidationError('请明确选择本页行或跨页范围。')
        rows = rows.filter(number__in=numbers)
    elif set(item) == {'id', 'version', 'kind'} and item['kind'] in ('', 'order', 'other'):
        if item['kind']:
            rows = rows.filter(data__kind=item['kind'])
    else:
        raise ValidationError('请选择全部可登记行或明确的费用分类。')
    count, parts, total = 0, 0, Decimal(0)
    chunk, subtotal = [], Decimal(0)

    def flush():
        WarehouseBillBatch.objects.create(plan=plan, number=offset+parts+1, upload=job,
            version=job.version+parts, selection=chunk, amount=subtotal)

    selected = rows.order_by('number').values_list('number', 'data', 'source__matching__order_id')
    for number, data, order in selected.iterator(chunk_size=500):
        charges.include(file_index, number, data, order)
        chunk.append(number)
        subtotal += Decimal(data['amount'])
        count += 1
        if len(chunk) == 500:
            flush()
            total += subtotal
            parts += 1
            chunk, subtotal = [], Decimal(0)
    if chunk:
        flush()
        total += subtotal
        parts += 1
    if not count or ('rows' in item and count != len(item['rows'])):
        raise ValidationError('没有符合条件的行或所选行已变化。')
    return dict(id=str(job.pk), name=job.file_name, version=job.version, selected=count, cross_rows=[],
                amount=str(total), batches=parts, excluded=job.processed-count,
                pending=job.rows.filter(status='error').count(), difference=job.summary['processing_difference'])


@transaction.atomic
def preview(user, data):
    files = data.get('files')
    if set(data) != {'operation', 'files'} or not isinstance(files, list) or not 1 <= len(files) <= 50:
        raise ValidationError('请选择待核对账单。')
    if any(not isinstance(f, dict) for f in files):
        raise ValidationError('账单选择无效。')
    ids = [serializers.UUIDField().run_validation(f.get('id')) for f in files]
    jobs = WarehouseBillUpload.objects.select_for_update().filter(
        tenant=user.tenant, uploaded_by=user, pk__in=ids).order_by('pk')
    by_id = {j.pk:j for j in jobs}
    if len(by_id) != len(files):
        raise ValidationError('账单重复、无权访问或不存在。')
    require_original(user)
    charges = PreviewCharges(user)
    plan = WarehouseBillPlan.objects.create(tenant=user.tenant, actor=user, snapshot={}, scope_hash=hash_value(charges.configs))
    selections, parts = [], 0
    for pk, item in zip(ids, files):
        file = freeze(plan, by_id[pk], item, parts, charges, len(selections))
        parts += file['batches']
        selections.append(file)
    charges.mark(selections)
    plan.snapshot = dict(files=selections, batches=parts, selected=sum(x['selected'] for x in selections),
                         amount=str(sum(Decimal(x['amount']) for x in selections)))
    plan.save(update_fields=['snapshot'])
    return describe_plan(plan)


@transaction.atomic
def failed(pk, number, reason):
    plan = WarehouseBillPlan.objects.select_for_update().filter(pk=pk, cursor=number, state='queued').first()
    if plan:
        plan.snapshot['failure'] = reason
        plan.state = 'failed'
        plan.save(update_fields=['snapshot','state','updated_at'])


def dispatch(pk, number):
    from .tasks import process_warehouse_fee_batch
    try:
        process_warehouse_fee_batch.apply_async(args=[str(pk), number], queue='warehouse-fees', retry=False)
    except Exception:
        failed(pk, number, '队列投递未确认，请核对成功回执后续办。')


@transaction.atomic
def submit(user, data):
    if (set(data) != {'operation', 'plan', 'coverage_confirmed'} or data['coverage_confirmed'] is not True
            or data['operation'] not in ('plan_start','plan_resume')):
        raise ValidationError('请确认工作表覆盖与冻结范围。')
    pk = serializers.UUIDField().run_validation(data['plan'])
    plan = WarehouseBillPlan.objects.select_for_update().filter(tenant=user.tenant, actor=user, pk=pk).first()
    if not plan or plan.scope_hash != scope(user):
        raise ValidationError('任务或权限已变化，请重新预览。')
    info = describe_plan(plan)
    if info['state'] in {'queued', 'completed'}:
        return info
    if ((data['operation'] == 'plan_start' and plan.state != 'preview')
            or (data['operation'] == 'plan_resume' and info['state'] not in {'failed','stalled'})):
        raise ValidationError('请核对当前任务回执。')
    pending = plan.parts.filter(completed_at__isnull=True).order_by('number').values_list('upload_id','version')
    versions = {}
    for upload_id, version in pending:
        versions.setdefault(upload_id, version)
    for job in WarehouseBillUpload.objects.select_for_update().filter(pk__in=versions).order_by('pk'):
        check_file(job, versions[job.pk])
    plan.snapshot.pop('failure', None)
    plan.state = 'queued'
    plan.save(update_fields=['state','updated_at','snapshot'])
    transaction.on_commit(lambda: dispatch(plan.pk, plan.cursor))
    return describe_plan(plan)


def run_batch(pk, number):
    try:
        with transaction.atomic():
            plan = WarehouseBillPlan.objects.select_for_update().filter(pk=pk, state='queued', cursor=number).first()
            if not plan:
                return
            Tenant.objects.select_for_update().get(pk=plan.tenant_id)
            user = plan.actor
            if user.tenant_id != plan.tenant_id or scope(user) != plan.scope_hash:
                raise ValidationError('操作权限已变化。')
            batch = plan.parts.get(number=number, completed_at__isnull=True)
            job = WarehouseBillUpload.objects.select_for_update().get(
                tenant=plan.tenant, uploaded_by=user, pk=batch.upload_id)
            check_file(job, batch.version)
            amounts = list(job.rows.select_for_update().filter(number__in=batch.selection,
                status='valid', fee__isnull=True).values_list('data', flat=True))
            if len(amounts) != len(batch.selection) or sum(Decimal(row['amount']) for row in amounts) != batch.amount:
                raise ValidationError('原始选择已变化。')
            file = next(f for f in plan.snapshot['files'] if f['id'] == str(job.pk))
            crossed = set(batch.selection).intersection(file.get('cross_rows', []))
            payload = dict(version=batch.version, rows=batch.selection, coverage_confirmed=True)
            confirm_rows(user, job, payload, **({'crossed': crossed} if crossed else {}))
            batch.completed_at = timezone.now()
            batch.save(update_fields=['completed_at'])
            plan.done += len(batch.selection)
            plan.done_amount += batch.amount
            plan.cursor += 1
            if plan.cursor > plan.snapshot['batches']:
                plan.state = 'completed'
            plan.save(update_fields=['done','done_amount','cursor','state','updated_at'])
            if plan.state == 'queued':
                transaction.on_commit(lambda: dispatch(plan.pk, plan.cursor))
    except Exception as exc:
        from rest_framework.exceptions import APIException
        detail = getattr(exc, 'detail', None)
        reason = str(detail[0])[:200] if isinstance(exc, APIException) and isinstance(detail, list) and detail else (
            '权限或状态已变化，请重新核对。' if isinstance(exc, APIException) else '本批未提交，请核对回执后续办。')
        failed(pk, number, reason)
        raise
