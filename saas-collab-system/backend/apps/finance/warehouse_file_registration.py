"""Register bill details separately from reviewed positive differences."""
from django.db import transaction
from rest_framework.exceptions import ValidationError

from .warehouse_bill_contract import POLICY, is_file_policy, refresh_processing_difference
from .warehouse_fee_models import WarehouseBillUpload, WarehouseFee


def registration_guard(user, fee):
    if not is_file_policy(fee.source): return
    if fee.source.get('type') != 'warehouse_refund' and (fee.source.get('order_warehouse') or fee.source.get('actual_v15')) and fee.kind == 'order':
        from .warehouse_bill_matching import LocalOrderLookup, apply_match
        from .warehouse_fee_services import content
        original = content(fee)
        checked = dict(original)
        source = dict(fee.source)
        lookup = LocalOrderLookup(user, [(checked, source)])
        error = apply_match(lookup, checked, source)
        if error or any(checked.get(k) != original.get(k) for k in ['warehouse_id', 'store_id', 'external_order_id']):
            raise ValidationError('订单或仓库关联已变化，请返回原文件重新核对。')
        if source.get('actual_v15'):
            fee.source = source
    job = WarehouseBillUpload.objects.filter(tenant=user.tenant, pk=fee.source.get('job_id')).first()
    if job:
        refresh_processing_difference(job.summary)
    if (not job or job.status not in {'ready', 'completed'} or job.summary.get('correction_warning')
            or job.summary.get('difference_state') not in {'no_fee', 'confirmation_required'}
            or job.summary.get('validation', {}).get('blocking')):
        raise ValidationError('原文件批次存在阻断项，只能保留草稿，不能确认登记。')
    from .warehouse_bill_uploads import check_review_version
    check_review_version(user, job)
    if not job.summary.get('file_confirmation', {}).get('coverage'):
        raise ValidationError('请在原文件工作台核对工作表覆盖后确认登记。')


def register_new_rows(user, job, rows, lookup):
    """Fast path for new, positive actual charges inside the file transaction."""
    from rest_framework.exceptions import PermissionDenied
    from apps.masterdata.models import CountrySiteMaster, WarehouseMaster
    from .warehouse_bill_edits import IDENTITY_FIELDS, plain
    from .warehouse_actual import apply_actual, unlinked_allowed
    from .warehouse_bill_uploads import require_original
    from .warehouse_fee_services import FeeInput, hash_value, representation, scope_configs, in_scope
    from .warehouse_fee_models import WarehouseBillRow
    from .models import FinanceAuditLog

    require_original(user)
    configs = scope_configs(user, 'register')
    countries = set(CountrySiteMaster.objects.filter(tenant=user.tenant).values_list('country_code',flat=True))
    warehouses = {wh.pk:wh for wh in WarehouseMaster.objects.select_for_update().filter(
        tenant=user.tenant, pk__in={r.data.get('warehouse_id') for r in rows}).order_by('pk')}
    batch, vouchers = {}, set()
    for row in rows:
        data, source = dict(row.data), row.source
        if (source.get('job_id') != str(job.pk) or source.get('sha256') != job.file_hash
                or not is_file_policy(source) or apply_actual(lookup,data,source)
                or any(data.get(k) != row.data.get(k) for k in ('store_id','external_order_id','warehouse_id'))):
            raise ValidationError('原费或归属已变化，请重新核对。')
        serializer = FeeInput(data=data,context={'allow_unmatched':unlinked_allowed(source)})
        serializer.is_valid(raise_exception=True)
        value = serializer.validated_data
        store = lookup.actual_stores.get(value['store_id'])
        wh = warehouses.get(value['warehouse_id'])
        if (value['country'] not in countries or not wh or wh.country_code != value['country']
                or (value['store_id'] and (not store or store.country_code != value['country']))
                or not in_scope(configs, value, store)):
            raise PermissionDenied('费用超出当前授权或档案范围。')
        key = hash_value([value[k] for k in IDENTITY_FIELDS])
        voucher = (value['bill_number'], value['bill_month'], wh.pk, value['reference'])
        if (key in batch or voucher in vouchers or value['currency'] != 'CNY'
                or value['reference'].startswith('SETTLEMENT:')):
            raise ValidationError('收费凭证重复或币种无效。')
        vouchers.add(voucher)
        order = source.get('matching',{}).get('order_id')
        if value['kind'] == 'order' and not order and not unlinked_allowed(source):
            raise ValidationError('订单未唯一关联，请核对。')
        status = 'matched' if order else 'unmatched' if value['kind']=='order' else 'not_applicable'
        charge = WarehouseFee(tenant=user.tenant, created_by=user, **value, source=source, order_id=order,
                              business_key=key, content_hash=hash_value(value), match_status=status)
        charge.store, charge.warehouse = store, wh
        batch[key] = (row,charge)
    fees = WarehouseFee.objects.filter(tenant=user.tenant)
    if (fees.filter(business_key__in=batch.keys()).exists() or
            fees.filter(source__sha256=job.file_hash).exclude(bill_number=rows[0].data['bill_number']).exclude(status='void').exists()):
        raise ValidationError('原文件或费用已有记录，请先核对其他入口。')
    existing = fees.filter(bill_month=rows[0].data['bill_month'], bill_number=rows[0].data['bill_number'],
                           reference__in=[v[3] for v in vouchers])
    if vouchers.intersection(existing.values_list('bill_number','bill_month','warehouse_id','reference')):
        raise ValidationError('收费凭证已有记录。')
    WarehouseFee.objects.bulk_create([fee for _,fee in batch.values()],batch_size=100)
    ids = dict(fees.filter(business_key__in=batch.keys()).values_list('business_key','pk'))
    events = []
    for key,(row,fee) in batch.items():
        fee.pk = ids[key]
        draft = plain(representation(fee))
        fee.status, fee.version = 'registered', 2
        for action,before,after in [('create',None,draft),('register',draft,plain(representation(fee)))]:
            events.append(FinanceAuditLog(tenant=user.tenant,actor=user,object_type='warehouse_fee',
                object_id=str(fee.pk),action=action,masked_detail=dict(before=before,after=after,reason='')))
        row.fee_id, row.status = fee.pk, 'existing'
    if fees.filter(pk__in=ids.values(),status='draft').update(status='registered',version=2) != len(rows):
        raise ValidationError('费用写入不完整。')
    FinanceAuditLog.objects.bulk_create(events,batch_size=100)
    WarehouseBillRow.objects.bulk_update(rows,['fee','status','source'],batch_size=100)


@transaction.atomic
def confirm_rows(user, job, payload, *, register=True, crossed=()):
    from apps.tenants.models import Tenant
    from .warehouse_fee_services import require, create_fee, operate
    from .warehouse_bill_matching import LocalOrderLookup, apply_match
    require(user, 'register' if register else 'import')
    Tenant.objects.select_for_update().get(pk=user.tenant_id)
    job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk,tenant=user.tenant,uploaded_by=user)
    from .warehouse_bill_uploads import check_review_version
    check_review_version(user, job)
    refresh_processing_difference(job.summary)
    if type(payload.get('version')) is not int or job.version != payload['version'] or job.status not in {'ready','completed'}:
        raise ValidationError('任务版本或状态已变化，请刷新后核对。')
    if job.summary.get('correction_warning'):
        raise ValidationError('人工修正无法对应原始行，请先核对修正冲突。')
    if register and (job.summary.get('validation', {}).get('blocking') or
                     job.summary.get('difference_state') not in {'no_fee', 'confirmation_required'}):
        raise ValidationError('整批存在阻断项，禁止确认登记及补差。')
    if register and payload.get('coverage_confirmed') is not True:
        raise ValidationError('请确认工作表覆盖与原文件依据。')
    numbers = payload.get('rows')
    if not isinstance(numbers, list) or not 1 <= len(numbers) <= 500 or any(type(n) is not int for n in numbers) or len(set(numbers)) != len(numbers):
        raise ValidationError('请明确选择1至500行，不允许重复行号。')
    rows = list(job.rows.select_for_update().filter(number__in=numbers).order_by('number'))
    if len(rows) != len(numbers) or any(r.status not in {'valid','created','existing'} for r in rows):
        raise ValidationError('所选行包含异常或已失效记录，请重新核对。')
    if job.summary.get('actual_v15'):
        handled = {r.fee_id for r in rows if r.fee_id}
        if handled:
            states = dict(WarehouseFee.objects.filter(tenant=user.tenant, pk__in=handled).values_list('pk', 'status'))
            if len(states) != len(handled) or 'void' in states.values():
                raise ValidationError('已关联费用失效，请核对原记录。')
            rows = [r for r in rows if not r.fee_id or (register and states[r.fee_id] == 'draft')]
            if not rows:
                return job
    if register:
        job.summary['file_confirmation'] = {**job.summary.get('file_confirmation', {}), 'coverage':True,
                                             'actor':user.pk,'version':job.version}
        job.save(update_fields=['summary','updated_at'])
    # Only the locked plan can supply preview flags. Do not trust client-provided row hints.
    for row in rows:
        if row.number in crossed:
            row.source['flags'] = sorted(set(row.source.get('flags', [])) | {'cross_warehouse'})
    lookup = LocalOrderLookup(user, [(r.data,r.source) for r in rows])
    from .warehouse_bill_edits import provenance_conflicts
    conflicts = provenance_conflicts(user, job, [r for r in rows if not r.fee_id])
    if conflicts:
        raise ValidationError('原文件该行已有其他导入记录，请核对来源，不能重复登记。')
    bulk = register and len(rows) > 1 and job.summary.get('actual_v15') and all(
        r.status == 'valid' and not r.fee_id and r.source.get('actual_v15') and not r.source.get('refund_binding')
        for r in rows)
    if bulk:
        register_new_rows(user, job, rows, lookup)
    for row in ([] if bulk else rows):
        binding = row.source.get('refund_binding')
        if binding:
            from .warehouse_refunds import refund_draft
            if row.fee_id:
                fee = WarehouseFee.objects.select_for_update().get(pk=row.fee_id,tenant=user.tenant)
                if fee.status == 'void' or fee.source.get('refund_binding') != binding:
                    raise ValidationError('退费记录已变化。')
            else:
                request = {k:binding[k] for k in ('expected_version','reference','reason','amount','bill_month')}
                fee, _ = refund_draft(user, binding['parent_id'], request, origin=row.source)
            if register and fee.status == 'draft':
                fee = operate(user,fee.pk,'register',fee.version)
            row.fee, row.status = fee, 'created' if fee.status == 'draft' else 'existing'
            row.save(update_fields=['fee','status'])
            continue
        checked = dict(row.data)
        checked_source = dict(row.source)
        error = apply_match(lookup, checked, checked_source)
        if error or any(checked.get(k) != row.data.get(k) for k in ['store_id','external_order_id'] + (['warehouse_id'] if row.source.get('order_warehouse') or row.source.get('actual_v15') else [])):
            raise ValidationError('订单关联已变化，请重新匹配。')
        if row.source.get('actual_v15'):
            row.source = checked_source
        if row.fee_id:
            fee = WarehouseFee.objects.select_for_update().get(pk=row.fee_id,tenant=user.tenant)
            if row.source.get('actual_v15') and fee.status == 'draft':
                from decimal import Decimal
                if fee.amount != Decimal(row.data['amount']) or fee.currency != row.data['currency']:
                    raise ValidationError('草稿金额已变化，请在草稿详情重新核对。')
        else:
            fee, created = create_fee(user,row.data,action='import',source=row.source)
            if not created and row.source.get('actual_v15'):
                raise ValidationError('相同费用已由其他入口处理，请先核对原费用。')
        if fee.status == 'void': raise ValidationError('费用已作废，不能重复登记。')
        if register and fee.status == 'draft': fee = operate(user,fee.pk,'register',fee.version)
        row.fee, row.status = fee, 'created' if fee.status == 'draft' else 'existing'
        row.save(update_fields=['fee','status','source'])
    if register:
        confirmation = job.summary['file_confirmation']
        confirmation['difference_pending'] = bool(
            job.summary.get('difference_state') == 'confirmation_required'
            and not job.summary.get('difference_allocation') and not confirmation.get('supplement_id'))
        confirmation['selected_count'] = len(rows)
        if job.summary.get('actual_v15'):
            from decimal import Decimal
            confirmation['selected_amount'] = str(sum(Decimal(r.data['amount']) for r in rows))
    job.version += 1
    job.save(update_fields=['summary','version','updated_at'])
    return job


@transaction.atomic
def allocate_difference(user, job, payload):
    from decimal import Decimal, InvalidOperation
    from apps.tenants.models import Tenant
    from .warehouse_fee_services import require, create_fee, operate, hash_value
    require(user, 'register')
    Tenant.objects.select_for_update().get(pk=user.tenant_id)
    job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk, tenant=user.tenant, uploaded_by=user)
    from .warehouse_bill_uploads import check_review_version
    check_review_version(user, job)
    refresh_processing_difference(job.summary)
    summary = job.summary
    if type(payload.get('version')) is not int or payload['version'] != job.version or job.status not in {'ready', 'completed'}:
        raise ValidationError('任务版本或状态已变化，请刷新后核对。')
    if summary.get('actual_v15'):
        raise ValidationError('实际账单请按原始凭证补录遗漏明细，不允许直接分配差额。')
    if summary.get('difference_state') != 'confirmation_required':
        raise ValidationError('仅正处理费差额可独立复核。')
    if any(item.get('code') == 'possible_return_overlap' for item in summary.get('validation', {}).get('items', [])):
        raise ValidationError('疑似重复汇总退件费，请保留待核或退回查漏。')
    if summary.get('file_confirmation', {}).get('supplement_id'):
        raise ValidationError('已有历史补差记录，请先复核。')
    import hashlib
    from .warehouse_bill_uploads import source_path
    try:
        with source_path(job).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != job.file_hash:
                raise ValidationError('原文件已变化，请重新核对。')
    except OSError as exc:
        raise ValidationError('无法核验原文件，请检查存档。') from exc
    if summary.get('validation', {}).get('blocking') or summary.get('correction_warning'):
        raise ValidationError('整批存在阻断项，请先核对。')
    if payload.get('coverage_confirmed') is not True or payload.get('difference_confirmed') is not True:
        raise ValidationError('请确认工作表覆盖和差额分配。')
    reason = payload.get('reason')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValidationError('请填写500字以内的分配依据。')
    if not job.rows.exists() or job.rows.exclude(fee__status='registered').exists():
        raise ValidationError('请先完成全部原文件明细登记，再分配差额。')
    if any(amount != Decimal(original) or currency != original_currency
           for amount, original, currency, original_currency in job.rows.values_list(
               'fee__amount', 'data__amount', 'fee__currency', 'data__currency').iterator(chunk_size=500)):
        raise ValidationError('明细金额已变化，请重新复核。')
    entries = payload.get('allocations')
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValidationError('请填写仓库分配金额。')
    amounts = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'warehouse_id', 'amount'}:
            raise ValidationError('分配字段无效。')
        warehouse = entry['warehouse_id']
        if type(warehouse) is not int or warehouse not in summary.get('warehouse_ids', []) or warehouse in amounts:
            raise ValidationError('只能分配至本账单仓库，且不能重复。')
        try:
            amount = Decimal(str(entry['amount']))
            if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -6:
                raise ValueError()
        except (InvalidOperation, ValueError):
            raise ValidationError('分配金额须为大于零、最多六位小数的数字。')
        amounts[warehouse] = amount
    if not summary.get('mixed_warehouses') and set(amounts) != {summary.get('settlement_warehouse_id')}:
        raise ValidationError('单仓账单必须唯一对应原收费仓库。')
    if sum(amounts.values()) != Decimal(summary['processing_difference']):
        raise ValidationError('分配合计必须等于整单处理费差额。')
    formula = {k:summary[k] for k in ['file_total','effective_order_total','effective_other_total','processing_difference']}
    allocation = [{'warehouse_id':w,'amount':format(a.normalize(), 'f')} for w,a in sorted(amounts.items())]
    basis = hash_value([formula, allocation])
    receipt = summary.get('difference_allocation')
    if receipt:
        if receipt['basis'] != basis or WarehouseFee.objects.filter(tenant=user.tenant, pk__in=receipt['fee_ids'], status='registered').count() != len(receipt['fee_ids']):
            raise ValidationError('已有分配记录或费用状态发生变化，请核对原记录，不能重复分配。')
        return job
    if WarehouseFee.objects.filter(tenant=user.tenant, source__sha256=job.file_hash, source__type='warehouse_file_supplement').exclude(status='void').exists():
        raise ValidationError('同一原文件已有差额记录，请核对原上传批次。')
    if WarehouseFee.objects.filter(tenant=user.tenant, source__sha256=job.file_hash, reference__startswith='FILE-NET:').exclude(status='void').exists():
        raise ValidationError('同一原文件已有旧版补差，不能重复登记。')
    fees = []
    for entry in allocation:
        data = dict(kind='other',country=summary['country'],warehouse_id=entry['warehouse_id'],
            store_id=None,external_order_id='',bill_number=summary['bill_number'],bill_month=summary['bill_month'],
            fee_item='处理费差额',reference='FILE-PROCESSING:' + hash_value([job.file_hash, entry['warehouse_id']])[:40],
            amount=entry['amount'],currency='CNY',note=reason.strip())
        source = dict(type='warehouse_file_supplement',registration_mode=POLICY,job_id=str(job.pk),
            sha256=job.file_hash,file_name=job.file_name,formula=formula,allocation=allocation,reason=reason.strip(),actor=user.pk)
        fee, _ = create_fee(user, data, action='import', source=source)
        if fee.status == 'draft': fee = operate(user,fee.pk,'register',fee.version)
        if fee.status != 'registered': raise ValidationError('差额记录已失效，请核对原费用。')
        fees.append(fee.pk)
    summary['difference_allocation'] = dict(basis=basis,allocations=allocation,fee_ids=fees,actor=user.pk,reason=reason.strip())
    summary.setdefault('file_confirmation', {})['difference_pending'] = False
    job.version += 1
    job.save(update_fields=['summary','version','updated_at'])
    return job


@transaction.atomic
def review_difference(user, job, payload):
    from decimal import Decimal
    from django.utils import timezone
    from .models import FinanceAuditLog
    from .warehouse_bill_matching import LocalOrderLookup, apply_match
    from .warehouse_bill_edits import plain
    from .warehouse_fee_services import require, validate_input
    from .warehouse_bill_uploads import check_review_version

    require(user, 'edit')
    job = WarehouseBillUpload.objects.select_for_update().get(pk=job.pk, tenant=user.tenant, uploaded_by=user)
    summary = job.summary
    if (not summary.get('actual_v15') or job.status not in {'ready', 'completed'}
            or type(payload.get('version')) is not int or payload['version'] != job.version):
        raise ValidationError('请刷新并核对当前实际账单版本。')
    check_review_version(user, job)
    refresh_processing_difference(summary)
    if (summary.get('difference_state') != 'confirmation_required' or summary.get('correction_warning')
            or summary.get('validation', {}).get('blocking') or summary.get('difference_allocation')):
        raise ValidationError('仅可复核无阻断的正差额。')
    action, reason = payload.get('decision'), payload.get('reason')
    fields = {'operation', 'version', 'decision', 'reason'}
    extra = {'kind', 'warehouse_id', 'fee_item', 'reference', 'external_order_id', 'amount'}
    if (action not in ('keep', 'check', 'incorrect', 'add') or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 500 or set(payload) != (fields | extra if action == 'add' else fields)):
        raise ValidationError('请填写差额复核方式和具体依据。')
    record = dict(decision=action, reason=reason.strip(), actor=user.pk, at=timezone.now().isoformat(),
                  before=summary['processing_difference'])
    if action == 'add':
        if (type(payload['warehouse_id']) is not int or payload['warehouse_id'] not in summary['warehouse_ids']
                or not all(isinstance(payload[k], str) for k in extra - {'warehouse_id'})
                or any(i['code'] == 'possible_return_overlap' for i in summary['validation']['items'])):
            raise ValidationError('请核对仓库、凭证、金额及重复取数风险。')
        base = job.rows.order_by('number').first().data
        data = {k: payload[k].strip() if isinstance(payload[k], str) else payload[k] for k in extra}
        data.update(country=base['country'], bill_number=base['bill_number'], bill_month=base['bill_month'],
                    currency='CNY', note=reason.strip(), store_id=None)
        number = job.processed + 1
        source = dict(type='warehouse_original_xlsx', job_id=str(job.pk), sha256=job.file_hash,
                      file_name=job.file_name, registration_mode=POLICY, actual_v15=True, lookup_numbers=True,
                      original_order_id=data['external_order_id'], sheet='凭证补录', row=number, source_rows=[number],
                      voucher=data['reference'], review=record.copy(), raw_amount=data['amount'])
        if data['kind'] not in ('order', 'other') or (data['kind'] == 'order' and not data['external_order_id']):
            raise ValidationError('请核对费用类型或原订单号。')
        error = apply_match(LocalOrderLookup(user, [(data, source)]), data, source)
        if error:
            raise ValidationError(error)
        value, key = validate_input(user, data, 'edit')
        amount = value['amount']
        if (amount > Decimal(record['before']) or job.rows.filter(data__reference=value['reference']).exists()
                or WarehouseFee.objects.filter(tenant=user.tenant, business_key=key).exists()):
            raise ValidationError('金额超过待核差额或已有相同凭证。')
        data = plain(value)
        source.update(original_data=data, registration_original_amount=data['amount'])
        job.rows.create(number=number, data=data, source=source, status='valid')
        job.processed = number
        record.update(number=number, voucher=value['reference'], amount=data['amount'])
        for field in ['valid', data['kind']]:
            summary['counts'][field] = summary['counts'].get(field, 0) + 1
        if data['kind'] == 'order':
            if summary.get('file_order_total') is None:
                raise ValidationError('缺少原表处理费小计，请先核对。')
            summary['corrected_order_difference'] = str(Decimal(summary['effective_order_total']) + amount
                                                        - Decimal(summary['file_order_total']))
        else:
            summary['corrected_other_total'] = str(Decimal(summary['effective_other_total']) + amount)
        for total in summary.get('corrected_totals', summary['totals']):
            if total['currency'] == 'CNY':
                total['amount'] = str(Decimal(total['amount']) + amount)
        refresh_processing_difference(summary)
        if 'file_confirmation' in summary:
            summary['file_confirmation']['difference_pending'] = summary['difference_state'] == 'confirmation_required'
    record['after'] = summary['processing_difference']
    summary.setdefault('difference_reviews', []).append(record)
    FinanceAuditLog.objects.create(tenant=user.tenant, actor=user, object_type='warehouse_bill',
        object_id=str(job.pk), action='review_difference', masked_detail=record)
    job.version += 1
    job.save(update_fields=['version', 'summary', 'processed', 'updated_at'])
    return job
