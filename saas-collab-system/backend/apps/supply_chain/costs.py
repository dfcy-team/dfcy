"""Deterministic fee allocation and append-only cost observations.

The procurement amount basis is shared by prices and fees. Settlement references
do not execute a payment and cost adjustments do not change receipt quantities.
"""
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP, localcontext

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, F, IntegerField, Sum, When
from rest_framework.exceptions import NotFound, PermissionDenied

from .cost_models import ShipmentPayableTax
from . import logistics, services, shipments, dispatch_allocations
from .models import (CostAdjustment, CostEntry, CostVersion, FeeRecord, FeeRevision,
                     InboundOrder, InternalStockReceiptLine, PurchaseContract, PurchaseOrder, SettlementRecord,
                     SettlementRevision, ShipmentLine, SupplierShipment, ShipmentDiscountAdjustment,
                     BusinessEvent, PayeeAccount, domain_write)
from .cost_models import FeeRevisionItem, PaymentRecord, PaymentApplication
from .document_time import document_time
from .payment_item_models import PaymentItem
from .permissions import MANAGE, VIEW, internal_orders
from .supplier_products import safe_image_url, shipment_line_product_details
from .shipment_sources import accessible_shipments, source_order_ids
from . import domestic_freight, fee_cost_exchange

ZERO = Decimal('0')
MONEY = Decimal('0.0001')
MEASURE = Decimal('0.000001')
UNIT = Decimal('0.00000001')
FEE_LABELS = {'shipment': '国内发货费用（集货或装柜）', 'batch': '货运费用', 'inbound': '清货费用'}


def decimal(value, *, places=4, nullable=False):
    if value is None and nullable:
        return None
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result != result.quantize(Decimal(1).scaleb(-places)):
            raise ValueError()
        return result
    except Exception as exc:
        raise ValidationError('金额或计量必须是精度范围内的非负数。') from exc


def money(value):
    return None if value is None else value.quantize(MONEY, rounding=ROUND_HALF_UP)


def text_number(value, quantum=MONEY):
    with localcontext() as ctx:
        ctx.prec = 60
        return None if value is None else format(value.quantize(quantum, rounding=ROUND_HALF_UP), 'f')


def target_for(actor, kind, pk, permission=VIEW):
    # This internal-only check must precede shipment_for's supplier-aware helper.
    internal_orders(actor, PurchaseOrder.objects.none(), permission)
    if kind == 'shipment':
        return shipments.shipment_for(actor, pk, permission)
    if kind == 'batch':
        return logistics.batch_for(actor, pk, permission)
    if kind == 'inbound':
        inbound = logistics.inbound_for(actor, pk, permission)
        if inbound.status == InboundOrder.Status.CANCELLED:
            raise ValidationError("已作废的入库单不能登记费用或付款。")
        return inbound
    raise NotFound('费用单据类型不存在。')


def payment_owner_fields(kind, obj):
    if kind == 'domestic_expense':
        return {'shipment': obj.shipment, 'domestic_expense_group': obj}
    if kind == 'domestic_freight':
        return {'shipment': obj, 'domestic_expense_group__isnull': True}
    return {'purchase_order' if kind == 'purchase' else kind: obj}


def _payee_owner(kind, obj):
    if kind == 'domestic_expense':
        return {'supplier_id': obj.supplier_id} if obj.supplier_id else {'freight_company_id': obj.carrier_id}

    if kind == 'domestic_freight':
        party_kind, party = domestic_freight.payable_party(obj)
        if party_kind == 'supplier':
            return {'supplier_id': party.pk}
        if party_kind == 'carrier':
            return {'freight_company_id': party.pk}
        raise ValidationError('供应商自行承担该国内运费，无需登记公司付款。')
    if kind == 'supplier':
        return {'supplier_id': obj.pk}
    if kind == 'purchase':
        return {'supplier_id': obj.supplier_id}
    if kind == 'freight_company':
        return {'freight_company_id': obj.pk}
    if kind == 'shipment':
        if not obj.order.supplier_id:
            raise ValidationError('该发货单未绑定供应商，无法维护收款账户。')
        return {'supplier_id': obj.order.supplier_id}
    if kind == 'batch':
        if not obj.freight_company_id:
            raise ValidationError('该发运批次未绑定货运公司，无法维护收款账户。')
        return {'freight_company_id': obj.freight_company_id}
    if kind == 'inbound':
        if not obj.batch.freight_company_id:
            raise ValidationError('该入库单所属批次未绑定货运公司，无法维护收款账户。')
        return {'freight_company_id': obj.batch.freight_company_id}
    raise ValidationError('该单据类型不支持收款账户。')


def _payee_context(actor, kind, pk, permission=VIEW):
    if kind in ('purchase', 'domestic_expense'):
        obj = _payment_owner(actor, kind, pk, permission)
    elif kind in ('shipment', 'batch', 'inbound', 'domestic_freight'):
        obj = target_for(actor, 'shipment' if kind == 'domestic_freight' else kind, pk, permission)
    elif kind == 'supplier':
        from .archives import allowed_suppliers
        obj = allowed_suppliers(actor, permission).filter(pk=pk).first()
        if obj is None:
            raise NotFound('供应商账户档案不存在或无权访问。')
    elif kind == 'freight_company':
        from .archives import freight_scope
        obj = freight_scope(actor, permission).filter(pk=pk).first()
        if obj is None:
            raise NotFound('货运公司账户档案不存在或无权访问。')
    else:
        raise NotFound('收款账户上下文不存在。')
    return obj, _payee_owner(kind, obj)


def _payee_data(row):
    return {'id': row.pk, 'nature': row.nature, 'account_name': row.account_name,
        'account_holder': row.account_holder, 'bank_name': row.bank_name,
        'account_number': row.account_number, 'active': row.active, 'version': row.version}


def _mask_account_number(value):
    value = str(value or '')
    return ('*' * max(0, len(value) - 4)) + value[-4:] if value else ''


def _settlement_allocation_data(revision):
    allocations = revision.payee_allocations or []
    allocated = sum((Decimal(str(item['amount'])) for item in allocations), ZERO)
    unclassified = max(revision.recorded_amount - allocated, ZERO)
    natures = {item.get('account_snapshot', {}).get('nature') for item in allocations
        if Decimal(str(item['amount'])) > ZERO}
    nature = ('unclassified' if not allocations or not natures else
        next(iter(natures)) if len(natures) == 1 and unclassified == ZERO else 'mixed')
    return allocations, nature, unclassified


def _visible_settlement_allocations(revision):
    allocations, _, _ = _settlement_allocation_data(revision)
    return [{**item, 'account_snapshot': {**item.get('account_snapshot', {}),
        'account_number': _mask_account_number(item.get('account_snapshot', {}).get('account_number'))}}
        for item in allocations]


def payee_accounts(actor, kind, pk):
    obj, owner = _payee_context(actor, kind, pk, VIEW)
    rows = list(PayeeAccount.objects.filter(tenant_id=actor.tenant_id,
        deleted=False, **owner).order_by('id')[:101])
    if len(rows) > 100:
        raise ValidationError('该业务对象收款账户超过100个，请先整理账户档案。')
    try:
        _payee_context(actor, kind, pk, MANAGE)
        can_manage = True
    except (PermissionDenied, NotFound):
        can_manage = False
    data = [_payee_data(row) for row in rows]
    if not can_manage:
        for item in data:
            item['account_number'] = _mask_account_number(item['account_number'])
    return data


@transaction.atomic
def create_payee_account(actor, kind, pk, payload, request_key):
    services._internal(actor)
    services._tenant_lock(actor)
    obj, owner = _payee_context(actor, kind, pk, MANAGE)
    fingerprint = {**payload, 'owner_kind': kind, 'owner_id': next(iter(owner.values()))}
    replay = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='payeeaccount',
        action='payee_account_created', request_key=services._key(request_key)).first()
    if replay:
        services._matching_replay(replay, services.request_hash(fingerprint))
        row = PayeeAccount.objects.filter(pk=replay.aggregate_id, tenant_id=actor.tenant_id, **owner).first()
        if not row:
            raise ValidationError('幂等记录对应账户不属于当前业务对象。')
        return _payee_data(row)
    if PayeeAccount.objects.filter(tenant_id=actor.tenant_id, deleted=False, **owner).count() >= 100:
        raise ValidationError('每个业务对象最多维护100个收款账户。')
    with domain_write():
        row = PayeeAccount.objects.create(tenant=actor.tenant, created_by=actor, **owner,
            nature=payload['nature'], account_name=payload['account_name'].strip(),
            account_holder=payload['account_holder'].strip(), bank_name=payload['bank_name'].strip(),
            account_number=payload['account_number'].strip(), active=payload.get('active', True))
        services._event(actor, row, 'payee_account_created', request_key, fingerprint,
            audit={'account_snapshot': _payee_data(row)})
    return _payee_data(row)


@transaction.atomic
def update_payee_account(actor, kind, pk, account_id, payload, request_key):
    services._internal(actor)
    services._tenant_lock(actor)
    obj, owner = _payee_context(actor, kind, pk, MANAGE)
    row = PayeeAccount.objects.select_for_update().filter(tenant_id=actor.tenant_id,
        pk=account_id, deleted=False, **owner).first()
    if not row:
        raise NotFound('收款账户不可访问。')
    fingerprint = {**payload, 'owner_kind': kind, 'owner_id': next(iter(owner.values())), 'account_id': row.pk}
    if services._prior_event(actor, row, 'payee_account_updated', request_key, fingerprint):
        return _payee_data(row)
    if payload.get('expected_version') != row.version:
        raise ValidationError('收款账户已变化，请重新加载。')
    with domain_write():
        for field in ('nature', 'account_name', 'account_holder', 'bank_name', 'account_number', 'active'):
            value = payload.get(field, getattr(row, field))
            setattr(row, field, value.strip() if isinstance(value, str) else value)
        row.version += 1
        row.save()
        services._event(actor, row, 'payee_account_updated', request_key, fingerprint,
            audit={'account_snapshot': _payee_data(row)})
    return _payee_data(row)


@transaction.atomic
def delete_supplier_payee_account(actor, kind, pk, account_id, expected_version, request_key):
    services._internal(actor)
    if kind != 'supplier':
        raise NotFound('仅供应商档案支持删除收款账户。')
    services._tenant_lock(actor)
    _, owner = _payee_context(actor, kind, pk, MANAGE)
    fingerprint = {**owner, 'account_id': account_id, 'expected_version': expected_version}
    event = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='payeeaccount',
        aggregate_id=account_id, action='payee_account_deleted', request_key=services._key(request_key)).first()
    if event:
        services._matching_replay(event, services.request_hash(fingerprint))
        return
    row = PayeeAccount.objects.select_for_update().filter(
        tenant_id=actor.tenant_id, pk=account_id, deleted=False, **owner).first()
    if row is None:
        raise NotFound('收款账户不可访问。')
    if row.version != expected_version:
        raise ValidationError('收款账户已变化，请重新加载。')

    used_message = '该账户已有业务记录，请在编辑中停用。'
    revisions = SettlementRevision.objects.filter(
        tenant_id=actor.tenant_id, settlement__shipment__order__supplier_id=row.supplier_id,
    ).values_list('payee_allocations', flat=True)
    if any(str(item.get('account_id')) == str(account_id)
           for allocations in revisions.iterator(chunk_size=500) for item in (allocations or [])):
        raise ValidationError(used_message)
    if row.payment_records.exists() or row.payment_batches.exists() or row.payment_requests.exists():
        raise ValidationError(used_message)
    with domain_write():
        row.active = False
        row.deleted = True
        row.version += 1
        row.save()
        services._event(actor, row, 'payee_account_deleted', request_key, fingerprint)


def targets(actor, kind):
    orders = internal_orders(actor, PurchaseOrder.objects.all())
    if kind == 'shipment':
        return accessible_shipments(orders, SupplierShipment.objects.filter(tenant=actor.tenant, status='submitted')).select_related('order__country', 'order__supplier', 'domestic_carrier')
    if kind == 'batch':
        return logistics.batches_for(actor).filter(status='active').select_related('country', 'freight_company')
    if kind == 'inbound':
        return InboundOrder.objects.filter(tenant=actor.tenant, batch__in=logistics.batches_for(actor)).select_related('batch__country', 'batch__freight_company')
    raise NotFound('费用单据类型不存在。')


def _prepayment_options(prepayments, usage, source_caps, applied_by_source):
    """Return independently selectable deposit balances and aggregate capped availability."""
    cap_left = {order_id: max(cap-source_applied, ZERO)
        for order_id, cap in source_caps.items()
        for source_applied in [applied_by_source.get(order_id, ZERO)]}
    options = []
    source_balances = {}
    for prepay in prepayments:
        order_id = prepay.purchase_order_id
        balance = min(prepay.amount-usage.get(prepay.pk, ZERO), cap_left.get(order_id, ZERO))
        if balance > ZERO:
            source_balances[order_id] = source_balances.get(order_id, ZERO) + balance
            options.append({'id': prepay.pk, 'reference_number': prepay.reference_number,
                'purchase_order_id': order_id, 'purchase_order_number': prepay.purchase_order.number,
                'available_amount': text_number(balance)})
    total = sum((min(cap_left[order_id], balance) for order_id, balance in source_balances.items()), ZERO)
    return options, total


def _allocate_source_tax(source_goods, tax_total):
    """Allocate shipment contract tax by source goods, with the final four-decimal remainder stable."""
    caps = dict(source_goods)
    goods_total = sum(caps.values(), ZERO)
    if goods_total <= ZERO or tax_total <= ZERO:
        return caps
    remaining_tax = tax_total
    ordered_sources = sorted(order_id for order_id, amount in caps.items() if amount > ZERO)
    for index, order_id in enumerate(ordered_sources):
        tax_share = remaining_tax if index == len(ordered_sources)-1 else min(remaining_tax, money(tax_total * caps[order_id] / goods_total))
        caps[order_id] += tax_share
        remaining_tax -= tax_share
    return caps


def prepare_target_parties(kind, rows):
    """Page-local parties and purchase sources; no product or per-row queries."""
    from collections import defaultdict
    from .models import DispatchMembership
    if kind == 'shipment' and rows:
        from .shipment_sources import prepare_source_orders
        prepare_source_orders(rows)
    for tenant_id in {row.tenant_id for row in rows}:
        scoped = [row for row in rows if row.tenant_id == tenant_id]
        ids = [row.pk if kind != 'inbound' else row.batch_id for row in scoped]
        lookup = 'shipment_id__in' if kind == 'shipment' else 'batch_id__in'
        members = DispatchMembership.objects.filter(tenant_id=tenant_id, active_guard=True,
            **{lookup: ids}).values_list('shipment_id', 'batch_id',
                'shipment__order__supplier__name', 'batch__freight_company__name').order_by('pk')
        suppliers, carriers = defaultdict(dict), defaultdict(dict)
        for shipment_id, batch_id, supplier, carrier in members:
            identity = shipment_id if kind == 'shipment' else batch_id
            if supplier:
                suppliers[identity][supplier] = None
            if carrier:
                carriers[identity][carrier] = None
        for row in scoped:
            identity = row.batch_id if kind == 'inbound' else row.pk
            names = [row.order.supplier.name] if kind == 'shipment' else list(suppliers[identity])
            company = list(carriers[identity]) if kind == 'shipment' else [
                (row.batch if kind == 'inbound' else row).freight_company.name]
            row._cost_parties = {'supplier_names': ', '.join(sorted(names)),
                'freight_company_names': ', '.join(sorted(company))}


def target_data(kind, obj):
    if not hasattr(obj, '_cost_parties'):
        prepare_target_parties(kind, [obj])
    country = obj.order.country_code_snapshot if kind == 'shipment' else (
        obj.batch.country_code_snapshot if kind == 'inbound' else obj.country_code_snapshot)
    country_master = obj.order.country if kind == 'shipment' else (
        obj.batch.country if kind == 'inbound' else obj.country)
    domestic = ({'domestic_carrier_id': obj.domestic_carrier_id,
        'domestic_carrier_name': obj.domestic_carrier.name if obj.domestic_carrier_id else '',
        'domestic_tracking_number': obj.domestic_tracking_number} if kind == 'shipment' else {})
    from .payment_process import source_links
    return {'source_links': source_links(kind, obj), 'kind': kind, 'id': obj.pk, 'number': obj.number,
            'document_time': document_time(kind, obj), 'country_code': country, **domestic, **obj._cost_parties,
            'country_name': country_master.name,
            'version': obj.version, 'stage': obj.stage if kind == 'batch' else obj.status,
            **getattr(obj, '_payment_projection', {})}


def prepare_target_financials(kind, rows):
    if kind not in ('shipment', 'batch', 'inbound') or not rows:
        return
    ids = [row.pk for row in rows]
    owner_field = f'{kind}_id'
    payments = {item[owner_field]: item['total'] or ZERO for item in PaymentRecord.objects.filter(
        tenant_id=rows[0].tenant_id, **{f'{kind}__in': rows}, purpose='goods', reverses__isnull=True,
        reversal__isnull=True).values(owner_field).annotate(total=Sum('amount'))}
    opening_rows = (SettlementRecord.objects.filter(tenant_id=rows[0].tenant_id,
        **{f'{kind}__in': rows}).select_related('current_revision') if kind in ('shipment', 'batch') else [])
    opening = {getattr(item, f'{kind}_id'): item.current_revision.recorded_amount
        for item in opening_rows if item.current_revision_id}
    applied = {item['shipment_id']: item['total'] or ZERO for item in PaymentApplication.objects.filter(
        tenant_id=rows[0].tenant_id, shipment_id__in=ids, reverses__isnull=True,
        reversal__isnull=True).values('shipment_id').annotate(total=Sum('amount'))} if kind == 'shipment' else {}
    due = {}
    listed_tax = {}
    payable_tax_details = {}
    if kind == 'shipment':
        prepare_receipt_adjustments(rows)
        taxes = dict(PurchaseContract.objects.filter(tenant_id=rows[0].tenant_id, shipment_id__in=ids,
            status='issued').values_list('shipment_id', 'settlement_tax_amount'))
        from .historical_tax_projection import latest_tax_rows
        confirmed_taxes = {pk: tax.added_tax_amount for pk, tax in latest_tax_rows(
            rows[0].tenant_id, ids).items()}
        listed_tax = {**confirmed_taxes, **taxes}
        from .monthly_nature_balances import corporate_tax_breakdown
        payable_tax_details = corporate_tax_breakdown(rows[0].tenant_id, ids)
        discounts = {item['shipment_id']: item['total'] or ZERO for item in ShipmentDiscountAdjustment.objects.filter(
            tenant_id=rows[0].tenant_id, shipment_id__in=ids).values('shipment_id').annotate(total=Sum('amount'))}
        valid_shipments = {row.pk for row in rows if row.status == 'submitted'}
        line_data = ShipmentLine.objects.filter(tenant_id=rows[0].tenant_id, shipment_id__in=ids,
            is_active=True).values('shipment_id').annotate(total=Sum(F('unit_price') * F('quantity')),
                missing=Sum(Case(When(unit_price__isnull=True, then=1), default=0, output_field=IntegerField())))
        for item in line_data:
            if item['shipment_id'] in valid_shipments:
                due[item['shipment_id']] = None if item['missing'] else (item['total'] or ZERO) + taxes.get(
                    item['shipment_id'], confirmed_taxes.get(item['shipment_id'], ZERO)) - discounts.get(item['shipment_id'], ZERO)
    elif kind == 'batch':
        active_batches = {row.pk for row in rows if row.status == 'active'}
        for item in FeeRecord.objects.filter(tenant_id=rows[0].tenant_id, batch_id__in=ids).select_related('current_revision'):
            revision = item.current_revision
            if item.batch_id in active_batches and revision and revision.state == 'confirmed':
                due[item.batch_id] = revision.amount
    else:
        active_inbounds = {row.pk for row in rows if row.batch.status == 'active'}
        for item in FeeRecord.objects.filter(tenant_id=rows[0].tenant_id, inbound_id__in=ids).select_related('current_revision'):
            revision = item.current_revision
            if item.inbound_id in active_inbounds and revision and revision.state == 'confirmed':
                due[item.inbound_id] = revision.amount
    for row in rows:
        oid = row.pk
        d = due.get(oid)
        if kind == 'shipment' and d is not None:
            if d < ZERO:
                raise ValidationError('发货单优惠合计超过原应付金额。')
            from .receipt_differences import payable_delta
            d = max(d + payable_delta(row), ZERO)
        opening_amount = opening.get(oid, ZERO)
        paid = opening_amount + payments.get(oid, ZERO)
        use = applied.get(oid, ZERO)
        tax, gross_known = payable_tax_details.get(row.pk, (None, False))
        row._payment_projection = {'due_amount': text_number(d),
            **({'added_tax_amount': text_number(listed_tax.get(row.pk)),
                'net_due_amount': text_number(
                    d - (tax or ZERO) if d is not None and not (gross_known and tax is None)
                    and (tax is None or tax <= d) else None)}
               if kind == 'shipment' else {}),
            'opening_amount': text_number(opening_amount),
            'paid_amount': text_number(paid), 'applied_amount': text_number(use),
            'remaining_amount': None if d is None else text_number(max(d-paid-use, ZERO))}


def fee_gate(kind, obj):
    if kind == 'shipment':
        return (obj.status == 'submitted' and (obj.collection_arrived or obj.delivery_mode == 'factory_loading'),
                '送集货中心须提交并标记集货到仓；货柜上门装载须先提交发货单。')
    if kind == 'batch':
        return (obj.status == 'active' and obj.stage != 'unmarked', '请先标记有效批次开船。')
    checked = obj.lines.exists() and not obj.lines.filter(received_quantity__isnull=True).exists()
    return (checked and obj.batch.status == 'active', '请先逐行填写实收数量，再维护清货费用。')


def source_lines(kind, obj):
    query = ShipmentLine.objects.filter(tenant=obj.tenant, is_active=True)
    if kind == 'shipment':
        query = query.filter(shipment=obj)
    elif kind == 'batch':
        query = query.filter(pk__in=dispatch_allocations.batch_quantities(obj))
    else:
        query = query.filter(inbound_lines__inbound=obj)
    return list(query.select_related('sku', 'shipment').order_by('pk'))


def measurements(kind, obj, overrides=None):
    lines = source_lines(kind, obj)
    details_by_line = shipment_line_product_details(lines)
    received = dict(obj.lines.values_list('shipment_line_id', 'received_quantity')) if kind == 'inbound' else {}
    batch_qty = dispatch_allocations.batch_quantities(obj) if kind == 'batch' else {}
    overrides = overrides or []
    ids = [row['shipment_line_id'] for row in overrides]
    if len(set(ids)) != len(ids) or not set(ids).issubset({line.pk for line in lines}):
        raise ValidationError('分摊计量行重复或不属于本单据。')
    by_id = {row['shipment_line_id']: row for row in overrides}
    result = []
    for line in lines:
        qty = received.get(line.pk) if kind == 'inbound' else batch_qty.get(line.pk, line.quantity)
        sku = line.sku
        unit_volume, volume_source = sku.package_volume, 'sku_volume'
        if unit_volume is None:
            dimensions = [sku.package_length_cm, sku.package_width_cm, sku.package_height_cm]
            if all(value is not None and value > 0 for value in dimensions):
                unit_volume = dimensions[0] * dimensions[1] * dimensions[2] / Decimal('1000000')
                volume_source = 'sku_dimensions'
        unit_weight = None if sku.package_weight is None else sku.package_weight / Decimal('1000')
        volume = None if unit_volume is None or qty is None else unit_volume * qty
        weight = None if unit_weight is None or qty is None else unit_weight * qty
        override = by_id.get(line.pk, {})
        weight_source = 'sku_weight'
        if override.get('volume_cbm') is not None:
            volume = decimal(override['volume_cbm'], places=6)
            volume_source = 'manual_total'
        if override.get('weight_kg') is not None:
            weight = decimal(override['weight_kg'], places=6)
            weight_source = 'manual_total'
        details = details_by_line.get(line.pk, {})
        result.append({'shipment_line_id': line.pk, 'sku': line.sku_code_snapshot,
            'legacy_sku_code': line.sku.legacy_sku_code or '',
            'product_details': {'image_url': details.get('image_url', '')},
            'image_preview_url': (f'/api/internal/supply-chain/v2/supplier-shipments/{line.shipment_id}/skus/{line.sku_id}/image/'
                if details.get('image_url') else ''),
            'product_name': line.product_name_snapshot, 'quantity': qty,
            'volume_cbm': text_number(volume, MEASURE), 'weight_kg': text_number(weight, MEASURE),
            'volume_source': volume_source, 'weight_source': weight_source,
            'sku_unit_volume_cbm': text_number(unit_volume, MEASURE),
            'sku_unit_weight_kg': text_number(unit_weight, MEASURE)})
    return result


def allocate(amount, rows, method, volume_percent):
    """Allocate integer money units; largest remainders then stable source ID."""
    amount = decimal(amount)
    percent = decimal(volume_percent, places=2)
    if method not in ('volume', 'weight', 'mixed') or percent > 100:
        raise ValidationError('请选择体积、重量或混合方式；体积占比须为 0–100。')
    if any(row['quantity'] is None for row in rows):
        raise ValidationError('未核对数量不能作为分摊依据。')
    participating = [row for row in rows if row['quantity'] > 0]
    if not participating and amount > 0:
        raise ValidationError('没有实收商品，不能分摊正数清货费用。')
    if amount == 0:
        return [{**row, 'amount': '0.0000'} for row in rows]
    with localcontext() as ctx:
        ctx.prec = 60
        volume_ratio = Decimal(1) if method == 'volume' else (ZERO if method == 'weight' else percent / 100)
        weight_ratio = 1 - volume_ratio
        for dimension, ratio, label in [('volume_cbm', volume_ratio, '体积'), ('weight_kg', weight_ratio, '重量')]:
            missing = [row for row in participating if row[dimension] is None or Decimal(row[dimension]) <= 0]
            if ratio and missing:
                sku_list = '、'.join(dict.fromkeys(str(row.get('sku') or row.get('product_name') or row['shipment_line_id']) for row in missing))
                raise ValidationError(f'分摊需要每个参与商品的正数{label}；缺少：{sku_list}。请完善商品档案或填写本次实测总量。')
        volume_total = sum((Decimal(row['volume_cbm']) for row in participating), ZERO) if volume_ratio else ZERO
        weight_total = sum((Decimal(row['weight_kg']) for row in participating), ZERO) if weight_ratio else ZERO
        units = int(amount / MONEY)
        raw = {}
        for row in participating:
            share = ((volume_ratio * Decimal(row['volume_cbm']) / volume_total if volume_ratio else ZERO)
                     + (weight_ratio * Decimal(row['weight_kg']) / weight_total if weight_ratio else ZERO))
            raw[row['shipment_line_id']] = units * share
        assigned = {pk: int(value.to_integral_value(rounding=ROUND_FLOOR)) for pk, value in raw.items()}
        remainder = units - sum(assigned.values())
        ranking = sorted(raw, key=lambda pk: (-(raw[pk] - assigned[pk]), pk))
        for pk in ranking[:remainder]:
            assigned[pk] += 1
        return [{**row, 'amount': text_number(Decimal(assigned.get(row['shipment_line_id'], 0)) * MONEY)} for row in rows]


def fee_record(kind, obj):
    return FeeRecord.objects.filter(tenant=obj.tenant, **{kind: obj}).select_related('current_revision').first()


def fee_data(revision):
    if not revision:
        return None
    return {'id': revision.fee_id, 'revision_id': revision.pk, 'version': revision.sequence,
            'amount': text_number(revision.amount), 'state': revision.state, 'method': revision.method,
            'method_label': revision.get_method_display(),
            'volume_percent': text_number(revision.volume_percent, Decimal('.01')),
            'billed_cbm': text_number(revision.billed_cbm, MEASURE), 'notes': revision.notes,
            'reason': revision.reason, 'allocations': revision.allocations,
            'item_breakdown': revision.item_breakdown, 'cost_exchange': revision.cost_exchange,
            'created_at': revision.created_at}


@transaction.atomic
def save_fee(actor, kind, pk, payload, key, *, initial_batch_estimate=False):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = target_for(actor, kind, pk, MANAGE)
    if services._prior_event(actor, obj, 'fee_revised', key, payload):
        return obj
    services._version(obj, payload['expected_source_version'])
    allowed, explanation = fee_gate(kind, obj)
    initial_estimate = (
        initial_batch_estimate and kind == 'batch' and obj.status == 'active'
        and obj.stage == 'unmarked' and payload['state'] == 'estimated'
        and payload['expected_version'] == 0
    )
    if not allowed and not initial_estimate:
        raise ValidationError(explanation)
    record = fee_record(kind, obj)
    if payload['expected_version'] != (record.version if record else 0):
        raise ValidationError('费用版本已变化，请重新加载。')
    item_breakdown = None
    if kind in ('batch', 'inbound'):
        prior_breakdown = record.current_revision.item_breakdown if record and record.current_revision else []
        # Older clients may update the ordinary amount fields. Preserve the
        # existing mode and reject any amount that no longer matches its items.
        item_breakdown = payload.get('item_breakdown', prior_breakdown)
        if item_breakdown:
            if not prior_breakdown and (PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj}, purpose='goods', fee_item__isnull=True, reverses__isnull=True, reversal__isnull=True).exists() or (kind == 'batch' and SettlementRecord.objects.filter(
                tenant_id=actor.tenant_id, batch=obj, current_revision__recorded_amount__gt=0).exists())):
                raise ValidationError('存在历史总费用或未归属项目的付款，需完成历史分配后才能启用分项费用。')
            seen, total, normalized = set(), ZERO, []
            for item in item_breakdown:
                item_id = int(item.get('fee_item_id') or 0)
                profile = PaymentItem.objects.filter(tenant_id=actor.tenant_id, pk=item_id).first()
                old = next((r for r in prior_breakdown if r.get('fee_item_id') == item_id), None)
                if profile and not old and (not profile.is_active or profile.party_type not in ['carrier', 'both']):
                    profile = None
                if not profile or item_id in seen:
                    raise ValidationError('费用分项必须选择不重复的启用中承运商项目。')
                seen.add(item_id)
                amount_item = decimal(item.get('amount'))
                nature = item.get('nature')
                if nature not in ('corporate', 'personal'):
                    raise ValidationError('请选择分项对公或对私性质。')
                paid_item = sum((p.amount for p in PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj},
                    fee_item_id=item_id, reverses__isnull=True, reversal__isnull=True)), ZERO)
                if paid_item and (not old or old.get('nature') != nature or amount_item < paid_item):
                    raise ValidationError(f'{profile.name}已有付款，不可删除、改性质或调低至已付以下。')
                from .tax_calculation import rate_value, inclusive_tax
                # Existing fee amounts are payable gross amounts. Split tax; never add it again.
                if nature == 'personal':
                    rate = Decimal(0)
                elif 'tax_rate' in item:
                    rate = rate_value(item['tax_rate'])
                    if rate is None and payload['state'] == 'confirmed' and 'item_breakdown' in payload:
                        raise ValidationError(f'{profile.name}请明确填写税点，免税请填0。')
                elif old:
                    rate = rate_value(old.get('tax_rate'))
                else:
                    rate = profile.default_tax_rate
                tax_fields = inclusive_tax(amount_item, rate)
                total += amount_item
                frozen_name = old.get('name') if old else profile.name
                normalized.append({'fee_item_id': item_id, 'name': frozen_name, 'amount': text_number(amount_item),
                    'nature': nature, 'counts_as_cost': old.get('counts_as_cost', True) if old else profile.counts_as_cost, **tax_fields})
            paid_item_ids = set(PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj},
                fee_item__isnull=False, reverses__isnull=True, reversal__isnull=True).values_list('fee_item_id', flat=True).distinct())
            if paid_item_ids - seen:
                raise ValidationError('已有有效付款的费用项目不能删除。')
            if decimal(payload['amount']) != total:
                raise ValidationError('费用总额必须等于所有分项金额之和。')
            item_breakdown = normalized
        elif prior_breakdown:
            if PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj}, fee_item__isnull=False,
                reverses__isnull=True, reversal__isnull=True).exists():
                raise ValidationError('已有有效分项付款，不能切回总费用模式。')
    if kind == 'shipment':
        active_domestic = PaymentRecord.objects.filter(tenant_id=actor.tenant_id, shipment=obj,
            purpose='domestic_freight', domestic_expense_group__isnull=True, reverses__isnull=True, reversal__isnull=True)
        paid_domestic = sum((row.amount for row in active_domestic), ZERO)
        if paid_domestic and (payload['state'] != 'confirmed' or decimal(payload['amount']) < paid_domestic):
            raise ValidationError('已有国内运费付款，费用不能改为暂估或调低至已付金额以下；请先冲销付款。')
    rows = measurements(kind, obj, payload.get('measurements'))
    allocation_amount = payload['amount']
    if item_breakdown:
        # All item amounts remain payable; only cost-marked items enter goods cost.
        allocation_amount = sum((decimal(item['amount']) for item in item_breakdown
            if item.get('counts_as_cost', True)), ZERO)
    previous_exchange = record.current_revision.cost_exchange if record and record.current_revision else {}
    cost_exchange = fee_cost_exchange.resolve(actor.tenant, payload.get('cost_exchange'), previous_exchange)
    if cost_exchange:
        allocation_amount = money(fee_cost_exchange.to_cny(allocation_amount, cost_exchange))
        cost_exchange['allocated_cny'] = text_number(allocation_amount)
    try:
        allocations = allocate(allocation_amount, rows, payload['method'], payload['volume_percent'])
    except ValidationError as error:
        # An initial estimate may be saved before product measurements are ready.
        # Keep it explicitly pending so the user can complete the fee record later.
        if not initial_estimate or '分摊需要每个参与商品的正数' not in str(error):
            raise
        allocations = []
    cbm = decimal(payload.get('billed_cbm'), places=6, nullable=True)
    if kind == 'shipment' and cbm is not None:
        raise ValidationError('到集货点费用不设置货运或清货计费方数。')
    with domain_write():
        if record is None:
            record = FeeRecord.objects.create(tenant=actor.tenant, created_by=actor, **{kind: obj})
        else:
            record.version += 1
        revision = FeeRevision.objects.create(tenant=actor.tenant, created_by=actor, fee=record,
            sequence=record.version, amount=decimal(payload['amount']), state=payload['state'],
            method=payload['method'], volume_percent=decimal(payload['volume_percent'], places=2),
            billed_cbm=cbm, notes=payload.get('notes', ''), reason=payload['reason'], allocations=allocations,
            cost_exchange=cost_exchange,
            item_breakdown=(item_breakdown if item_breakdown is not None else (record.current_revision.item_breakdown if record.current_revision else [])))
        FeeRevisionItem.objects.bulk_create([
            FeeRevisionItem(revision=revision, fee_item_id=int(item['fee_item_id']),
                name=item['name'], amount=decimal(item['amount']))
            for item in revision.item_breakdown])
        record.current_revision = revision
        record.save()
        if kind == 'batch':
            obj.billed_cbm = cbm
        elif kind == 'inbound':
            obj.clearance_cbm = cbm
        obj.version += 1
        obj.save()
        services._event(actor, obj, 'fee_revised', key, payload,
                        audit={'fee_id': record.pk, 'fee_revision_id': revision.pk, 'allocations': allocations})
    return obj


def canonical(actor, kind, obj, permission=VIEW):
    if kind == 'inbound':
        return 'batch', logistics.batch_for(actor, obj.batch_id, permission)
    if kind == 'shipment':
        memberships = list(obj.dispatch_memberships.filter(active_guard=True))
        membership = memberships[0] if len(memberships) == 1 else None
        if membership:
            return 'batch', logistics.batch_for(actor, membership.batch_id, permission)
    return kind, obj


def inputs(kind, obj, *, data=None):
    # One serializer serves interactive calculation and batched ledger refresh.
    lines = source_lines(kind, obj) if data is None else data['lines'][(kind, obj.pk)]
    inbounds = ((list(InboundOrder.objects.filter(batch=obj).order_by('pk')) if data is None else data['inbounds'].get(obj.pk, [])) if kind == 'batch' else [])
    def inbound_lines(item):
        return list(item.lines.order_by('shipment_line_id')) if data is None else data['inbound_lines'].get(item.pk, [])
    final_terminations = ((list(obj.inbound_shortage_terminations.filter(origin='final_shortage').order_by('pk').values('id', 'shipment_line_id', 'quantity', 'origin')) if data is None else data['terminations'].get(obj.pk, [])) if kind == 'batch' else [])
    multi = bool(final_terminations) or (bool(inbounds) and (len(inbounds) > 1 or inbounds[0].receipt_mode != 'legacy_full'))
    inbound = inbounds[0] if len(inbounds) == 1 else None
    inbound_rows = inbound_lines(inbound) if inbound else []
    batch_qty = ((dispatch_allocations.batch_quantities(obj) if data is None else data['quantities'].get(obj.pk, {})) if kind == 'batch' else {})
    source = {'kind': kind, 'id': obj.pk, 'status': obj.status,
        'lines': [{'id': line.pk, 'shipment_id': line.shipment_id, 'sku': line.sku_code_snapshot,
                   'quantity': batch_qty.get(line.pk, line.quantity), 'unit_price': text_number(line.unit_price),
                   'collection_arrived': line.shipment.collection_arrived} for line in lines],
        'inbound': None if not inbound else {'id': inbound.pk, 'status': inbound.status,
                   'receipt_ref': inbound.stock_receipt_ref,
                   'lines': [{'id': row.pk, 'shipment_line_id': row.shipment_line_id,
                              'received_quantity': row.received_quantity} for row in inbound_rows]}, 'fees': []}
    owners = [('shipment', shipment) for shipment in {line.shipment_id: line.shipment for line in lines}.values()]
    if kind == 'batch':
        owners.append(('batch', obj))
    owners.extend(('inbound', item) for item in inbounds)
    if multi:
        source.pop('inbound')
        source['schema_version'] = 2
        source['inbounds'] = [{'id': item.pk, 'status': item.status, 'receipt_mode': item.receipt_mode,
            'warehouse_id': item.warehouse_id, 'receipt_ref': item.stock_receipt_ref,
            'lines': [{'id': row.pk, 'shipment_line_id': row.shipment_line_id, 'expected_quantity': row.expected_quantity, 'received_quantity': row.received_quantity} for row in inbound_lines(item)]}
            for item in inbounds]
        source['shortage_terminations'] = final_terminations
    revisions = {}
    for owner_kind, owner in owners:
        if data is None:
            record = fee_record(owner_kind, owner)
            revision = record.current_revision if record else None
        else:
            revision = data['revisions'].get((owner_kind, owner.pk))
        revisions[(owner_kind, owner.pk)] = revision
        if owner_kind == 'shipment' and domestic_freight.settlement_mode(owner) == domestic_freight.SUPPLIER_BORNE:
            source.setdefault('supplier_borne_shipments', []).append(owner.pk)
        source['fees'].append({'kind': owner_kind, 'id': owner.pk,
                              'revision_id': revision.pk if revision else None})
        if revision and revision.cost_exchange:
            source['fees'][-1]['cost_exchange'] = revision.cost_exchange
    line_ids = {line.pk for line in lines}
    source['dispatch_distribution'] = (list(dispatch_allocations.active().filter(shipment_line_id__in=line_ids).order_by('membership__batch_id', 'shipment_line_id').values('membership__batch_id', 'shipment_line_id', 'quantity')) if data is None else [row for row in data['distribution'] if row['shipment_line_id'] in line_ids])
    from .tax_calculation import contract_cost_allocations
    shipment_ids = {line.shipment_id for line in lines}
    contract_taxes = contract_cost_allocations(shipment_ids) if data is None else [row for row in data['taxes'] if row['shipment_id'] in shipment_ids]
    if contract_taxes: source['contract_cost_taxes'] = contract_taxes
    from .domestic_expense_costs import snapshots
    expense_groups = (snapshots(obj.tenant_id, shipment_ids) if data is None or 'expense_groups' not in data
        else [row for row in data['expense_groups'] if row['shipment_id'] in shipment_ids])
    if expense_groups:
        source['domestic_expense_groups'] = expense_groups
    if 'supplier_borne_shipments' in source:
        source['supplier_borne_shipments'].sort()
    source['fees'].sort(key=lambda row: (row['kind'], row['id']))
    return source, services.request_hash(source), lines, inbound, inbound_rows, revisions


def fee_amounts(kind, owner, revision, issues):
    if kind == 'shipment' and domestic_freight.settlement_mode(owner) == domestic_freight.SUPPLIER_BORNE:
        return {line.pk: ZERO for line in source_lines(kind, owner)}
    if revision is None:
        if getattr(settings, 'MONTHLY_PRODUCT_COST_ENABLED', False):
            # V548 estimate behavior is opt-in with monthly costing.
            return {line.pk: ZERO for line in source_lines(kind, owner)}
        if kind == 'inbound':
            return {}
        issues.append(f'{owner.number}：{FEE_LABELS[kind]}未维护；无费用时也需确认零。')
        return {line.pk: None for line in source_lines(kind, owner)}
    if not revision.cost_exchange and revision.amount:
        from .cost_models import PaymentCurrencyConfirmation
        purpose = 'domestic_freight' if kind == 'shipment' else 'goods'
        payments = PaymentRecord.objects.filter(tenant_id=owner.tenant_id, **{kind: owner},
            purpose=purpose, reverses__isnull=True, reversal__isnull=True)
        confirmations = dict(PaymentCurrencyConfirmation.objects.filter(
            tenant_id=owner.tenant_id, payment_id__in=payments.values('pk')).values_list('payment_id', 'currency'))
        currencies = {(payment.account_snapshot or {}).get('currency') or confirmations.get(payment.pk)
            for payment in payments}
        if currencies - {None, '', 'CNY'}:
            issues.append(f'{owner.number}：有外币付款，请在费用维护中确认费用币种和折算汇率。')
            return {line.pk: None for line in source_lines(kind, owner)}
    if kind == 'batch' and revision.state == 'estimated' and not revision.allocations:
        rows = measurements(kind, owner)
        method = getattr(revision, 'method', 'volume')
        percent = getattr(revision, 'volume_percent', Decimal('50'))
        needed = ({'volume_cbm'} if method == 'volume' else {'weight_kg'} if method == 'weight' else ({'volume_cbm'} if percent > ZERO else set()) | ({'weight_kg'} if percent < Decimal('100') else set())) if method in ('volume', 'weight', 'mixed') else set()
        missing = [str(row.get('sku') or row.get('product_name') or row.get('shipment_line_id')) for row in rows if row.get('quantity') is not None and Decimal(row['quantity']) > ZERO and any(row.get(field) is None or Decimal(row[field]) <= 0 for field in needed)]
        detail = f"缺少计量资料 SKU：{'、'.join(dict.fromkeys(missing))}。" if missing else '费用分摊尚未生成。'
        issues.append(f'{owner.number}：批次运费已暂估，待维护费用分摊。{detail}')
        return {line.pk: None for line in source_lines(kind, owner)}
    if kind == 'shipment' and revision.state == 'confirmed' and revision.amount > ZERO and not revision.allocations:
        # Imported fee totals may intentionally have no allocation snapshot.
        # Preserve the unknown cost; never infer a zero or rebuild confirmed fees.
        issues.append(f'{owner.number}：{FEE_LABELS[kind]}缺少分摊快照，请维护费用分摊；金额暂未知。')
        return {line.pk: None for line in source_lines(kind, owner)}
    current = {row['shipment_line_id']: row['quantity'] for row in measurements(kind, owner)}
    frozen = {row['shipment_line_id']: row['quantity'] for row in revision.allocations}
    if current != frozen:
        raise ValidationError(f'{owner.number}：分摊数量已变化，请重新维护{FEE_LABELS[kind]}。')
    if revision.state != 'confirmed':
        issues.append(f'{owner.number}：{FEE_LABELS[kind]}仍为暂估。')
    return {row['shipment_line_id']: Decimal(row['amount']) for row in revision.allocations}


def entry_data(entry, details=None):
    details = details or {'image_url': safe_image_url(entry.shipment_line.sku.image_url, entry.tenant_id)}
    image_url = details.get('image_url', '')
    result = {'shipment_line_id': entry.shipment_line_id, 'receipt_line_id': entry.receipt_line_id,
              'sku': entry.shipment_line.sku_code_snapshot,
              'legacy_sku_code': entry.shipment_line.sku.legacy_sku_code or '', 'quantity': entry.quantity,
              'product_details': {'image_url': image_url},
              'image_preview_url': (f'/api/internal/supply-chain/v2/supplier-shipments/{entry.shipment_line.shipment_id}/skus/{entry.shipment_line.sku_id}/image/'
                  if image_url else ''),
              'received_quantity': entry.received_quantity}
    for name in ('goods_amount', 'goods_tax_amount', 'collection_fee', 'freight_fee', 'clearance_fee', 'received_goods_amount',
                 'received_collection_fee', 'received_freight_fee', 'shipped_total', 'received_total', 'pending_total'):
        result[name] = text_number(getattr(entry, name))
    for name in ('shipped_unit_cost', 'received_unit_cost'):
        result[name] = text_number(getattr(entry, name), UNIT)
    return result


def cost_data(obj, fingerprint=None, *, detail=True):
    result = {'id': obj.pk, 'sequence': obj.sequence,
        'status': 'recalculation_required' if fingerprint and obj.input_fingerprint != fingerprint else obj.state,
        'calculated_status': obj.state, 'stage': obj.stage, 'issues': obj.issues,
        'summary': obj.summary, 'created_at': obj.created_at}
    if detail:
        entries = list(obj.entries.select_related('shipment_line__sku__spu__category_node',
            'shipment_line__shipment__order'))
        details_by_line = shipment_line_product_details([entry.shipment_line for entry in entries])
        result['entries'] = [entry_data(entry, details_by_line.get(entry.shipment_line_id, {})) for entry in entries]
        result['adjustments'] = [{'receipt_line_id': row.receipt_line_id,
            'previous_amount': text_number(row.previous_amount), 'current_amount': text_number(row.current_amount),
            'delta': text_number(row.delta)} for row in obj.adjustments.order_by('receipt_line_id')]
    return result


@transaction.atomic
def calculate(actor, kind, pk, payload, key, *, force_estimated=False, automatic_inbound_id=None, automatic_reason=None, _fallback_reason=None):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = target_for(actor, kind, pk, MANAGE)
    if kind == 'shipment' and obj.dispatch_memberships.filter(active_guard=True).exists():
        raise ValidationError('已集货的成本请按具体集货批次计算。')
    canonical_kind, canonical_obj = canonical(actor, kind, obj, MANAGE)
    if canonical_kind != kind or canonical_obj.pk != obj.pk:
        raise ValidationError('已集货的成本请按集货批次计算，避免重复形成入库成本调整。')
    digest, key = services.request_hash({'kind': kind, 'id': pk, **payload}), services._key(key)
    replay = CostVersion.objects.filter(tenant=actor.tenant, creation_key=key).first()
    if replay:
        services._matching_replay(replay, digest)
        return replay
    services._version(obj, payload['expected_source_version'])
    if obj.status != ('submitted' if kind == 'shipment' else 'active'):
        raise ValidationError('请对已提交发货单或有效集货批次计算成本。')
    source, fingerprint, lines, inbound, inbound_rows, revisions = inputs(kind, obj)
    if payload['expected_input_fingerprint'] != fingerprint:
        raise ValidationError('价格、费用或入库数量已变化，请重新加载后计算。')
    if not lines:
        raise ValidationError('没有商品，不能计算成本。')
    issues, collection = [], {}
    if automatic_inbound_id is not None or automatic_reason:
        issues.append(automatic_reason or '入库自动暂估，须人工核对确认成本。')
    if _fallback_reason:
        issues.append('费用重新计量失败：' + str(_fallback_reason))
    def read_fee(owner_kind, owner, revision):
        if _fallback_reason:
            return {line.pk: None for line in source_lines(owner_kind, owner)}
        return fee_amounts(owner_kind, owner, revision, issues)
    goods_taxes = {row['shipment_line_id']: Decimal(row['amount']) for contract in source.get('contract_cost_taxes', []) for row in contract['allocations']}
    for shipment in {line.shipment_id: line.shipment for line in lines}.values():
        legacy = revisions[('shipment', shipment.pk)]
        groups = source.get('domestic_expense_groups', [])
        has_expenses = any(group['shipment_id'] == shipment.pk for group in groups)
        original = (read_fee('shipment', shipment, legacy) if legacy or not has_expenses
                    else {line.pk: ZERO for line in source_lines('shipment', shipment)})
        from .domestic_expense_costs import amounts
        extra = amounts(shipment, groups, issues) if has_expenses else {}
        collection.update({
            line_id: None if amount is None or extra.get(line_id, ZERO) is None
            else amount + extra.get(line_id, ZERO)
            for line_id, amount in original.items()
        })
    batch_qty = dispatch_allocations.batch_quantities(obj) if kind == 'batch' else {}
    if kind == 'batch':
        # Cumulative rounding assigns each source fee exactly once, including the unallocated remainder.
        before = {}
        for allocation in source['dispatch_distribution']:
            if allocation['membership__batch_id'] < obj.pk:
                pk = allocation['shipment_line_id']
                before[pk] = before.get(pk, 0) + allocation['quantity']
        for line in lines:
            amount = collection.get(line.pk)
            if amount is not None:
                start = before.get(line.pk, 0)
                collection[line.pk] = money(amount * Decimal(start + batch_qty[line.pk]) / line.quantity) - money(amount * Decimal(start) / line.quantity)
    if kind == 'batch':
        for line in lines:
            tax = goods_taxes.get(line.pk, ZERO)
            start = before.get(line.pk, 0)
            goods_taxes[line.pk] = money(tax * Decimal(start + batch_qty[line.pk]) / line.quantity) - money(tax * Decimal(start) / line.quantity)
    freight = read_fee('batch', obj, revisions[('batch', obj.pk)]) if kind == 'batch' else {}
    if source.get('schema_version') == 2:
        from .inbound_costs import calculate_partial
        return calculate_partial(actor, obj, source, fingerprint, lines, revisions, batch_qty,
            goods_taxes, collection, freight, issues, payload, key, digest,
            automatic_inbound_id=automatic_inbound_id, fallback_reason=_fallback_reason)
    clearance = read_fee('inbound', inbound, revisions[('inbound', inbound.pk)]) if inbound else {}
    checked = bool(inbound_rows) and all(row.received_quantity is not None for row in inbound_rows)
    if inbound and (not checked or inbound.status != 'confirmed'):
        issues.append('入库数量尚未核对并确认，入库成本仅为暂估。')
    if not inbound:
        issues.append('尚未生成并确认入库，本次为发货阶段成本。')
    quantities = {row.shipment_line_id: row.received_quantity for row in inbound_rows}
    receipts = {row.inbound_line.shipment_line_id: row for row in
        InternalStockReceiptLine.objects.filter(receipt__inbound=inbound, inbound_line__isnull=False).select_related('inbound_line')} if inbound else {}
    entries = []
    with localcontext() as ctx:
        ctx.prec = 60
        for line in lines:
            qty, received = batch_qty.get(line.pk, line.quantity), quantities.get(line.pk) if checked else None
            goods_tax = goods_taxes.get(line.pk, ZERO)
            goods = None if line.unit_price is None else money(line.unit_price * qty) + goods_tax
            if goods is None:
                issues.append(f'{line.shipment.number} / {line.sku_code_snapshot}：实际采购价格未填写。')
            collect, transport, clear = collection.get(line.pk, ZERO), freight.get(line.pk, ZERO), clearance.get(line.pk, ZERO)
            shipped_total = None if any(value is None for value in (goods, collect, transport)) else goods + collect + transport
            proportion = None if received is None else Decimal(min(received, qty)) / qty
            released_goods = None if proportion is None or goods is None else money(goods * proportion)
            released_collect = None if proportion is None or collect is None else money(collect * proportion)
            released_transport = None if proportion is None or transport is None else money(transport * proportion)
            if received == 0:
                released_goods = released_collect = released_transport = ZERO
            received_total = (None if received is None or any(value is None for value in (
                              released_goods, released_collect, released_transport, clear)) else
                              released_goods + released_collect + released_transport + clear)
            pending = None if shipped_total is None else (shipped_total if received is None else
                      shipped_total - (released_goods or ZERO) - released_collect - released_transport)
            if received is not None and received > qty:
                issues.append(f'{line.sku_code_snapshot}：实收超发货；额外货值尚需采购核对，成本仍为暂估。')
            entries.append({'shipment_line': line, 'receipt_line': receipts.get(line.pk),
                'quantity': qty, 'received_quantity': received, 'goods_amount': goods, 'goods_tax_amount': goods_tax,
                'collection_fee': collect, 'freight_fee': transport, 'clearance_fee': clear,
                'received_goods_amount': released_goods, 'received_collection_fee': released_collect,
                'received_freight_fee': released_transport, 'shipped_total': shipped_total,
                'received_total': received_total, 'pending_total': pending,
                'shipped_unit_cost': None if shipped_total is None else (shipped_total / qty).quantize(UNIT, rounding=ROUND_HALF_UP),
                'received_unit_cost': None if not received or received_total is None else (received_total / received).quantize(UNIT, rounding=ROUND_HALF_UP)})
    def total(name):
        with localcontext() as ctx:
            ctx.prec = 60
            return None if any(row[name] is None for row in entries) else text_number(sum((row[name] for row in entries), ZERO))
    summary = {'shipped_quantity': sum(row['quantity'] for row in entries),
        'received_quantity': sum(row['received_quantity'] for row in entries) if checked else None,
        'shipped_total': total('shipped_total'), 'received_total': total('received_total'), 'pending_total': total('pending_total')}
    if automatic_inbound_id is not None:
        summary['trigger_inbound_id'] = automatic_inbound_id
    prior = CostVersion.objects.filter(tenant=actor.tenant, **{kind: obj}).order_by('-sequence').first()
    prior_entries = {row.receipt_line_id: row for row in prior.entries.all() if row.receipt_line_id} if prior else {}
    with domain_write():
        version = CostVersion.objects.create(tenant=actor.tenant, created_by=actor, **{kind: obj},
            sequence=prior.sequence + 1 if prior else 1,
            state='estimated' if issues or force_estimated else 'confirmed',
            stage='received' if checked else 'shipped', input_fingerprint=fingerprint, source_snapshot=source,
            summary=summary, issues=list(dict.fromkeys(issues)), creation_key=key, request_hash=digest)
        for row in entries:
            entry = CostEntry.objects.create(tenant=actor.tenant, created_by=actor, cost_version=version, **row)
            old = prior_entries.get(entry.receipt_line_id)
            if (old and old.received_total is not None and entry.received_total is not None
                    and old.received_total != entry.received_total):
                CostAdjustment.objects.create(tenant=actor.tenant, created_by=actor, previous_version=prior,
                    current_version=version, receipt_line=entry.receipt_line, previous_amount=old.received_total,
                    current_amount=entry.received_total, delta=entry.received_total - old.received_total)
        services._event(actor, obj, 'cost_calculated', key, payload, audit={'cost_version_id': version.pk,
                       'cost_sequence': version.sequence, 'input_fingerprint': fingerprint, 'summary': summary})
    if version.state == 'confirmed' and version.stage == 'received':
        from .product_cost_sync import publish_received_costs
        publish_received_costs(version, actor)
    return version


def calculate_inbound_estimate(actor, batch):
    """Create the first received-stage estimate as part of inbound confirmation."""
    source, fingerprint, _, _, _, _ = inputs('batch', batch)
    payload = {'expected_source_version': batch.version,
               'expected_input_fingerprint': fingerprint}
    key = f'inbound-confirmed-estimate:{batch.pk}'
    return calculate(actor, 'batch', batch.pk, payload, key, force_estimated=True)


def contract_payable_tax(obj, field='settlement_tax_amount'):
    from .models import PurchaseContract
    return PurchaseContract.objects.filter(tenant_id=obj.tenant_id, shipment_id=obj.pk, status='issued').values_list(field, flat=True).first() or ZERO


def shipment_payable_tax(obj):
    from .historical_tax_projection import current_tax
    return current_tax(obj)


def shipment_added_tax(obj):
    contract_tax = PurchaseContract.objects.filter(tenant_id=obj.tenant_id, shipment=obj,
        status='issued').values_list('settlement_tax_amount', flat=True).first()
    if contract_tax is not None:
        return contract_tax
    snapshot = shipment_payable_tax(obj)
    return snapshot.added_tax_amount if snapshot else ZERO


def shipment_discount_total(obj):
    return ShipmentDiscountAdjustment.objects.filter(tenant_id=obj.tenant_id, shipment=obj).aggregate(total=Sum('amount'))['total'] or ZERO


def shipment_discount_data(obj):
    return [{'id': row.pk, 'amount': text_number(row.amount), 'source_reference': row.source_reference,
        'reason': row.reason, 'created_at': row.created_at}
        for row in ShipmentDiscountAdjustment.objects.filter(tenant_id=obj.tenant_id, shipment=obj).order_by('pk')]


@transaction.atomic
def record_shipment_discount_adjustment(actor, pk, payload, request_key):
    services._internal(actor)
    services._tenant_lock(actor)
    shipment = _payment_owner(actor, 'shipment', pk, MANAGE)
    source_reference = payload['source_reference'].strip()
    reason = payload['reason'].strip()
    amount = decimal(payload['amount'])
    if not source_reference or not reason:
        raise ValidationError('优惠来源单号和原因必须填写。')
    if shipment.status != 'submitted':
        raise ValidationError('只有已提交发货单可登记整单优惠。')
    key = services._key(request_key)
    fingerprint = {'shipment_id': shipment.pk, 'amount': text_number(amount),
        'source_reference': source_reference, 'reason': reason}
    prior = BusinessEvent.objects.filter(tenant_id=actor.tenant_id,
        aggregate_type='shipmentdiscountadjustment', action='shipment_discount_recorded', request_key=key).first()
    if prior:
        services._matching_replay(prior, services.request_hash(fingerprint))
        return ShipmentDiscountAdjustment.objects.get(tenant_id=actor.tenant_id, pk=prior.aggregate_id)
    if ShipmentDiscountAdjustment.objects.filter(tenant_id=actor.tenant_id, shipment=shipment,
            source_reference=source_reference).exists():
        raise ValidationError('该来源优惠已登记，请使用原幂等键重放。')
    current = settlement_amount('shipment', shipment)
    if current is None or amount > current:
        raise ValidationError('优惠金额不能超过发货单当前应付金额。')
    with domain_write():
        row = ShipmentDiscountAdjustment.objects.create(tenant=actor.tenant, created_by=actor,
            shipment=shipment, amount=amount, source_reference=source_reference,
            reason=reason, idempotency_key=key)
        services._event(actor, row, 'shipment_discount_recorded', key, fingerprint,
            audit={'discount_id': row.pk, 'discount_amount': text_number(amount)})
    return row


def prepare_receipt_adjustments(shipments):
    if not shipments:
        return
    from .models import InboundLine
    from django.db.models import Exists, OuterRef
    lines = list(ShipmentLine.objects.filter(tenant_id=shipments[0].tenant_id,
        shipment_id__in=[obj.pk for obj in shipments], is_active=True))
    valid = dispatch_allocations.active().filter(shipment_line_id=OuterRef('shipment_line_id'),
        membership__batch_id=OuterRef('inbound__batch_id'))
    receipts = list(InboundLine.objects.filter(tenant_id=shipments[0].tenant_id,
        shipment_line_id__in=[line.pk for line in lines], inbound__status='confirmed',
        inbound__batch__status='active', received_quantity__isnull=False).filter(Exists(valid)))
    for obj in shipments:
        obj._receipt_lines = [line for line in lines if line.shipment_id == obj.pk]
        ids = {line.pk for line in obj._receipt_lines}
        obj._receipt_rows = [row for row in receipts if row.shipment_line_id in ids]
        obj.__dict__.pop('_receipt_adjustment', None)
        obj._receipt_adjustment = shipment_receipt_adjustment(obj)
        del obj._receipt_lines, obj._receipt_rows


def shipment_receipt_adjustment(obj):
    """Confirmed allocated receipts only; never infer shortage from unreceived stock.

    Final-shortage terminations describe outstanding stock, not another deduction
    from receipts. They remain operational until a payable decision is recorded.
    """
    cached = getattr(obj, "_receipt_adjustment", None)
    if cached is not None:
        return cached
    lines = getattr(obj, "_receipt_lines", None)
    if lines is None:
        lines = list(obj.lines.filter(is_active=True))
    totals = {}
    from .models import InboundLine
    from django.db.models import Exists, OuterRef
    valid = dispatch_allocations.active().filter(shipment_line_id=OuterRef('shipment_line_id'),
        membership__batch_id=OuterRef('inbound__batch_id'))
    receipt_rows = getattr(obj, "_receipt_rows", None)
    if receipt_rows is None:
        receipt_rows = InboundLine.objects.filter(tenant_id=obj.tenant_id,
            shipment_line_id__in=[line.pk for line in lines],
            inbound__status='confirmed', inbound__batch__status='active',
            received_quantity__isnull=False).filter(Exists(valid))
    for row in receipt_rows:
        expected, received = totals.get(row.shipment_line_id, (0, 0))
        totals[row.shipment_line_id] = (expected + row.expected_quantity,
                                         received + row.received_quantity)
    details = []
    for line in lines:
        expected, received = totals.get(line.pk, (0, 0))
        # Cap cumulative confirmed expectation at the source quantity before
        # subtracting actual receipts. Per-receipt overages can offset later
        # expected receipts, so capping the net difference is incorrect.
        shortage = max(min(expected, line.quantity) - received, 0)
        if shortage and line.unit_price is not None:
            details.append({'shipment_line_id': line.pk, 'sku': line.sku_code_snapshot,
                'expected_quantity': expected, 'received_quantity': received,
                'shortage_quantity': shortage,
                'amount': text_number(money(line.unit_price * shortage))})
    return sum((Decimal(row['amount']) for row in details), ZERO), details


def shipment_invoice_base(obj):
    """Unclamped invoice basis, shared by stored balances and decision previews."""
    lines = source_lines('shipment', obj)
    if obj.status != 'submitted' or not lines or any(line.unit_price is None for line in lines):
        return None
    with localcontext() as ctx:
        ctx.prec = 60
        gross = sum((money(line.unit_price * line.quantity) for line in lines), ZERO) + shipment_added_tax(obj)
        due = gross - shipment_discount_total(obj)
        if due < ZERO:
            raise ValidationError('发货单优惠合计超过原应付金额。')
        return due


def settlement_amount(kind, obj):
    if kind == 'domestic_expense':
        return obj.amount if obj.is_active and obj.shipment.status == 'submitted' else None

    if kind == 'domestic_freight':
        if domestic_freight.settlement_mode(obj) == domestic_freight.SUPPLIER_BORNE:
            return ZERO
        if obj.status != 'submitted':
            return None
        record = fee_record('shipment', obj)
        revision = record.current_revision if record else None
        return revision.amount if revision and revision.state == 'confirmed' else None
    if kind == 'shipment':
        due = shipment_invoice_base(obj)
        if due is None:
            return None
        from .receipt_differences import payable_delta
        return max(due + payable_delta(obj), ZERO)
    if kind == 'batch':
        record = fee_record(kind, obj)
        revision = record.current_revision if record else None
        return revision.amount if obj.status == 'active' and revision and revision.state == 'confirmed' else None
    if kind == 'inbound':
        record = fee_record(kind, obj)
        revision = record.current_revision if record else None
        return revision.amount if obj.batch.status == 'active' and revision and revision.state == 'confirmed' else None
    return None


def settlement_data(kind, obj):
    if kind not in ('shipment', 'batch'):
        return None, []
    current = settlement_amount(kind, obj)
    record = SettlementRecord.objects.filter(tenant=obj.tenant, **{kind: obj}).select_related('current_revision').first()
    revision = record.current_revision if record else None
    history_rows = list(record.revisions.order_by('-sequence')) if record else []
    attachments_by_revision = {}
    if history_rows:
        from .models import PaymentVoucher
        for voucher in PaymentVoucher.objects.filter(tenant_id=obj.tenant_id,
                settlement_revision_id__in=[row.pk for row in history_rows]).select_related('created_by').defer('content'):
            attachments_by_revision.setdefault(voucher.settlement_revision_id, []).append({
                'id': voucher.pk, 'file_name': voucher.file_name, 'media_type': voucher.media_type,
                'byte_size': voucher.byte_size, 'sha256': voucher.sha256, 'created_at': voucher.created_at,
                'uploaded_by': voucher.created_by.full_name or voucher.created_by.username})
    history = [] if not record else [{'id': row.pk, 'version': row.sequence, 'recorded_amount': text_number(row.recorded_amount),
        'reference_number': row.reference_number, 'date': row.date, 'notes': row.notes, 'reason': row.reason,
        'allocations': _visible_settlement_allocations(row), 'settlement_nature': _settlement_allocation_data(row)[1],
        'unclassified_amount': text_number(_settlement_allocation_data(row)[2]),
        'source_amount': row.source_snapshot.get('amount'), 'created_at': row.created_at,
        'attachments': attachments_by_revision.get(row.pk, [])}
        for row in history_rows]
    recorded = revision.recorded_amount if revision else ZERO
    if revision and current is not None:
        due = current - Decimal(revision.source_snapshot['amount'])
    else:
        due = None
    terms = None
    if kind == 'shipment':
        from .payment_terms import shipment_payment_reference
        terms = shipment_payment_reference(obj)
    allocations, nature, unclassified = _settlement_allocation_data(revision) if revision else ([], 'unclassified', ZERO)
    return {'version': record.version if record else 0, 'recorded_amount': text_number(recorded),
        'allocations': _visible_settlement_allocations(revision) if revision else allocations,
        'settlement_nature': nature, 'unclassified_amount': text_number(unclassified), 'payment_terms': terms,
        'reference_number': revision.reference_number if revision else '', 'date': revision.date if revision else None,
        'notes': revision.notes if revision else '', 'current_amount': text_number(current),
        'unsettled_amount': None if current is None else text_number(max(current - recorded, ZERO)),
        'over_recorded_amount': None if current is None else text_number(max(recorded - current, ZERO)),
        'status': ('unsettled' if not revision or current is None or (recorded == 0 and current > 0) else
                   'partially_settled' if recorded < current else 'settled'),
        'adjustment_due': text_number(due), 'supported': True}, history


@transaction.atomic
def save_settlement(actor, kind, pk, payload, key):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = target_for(actor, kind, pk, MANAGE)
    if kind not in ('shipment', 'batch'):
        raise ValidationError('结算登记仅适用于供应商发货货值与集货货运费用。')
    if services._prior_event(actor, obj, 'settlement_registered', key, payload):
        return obj
    if (PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj}, purpose='goods').exists() or
            (kind == 'shipment' and PaymentApplication.objects.filter(tenant_id=actor.tenant_id, shipment=obj).exists())):
        raise ValidationError('本单据已启用逐笔付款或预付款抵扣，请通过付款记录登记。')
    services._version(obj, payload['expected_source_version'])
    current = settlement_amount(kind, obj)
    if current is None:
        raise ValidationError('请先补齐有效发货价格，或将货运费用标记为已确认。')
    if not payload['reference_number'].strip() or not payload['reason'].strip():
        raise ValidationError('请填写结算来源单号和登记原因。')
    record = SettlementRecord.objects.filter(tenant=obj.tenant, **{kind: obj}).first()
    if payload['expected_version'] != (record.version if record else 0):
        raise ValidationError('结算登记已变化，请重新加载。')
    prior_revision = record.current_revision if record else None
    if 'payee_allocations' not in payload and prior_revision and prior_revision.payee_allocations:
        raise ValidationError('本结算已有收款账户分配，请提交payee_allocations避免丢失。')
    allocation_inputs = payload.get('payee_allocations', [])
    if len({item['account_id'] for item in allocation_inputs}) != len(allocation_inputs):
        raise ValidationError('同一结算不可重复选择收款账户。')
    allocated_amount = sum((decimal(item['amount']) for item in allocation_inputs), ZERO)
    recorded_amount = decimal(payload['recorded_amount'])
    if allocation_inputs and allocated_amount != recorded_amount:
        raise ValidationError('收款账户分配金额合计必须等于登记累计金额。')
    if allocation_inputs and not recorded_amount:
        raise ValidationError('登记金额为0时不能选择收款账户。')
    owner = _payee_owner(kind, obj) if allocation_inputs else {}
    previous_allocations = {item['account_id']: item for item in (prior_revision.payee_allocations or [])} if prior_revision else {}
    accounts = {row.pk: row for row in PayeeAccount.objects.filter(tenant_id=actor.tenant_id,
        pk__in=[item['account_id'] for item in allocation_inputs], deleted=False, **owner)}
    if len(accounts) != len(allocation_inputs):
        raise ValidationError('收款账户不可用或不属于当前业务对象。')
    snapshots = []
    for item in allocation_inputs:
        account = accounts[item['account_id']]
        amount = decimal(item['amount'])
        previous = previous_allocations.get(account.pk)
        previous_amount = decimal(previous['amount']) if previous else ZERO
        if not account.active and (not previous or amount > previous_amount):
            raise ValidationError('已停用收款账户只能保留或减少原有累计分配。')
        # An account's classification and banking details are frozen at its first
        # allocation. Later cumulative revisions reuse that historical snapshot.
        snapshot = previous.get('account_snapshot') if previous else _payee_data(account)
        snapshots.append({'account_id': account.pk, 'amount': text_number(amount), 'account_snapshot': snapshot})
    with domain_write():
        if record is None:
            record = SettlementRecord.objects.create(tenant=actor.tenant, created_by=actor, **{kind: obj})
        else:
            record.version += 1
        revision = SettlementRevision.objects.create(tenant=actor.tenant, created_by=actor, settlement=record,
            sequence=record.version, recorded_amount=recorded_amount, payee_allocations=snapshots,
            reference_number=payload['reference_number'], date=services._date(payload['date']),
            notes=payload.get('notes', ''), reason=payload['reason'],
            source_snapshot={'kind': kind, 'id': obj.pk, 'source_version': obj.version, 'amount': text_number(current)})
        record.current_revision = revision
        record.save()
        services._event(actor, obj, 'settlement_registered', key, payload, audit={'settlement_revision_id': revision.pk,
            'source_amount': text_number(current), 'registered_cumulative_amount': text_number(revision.recorded_amount)})
    return obj


def _payment_owner(actor, kind, pk, permission=VIEW):
    if kind == 'domestic_expense':
        from .domestic_expense_models import DomesticExpenseGroup
        group = DomesticExpenseGroup.objects.filter(tenant_id=actor.tenant_id, pk=pk, is_active=True).select_related('shipment__order', 'supplier', 'carrier').first()
        if group is None:
            raise NotFound('国内运输费用不存在。')
        from . import shipments
        shipments.shipment_for(actor, group.shipment_id, permission)
        return group

    if kind == 'purchase':
        rows = internal_orders(actor, PurchaseOrder.objects.all(), permission)
        obj = rows.filter(pk=pk).first()
        if obj is None:
            raise NotFound('采购单不存在或无权访问。')
        return obj
    if kind in ('shipment', 'batch', 'inbound', 'domestic_freight'):
        obj = target_for(actor, 'shipment' if kind == 'domestic_freight' else kind, pk, permission)
        return obj
    raise NotFound('付款单据类型不存在。')


def _payment_currency_codes(actor,kind,obj):
    if kind == 'domestic_expense':
        return {obj.currency}
    from .cost_models import PaymentPlanRecord, PayableClassificationRecord
    from .payment_plans import _source_currency
    codes=[]
    source=_source_currency(kind,obj)
    if source: codes.append(source)
    owner={'shipment':obj} if kind in ('shipment','domestic_freight') else {'batch':obj} if kind=='batch' else None
    if owner:
        for model in (PaymentPlanRecord,PayableClassificationRecord):
            saved=model.objects.filter(tenant_id=actor.tenant_id,kind=kind,**owner).first()
            if saved and saved.currency: codes.append(saved.currency)
    return set(codes)


def source_payment_currency(actor,kind,obj):
    codes=_payment_currency_codes(actor,kind,obj)
    return next(iter(codes)) if len(codes)==1 else None


def validate_payment_currency(actor,kind,obj,value):
    code=(value or '').strip()
    if code and (len(code)!=3 or not code.isalpha() or not code.isascii() or code!=code.upper()):
        raise ValidationError({'currency':'币种须为三个大写字母代码。'})
    known=_payment_currency_codes(actor,kind,obj)
    if code and any(code!=item for item in known):
        raise ValidationError({'currency':'付款币种与来源或已确认的应付/付款计划币种不一致，请先核对。'})
    if len(known)>1:
        raise ValidationError({'currency':'来源币种信息不一致，请先核对。'})
    return code or (next(iter(known)) if len(known)==1 else '')


def recorded_payment_currency(actor, payment):
    """Only immutable posting currency is an authorization boundary.

    Legacy display confirmations are editable by business managers and cannot
    grant finance access. Missing posting currency remains unrestricted-only.
    """
    if payment.tenant_id != actor.tenant_id:
        raise PermissionDenied()
    return (payment.account_snapshot or {}).get('currency') or ''


def payment_summary(actor, kind, pk):
    obj = _payment_owner(actor, kind, pk, VIEW)
    legacy = None
    if kind == 'purchase':
        lines = list(obj.lines.filter(is_active=True))
        due = sum((money(line.unit_price * line.quantity) for line in lines if line.unit_price is not None), ZERO)
        if any(line.unit_price is None for line in lines):
            due = None
        related = {'purchase_order': obj}
        opening = ZERO
    else:
        due = settlement_amount(kind, obj)
        related = payment_owner_fields(kind, obj)
        legacy = (SettlementRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj}).select_related('current_revision').first()
            if kind in ('shipment', 'batch') else None)
        opening = legacy.current_revision.recorded_amount if legacy and legacy.current_revision else ZERO
    purpose = 'domestic_freight' if kind in ('domestic_freight', 'domestic_expense') else 'goods'
    entries = list(PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **related, purpose=purpose).select_related('payee_account', 'supplier_deposit_transfer').prefetch_related('reversal').order_by('date', 'id'))
    effective_entries = [row for row in entries if row.reverses_id is None and not row.reversal.all()]
    paid = opening + sum((row.amount for row in effective_entries), ZERO)
    applications = list(PaymentApplication.objects.filter(tenant_id=actor.tenant_id, **({'shipment_id': obj.pk} if kind == 'shipment' else {'prepayment__purchase_order_id': obj.pk})).select_related('prepayment', 'shipment').prefetch_related('reversal')) if kind in ('shipment', 'purchase') else []
    effective_applications = [row for row in applications if row.reverses_id is None and not row.reversal.all()]
    applied = sum((row.amount for row in effective_applications), ZERO)
    cross_prepayments = []
    cross_targets = []
    available_prepayments = []
    available = ZERO
    source_ids = source_order_ids(obj) if kind == 'shipment' else set()
    prepay_scope = PaymentRecord.objects.filter(tenant_id=actor.tenant_id, purchase_order=obj if kind == 'purchase' else None, reverses__isnull=True).exclude(reversal__isnull=False) if kind == 'purchase' else (PaymentRecord.objects.filter(tenant_id=actor.tenant_id, purchase_order_id__in=source_ids, reverses__isnull=True).exclude(reversal__isnull=False).select_related('purchase_order') if kind == 'shipment' else PaymentRecord.objects.none())
    if kind == 'shipment':
        scoped_orders = internal_orders(actor, PurchaseOrder.objects.filter(
            tenant_id=actor.tenant_id, supplier_id=obj.order.supplier_id,
            country_id=obj.order.country_id), VIEW)
        prepay_scope = PaymentRecord.objects.filter(tenant_id=actor.tenant_id,
            purchase_order__in=scoped_orders, purpose='goods', reverses__isnull=True,
            reversal__isnull=True).select_related('purchase_order').order_by('pk')
    usage = {item['prepayment_id']: item['total'] or ZERO for item in PaymentApplication.objects.filter(
        tenant_id=actor.tenant_id, prepayment__in=prepay_scope, reverses__isnull=True, reversal__isnull=True
        ).values('prepayment_id').annotate(total=Sum('amount'))}
    if kind == 'purchase':
        applied = sum(usage.values(), ZERO)
        for prepay in prepay_scope:
            used = usage.get(prepay.pk, ZERO)
            bal = prepay.amount-used
            if bal > ZERO:
                available += bal
                available_prepayments.append({'id': prepay.pk, 'reference_number': prepay.reference_number, 'available_amount': text_number(bal)})
    elif kind == 'shipment':
        # A source PO can only fund its own shipment goods. Additional unlinked
        # lines are assigned to the primary anchor by source_order_ids().
        source_caps = {}
        for line in obj.lines.filter(is_active=True).select_related('purchase_line'):
            source_id = line.purchase_line.order_id if line.purchase_line_id else obj.order_id
            source_caps[source_id] = source_caps.get(source_id, ZERO) + (line.quantity * line.unit_price if line.unit_price is not None else ZERO)
        from .models import ReceiptDifferenceDecision
        source_map = {line.pk: (line.purchase_line.order_id if line.purchase_line_id else obj.order_id)
                      for line in obj.lines.filter(is_active=True).select_related('purchase_line')}
        for decision in ReceiptDifferenceDecision.objects.filter(tenant_id=obj.tenant_id, shipment=obj):
            source_id = source_map.get(decision.source_snapshot.get('shipment_line_id'), obj.order_id)
            from .decision_projection import effective_delta
            source_caps[source_id] = source_caps.get(source_id, ZERO) + effective_delta(decision)
        source_caps = _allocate_source_tax(source_caps, shipment_added_tax(obj))
        cross_allocations = dict(BusinessEvent.objects.filter(tenant_id=actor.tenant_id,
            aggregate_type='paymentapplication', action='prepayment_applied',
            aggregate_id__in=[row.pk for row in effective_applications],
            payload__cross_order=True).values_list('aggregate_id', 'payload__target_purchase_order_id'))
        applied_by_source = {}
        for row in effective_applications:
            order_id = int(cross_allocations.get(row.pk, row.prepayment.purchase_order_id))
            applied_by_source[order_id] = applied_by_source.get(order_id, ZERO) + row.amount
        targets = scoped_orders.filter(pk__in=source_ids).values_list('pk', 'number')
        for order_id, number in targets:
            left = source_caps.get(order_id, ZERO) - applied_by_source.get(order_id, ZERO)
            if left > ZERO:
                cross_targets.append({'purchase_order_id': order_id, 'purchase_order_number': number,
                    'available_amount': text_number(left)})
        for row in prepay_scope:
            left = row.amount - usage.get(row.pk, ZERO)
            if left > ZERO and any(t['purchase_order_id'] != row.purchase_order_id for t in cross_targets):
                cross_prepayments.append({'id': row.pk, 'reference_number': row.reference_number,
                    'purchase_order_id': row.purchase_order_id, 'purchase_order_number': row.purchase_order.number,
                    'available_amount': text_number(left)})
        available_prepayments, available = _prepayment_options(prepay_scope, usage, source_caps, applied_by_source)
    payment_ids = [row.pk for row in entries] + [row.prepayment_id for row in applications]
    payment_ids += [item['id'] for item in available_prepayments]
    payment_ids = list(set(payment_ids))
    vouchers = {}
    if payment_ids:
        from .models import PaymentVoucher
        for voucher in PaymentVoucher.objects.filter(tenant_id=actor.tenant_id, payment_id__in=payment_ids).defer('content'):
            vouchers.setdefault(voucher.payment_id, []).append({'id': voucher.pk, 'file_name': voucher.file_name,
                'media_type': voucher.media_type, 'byte_size': voucher.byte_size, 'sha256': voucher.sha256})
    def visible_snapshot(snapshot):
        snapshot = dict(snapshot or {})
        if snapshot.get('account_number'):
            snapshot['account_number'] = _mask_account_number(snapshot['account_number'])
        return snapshot
    from .payment_fx import effective_snapshot
    def payment_fx_fields(row):
        rate, cny = effective_snapshot((row.account_snapshot or {}).get('currency'), row.amount, row.exchange_rate, row.cny_amount)
        return {'exchange_rate': str(rate) if rate is not None else None,
            'cny_amount': str(cny) if cny is not None else None}
    rendered_entries = [{'id': row.pk, 'entry_type': 'payment', 'amount': text_number(row.amount), 'date': row.date,
        'recorded_at': row.created_at, 'reference_number': row.reference_number, 'notes': row.notes, 'account_snapshot': row.account_snapshot,
        'currency': (row.account_snapshot or {}).get('currency') or None,
        **payment_fx_fields(row),
        'fee_item_id': row.fee_item_id, 'item_snapshot': row.item_snapshot,
        'attachments': vouchers.get(row.pk, []), 'reversed': bool(row.reverses_id or row.reversal.all()),
        'is_reversal': bool(row.reverses_id), 'reversal_reason': row.reversal_reason,
        'supplier_deposit_conversion': hasattr(row, 'supplier_deposit_transfer')} for row in entries]
    from .payment_request_models import SupplyPaymentRequest
    group_ids = dict(SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id,
        payment_id__in=[row.pk for row in entries], batch__isnull=False).values_list('payment_id','batch_id'))
    for entry in rendered_entries:
        if entry['id'] in group_ids:
            entry['payment_batch_id']=group_ids[entry['id']]
            entry['payment_batch_href']=f"/supply-chain/costs?tab=reconciliation&payment_batch_id={group_ids[entry['id']]}"
    for item in rendered_entries:
        item['account_snapshot'] = visible_snapshot(item['account_snapshot'])
    from .cost_models import PaymentClassification
    classification_ids=list({row.pk for row in entries}|{row.prepayment_id for row in applications})
    opening_ids=[legacy.current_revision_id] if legacy and legacy.current_revision_id else []
    classification_by_payment={row.payment_id:row for row in PaymentClassification.objects.filter(
        tenant_id=actor.tenant_id,payment_id__in=classification_ids).only('payment_id','version','allocations')}
    classification_by_opening={row.settlement_revision_id:row for row in PaymentClassification.objects.filter(
        tenant_id=actor.tenant_id,settlement_revision_id__in=opening_ids).only('settlement_revision_id','version','allocations')}
    for item in rendered_entries:
        if item['entry_type']=='payment':
            record=classification_by_payment.get(item['id'])
            snapshot_nature=(item['account_snapshot'] or {}).get('nature')
            allocations=([{'nature':snapshot_nature,'amount':item['amount']}] if snapshot_nature in ('corporate','personal') else (record.allocations if record else []))
            natures={row.get('nature') for row in allocations}
            nature=next(iter(natures)) if len(natures)==1 and allocations else ('mixed' if len(natures)>1 else 'unclassified')
            item['classification']={'version':record.version if record else 0,'nature':nature,'allocations':allocations,
                'can_edit':not item['reversed'] and snapshot_nature not in ('corporate','personal')}
    for application in applications:
        original_classification=classification_by_payment.get(application.prepayment_id)
        original_nature=(application.prepayment.account_snapshot or {}).get('nature')
        inherited_nature=original_nature if original_nature in ('corporate','personal') else 'unclassified'
        if original_classification and original_nature not in ('corporate','personal'):
            ns={row.get('nature') for row in original_classification.allocations}
            inherited_nature=next(iter(ns)) if len(ns)==1 else ('mixed' if len(ns)>1 else 'unclassified')
        rendered_entries.append({'id': application.pk, 'entry_type': 'application', 'amount': text_number(application.amount),
            'date': application.date, 'recorded_at': application.created_at, 'reference_number': application.prepayment.reference_number, 'notes': '预付款抵扣',
            'related_number': application.shipment.number if kind == 'purchase' else '',
            'related_href': f'/supply-chain/costs?kind=shipment&id={application.shipment_id}' if kind == 'purchase' else '',
            'account_snapshot': visible_snapshot(application.prepayment.account_snapshot), 'attachments': vouchers.get(application.prepayment_id, []),
            'source_kind': 'purchase', 'source_id': application.prepayment.purchase_order_id,
            'payment_id': application.prepayment_id,
            'classification': {'version': original_classification.version if original_classification else 0,
                'nature': inherited_nature, 'allocations': [], 'inherited': True, 'can_edit': False},
            'reversed': bool(application.reverses_id or application.reversal.all()),
            'is_reversal': bool(application.reverses_id), 'reversal_reason': application.reversal_reason})
    if opening:
        revision = legacy.current_revision
        classification=classification_by_opening.get(revision.pk)
        allocations=classification.allocations if classification else []
        natures={row.get('nature') for row in allocations}
        nature=next(iter(natures)) if len(natures)==1 and allocations else ('mixed' if len(natures)>1 else 'unclassified')
        from .payment_classification import _authoritative
        authoritative_allocations,authoritative=_authoritative(revision)
        if authoritative and not classification:
            allocations=authoritative_allocations
            natures={row['nature'] for row in allocations}
            nature=next(iter(natures)) if len(natures)==1 else 'mixed'
        rendered_entries.append({'id': f'opening-{revision.pk}', 'entry_type': 'opening', 'amount': text_number(opening),
            'date': revision.date, 'reference_number': revision.reference_number, 'notes': revision.notes,
            'account_snapshot': {}, 'attachments': [], 'reversed': False,
            'classification': {'version':classification.version if classification else 0,'nature':nature,
                'allocations': allocations, 'can_edit': not bool(authoritative)}})
    from .cost_models import PaymentCurrencyConfirmation
    from .payment_currencies import _opening_currency
    payment_sources={r.pk:r for r in entries}
    original_ids={r.reverses_id or r.pk for r in entries} | {a.prepayment_id for a in applications}
    confirmations={c.payment_id:c.currency for c in PaymentCurrencyConfirmation.objects.filter(tenant_id=actor.tenant_id,payment_id__in=original_ids)}
    application_sources={a.pk:a.prepayment for a in applications}
    for rendered in rendered_entries:
        if rendered['entry_type']=='payment':
            source=payment_sources[rendered['id']]
            rendered['currency']=(source.account_snapshot or {}).get('currency') or confirmations.get(source.reverses_id or source.pk)
        elif rendered['entry_type']=='application':
            source=application_sources[rendered['id']]
            rendered['currency']=(source.account_snapshot or {}).get('currency') or confirmations.get(source.pk)
        elif rendered['entry_type']=='opening' and legacy and legacy.current_revision:
            confirmed=PaymentCurrencyConfirmation.objects.filter(tenant_id=actor.tenant_id,settlement_revision_id=legacy.current_revision_id).first()
            rendered['currency']=_opening_currency(legacy.current_revision) or (confirmed.currency if confirmed else None)
    from .payment_process import annotate_process, source_links
    rendered_entries = annotate_process(rendered_entries, due, kind)
    item_balances = []
    if kind in ('batch', 'inbound'):
        fee = fee_record(kind, obj)
        breakdown = fee.current_revision.item_breakdown if fee and fee.current_revision else []
        for item in breakdown:
            item_paid = sum((p.amount for p in PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj},
                fee_item_id=item['fee_item_id'], reverses__isnull=True, reversal__isnull=True)), ZERO)
            item_balances.append({**item, 'paid_amount': text_number(item_paid),
                'remaining_amount': text_number(max(Decimal(item['amount'])-item_paid, ZERO))})
    tax_snapshot = shipment_payable_tax(obj) if kind == 'shipment' else None
    contract = (PurchaseContract.objects.filter(tenant_id=obj.tenant_id, shipment=obj, status='issued')
        .only('nature', 'settlement_tax_amount', 'cost_tax_amount').first() if kind == 'shipment' else None)
    confirmed_tax = None
    if tax_snapshot and not contract:
        confirmed_tax = {'tax_rate': str(tax_snapshot.tax_rate),
            'taxable_amount': text_number(tax_snapshot.taxable_amount),
            'added_tax_amount': text_number(tax_snapshot.added_tax_amount),
            'reason': tax_snapshot.reason}
    corporate_payment = None
    if kind == 'shipment':
        from .cost_models import PayableClassificationRecord
        rate = obj.order.supplier.default_tax_rate
        classification = PayableClassificationRecord.objects.filter(
            tenant_id=obj.tenant_id, kind='shipment', shipment=obj).first()
        classified = (classification and classification.payable_amount == due
            and classification.party_snapshot.get('id') == obj.order.supplier_id
            and classification.party_snapshot.get('type') == 'supplier'
            and classification.party_snapshot.get('name') == obj.order.supplier.name)
        corporate_amount = classification.corporate_amount if classified else (
            due if contract and contract.nature == 'corporate' else None)
        added_tax = contract.settlement_tax_amount if contract else (
            tax_snapshot.added_tax_amount if tax_snapshot else ZERO if rate == 0 else None)
        if contract and contract.nature == 'corporate' and not added_tax:
            from .monthly_nature_balances import corporate_tax_breakdown
            added_tax = corporate_tax_breakdown(obj.tenant_id, [obj.pk]).get(obj.pk, (None, False))[0]
        if tax_snapshot and not contract and tax_snapshot.taxable_amount == ZERO and tax_snapshot.tax_rate > ZERO:
            added_tax = None
        needs_confirmation = False
        requires_full = False
        net_basis = None
        if due is not None and (not contract or contract.nature == 'corporate'):
            if (added_tax is None and rate is not None and not contract and not tax_snapshot
                    and (not classification or classified)):
                net_basis = corporate_amount if classified else due
                if net_basis > 0:
                    added_tax = (net_basis * rate / 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                    needs_confirmation = True
                    requires_full = not classification
                else:
                    net_basis = None
            elif added_tax is not None and (not classification or classified):
                net_basis = (corporate_amount if classified else due) - added_tax
        corporate_payment = {
            'supplier_tax_rate': str(rate) if rate is not None else None,
            'corporate_amount': text_number(net_basis + added_tax if needs_confirmation else corporate_amount),
            'net_basis': text_number(net_basis),
            'added_tax_amount': text_number(added_tax) if net_basis is not None else None,
            'needs_confirmation': needs_confirmation,
            'requires_full': requires_full,
        }
    discount_adjustments = shipment_discount_data(obj) if kind == 'shipment' else []
    discount_amount = shipment_discount_total(obj) if kind == 'shipment' else ZERO
    receipt_summary = {}
    if kind == 'shipment':
        shortage_amount, shortage_details = shipment_receipt_adjustment(obj)
        from .receipt_differences import payable_delta
        receipt_summary = {
            'shipped_goods_amount': text_number(sum((money(line.unit_price * line.quantity)
                for line in obj.lines.filter(is_active=True) if line.unit_price is not None), ZERO)),
            'inbound_shortage_amount': text_number(shortage_amount),
            'inbound_shortage_auto_deducted': False,
            'receipt_settlement_basis': 'shipment_invoice_v1',
            'receipt_decision_delta': text_number(payable_delta(obj)),
            'inbound_shortage_details': shortage_details,
            'cash_paid_amount': text_number(paid - opening),
            'historical_difference_settled_amount': text_number(opening if legacy and legacy.current_revision and (legacy.current_revision.notes or '').startswith('HIST-PH-COUNT-20261106') else ZERO),
        }
    return {'target': {'kind': kind, 'id': obj.pk, 'number': obj.number, 'source_links': source_links(kind, obj)},
        'process_basis': '按登记顺序展示；逐笔余额按当前应付金额重算，不代表历史时点应付。历史累计仅作期初，不能还原历史逐笔转账。',
        'currency': source_payment_currency(actor,kind,obj),
        'summary': {**receipt_summary, 'due_amount': text_number(due), 'confirmed_payable_tax': confirmed_tax, 'corporate_payment': corporate_payment, 'discount_amount': text_number(discount_amount), 'contract_tax_amount': text_number(contract.settlement_tax_amount if contract else ZERO), 'contract_cost_tax_amount': text_number(contract.cost_tax_amount if contract else ZERO), 'opening_amount': text_number(opening),
            'paid_amount': text_number(paid), 'applied_amount': text_number(applied),
            'remaining_amount': None if due is None else text_number(max(due-paid-(applied if kind != 'purchase' else ZERO), ZERO)),
            'available_prepayment': text_number(available)},
        'version': len(entries)+(len(applications)+len(discount_adjustments) if kind == 'shipment' else 0), 'entries': rendered_entries, 'available_prepayments': available_prepayments,
        'cross_prepayments': cross_prepayments, 'cross_targets': cross_targets,
        'fee_items': item_balances, 'itemized': bool(item_balances), 'discount_adjustments': discount_adjustments}


@transaction.atomic
def create_payment(actor, kind, pk, payload, request_key, *, verified_request=None, verified_batch=None,
                   verified_batch_currency=None):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = _payment_owner(actor, kind, pk, MANAGE)
    if kind == 'purchase' and obj.status != 'confirmed':
        raise ValidationError('采购单须先确认，才能登记定金。')
    related = payment_owner_fields(kind, obj)
    digest_payload = {**payload, 'kind': kind, 'owner_id': obj.pk}
    event = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='paymentrecord',
        action='payment_created', request_key=services._key(request_key)).first()
    if event:
        services._matching_replay(event, services.request_hash(digest_payload))
        return payment_summary(actor, kind, pk)
    state = payment_summary(actor, kind, pk)
    if payload['expected_version'] != state['version']:
        raise ValidationError('付款记录已变化，请重新加载。')
    account_owner = _payee_owner(kind, obj)
    account = PayeeAccount.objects.filter(tenant_id=actor.tenant_id, active=True,
        pk=payload['payee_account_id'], **account_owner).first()
    if account is None:
        raise ValidationError('收款账户无效或不属于当前业务对象。')
    amount = decimal(payload['amount'])
    # Requests in submitted state reserve their amount until paid or explicitly
    # withdrawn/rejected. Only verified internal posting flows may exclude the
    # request (or its containing batch) currently being posted.
    from .payment_request_models import SupplyPaymentRequest, SupplyPaymentBatch
    if verified_request is not None:
        if (not isinstance(verified_request, SupplyPaymentRequest) or
                verified_request.tenant_id != actor.tenant_id or verified_request.kind != kind or
                verified_request.source_id != obj.pk or verified_request.status != 'submitted' or
                verified_request.payment_id is not None or not verified_request.approval_id or
                verified_request.approval.status != 'approved' or
                verified_request.amount != amount or verified_request.payee_account_id != payload['payee_account_id'] or
                verified_request.fee_item_id != payload.get('fee_item_id')):
            raise ValidationError('付款申请与当前入账对象不匹配。')
    if verified_batch is not None:
        from .payment_batches import _manual_allowed
        approved = (verified_batch.status == 'submitted' and verified_batch.approval_id and verified_batch.approval.status == 'approved')
        if verified_batch_currency is None:
            manual = not approved and _manual_allowed(actor, verified_batch)
        else:
            # post_batch has checked the entire batch under this tenant lock.
            # Retain per-line checks without scanning all other lines again.
            from .payment_approval_api import approval_required
            from .payment_requests import finance_allowed
            manual = (verified_batch.status == 'draft' and not verified_batch.approval_id and
                not approval_required(actor) and finance_allowed(actor, verified_batch_currency, unknown_as_cny=False) and
                (source_payment_currency(actor, kind, obj) or '') == verified_batch_currency)
        if (not isinstance(verified_batch, SupplyPaymentBatch) or
                verified_batch.tenant_id != actor.tenant_id or
                not (approved or manual) or
                not verified_batch.lines.filter(tenant_id=actor.tenant_id, kind=kind, source_id=obj.pk,
                    amount=amount, payee_account_id=payload['payee_account_id'],
                    fee_item_id=payload.get('fee_item_id'), status=verified_batch.status, payment__isnull=True).exists()):
            raise ValidationError('付款批次与当前入账对象不匹配。')
    if verified_request is not None and verified_batch is not None:
        raise ValidationError('不能同时指定付款申请和付款批次。')
    stored_currency=verified_request.currency if verified_request is not None else verified_batch.currency if verified_batch is not None else ''
    if stored_currency and payload.get('currency') != stored_currency:
        raise ValidationError({'currency':'付款币种与已批准申请或批次不一致。'})
    currency=validate_payment_currency(actor,kind,obj,payload.get('currency') or stored_currency)
    fx_source = verified_request or (verified_batch.lines.filter(tenant_id=actor.tenant_id,kind=kind,source_id=obj.pk,amount=amount,payee_account_id=payload['payee_account_id'],fee_item_id=payload.get('fee_item_id'),payment__isnull=True).first() if verified_batch is not None else None)
    fx_rate = fx_source.exchange_rate if fx_source is not None else payload.get('exchange_rate')
    if fx_source is not None and payload.get('exchange_rate') is not None and payload['exchange_rate'] != fx_source.exchange_rate:
        raise ValidationError({'exchange_rate':'汇率与已批准申请或批次明细不一致。'})
    from .payment_fx import snapshot as fx_snapshot, effective_snapshot
    exchange_rate, cny_amount = fx_snapshot(currency, amount, fx_rate)
    source_rate, source_cny = effective_snapshot(fx_source.currency, fx_source.amount, fx_source.exchange_rate, fx_source.cny_amount) if fx_source is not None else (None, None)
    if fx_source is not None and (source_rate, source_cny) != (exchange_rate, cny_amount):
        raise ValidationError({'exchange_rate':'人民币折算金额与已批准申请或批次明细不一致。'})
    active_requests = SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id,
        kind=kind, source_id=obj.pk, status='submitted', payment__isnull=True).exclude(
        approval__status__in=['rejected', 'withdrawn']).exclude(
        batch__approval__status__in=['rejected', 'withdrawn'])
    if verified_request is not None:
        active_requests = active_requests.exclude(pk=verified_request.pk)
    if verified_batch is not None:
        active_requests = active_requests.exclude(batch_id=verified_batch.pk)
    reserved = active_requests.aggregate(v=Sum('amount'))['v'] or ZERO
    fee_item = None
    item_snapshot = {}
    if kind in ('batch', 'inbound'):
        fee = fee_record(kind, obj)
        breakdown = fee.current_revision.item_breakdown if fee and fee.current_revision else []
        if breakdown:
            selected = next((item for item in breakdown if str(item['fee_item_id']) == str(payload.get('fee_item_id'))), None)
            if not selected:
                raise ValidationError('分项费用模式下，付款必须指定费用项目。')
            if account.nature != selected['nature']:
                raise ValidationError('收款账户对公／对私性质与费用项目不一致。')
            fee_item = PaymentItem.objects.filter(tenant_id=actor.tenant_id, pk=selected['fee_item_id']).first()
            item_paid = sum((p.amount for p in PaymentRecord.objects.filter(tenant_id=actor.tenant_id, **{kind: obj},
                fee_item_id=selected['fee_item_id'], reverses__isnull=True, reversal__isnull=True)), ZERO)
            item_reserved = active_requests.filter(fee_item_id=selected['fee_item_id']).aggregate(v=Sum('amount'))['v'] or ZERO
            if amount + item_paid + item_reserved > Decimal(selected['amount']):
                if item_reserved:
                    raise ValidationError('付款被已提交的付款申请占用，金额超出该费用项目可用余额；请先核对并处理占用申请。')
                raise ValidationError('付款金额超过该费用项目剩余应付金额。')
            item_snapshot = dict(selected)
    if state['summary']['remaining_amount'] is not None and amount + reserved > Decimal(state['summary']['remaining_amount']):
        if reserved:
            raise ValidationError('付款被已提交的付款申请占用，金额超出来源可用余额；请先核对并处理占用申请。')
        raise ValidationError('付款金额不能超过当前应付剩余金额。')
    if kind != 'purchase' and state['summary']['due_amount'] is None:
        raise ValidationError('请先确认本单应付金额，再登记付款。')
    with domain_write():
        account_snapshot=_payee_data(account)
        if currency: account_snapshot['currency']=currency
        row = PaymentRecord.objects.create(tenant=actor.tenant, created_by=actor, **{k:v for k,v in related.items() if '__' not in k}, purpose='domestic_freight' if kind in ('domestic_freight', 'domestic_expense') else 'goods', amount=amount, exchange_rate=exchange_rate, cny_amount=cny_amount,
            date=services._date(payload['date']), reference_number=payload.get('reference_number') or f'PAY-{kind}-{obj.pk}-{services._key(request_key)[:12]}',
            notes=payload.get('notes', ''), payee_account=account, account_snapshot=account_snapshot, fee_item=fee_item, item_snapshot=item_snapshot,
            idempotency_key=services._key(request_key))
        row.version = 1
        services._event(actor, row, 'payment_created', request_key, digest_payload, audit={'payment_id': row.pk})
    return payment_summary(actor, kind, pk)


@transaction.atomic
def apply_prepayment(actor, pk, payload, request_key):
    services._internal(actor)
    services._tenant_lock(actor)
    shipment = _payment_owner(actor, 'shipment', pk, MANAGE)
    digest = {'shipment_id': shipment.pk, **payload}
    prior = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='paymentapplication',
        action='prepayment_applied', request_key=services._key(request_key)).first()
    if prior:
        services._matching_replay(prior, services.request_hash(digest))
        return payment_summary(actor, 'shipment', pk)
    state = payment_summary(actor, 'shipment', pk)
    if payload['expected_version'] != state['version']:
        raise ValidationError('付款记录已变化，请重新加载。')
    cross_order = payload.get('cross_order') is True
    target_id = payload.get('target_purchase_order_id')
    if cross_order != (target_id is not None):
        raise ValidationError('跨单抵扣需要同时选择目标采购单。')
    orders = internal_orders(actor, PurchaseOrder.objects.filter(tenant_id=actor.tenant_id,
        supplier_id=shipment.order.supplier_id, country_id=shipment.order.country_id), MANAGE)
    if not cross_order:
        orders = orders.filter(pk__in=source_order_ids(shipment))
    prepay = PaymentRecord.objects.select_for_update().filter(tenant_id=actor.tenant_id,
        pk=payload['payment_id'], purchase_order__in=orders, purpose='goods',
        reverses__isnull=True, reversal__isnull=True).first()
    if prepay is None:
        raise ValidationError('定金不存在或不属于该发货单供应商。')
    used = sum((a.amount for a in prepay.applications.filter(reverses__isnull=True, reversal__isnull=True)), ZERO)
    amount = decimal(payload['amount'])
    if amount <= ZERO:
        raise ValidationError('抵扣金额必须大于零。')
    if cross_order:
        target = next((target for target in state['cross_targets']
            if target['purchase_order_id'] == target_id), None)
        if (target_id == prepay.purchase_order_id or target is None or
                amount > Decimal(target['available_amount']) or not orders.filter(pk=target_id).exists()):
            raise ValidationError('目标采购来源或其可抵扣额度无效。')
    options = state['cross_prepayments'] if cross_order else state['available_prepayments']
    eligible = next((row for row in options if row['id'] == prepay.pk), None)
    if eligible is None or amount > Decimal(eligible['available_amount']):
        raise ValidationError('定金超过该采购来源在本发货单的可抵扣额度。')
    if amount > prepay.amount-used:
        raise ValidationError('抵扣金额超过该笔定金剩余金额。')
    due = settlement_amount('shipment', shipment)
    if due is None:
        raise ValidationError('请先确认发货单应付金额，再抵扣预付款。')
    paid = Decimal(state['summary']['paid_amount'])+Decimal(state['summary']['applied_amount'])
    from .payment_request_models import SupplyPaymentRequest
    active_requests = SupplyPaymentRequest.objects.filter(tenant_id=actor.tenant_id,
        kind='shipment', source_id=shipment.pk, status='submitted', payment__isnull=True).exclude(
        approval__status__in=['rejected', 'withdrawn']).exclude(
        batch__approval__status__in=['rejected', 'withdrawn'])
    reserved = active_requests.aggregate(v=Sum('amount'))['v'] or ZERO
    if amount + reserved > max(due-paid, ZERO):
        if reserved:
            raise ValidationError('预付款抵扣被已提交的付款申请占用，金额超出来源可用余额；请先核对并处理占用申请。')
        raise ValidationError('抵扣金额超过发货单应付剩余金额。')
    with domain_write():
        row = PaymentApplication.objects.create(tenant=actor.tenant, created_by=actor,
            prepayment=prepay, shipment=shipment, amount=amount, date=services._date(payload['date']),
            idempotency_key=services._key(request_key))
        services._event(actor, row, 'prepayment_applied', request_key, digest, audit={'application_id': row.pk})
    return payment_summary(actor, 'shipment', pk)


@transaction.atomic
def reverse_payment(actor, kind, pk, payment_id, payload, request_key, *, allow_payment_batch=False):
    services._internal(actor)
    services._tenant_lock(actor)
    obj = _payment_owner(actor, kind, pk, MANAGE)
    owner_filter = payment_owner_fields(kind, obj)
    row = PaymentRecord.objects.select_for_update().filter(tenant_id=actor.tenant_id, pk=payment_id, **owner_filter,
        purpose='domestic_freight' if kind in ('domestic_freight', 'domestic_expense') else 'goods').first()
    if row is None:
        raise NotFound('付款记录不存在或无权访问。')
    if hasattr(row, 'supplier_deposit_transfer'):
        raise ValidationError('该笔预付款源于供应商定金转款，请通过定金台账处理。')
    request_row = getattr(row, 'payment_request', None)
    if request_row and request_row.batch_id and not allow_payment_batch:
        raise ValidationError('该付款属于付款批次，请在批次中整体冲销。')
    fingerprint = {'payment_id': row.pk, **payload}
    prior = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, action='payment_reversed', request_key=services._key(request_key)).first()
    if prior:
        services._matching_replay(prior, services.request_hash(fingerprint))
        return payment_summary(actor, kind, pk)
    if row.reverses_id or row.reversal.exists():
        raise ValidationError('该付款已冲销或不能重复冲销。')
    if row.purchase_order_id and row.applications.filter(reverses__isnull=True, reversal__isnull=True).exists():
        raise ValidationError('该定金已有抵扣，请先冲销抵扣记录。')
    state = payment_summary(actor, kind, pk)
    if payload['expected_version'] != state['version']:
        raise ValidationError('付款记录已变化，请重新加载。')
    with domain_write():
        reversal = PaymentRecord.objects.create(tenant=actor.tenant, created_by=actor, **{k:v for k,v in owner_filter.items() if '__' not in k}, purpose=row.purpose,
            amount=row.amount, exchange_rate=row.exchange_rate, cny_amount=row.cny_amount, date=services._date(payload['date']) if payload.get('date') else row.date,
            reference_number=f'REV-{row.pk}', notes=payload['reason'], payee_account=row.payee_account,
            account_snapshot=row.account_snapshot, fee_item=row.fee_item, item_snapshot=row.item_snapshot,
            idempotency_key=services._key(request_key), reverses=row, reversal_reason=payload['reason'])
        services._event(actor, reversal, 'payment_reversed', request_key, fingerprint, audit={'reversed_payment_id': row.pk})
    return payment_summary(actor, kind, pk)


@transaction.atomic
def reverse_prepayment_application(actor, pk, application_id, payload, request_key):
    services._internal(actor)
    services._tenant_lock(actor)
    shipment = _payment_owner(actor, 'shipment', pk, MANAGE)
    row = PaymentApplication.objects.select_for_update().filter(tenant_id=actor.tenant_id,
        pk=application_id, shipment=shipment).first()
    if row is None:
        raise NotFound('预付款抵扣记录不存在或无权访问。')
    fingerprint = {'application_id': row.pk, **payload}
    prior = BusinessEvent.objects.filter(tenant_id=actor.tenant_id, action='prepayment_application_reversed', request_key=services._key(request_key)).first()
    if prior:
        services._matching_replay(prior, services.request_hash(fingerprint))
        return payment_summary(actor, 'shipment', pk)
    if row.reverses_id or row.reversal.exists():
        raise ValidationError('该抵扣已冲销或不能重复冲销。')
    state = payment_summary(actor, 'shipment', pk)
    if payload['expected_version'] != state['version']:
        raise ValidationError('付款记录已变化，请重新加载。')
    with domain_write():
        reversal = PaymentApplication.objects.create(tenant=actor.tenant, created_by=actor,
            prepayment=row.prepayment, shipment=shipment, amount=row.amount, date=row.date,
            idempotency_key=services._key(request_key), reverses=row, reversal_reason=payload['reason'])
        services._event(actor, reversal, 'prepayment_application_reversed', request_key, fingerprint,
            audit={'reversed_application_id': row.pk})
    return payment_summary(actor, 'shipment', pk)


def context(actor, kind, pk):
    domestic_kind = kind == 'domestic_freight'
    owner_kind = 'shipment' if domestic_kind else kind
    obj = target_for(actor, owner_kind, pk)
    freight_mode = domestic_freight.settlement_mode(obj) if domestic_kind else None
    payable_kind, payable_obj = domestic_freight.payable_party(obj) if domestic_kind else (None, None)
    prepare_target_financials(owner_kind, [obj])
    allowed, reason = (False, '国内运费由确认的发货单费用决定。') if domestic_kind else fee_gate(kind, obj)
    try:
        target_for(actor, owner_kind, pk, MANAGE)
    except (NotFound, PermissionDenied):
        allowed, reason = False, '本单据仅有查看权限。'
    target = {**target_data(owner_kind, obj), 'fee_editable': allowed, 'fee_block_reason': '' if allowed else reason,
              'calculation_kind': owner_kind, 'calculation_id': obj.pk, 'calculation_version': obj.version,
              'calculation_allowed': False}
    latest, history, fingerprint = None, [], None
    try:
        calc_kind, calc_obj = canonical(actor, kind, obj)
        target.update(calculation_kind=calc_kind, calculation_id=calc_obj.pk, calculation_version=calc_obj.version)
        _, fingerprint, *_ = inputs(calc_kind, calc_obj)
        versions = CostVersion.objects.filter(tenant=actor.tenant, **{calc_kind: calc_obj}).order_by('-sequence')
        latest_obj = versions.first()
        latest = cost_data(latest_obj, fingerprint) if latest_obj else None
        history = [cost_data(row, detail=False) for row in versions[:100]]
        target_for(actor, calc_kind, calc_obj.pk, MANAGE)
        target['related_batches'] = dispatch_allocations.distribution(obj) if kind == 'shipment' else []
        target['calculation_allowed'] = (kind != 'shipment' or not target['related_batches']) and calc_obj.status == (
            'submitted' if calc_kind == 'shipment' else 'active')
    except (NotFound, PermissionDenied):
        # A scoped buyer may see this supplier's shipment but not the whole batch.
        target['calculation_allowed'] = False
    record = fee_record(owner_kind, obj)
    fee = fee_data(record.current_revision) if record else None
    if fee and Decimal(fee['amount']) > ZERO and not fee['allocations']:
        revision = record.current_revision
        rows = measurements(owner_kind, obj)
        method = getattr(revision, 'method', 'volume')
        percent = getattr(revision, 'volume_percent', Decimal('50'))
        needed = ({'volume_cbm'} if method == 'volume' else {'weight_kg'} if method == 'weight' else ({'volume_cbm'} if percent > ZERO else set()) | ({'weight_kg'} if percent < Decimal('100') else set())) if method in ('volume', 'weight', 'mixed') else set()
        missing = [str(row.get('sku') or row.get('product_name') or row.get('shipment_line_id')) for row in rows if row.get('quantity') is not None and Decimal(row['quantity']) > ZERO and any(row.get(field) is None or Decimal(row[field]) <= 0 for field in needed)]
        target['allocation_pending_reason'] = (f"费用已保存，以下 SKU 缺少分摊计量资料：{'、'.join(dict.fromkeys(missing))}。补齐资料后保存费用即可生成分摊。" if missing else '费用已保存，但商品分摊尚未生成。请检查计量资料并重新保存费用。')
    fee_history = [fee_data(row) for row in record.revisions.order_by('-sequence')[:100]] if record else []
    settlement, settlement_history = (None, []) if domestic_kind else settlement_data(kind, obj)
    current_measurements = measurements(owner_kind, obj)
    # Retain explicitly measured totals when only amount/ratio changes; a changed
    # quantity needs new measurement and must not reuse the old total silently.
    frozen = {row['shipment_line_id']: row for row in fee['allocations']} if fee else {}
    for row in current_measurements:
        old = frozen.get(row['shipment_line_id'])
        if old and old['quantity'] == row['quantity']:
            for name, source_name in [('volume_cbm', 'volume_source'), ('weight_kg', 'weight_source')]:
                if old.get(source_name) == 'manual_total':
                    row[name], row[source_name] = old[name], 'manual_total'
    legacy_by_line = {row['shipment_line_id']: row['legacy_sku_code'] for row in current_measurements}
    image_by_line = {row['shipment_line_id']: (row['product_details'], row['image_preview_url']) for row in current_measurements}
    for fee_value in [fee, *fee_history]:
        if fee_value:
            for allocation in fee_value.get('allocations', []):
                if 'legacy_sku_code' not in allocation:
                    allocation['legacy_sku_code'] = legacy_by_line.get(allocation['shipment_line_id'], '')
                if 'product_details' not in allocation:
                    allocation['product_details'], allocation['image_preview_url'] = image_by_line.get(
                        allocation['shipment_line_id'], ({'image_url': ''}, ''))
    from .freight_channels import freight_reference
    quote_reference = freight_reference(obj, fee.get('billed_cbm') if fee else None) if kind == 'batch' else None
    fee_item_options = list(PaymentItem.objects.filter(tenant_id=actor.tenant_id, is_active=True,
        party_type__in=['carrier', 'both']).values('id', 'name', 'default_nature', 'default_tax_rate', 'default_allocation', 'counts_as_cost')) if kind in ('batch', 'inbound') else []
    if owner_kind == 'shipment':
        mode = domestic_freight.settlement_mode(obj)
        party_kind, party = domestic_freight.payable_party(obj)
        target.update(domestic_freight_settlement_mode=mode,
            domestic_freight_payable_party_type=party_kind,
            domestic_freight_payable_party_name=party.name if party else '')
    if domestic_kind:
        target.update(settlement_mode=freight_mode, payable_party_type=payable_kind,
            payable_party_name=getattr(payable_obj, 'name', '') if payable_obj else '')
    from .related_fee_summary import related_fees
    return {'target': target, 'fee': fee, 'related_fees': related_fees(actor, kind, obj),
        'fee_history': fee_history, 'fee_item_options': fee_item_options, 'freight_quote_reference': quote_reference,
        'measurements': current_measurements, 'latest_cost': latest, 'cost_history': history,
        'input_fingerprint': fingerprint, 'settlement': settlement,
        'settlement_supported': kind in ('shipment', 'batch'), 'payment_supported': (bool(payable_kind) if domestic_kind else kind in ('shipment', 'batch', 'inbound')),
        'settlement_history': settlement_history}


def version_for(actor, kind, pk, sequence):
    obj = target_for(actor, kind, pk)
    calc_kind, calc_obj = canonical(actor, kind, obj)
    version = CostVersion.objects.filter(tenant=actor.tenant, sequence=sequence, **{calc_kind: calc_obj}).first()
    if version is None:
        raise NotFound('成本版本不存在。')
    return cost_data(version)
