"""Actual charges use bill warehouses and system orders, never fulfilment eligibility."""
import re
from collections import defaultdict

from apps.masterdata.models import StoreMaster
from .warehouse_bill_matching import MATCH_ERRORS, billing_code, reservation

MATCHED = {'matched', 'booking_matched', 'reservation_matched'}
TEMU_PO = re.compile(r'PO-\d{3}-\d{17}')


def platform_of(source):
    evidence = source.get('billing_evidence') or {}
    values = [source.get('raw_platform'), evidence.get('platform'), (evidence.get('shipment') or {}).get('platform')]
    found = {p for value in values for p in ('shopee', 'tiktok', 'lazada', 'temu')
             if p in str(value or '').casefold()}
    if reservation(source.get('original_order_id', '')):
        found.add('shopee')
    return 'conflict' if len(found) > 1 else next(iter(found), '')


def default_store(stores):
    choices = [s for s in stores if s.country_code == 'PH' and s.platform.platform_type == 'temu']
    if len(choices) == 1 and choices[0].status == 'active' and choices[0].code == 'TEMU1PH':
        return choices[0].pk


def prepare_bill(facts, warehouses, overrides):
    aliases = defaultdict(set)
    for wh in warehouses:
        for name in [wh.code, wh.name, *(wh.legacy_codes or [])]:
            if name:
                aliases[wh.country_code, name.strip()].add(wh.pk)
    scope = set()
    for fact in facts:
        country = fact['country']
        for name in fact.get('billing_scope', []):
            scope.update(aliases[country, billing_code(country, name) or name] or {None})
        ev = fact.get('billing_evidence') or {}
        names = set(fact.get('raw_warehouses') or []) | {fact.get('raw_warehouse'), ev.get('warehouse')}
        ids = set()
        for name in filter(None, names):
            mapped = overrides.get('warehouses', {}).get(name)
            matches = aliases[country, billing_code(country, name) or name.strip()]
            if mapped is not None and (not matches or mapped in matches):
                matches = {mapped}
            ids.update(matches or {None})
        if ev.get('warehouse_conflict'):
            ids.add(None)
        scope.update(ids)
        fact['billing_ids'] = ids
    if overrides.get('warehouse_id'):
        scope.add(overrides['warehouse_id'])
    for fact in facts:
        ids = fact.pop('billing_ids') or scope
        fact['billed_id'] = next(iter(ids)) if len(ids) == 1 else None
        fact.update(raw_store='', raw_stores=[])
        ev = fact.get('billing_evidence') or {}
        ev.pop('store', None)
        (ev.get('shipment') or {}).pop('store', None)


def attribute(data, source, result, temu_id, flags=()):
    status = result['status']
    source.update(matching=result, flags=sorted(set(flags)), order_unlinked=False)
    if data['kind'] == 'other':
        source['attribution'] = 'warehouse'
        return ''
    original = source['original_order_id']
    platform = platform_of(source)
    source.update(attribution='pending', order_unlinked=True, platform=platform)
    source.pop('default_rule', None)
    if platform == 'conflict' or (platform and result.get('platform') and result['platform'] != platform):
        return '平台证据冲突，请核对原单号。'
    if status in MATCHED:
        if result.get('order_status') in {'cancelled', 'canceled'}:
            source['flags'] = sorted(set(source['flags']) | {'cancelled'})
        source.update(attribution=status, order_unlinked=False, platform=result.get('platform') or platform)
        data.update(store_id=result['store_id'], external_order_id=result['external_order_id'])
        return ''
    if (status == 'temu_unintegrated' and platform == 'temu' and data['country'] == 'PH'
            and TEMU_PO.fullmatch(original) and temu_id):
        data.update(store_id=temu_id, external_order_id=original)
        source.update(attribution='default', default_rule='PH-TEMU-1')
        source['flags'].extend(['default', 'unlinked'])
        return ''
    decision = source.get('assignment') or {}
    if status in {'missing_order', 'missing_tracking', 'tracking_unmatched', 'booking_order_missing',
                  'manual_pending', 'temu_unintegrated'} and decision.get('reason') and decision.get('actor'):
        if decision.get('country_only') and status == 'manual_pending' and original.upper().startswith('OD'):
            data.update(store_id=None, external_order_id=original)
            source['attribution'] = 'manual_country'
        elif decision.get('store_id'):
            data.update(store_id=decision['store_id'], external_order_id=original)
            source['attribution'] = 'manual_store'
        else:
            return '请核对人工归属。'
        source['flags'].extend(['manual', 'unlinked'])
        return ''
    return MATCH_ERRORS.get(status) or '订单未唯一匹配，请核对归属。'


def apply_actual(lookup, data, source):
    result = lookup.resolve(data, source)
    order = result.get('order_id')
    if order:
        result['platform'] = lookup.orders_by_id[order].platform.platform_type
    decision = source.get('assignment') or {}
    if decision.get('formal'):
        choices = lookup.orders[decision['formal']]
        if len(choices) != 1 or result['status'] in {'ambiguous', 'country_conflict', 'store_conflict'}:
            return '正式订单无法唯一确认。'
        chosen = next(iter(choices.values()))
        if (chosen.store.country_code != data['country'] or chosen.store.tenant_id != lookup.user.tenant_id
                or (order and order != chosen.pk)
                or any(number != chosen.external_order_id or (shop and shop != chosen.store_id)
                       for number, shop in lookup.booking_refs[source['original_order_id']])):
            return '所选订单与原始证据矛盾。'
        result = dict(result, status='matched', order_id=chosen.pk, order_status=chosen.normalized_status,
                      platform=chosen.platform.platform_type, store_id=chosen.store_id,
                      external_order_id=chosen.external_order_id)
        order = chosen.pk
    if decision.get('store_id'):
        store = lookup.actual_stores.get(decision['store_id'])
        if (not store or store.country_code != data['country'] or store.status != 'active'
                or (platform_of(source) and store.platform.platform_type != platform_of(source))):
            return '指定店铺已失效或国家、平台不一致。'
    if order and (decision.get('country_only') or
                  (decision.get('store_id') and decision['store_id'] != result['store_id'])):
        data.update(store_id=decision.get('store_id'), external_order_id=source['original_order_id'])
        source.update(matching=result, flags=['manual', 'link_review'], attribution='pending', order_unlinked=True)
        return '新匹配订单与人工归属不一致，请复核。'
    flags = set(lookup.flags.get(order, ()))
    if (lookup.charged.get(order, set()) - {data.get('warehouse_id')} or
            (order and order == source.get('matching', {}).get('order_id')
             and 'cross_warehouse' in source.get('flags', []))):
        flags.add('cross_warehouse')
    previous = source.get('default_rule')
    error = attribute(data, source, result, lookup.temu_id, flags)
    if source.get('attribution') == 'default':
        source['default_rule'] = f'PH-TEMU-{lookup.temu_version}'
        if previous and previous != source['default_rule']:
            return '默认归属规则版本已变化，请重新解析。'
    if decision.get('formal') and not error:
        source['attribution'] = 'manual_formal'
        source['flags'].append('manual')
    return error


def load_actual(lookup):
    from apps.commerce.models import RefundReturn
    from apps.sales_management.aftersales_models import AftersalesCase
    from .warehouse_fee_models import WarehouseFee
    lookup.actual_stores = {s.pk: s for s in StoreMaster.objects.filter(
        tenant=lookup.user.tenant).select_related('platform')}
    rule = temu_policy(lookup.user, lookup.actual_stores.values())
    lookup.temu_id = rule['store_id'] if rule['active'] else None
    lookup.temu_version = rule['version']
    lookup.orders_by_id = {o.pk: o for index in (lookup.orders, lookup.tracking, lookup.bookings)
                           for orders in index.values() for o in orders.values()}
    lookup.flags = defaultdict(set)
    lookup.charged = defaultdict(set)
    ids = sorted(lookup.orders_by_id)
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        for pk, kind in RefundReturn.objects.filter(tenant=lookup.user.tenant, sales_order_id__in=batch).order_by().values_list(
                'sales_order_id', 'case_type'):
            if 'return' in kind.lower():
                lookup.flags[pk].add('return')
            if 'refund' in kind.lower():
                lookup.flags[pk].add('refund')
        cases = AftersalesCase.objects.filter(
            tenant=lookup.user.tenant, order_id__in=batch, requires_return=True,
            return_status__in=['received', 'review', 'pending'])
        for pk, shop, status in cases.values_list('order_id', 'store_id', 'return_status'):
            if lookup.orders_by_id[pk].store_id == shop:
                lookup.flags[pk].add('return_' + status)
                if status == 'received':
                    lookup.flags[pk].add('return')
        for pk, wh in WarehouseFee.objects.filter(tenant=lookup.user.tenant, order_id__in=batch,
                status='registered').order_by().values_list('order_id', 'warehouse_id'):
            lookup.charged[pk].add(wh)


def unlinked_allowed(source):
    return bool(source and source.get('actual_v15') and source.get('order_unlinked')
                and source.get('attribution') in {'manual_country', 'manual_store', 'default'})


def assign_rows(user, job, payload):
    from django.db import transaction
    from django.utils import timezone
    from rest_framework.exceptions import ValidationError
    from .warehouse_bill_matching import LocalOrderLookup
    from .warehouse_bill_edits import audit_id
    from .warehouse_fee_models import WarehouseBillUpload
    from .warehouse_fee_services import require, validate_input
    from .models import FinanceAuditLog
    require(user, 'edit')
    numbers = payload.get('rows')
    reason = payload.get('reason')
    target = payload.get('store_id')
    country_only = payload.get('country_only') is True
    formal = payload.get('formal')
    if (set(payload) - {'operation', 'version', 'rows', 'reason', 'store_id', 'country_only', 'formal'}
            or not isinstance(numbers, list) or not 1 <= len(numbers) <= 500
            or any(type(n) is not int for n in numbers) or len(numbers) != len(set(numbers))
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500
            or (target is not None and type(target) is not int)
            or sum([country_only, bool(target), bool(formal)]) != 1
            or (formal and (len(numbers) != 1 or not isinstance(formal, str) or not formal.strip()))):
        raise ValidationError('请核对归属行、唯一目标及确认依据。')
    with transaction.atomic():
        job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk, tenant=user.tenant, uploaded_by=user)
        if (not job.summary.get('actual_v15') or job.status not in {'ready', 'completed'}
                or type(payload.get('version')) is not int or job.version != payload['version']):
            raise ValidationError('仅可处置当前实际账单的待归属明细。')
        rows = list(job.rows.select_for_update().filter(number__in=numbers, status='error', fee__isnull=True))
        if len(rows) != len(numbers) or len({(r.data['country'], r.data['warehouse_id'], platform_of(r.source))
                                            for r in rows}) != 1:
            raise ValidationError('只能选择同国家、同仓库、同平台的待归属行。')
        probes = [(r.data, r.source) for r in rows]
        if formal:
            probes = [(rows[0].data, dict(rows[0].source, assignment={'formal': formal.strip()}))]
        lookup = LocalOrderLookup(user, probes)
        for row in rows:
            data, source = row.data, row.source
            if (data['kind'] != 'order' or not source.get('actual_v15') or not data.get('warehouse_id')
                    or source.get('parser_issues') or source.get('possible_duplicate')
                    or source.get('attribution') != 'pending'):
                raise ValidationError('请先处理金额、来源或仓库异常，不能覆盖已确定的归属。')
            before = dict(data)
            result = lookup.resolve(data, source)
            if result['status'] in MATCHED or result['status'] in {'ambiguous', 'country_conflict', 'store_conflict'}:
                raise ValidationError('正式订单已存在或有冲突，请重新核对。')
            source['assignment'] = dict(actor=user.pk, reason=reason.strip(), at=timezone.now().isoformat(),
                                        store_id=target, country_only=country_only, formal=formal and formal.strip())
            error = apply_actual(lookup, data, source)
            if error or (country_only and source.get('attribution') != 'manual_country'):
                raise ValidationError(error or '仅已确认手工单允许不填店铺。')
            validate_input(user, data, 'edit', allow_unmatched=country_only)
            row.status, row.error = 'valid', ''
            row.save(update_fields=['status', 'error', 'source', 'data'])
            FinanceAuditLog.objects.create(tenant=user.tenant, actor=user, object_type='warehouse_bill_row',
                object_id=audit_id(job, row), action='assign',
                masked_detail={'before': before, 'after': data, 'decision': source['assignment']})
        counts = job.summary['counts']
        counts['valid'] = counts.get('valid', 0) + len(rows)
        counts['error'] -= len(rows)
        job.version += 1
        job.save(update_fields=['summary', 'version', 'updated_at'])
        return job


def reconcile_order(user, fee):
    """Resolve the original evidence again without changing an operator's ownership."""
    from .warehouse_bill_matching import LocalOrderLookup
    from .warehouse_fee_services import content, hash_value, log, representation, scoped
    from .warehouse_fee_models import WarehouseFee
    data = content(fee)
    source = dict(fee.source)
    lookup = LocalOrderLookup(user, [(data, source)])
    result = lookup.resolve(data, source)
    flags = set(source.get('flags', []))
    if result['status'] in MATCHED:
        flags.discard('link_review')
        order = lookup.orders_by_id[result['order_id']]
        platform = source.get('platform') or (fee.store.platform.platform_type if fee.store_id else '')
        if (fee.store_id and order.store_id == fee.store_id and order.store.country_code == fee.country
                and order.platform.platform_type == platform and order.store.tenant_id == fee.tenant_id):
            credits = WarehouseFee.objects.select_for_update().filter(tenant_id=fee.tenant_id,
                source__type='warehouse_refund', source__parent_id=fee.pk).exclude(status='void').order_by('pk')
            for credit in credits:
                if (not scoped(user, 'edit').filter(pk=credit.pk).exists()
                        or credit.external_order_id != fee.external_order_id or credit.store_id != fee.store_id
                        or credit.warehouse_id != fee.warehouse_id or credit.order_id not in (None, order.pk)):
                    from rest_framework.exceptions import ValidationError
                    raise ValidationError('关联退费依据已变化，请核对原费用和退费。')
                before = representation(credit)
                credit.order_id, credit.match_status = order.pk, 'matched'
                credit.external_order_id = order.external_order_id
                credit.source = dict(credit.source, matching=result, order_unlinked=False)
                credit.content_hash = hash_value(content(credit))
                credit.version += 1
                credit.save()
                log(credit, user, 'link', before, '随原费用关联正式订单')
            fee.order_id, fee.match_status = order.pk, 'matched'
            fee.external_order_id = order.external_order_id
            fee.content_hash = hash_value(content(fee))
            source['matching'] = result
            source['order_unlinked'] = False
            flags.discard('unlinked')
            flags.update(lookup.flags[order.pk])
            if lookup.charged[order.pk] - {fee.warehouse_id}:
                flags.add('cross_warehouse')
            if order.normalized_status in {'cancelled','canceled'}:
                flags.add('cancelled')
        else:
            flags.add('link_review')
    elif result['status'] in {'ambiguous','country_conflict','store_conflict','booking_order_missing'}:
        flags.add('link_review')
    source['flags'] = sorted(flags)
    fee.source = source


def temu_policy(user, stores=None):
    from .warehouse_fee_models import WarehouseTemuPolicy
    policy = WarehouseTemuPolicy.objects.filter(tenant=user.tenant).first()
    if stores is None:
        stores = StoreMaster.objects.filter(tenant=user.tenant,country_code='PH').select_related('platform')
    store_id = default_store(stores)
    return dict(version=policy.version if policy else 1, active=policy.active if policy else True,
                available=bool(store_id),store_id=store_id)


def update_temu_policy(user, payload):
    from django.db import transaction
    from rest_framework.exceptions import ValidationError
    from apps.tenants.models import Tenant
    from .warehouse_bill_uploads import require_original
    from .warehouse_fee_models import WarehouseTemuPolicy
    from .models import FinanceAuditLog

    require_original(user)
    if (set(payload) != {'operation','version','active','reason'} or type(payload['active']) is not bool
            or type(payload['version']) is not int or not isinstance(payload['reason'],str)
            or not 1 <= len(payload['reason'].strip()) <= 500):
        raise ValidationError('请提供规则版本、启停状态和依据。')
    with transaction.atomic():
        Tenant.objects.select_for_update().get(pk=user.tenant_id)
        current = temu_policy(user)
        if current['version'] != payload['version'] or current['active'] == payload['active']:
            raise ValidationError('规则版本或状态已变化，请刷新。')
        if payload['active'] and not current['available']:
            raise ValidationError('仅菲律宾唯一启用的 TEMU1PH 店铺可恢复默认归属。')
        rule,_ = WarehouseTemuPolicy.objects.update_or_create(tenant=user.tenant,defaults={
            'active':payload['active'],'version':current['version']+1})
        FinanceAuditLog.objects.create(tenant=user.tenant,actor=user,object_type='warehouse_temu_policy',
            object_id=str(rule.pk),action='change',masked_detail={'before':current,'active':rule.active,
            'version':rule.version,'reason':payload['reason'].strip()})
        return temu_policy(user)
