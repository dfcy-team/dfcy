"""Local-only bill matching. Never call a platform or an external database."""
import re
from collections import defaultdict

from django.db.models import Q

from apps.commerce.models import SalesOrder, ShipmentRecord
from apps.integrations.models import SyncRawEnvelope
from apps.integrations.raw_services import payload_digest
from apps.masterdata.models import WarehouseMaster
from .warehouse_fee_models import WarehouseBookingReference


MATCH_ERRORS = {
    'missing_order': '本地未找到销售订单，请补齐本地订单后重新匹配',
    'missing_tracking': '预约单缺少完整运单号，请核对原账单物流明细',
    'tracking_unmatched': '未找到本地运单与销售订单关联，请补齐本地物流数据',
    'ambiguous': '匹配到多个实际订单，请核对，未自动选择或分摊',
    'temu_unintegrated': 'Temu订单尚未关联本地销售订单，不转为国家其他处理费',
    'manual_pending': '疑似手工单，请核实手工单证据并明确确认系统店铺',
    'manual_confirmed': '手工单归属已确认，但未关联本地销售订单，保留待核对，不导入',
    'bf_candidate': '发现去除附加BF的本地订单候选，请编辑订单号并填写确认原因',
    'country_conflict': '本地订单国家与账单国家不一致，请核对',
    'store_conflict': '所选店铺与本地实际订单归属不一致',
    'booking_order_missing': '本地归档已找到预约号对应关系，但缺少对应销售订单，请补齐本地订单',
}


def reservation(value):
    return bool(re.fullmatch(r'\d{6}AAS[A-Z0-9]{10}', value, re.I))


def full_tracking(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{6,191}', value.strip()))


def manual_source(source):
    names = source.get('raw_stores') or [source.get('raw_store', '')]
    return any(str(name).strip().lower() in {'manual orders', '手工订单店铺', '手工单', '手工订单'} for name in names)


def tracking_pairs(node, order='', depth=0, *, include_packages=False):
    """Carry an order only down its own object, never across sibling orders."""
    if depth > 20:
        return
    if isinstance(node, list):
        for child in node:
            yield from tracking_pairs(child, order, depth + 1, include_packages=include_packages)
    elif isinstance(node, dict):
        own = node.get('order_sn') or node.get('external_order_id') or node.get('order_id')
        if isinstance(own, (str, int)) and not isinstance(own, bool):
            order = str(own).strip()
        keys = ['tracking_number', 'tracking_no', 'tracking_code']
        if include_packages:
            keys += ['package_number', 'package_id']
        for key in keys:
            value = node.get(key)
            if order and full_tracking(value):
                yield order, value.strip()
        for child in node.values():
            if isinstance(child, (dict, list)):
                yield from tracking_pairs(child, order, depth + 1, include_packages=include_packages)


def booking_pairs(node, depth=0):
    """Only accept booking_sn and formal order_sn from the same local record."""
    if depth > 20:
        return
    if isinstance(node, list):
        for child in node:
            yield from booking_pairs(child, depth + 1)
    elif isinstance(node, dict):
        booking, order = node.get('booking_sn'), node.get('order_sn')
        if isinstance(booking, str) and reservation(booking) and isinstance(order, str) and order.strip():
            yield booking, order.strip()
        for child in node.values():
            if isinstance(child, (dict, list)):
                yield from booking_pairs(child, depth + 1)


class LocalOrderLookup:
    def __init__(self, user, rows):
        self.user = user
        self.orders = defaultdict(dict)
        self.tracking = defaultdict(dict)
        self.bookings = defaultdict(dict)
        self.booking_refs = defaultdict(set)
        self.booking_missing = set()
        self.warehouse_results = {}
        self.warehouse_states = {}
        self.billing_warehouses = {}
        self.use_order_warehouse = any(source.get('order_warehouse') for _, source in rows)
        self.lookup_numbers = any(source.get('lookup_numbers') for _, source in rows)
        ids, tracking, bookings = set(), set(), set()
        for data, source in rows:
            if data['kind'] != 'order':
                continue
            for value in [data.get('external_order_id'), source.get('original_order_id')]:
                if value:
                    ids.add(value)
                    if source.get('lookup_numbers') and full_tracking(value):
                        tracking.add(value)
                    if value.endswith('BF') and re.fullmatch(r'(?:\d{6}[A-Z0-9]{8}|\d{18})BF', value):
                        ids.add(value[:-2])
            if reservation(source.get('original_order_id') or data.get('external_order_id', '')):
                bookings.add(source.get('original_order_id') or data['external_order_id'])
                tracking.update(t.strip() for t in source.get('tracking_numbers', []) if full_tracking(t))
        self.load_orders(ids)
        if self.lookup_numbers:
            tracking.difference_update(self.orders)
            bookings.difference_update(self.orders)
        if tracking or bookings:
            self.load_references(tracking, bookings)

        if self.use_order_warehouse:
            from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
            if any(src.get('billing_evidence') for _, src in rows):
                self.billing_warehouses = {(w.country_code, w.code): w.pk for w in
                    WarehouseMaster.objects.filter(tenant=user.tenant, status='active')}
            ids = {o.pk for index in [self.orders, self.tracking, self.bookings] for matches in index.values() for o in matches.values()}
            ordered_ids = sorted(ids)
            for offset in range(0, len(ordered_ids), 500):
                for row in OrderWarehouseLookup.objects.filter(order_id__in=ordered_ids[offset:offset+500], order__tenant=user.tenant).select_related('warehouse'):
                    self.warehouse_states[row.order_id] = (row.status, row.warehouse_id)
                    if row.status == 'matched' and row.warehouse_id and row.warehouse.tenant_id == user.tenant_id:
                        self.warehouse_results[row.order_id] = (row.warehouse_id, row.warehouse.country_code)

    def load_orders(self, ids):
        ids = sorted(ids)
        for offset in range(0, len(ids), 500):
            orders = SalesOrder.objects.filter(tenant=self.user.tenant,
                external_order_id__in=ids[offset:offset + 500]).select_related('store', 'platform')
            for order in orders:
                self.orders[order.external_order_id][order.pk] = order

    def load_references(self, wanted, bookings):
        if bookings:
            refs = WarehouseBookingReference.objects.filter(store__tenant=self.user.tenant,
                store__platform__platform_type='shopee', booking__in=bookings)
            for booking, external, store in refs.values_list('booking', 'external_order_id', 'store_id'):
                self.booking_refs[booking].add((external, store))
            details = SalesOrder.objects.filter(tenant=self.user.tenant, platform__platform_type='shopee',
                source_details__booking_sn__in=bookings)
            for booking, external, store in details.values_list('source_details__booking_sn', 'external_order_id', 'store_id'):
                if booking in bookings:
                    self.booking_refs[booking].add((external, store))
        numbers = sorted(wanted)
        for offset in range(0, len(numbers), 500):
            batch = numbers[offset:offset + 500]
            condition = Q(tracking_reference_masked__in=batch)
            if self.lookup_numbers:
                condition |= Q(external_shipment_id__in=batch)
            shipments = ShipmentRecord.objects.filter(condition, tenant=self.user.tenant, sales_order__isnull=False).select_related('sales_order__store', 'sales_order__platform')
            for shipment in shipments:
                order = shipment.sales_order
                if order.tenant_id == self.user.tenant_id and order.store_id == shipment.store_id:
                    refs = [shipment.tracking_reference_masked]
                    if self.lookup_numbers:
                        refs.append(shipment.external_shipment_id)
                    for ref in refs:
                        if ref in wanted and full_tracking(ref):
                            self.tracking[ref][order.pk] = order
        # Full tracking may exist only in retained, immutable local API envelopes.
        # Masked references are never fuzzy-matched; no network operation occurs.
        pairs = defaultdict(set)
        envelopes = SyncRawEnvelope.objects.filter(tenant=self.user.tenant, platform='shopee', payload_storage_alias__isnull=True).filter(
            Q(sync_run__sync_job__resource_type__in=['sales_order', 'shipment'])
            | Q(endpoint__icontains='get_tracking_number')).order_by()
        for store, payload, digest in envelopes.values_list('store_id', 'payload', 'payload_hash').iterator(chunk_size=100):
            if not isinstance(payload, dict) or payload_digest(payload) != digest:
                continue
            for external, number in tracking_pairs(payload, include_packages=self.lookup_numbers):
                if number in wanted:
                    pairs[number].add((external, store))
            for booking, external in booking_pairs(payload):
                if booking in bookings:
                    self.booking_refs[booking].add((external, store))
        external_ids = {external for values in pairs.values() for external, _ in values}
        external_ids.update(external for values in self.booking_refs.values() for external, _ in values)
        self.load_orders(external_ids)
        for booking, values in self.booking_refs.items():
            for external, store in values:
                linked = [o for o in self.orders[external].values()
                          if o.platform.platform_type == 'shopee' and (store is None or o.store_id == store)]
                if not linked:
                    self.booking_missing.add(booking)
                for order in linked:
                    self.bookings[booking][order.pk] = order
        for number, values in pairs.items():
            for external, store in values:
                for order in self.orders[external].values():
                    if order.platform.platform_type == 'shopee' and (store is None or order.store_id == store):
                        self.tracking[number][order.pk] = order

    def resolve(self, data, source):
        if data['kind'] == 'other':
            return {'status': 'not_applicable', 'candidates': []}
        original = source.get('original_order_id') or data.get('external_order_id', '')
        changed = 'external_order_id' in source.get('correction', {}).get('changes', {})
        external = data.get('external_order_id', '') if changed else original
        is_reservation = reservation(external)
        base = {'original_order_id': original, 'tracking_numbers': source.get('tracking_numbers', []), 'candidates': []}
        has_booking = is_reservation and bool(self.booking_refs[external])
        if source.get('lookup_numbers') and self.orders[external]:
            candidates = self.orders[external]
            is_reservation = False
        elif has_booking:
            candidates = self.bookings[external]
            if external in self.booking_missing:
                return {**base, 'status': 'ambiguous' if candidates else 'booking_order_missing'}
        elif is_reservation:
            numbers = {t.strip() for t in source.get('tracking_numbers', []) if full_tracking(t)}
            if not numbers:
                return {**base, 'status': 'missing_tracking'}
            candidates = {pk: order for number in numbers for pk, order in self.tracking[number].items()}
        else:
            candidates = self.orders[external]
            if not candidates and source.get('lookup_numbers'):
                candidates = self.tracking[external]
        platform = next((p for p in ['shopee', 'tiktok', 'lazada'] if p in source.get('raw_platform', '').lower()), '')
        eligible = {pk: order for pk, order in candidates.items()
                    if order.store.country_code == data['country'] and (not platform or order.platform.platform_type == platform)}
        base['candidates'] = [{'order_id': o.pk, 'external_order_id': o.external_order_id, 'store_id': o.store_id}
                              for o in eligible.values()]
        if len(eligible) == 1:
            order = next(iter(eligible.values()))
            if 'store_id' in source.get('correction', {}).get('changes', {}) and data.get('store_id') != order.store_id:
                return {**base, 'status': 'store_conflict'}
            status = 'booking_matched' if has_booking else 'reservation_matched' if is_reservation else 'matched'
            return {**base, 'status': status, 'order_status': order.normalized_status,
                    'order_id': order.pk, 'external_order_id': order.external_order_id, 'store_id': order.store_id}
        if eligible:
            return {**base, 'status': 'ambiguous'}
        if candidates:
            return {**base, 'status': 'country_conflict'}
        if is_reservation:
            return {**base, 'status': 'tracking_unmatched'}
        if (manual_source(source) and data.get('store_id')
                and 'store_id' in source.get('correction', {}).get('changes', {})
                and source.get('correction', {}).get('reason', '').strip()):
            return {**base, 'status': 'manual_confirmed'}
        if external.upper().startswith('PO-'):
            return {**base, 'status': 'temu_unintegrated'}
        if external.upper().startswith('OD') or manual_source(source):
            return {**base, 'status': 'manual_pending'}
        if external.endswith('BF') and re.fullmatch(r'(?:\d{6}[A-Z0-9]{8}|\d{18})BF', external):
            options = [o for o in self.orders[external[:-2]].values() if o.store.country_code == data['country']]
            if options:
                return {**base, 'status': 'bf_candidate', 'candidates': [
                    {'order_id': o.pk, 'external_order_id': o.external_order_id, 'store_id': o.store_id} for o in options]}
        return {**base, 'status': 'missing_order'}


def billing_code(country, name):
    return {('PH', 'Weplay-PH'): 'PH001', ('PH', 'HY-(026)'): 'PH001',
            ('MY', 'MY-A1'): 'MY003', ('MY', 'SA_01'): 'MY002', ('MY', '恒置'): 'MY001',
            ('TH', '泰国泰博'): 'TH001', ('TH', 'THA-A1'): 'TH002'}.get((country, name))


def apply_match(lookup, data, source):
    result = lookup.resolve(data, source)
    if source.get('order_warehouse') and data['kind'] == 'order':
        data['warehouse_id'] = None
        if result['status'] in {'matched', 'booking_matched', 'reservation_matched'}:
            warehouse = lookup.warehouse_results.get(result['order_id'])
            evidence = source.get('billing_evidence') or {}
            if evidence:
                source['matching'] = result
                data.update(store_id=result['store_id'], external_order_id=result['external_order_id'])
                if evidence.get('conflict') or evidence.get('order') != result['original_order_id'] or (
                        'external_order_id' in source.get('correction', {}).get('changes', {})):
                    return '原表仓库依据冲突或订单号已修改，请核对。'
                if reservation(result['original_order_id']):
                    if evidence.get('package_status') == '已取消' or result['order_status'] not in {'completed', 'fulfilled'}:
                        return '预约单已取消或尚未完成，请核对发货及收费依据。'
                    if result['status'] == 'reservation_matched':
                        return '预约单仅有物流关联，缺少正式订单对应依据，请核对。'
                    order = lookup.orders[result['external_order_id']][result['order_id']]
                    if evidence.get('store') and evidence['store'].strip().casefold() not in {
                            (v or '').strip().casefold() for v in (order.store.name, order.store.code, order.store.platform_store_name)}:
                        return '预约单店铺与原表不一致，请核对。'
                code = billing_code(data['country'], evidence['warehouse'])
                billed = lookup.billing_warehouses.get((data['country'], code))
                state, bound = lookup.warehouse_states.get(result['order_id'], ('none', None))
                if not billed or (bound and bound != billed) or state not in {'none', 'pending', 'matched'}:
                    return '收费仓库未确认、查仓异常或履约仓库不一致，请核对。'
                if state in {'none', 'pending'} and result['order_status'] not in {'cancelled', 'canceled'}:
                    warehouse = (billed, data['country'])
                    result['warehouse_basis'] = 'bill'
                elif not warehouse or warehouse[0] != billed:
                    return '收费仓库与订单仓库无法一致确认，请核对。'
                else:
                    result['warehouse_basis'] = 'order_and_bill'
            if not warehouse or warehouse[1] != data['country']:
                source['matching'] = result
                data.update(store_id=result['store_id'], external_order_id=result['external_order_id'])
                return '匹配订单的仓库尚未确认或国家不一致，请先在SaaS订单中核对仓库。'
            data['warehouse_id'] = warehouse[0]
            result['warehouse_id'] = warehouse[0]
    source['matching'] = result
    if (source.get('billing_evidence') or {}).get('package_status') == '已取消':
        return '极风包裹已取消，请核对是否应收处理费。'
    if result['status'] in {'matched', 'booking_matched', 'reservation_matched'}:
        data.update(store_id=result['store_id'], external_order_id=result['external_order_id'])
    if data['kind'] == 'order' and result['status'] not in {'matched', 'booking_matched', 'reservation_matched'}:
        source['order_unlinked'] = True
    else:
        source.pop('order_unlinked', None)
    return MATCH_ERRORS.get(result['status'], '')
