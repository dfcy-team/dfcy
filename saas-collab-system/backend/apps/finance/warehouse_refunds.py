"""Warehouse credit notes remain separate from consumer refunds and adjustments."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.tenants.models import Tenant
from .warehouse_fee_models import WarehouseFee
from .warehouse_fee_services import scoped, content, hash_value, log


def reserved(parent, exclude=None):
    credits = WarehouseFee.objects.filter(tenant_id=parent.tenant_id, source__parent_id=parent.pk,
                                          source__type='warehouse_refund').exclude(status='void')
    if exclude:
        credits = credits.exclude(pk=exclude)
    return -(credits.aggregate(total=Sum('amount'))['total'] or Decimal(0))


def check_credit(user, credit):
    parent = scoped(user, 'register').select_for_update().filter(
        pk=credit.source['parent_id'], status='registered', amount__gt=0).first()
    if (not parent or credit.amount >= 0 or reserved(parent, credit.pk) - credit.amount > parent.amount
            or any(getattr(credit, key) != getattr(parent, key) for key in
                   ('warehouse_id', 'country', 'store_id', 'external_order_id', 'kind', 'currency', 'bill_month'))):
        raise ValidationError('退费依据已变化或金额超过可退余额，请复核。')


@transaction.atomic
def refund_draft(user, pk, payload, *, preview=False, origin=None):
    if set(payload) != {'expected_version', 'bill_month', 'reference', 'amount', 'reason'}:
        raise ValidationError('请填写退费凭证、期间、负数金额和原因。')
    reason = serializers.CharField(max_length=500).run_validation(payload['reason'])
    voucher = serializers.RegexField(r'^[a-zA-Z0-9_-]{1,191}$').run_validation(payload['reference'])
    amount = serializers.DecimalField(max_digits=20, decimal_places=6,
                                      max_value=Decimal('-0.000001')).run_validation(payload['amount'])
    Tenant.objects.select_for_update().get(pk=user.tenant_id)
    parent = scoped(user, 'create').select_for_update().filter(pk=pk, status='registered', amount__gt=0).first()
    if (not parent or type(payload['expected_version']) is not int or parent.version != payload['expected_version']
            or not scoped(user, 'view').filter(pk=pk).exists() or not parent.warehouse_id
            or parent.source.get('type') in {'warehouse_file_supplement', 'warehouse_settlement_adjustment'}):
        raise ValidationError('原费用无效、无权限或版本已变化。')
    if payload['bill_month'] != parent.bill_month or parent.original_currency:
        raise ValidationError('跨期或涉及原币换算的退费请先人工复核。')
    key = hash_value(['warehouse_refund', voucher.casefold()])
    previous = WarehouseFee.objects.filter(tenant=user.tenant, business_key=key).first()
    if previous:
        if (preview or origin or previous.source.get('parent_id') != parent.pk or previous.amount != amount
                or previous.status == 'void' or previous.source.get('reason') != reason):
            raise ValidationError('退费凭证已使用，请核对原记录。')
        return previous, False
    if reserved(parent) - amount > parent.amount:
        raise ValidationError('含待登记退费在内的累计金额超过原金额。')
    if preview:
        return
    value = dict(content(parent), reference=voucher, amount=amount, note=reason, occurred_on=None)
    source = dict(type='warehouse_refund', parent_id=parent.pk, reason=reason, actor=user.pk,
                  original_order_id=parent.source.get('original_order_id', parent.external_order_id))
    if origin:
        source = {**origin, **source}
    credit = WarehouseFee.objects.create(**value, tenant=user.tenant, created_by=user, source=source,
        order_id=parent.order_id, match_status=parent.match_status, business_key=key, content_hash=hash_value(value))
    log(credit, user, 'create', reason=reason)
    return credit, True


@transaction.atomic
def bind_refund(user, job, payload):
    from django.utils import timezone
    from .models import FinanceAuditLog
    from .warehouse_bill_edits import audit_id
    from .warehouse_fee_models import WarehouseBillUpload
    from .warehouse_fee_services import require
    require(user, 'edit')
    if (set(payload) != {'operation','version','number','parent_id','reference','reason'}
            or any(type(payload[key]) is not int for key in ('version','number','parent_id'))):
        raise ValidationError('请核对原费编号、凭证及原因。')
    Tenant.objects.select_for_update().get(pk=user.tenant_id)
    job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk, tenant=user.tenant, uploaded_by=user)
    if (not job.summary.get('actual_v15') or job.status != 'ready' or job.version != payload['version']):
        raise ValidationError('账单版本已变化，请重新预览。')
    row = job.rows.select_for_update().filter(number=payload['number'], status='error', fee=None).first()
    if (not row or not row.source.get('refund_pending') or row.source.get('possible_duplicate')
            or row.source.get('parser_issues') or row.source.get('correction')
            or row.source.get('matching', {}).get('status') in ('ambiguous','country_conflict','store_conflict')):
        raise ValidationError('仅可处理单独待关联的负数退费。')
    parent = scoped(user, 'view').select_for_update().filter(pk=payload['parent_id'],
        pk__in=scoped(user, 'edit').values('pk')).first()
    if (not parent or any(row.data[k] != getattr(parent,k) for k in ('warehouse_id','kind','country','currency'))
            or (row.data['store_id'] and row.data['store_id'] != parent.store_id)
            or (parent.kind == 'order' and not ({row.source['original_order_id'], row.data['external_order_id']} &
                {parent.external_order_id, parent.source.get('original_order_id')} - {None, ''}))):
        raise ValidationError('请核对原费用的订单、国家、收费仓库和币种。')
    data = dict(expected_version=parent.version, bill_month=row.data['bill_month'], amount=row.data['amount'],
                reference=payload['reference'], reason=payload['reason'])
    refund_draft(user, parent.pk, data, preview=True)
    decision = dict(parent_id=parent.pk, actor=user.pk, at=timezone.now().isoformat(), **data)
    row.source.update(refund_binding=decision, attribution='refund', refund_pending=False)
    row.data.update(store_id=parent.store_id, external_order_id=parent.external_order_id)
    row.status, row.error = 'valid', ''
    row.save(update_fields=['data','source','status','error'])
    FinanceAuditLog.objects.create(tenant=user.tenant, actor=user, object_type='warehouse_bill_row',
        object_id=audit_id(job,row), action='bind_refund', masked_detail=decision)
    counts = job.summary['counts']
    counts['valid'] = counts.get('valid',0)+1
    counts['error'] -= 1
    job.version += 1
    job.save(update_fields=['version','summary','updated_at'])
    return job
