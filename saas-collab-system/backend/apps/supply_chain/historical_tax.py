"""Audited per-shipment historical tax revisions; no supplier default writes."""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from django.db import transaction
from rest_framework.exceptions import ValidationError
from . import costs, services
from .models import domain_write, PurchaseContract
from .cost_models import HistoricalShipmentTaxRevision
from .permissions import MANAGE


def amounts(base, corporate, personal, rate):
    try:
        values = [Decimal(str(x)) for x in (base, corporate, personal, rate)]
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError('金额和税率格式不正确。')
    if any(not x.is_finite() or x < 0 for x in values) or values[3] > 100:
        raise ValidationError('金额和税率须为非负有限数，税率不能超过100%。')
    base, corporate, personal, rate = values
    if corporate + personal != base:
        raise ValidationError('对公未税金额与对私金额合计必须等于本单发货未税金额。')
    tax = (corporate * rate / 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    return dict(taxable_amount=corporate, personal_amount=personal, tax_rate=rate, added_tax_amount=tax, gross_amount=base + tax)


@transaction.atomic
def save(actor, pk, payload, key):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = costs._payment_owner(actor, 'shipment', pk, MANAGE)
    if not services.BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='suppliershipment', aggregate_id=obj.pk, action='historical_imported').exists():
        raise ValidationError('仅历史导入单据可维护历史税费。')
    if PurchaseContract.objects.filter(tenant_id=actor.tenant_id, shipment=obj, status='issued').exists():
        raise ValidationError('已有生效合同税费，请维护合同税费。')
    if not str(payload.get('reason', '')).strip():
        raise ValidationError('维护依据必填。')
    prior = services.BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='suppliershipment', aggregate_id=obj.pk, action='historical_tax_revised', request_key=services._key(key)).first()
    if prior:
        services._matching_replay(prior, services.request_hash(payload))
        return HistoricalShipmentTaxRevision.objects.get(tenant_id=actor.tenant_id, request_key=services._key(key))
    services._version(obj, payload['expected_source_version'])
    revisions = HistoricalShipmentTaxRevision.objects.filter(tenant_id=actor.tenant_id, shipment=obj)
    last = revisions.order_by('-sequence').first()
    if (last.sequence if last else 0) != payload['expected_version']:
        raise ValidationError('税费版本已变化，请刷新。')
    state = costs.payment_summary(actor, 'shipment', pk)['summary']
    result = amounts(state['shipped_goods_amount'], payload['taxable_amount'], payload['personal_amount'], payload['tax_rate'])
    paid = Decimal(state['paid_amount']) + Decimal(state['applied_amount'])
    adjustment = Decimal(state.get('receipt_decision_delta') or '0') - Decimal(state.get('discount_amount') or '0')
    if adjustment != 0:
        raise ValidationError('本单已有折扣或人工差异调整，请先核对调整归属后维护税费。')
    from .payable_classifications import classification_data
    if not classification_data(actor, 'shipment', pk)['currency']:
        raise ValidationError('请先确认本单应付币种。')
    if result['gross_amount'] + adjustment < paid:
        raise ValidationError('调整后应付不能低于已付款及已抵扣金额。')
    from .payment_request_models import SupplyPaymentRequest
    if SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id, kind='shipment', source_id=obj.pk, status='submitted', payment__isnull=True).exclude(approval__status__in=['rejected','withdrawn']).exclude(batch__approval__status__in=['rejected','withdrawn']).exists():
        raise ValidationError('存在付款申请，请先核实并撤回申请后维护税费。')
    with domain_write():
        revision = HistoricalShipmentTaxRevision.objects.create(tenant=actor.tenant, created_by=actor, shipment=obj,
            sequence=(last.sequence if last else 0)+1, source_version=obj.version,
            reason=payload['reason'].strip(), request_key=services._key(key),
            **{k:v for k,v in result.items() if k!='gross_amount'})
        obj.version += 1
        obj.save()
        services._event(actor, obj, 'historical_tax_revised', key, payload,
            audit={'revision_id':revision.pk, 'gross_amount':str(result['gross_amount'])})
    from .payable_classifications import save_classification, classification_data
    classification = classification_data(actor, 'shipment', pk)
    save_classification(actor, 'shipment', pk, {'expected_version':classification['version'], 'expected_source_version':obj.version, 'expected_payable_amount':result['gross_amount']+adjustment, 'currency':classification['currency'], 'corporate_amount':result['taxable_amount']+result['added_tax_amount'], 'personal_amount':result['personal_amount'], 'reason':payload['reason']}, 'tax-classification:'+services._key(key))
    return revision


def preview(actor, pk, payload):
    obj = costs._payment_owner(actor, 'shipment', pk, MANAGE)
    if not services.BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='suppliershipment', aggregate_id=obj.pk, action='historical_imported').exists():
        raise ValidationError('仅历史导入单据可维护历史税费。')
    if PurchaseContract.objects.filter(tenant_id=actor.tenant_id, shipment=obj, status='issued').exists():
        raise ValidationError('已有生效合同税费，请维护合同税费。')
    state = costs.payment_summary(actor, 'shipment', pk)['summary']
    result = amounts(state['shipped_goods_amount'],payload['taxable_amount'],payload['personal_amount'],payload['tax_rate'])
    adjustment = Decimal(state.get('receipt_decision_delta') or '0') - Decimal(state.get('discount_amount') or '0')
    if adjustment != 0:
        raise ValidationError('本单已有折扣或人工差异调整，请先核对调整归属后维护税费。')
    if result['gross_amount'] < Decimal(state['paid_amount']) + Decimal(state['applied_amount']):
        raise ValidationError('调整后应付不能低于已付款及已抵扣金额。')
    from .payment_request_models import SupplyPaymentRequest
    if SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id, kind='shipment', source_id=obj.pk, status='submitted', payment__isnull=True).exclude(approval__status__in=['rejected','withdrawn']).exclude(batch__approval__status__in=['rejected','withdrawn']).exists():
        raise ValidationError('存在付款申请，请先核实并撤回申请后维护税费。')
    result['previous_due_amount'] = state['due_amount']
    result['due_amount'] = result['gross_amount'] + Decimal(state.get('receipt_decision_delta') or 0) - Decimal(state.get('discount_amount') or 0)
    return {k:str(v) for k,v in result.items()}


def eligibility(actor, pk):
    try:
        obj = costs._payment_owner(actor, 'shipment', pk, MANAGE)
        state = costs.payment_summary(actor, 'shipment', pk)['summary']
        from .payable_classifications import classification_data
        if not classification_data(actor, 'shipment', pk)['currency']:
            raise ValidationError('请先确认本单应付币种。')
        if not services.BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='suppliershipment', aggregate_id=obj.pk, action='historical_imported').exists():
            raise ValidationError('仅历史导入单据可维护历史税费。')
        if PurchaseContract.objects.filter(tenant_id=actor.tenant_id, shipment=obj, status='issued').exists():
            raise ValidationError('已有生效合同税费，请维护合同税费。')
        if Decimal(state.get('receipt_decision_delta') or 0) or Decimal(state.get('discount_amount') or 0):
            raise ValidationError('本单已有折扣或人工差异调整，请先核对调整归属。')
        from .payment_request_models import SupplyPaymentRequest
        if SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id, kind='shipment', source_id=obj.pk, status='submitted', payment__isnull=True).exclude(approval__status__in=['rejected','withdrawn']).exclude(batch__approval__status__in=['rejected','withdrawn']).exists():
            raise ValidationError('存在付款申请，请先核实并撤回申请。')
        return {'can_manage': True, 'blocked_reason': ''}
    except Exception as exc:
        from rest_framework.exceptions import APIException
        if not isinstance(exc, APIException):
            raise
        return {'can_manage': False, 'blocked_reason': str(exc.detail)}
