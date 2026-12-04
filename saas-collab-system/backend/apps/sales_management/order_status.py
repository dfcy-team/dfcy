"""One read-only order status across marketplace and linked aftersales facts."""

from decimal import Decimal

from collections import Counter

import json

from django.db import connections

from django.db.models.expressions import RawSQL



from django.db.models import BigIntegerField, Case, CharField, Count, DecimalField, Exists, F, OuterRef, Q, Subquery, Sum, Value, When

from django.db.models.functions import Coalesce, Upper



from apps.commerce.models import RefundReturn

from apps.masterdata.models import PlatformMaster



ORDER_STATES = {

    'unpaid': '待付款', 'pending': '待处理', 'awaiting_shipment': '待发货',

    'awaiting_collection': '待揽收', 'partially_shipped': '部分发货',

    'in_transit': '运输中', 'delivered': '已送达', 'completed': '已完成',

    'cancellation_pending': '取消中', 'cancelled': '已取消',

    'shipping_exception': '发货异常', 'returning': '退货中', 'returned': '已退货',

    'refunding': '退款中', 'partially_refunded': '部分退款', 'refunded': '已退款',

    'needs_review': '待核实',

}

BASE_STATES = {

    'unpaid': ('UNPAID',), 'pending': ('PENDING', 'ON_HOLD'),

    'awaiting_shipment': ('AWAITING_SHIPMENT',),

    'awaiting_collection': ('AWAITING_COLLECTION', 'PROCESSED', 'PACKED', 'REPACKED'),

    'partially_shipped': ('PARTIALLY_SHIPPING',), 'in_transit': ('SHIPPED', 'IN_TRANSIT'),

    'delivered': ('DELIVERED', 'TO_CONFIRM_RECEIVE'), 'completed': ('COMPLETED',),

    'cancellation_pending': ('IN_CANCEL',), 'cancelled': ('CANCELLED', 'CANCELED'),

    'shipping_exception': ('RETRY_SHIP', 'FAILED_DELIVERY', 'LOST_BY_3PL', 'DAMAGED_BY_3PL'),

    'returning': ('TO_RETURN', 'SHIPPED_BACK'), 'returned': ('RETURNED', 'SHIPPED_BACK_SUCCESS'),

}

ACTIVE_REFUNDS = ('pending', 'requested', 'accepted', 'approved', 'processing',

                  'in_progress', 'judging', 'seller_dispute', 'returning', 'awaiting_return')

# Provider terminal states are read projections; stored and financial facts stay intact.

PROVIDER_COMPLETED_REFUNDS = (

    Q(platform__platform_type='shopee', raw_status__iexact='ACCEPTED', normalized_status='accepted') |

    Q(platform__platform_type='lazada', raw_status__iexact='REFUND_SUCCESS', normalized_status='refund_success'))

LAZADA_REFUNDING = Q(platform__platform_type='lazada',

    raw_status__in=['REFUND_PENDING', 'REFUND_AUTHORIZED', 'SELLER_AGREE_REFUND'],

    normalized_status__in=['refund_pending', 'refund_authorized', 'seller_agree_refund'])

LAZADA_RETURNING = Q(platform__platform_type='lazada',

    raw_status__in=['REQUEST_INITIATE', 'SELLER_AGREE_RETURN', 'BUYER_RETURN_ITEM'],

    normalized_status__in=['request_initiate', 'seller_agree_return', 'buyer_return_item'])

REFUND_PAYMENT_PENDING = LAZADA_REFUNDING | Q(platform__platform_type='tiktok',

    raw_status='RETURN_OR_REFUND_REQUEST_SUCCESS', normalized_status='processing')

MAX_STATUS_CANDIDATES = 32768





def _candidate_ids(queryset, ids):

    if ids and connections[queryset.db].vendor == 'mysql':

        # A small constant table avoids expanding thousands of optimizer ranges.

        return RawSQL("SELECT order_id FROM JSON_TABLE(%s, '$[*]' COLUMNS(order_id BIGINT PATH '$')) _order_state_ids",

                      [json.dumps(ids, separators=(',', ':'))], output_field=BigIntegerField())

    return ids





def _linked_aftersales():

    return RefundReturn.objects.filter(sales_order_id__isnull=False,

        tenant_id=F('sales_order__tenant_id'), store_id=F('sales_order__store_id'),

        platform_id=F('sales_order__platform_id')).filter(

        Q(normalized_status__in=[*ACTIVE_REFUNDS, 'completed', 'closed']) |

        PROVIDER_COMPLETED_REFUNDS | LAZADA_REFUNDING | LAZADA_RETURNING)





def _native_state(raw, lazada=False):

    raw = (raw or '').upper()

    if lazada and raw in {'PENDING', 'CONFIRMED', 'READY_TO_SHIP'}:

        return {'PENDING': 'awaiting_shipment', 'CONFIRMED': 'completed', 'READY_TO_SHIP': 'awaiting_collection'}[raw]

    if raw == 'READY_TO_SHIP': return 'awaiting_shipment'

    if raw == 'CONFIRMED': return 'pending'

    return next((state for state, values in BASE_STATES.items() if raw in values), 'needs_review')





def unified_state_counts(queryset):

    """Group native facts through the read index; evaluate refunds only for affected orders."""

    lazada = list(PlatformMaster.objects.filter(platform_type='lazada').values_list('pk', flat=True))

    linked = _linked_aftersales().filter(sales_order_id__in=Subquery(queryset.order_by().values('pk')))

    ids = list(linked.order_by().values_list('sales_order_id', flat=True).distinct()[:MAX_STATUS_CANDIDATES + 1])

    if len(ids) > MAX_STATUS_CANDIDATES:

        return [{'normalized_status': row['order_state'], 'count': row['count']} for row in

                annotate_order_states(queryset).order_by().values('order_state').annotate(count=Count('pk'))]

    keys = ['raw_status', '_count_kind', '_count_state', '_count_platform']

    native = queryset.order_by().annotate(_count_kind=Value('native'), _count_state=Value(''), _count_platform=Value(0)).values(*keys).annotate(count=Count('pk'))

    special = queryset.filter(platform_id__in=lazada).filter(

        Q(raw_status__iexact='PENDING') | Q(raw_status__iexact='CONFIRMED') | Q(raw_status__iexact='READY_TO_SHIP'))

    special = special.order_by().annotate(_count_kind=Value('lazada'), _count_state=Value(''), _count_platform=Value(0)).values(*keys).annotate(count=Count('pk'))

    affected = annotate_order_states(queryset.filter(pk__in=_candidate_ids(queryset, ids))).order_by().annotate(

        _count_kind=Value('aftersale'), _count_state=F('order_state'), _count_platform=F('platform_id')).values(*keys).annotate(count=Count('pk'))

    counts = Counter()

    # One statement gives all three groups the same database snapshot.

    adjustments = []

    for row in native.union(special, affected, all=True):

        if row['_count_kind'] == 'native': counts[_native_state(row['raw_status'])] += row['count']

        else: adjustments.append(row)

    for row in adjustments:

        if row['_count_kind'] == 'lazada':

            counts[_native_state(row['raw_status'])] -= row['count']

            counts[_native_state(row['raw_status'], True)] += row['count']

        else:

            counts[_native_state(row['raw_status'], row['_count_platform'] in lazada)] -= row['count']

            counts[row['_count_state']] += row['count']

    return [{'normalized_status': state, 'count': counts[state]} for state in ORDER_STATES if counts[state]]





def annotate_order_states(queryset):

    """Leave stored normalized/financial facts intact; SQL also drives filters/counts."""

    if 'order_state' in queryset.query.annotations:

        return queryset

    refunds = RefundReturn.objects.filter(

        sales_order_id=OuterRef('pk'), tenant_id=OuterRef('tenant_id'),

        store_id=OuterRef('store_id'), platform_id=OuterRef('platform_id'),

    )

    # Shopee Return Refund Management: PROCESSING is return in progress;

    # ACCEPTED is the refund terminal state, including accelerated refunds.

    completed_status = Q(normalized_status='completed') | PROVIDER_COMPLETED_REFUNDS

    active = refunds.filter(Q(normalized_status__in=ACTIVE_REFUNDS) |

                            LAZADA_REFUNDING | LAZADA_RETURNING).exclude(completed_status)

    physical = Q(requires_physical_return=True) | (

        Q(requires_physical_return__isnull=True) &

        Q(case_type__in=['return', 'return_refund', 'RETURN_AND_REFUND', 'RETURN_REFUND']))

    complete = refunds.filter(completed_status, currency=OuterRef('currency'))

    amounts = complete.order_by().values('sales_order_id').annotate(amount=Sum('refund_amount'))

    money = DecimalField(max_digits=24, decimal_places=4)

    queryset = queryset.annotate(

        _order_raw=Upper('raw_status'),

        _order_refund_amount=Coalesce(Subquery(amounts.values('amount')[:1], output_field=money),

                                     Value(Decimal('0'), output_field=money)),

        _order_return_active=Exists(active.filter(physical).exclude(REFUND_PAYMENT_PENDING)),

        _order_refund_active=Exists(active),

        _order_refund_complete=Exists(refunds.filter(completed_status)),

        _order_refund_unresolved=Exists(refunds.filter(normalized_status='closed')),

        _order_partial_return=Exists(active.filter(physical, is_partial_quantity_return=True)),

    )

    refund_branches = [

        When(_order_refund_amount__gte=F('order_total_amount'), order_total_amount__gt=0, then=Value('refunded')),

        When(_order_return_active=True, then=Value('returning')),

        When(_order_refund_active=True, then=Value('refunding')),

        When(_order_refund_amount__gt=0, order_total_amount__gt=0, then=Value('partially_refunded')),

        When(Q(_order_refund_complete=True) | Q(_order_refund_unresolved=True), then=Value('needs_review')),

    ]

    lazada = PlatformMaster.objects.filter(platform_type='lazada').order_by().values('pk')

    branches = [

        When(platform_id__in=Subquery(lazada), _order_raw='CONFIRMED', then=Value('completed')),

        When(platform_id__in=Subquery(lazada), _order_raw='PENDING', then=Value('awaiting_shipment')),

        When(platform_id__in=Subquery(lazada), _order_raw='READY_TO_SHIP', then=Value('awaiting_collection')),

        When(_order_raw='READY_TO_SHIP', then=Value('awaiting_shipment')),

        # Legacy confirmed facts do not establish a precise shipping stage.

        When(_order_raw='CONFIRMED', then=Value('pending')),

    ]

    branches.extend(When(_order_raw__in=raw, then=Value(state)) for state, raw in BASE_STATES.items())

    base = Case(*branches, default=Value('needs_review'), output_field=CharField())

    return queryset.annotate(order_state=Case(

        When(Exists(refunds), then=Case(*refund_branches,default=base,output_field=CharField())),

        default=base,output_field=CharField()))





def _native_order_state_filter(state, is_lazada):
    raw=list(BASE_STATES.get(state,()))

    if state=='awaiting_shipment':raw+=['READY_TO_SHIP','PENDING']

    if state=='awaiting_collection':raw+=['READY_TO_SHIP']

    if state=='completed':raw+=['CONFIRMED']

    if state=='pending':raw+=['CONFIRMED']

    native=Q(pk__in=[])

    for value in raw:native|=Q(raw_status__iexact=value)

    if state=='pending':native &= ~(is_lazada & Q(raw_status__iexact='PENDING')) & ~(is_lazada & Q(raw_status__iexact='CONFIRMED'))

    if state=='awaiting_shipment':native &= ~(is_lazada & Q(raw_status__iexact='READY_TO_SHIP'));native &= ~Q(raw_status__iexact='PENDING') | is_lazada

    if state=='awaiting_collection':native &= ~Q(raw_status__iexact='READY_TO_SHIP') | is_lazada

    if state=='completed':native &= ~Q(raw_status__iexact='CONFIRMED') | is_lazada

    if state == 'needs_review':
        known = {v for values in BASE_STATES.values() for v in values} | {'READY_TO_SHIP', 'CONFIRMED'}
        native = ~Q(raw_status__in=[])
        for value in known:
            native &= ~Q(raw_status__iexact=value)
    return native


def filter_order_state(queryset,state):

    """Keep common fulfillment counts out of per-order aftersales CASE queries."""

    states = list(dict.fromkeys([state] if isinstance(state, str) else state))
    lazada = PlatformMaster.objects.filter(platform_type='lazada').order_by().values('pk')
    is_lazada = Q(platform_id__in=Subquery(lazada))
    native = Q(pk__in=[])
    for selected in states:
        native |= _native_order_state_filter(selected, is_lazada)

    linked=_linked_aftersales().filter(sales_order_id__in=Subquery(queryset.order_by().values('pk')))

    linked_ids=list(linked.order_by().values_list('sales_order_id',flat=True).distinct()[:MAX_STATUS_CANDIDATES+1])

    affected=Q(pk__in=(_candidate_ids(queryset,linked_ids) if len(linked_ids)<=MAX_STATUS_CANDIDATES

                      else Subquery(linked.order_by().values('sales_order_id'))))

    aftersale_states=['returning','returned','refunding','partially_refunded','refunded','needs_review']

    if not set(states).intersection(aftersale_states):

        return annotate_order_states(queryset.filter(native & ~affected))

    # Bind a bounded set of IDs so MySQL starts with matching orders instead

    # of fetching every historical order before applying the aftersales CASE.

    candidates = queryset.filter(native).order_by().values('pk').union(

        queryset.filter(affected).order_by().values('pk'))

    ids = list(candidates.values_list('pk', flat=True)[:MAX_STATUS_CANDIDATES + 1])

    if len(ids) > MAX_STATUS_CANDIDATES:

        grouped = (queryset.filter(native | affected).order_by().values('pk').annotate(_state_candidates=Count('pk'))

                   .filter(_state_candidates__gt=0).values('pk'))

        matches = Subquery(grouped)

    else:

        matches = _candidate_ids(queryset, ids)

    return annotate_order_states(queryset.filter(pk__in=matches)).filter(order_state__in=states)





def state_label(order):

    state = order.order_state

    if state == 'returning' and order._order_partial_return:

        return '部分退货中'

    return ORDER_STATES[state]
