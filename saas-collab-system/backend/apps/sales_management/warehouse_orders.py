from django.conf import settings
from django.utils.dateparse import parse_datetime
from datetime import timezone as dt_timezone
from .warehouse_failure_guard import CircuitOpen, shared_guard, FAILURE_CODES
"""Durable, read-only warehouse enrichment. Never updates order/financial facts."""
from datetime import timedelta, timezone as dt_timezone
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.commerce.models import SalesOrder
from apps.integrations.models import WarehouseAuthorization
from apps.integrations.warehouse_api_service import execute_operation
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed
from .scopes import filter_sales_queryset
from .warehouse_order_models import OrderWarehouseLookup
from .warehouse_order_policy import fingerprint, unpaid, next_refresh


LABELS = {'pending': '等待查询', 'running': '查询中', 'matched': '已关联仓库', 'cancelled': '订单已取消',
          'not_found': '仓库未查到', 'conflict': '多个仓库匹配', 'partial': '查询未完成',
          'blocked': '查询条件未就绪', 'failed': '查询失败', 'not_requested': '尚未查询', 'deferred': '待付款，暂缓查询'}

WAREHOUSE_INTEGRITY_CODES = frozenset(('warehouse_time_invalid', 'warehouse_order_status_invalid', 'warehouse_items_invalid', 'warehouse_provider_unsupported', 'warehouse_order_time_future', 'warehouse_segment_package_duplicate', 'warehouse_order_changed', 'warehouse_country_mismatch', 'warehouse_page_shape_invalid', 'warehouse_page_counts_invalid', 'warehouse_total_changed', 'warehouse_order_identity_mismatch', 'warehouse_code_missing', 'warehouse_package_identity_invalid', 'warehouse_row_count_mismatch', 'warehouse_page_ended_early', 'warehouse_page_limit_exceeded'))


def warehouse_validation_code(exc):
    """Persist only a fixed local code; never stringify provider exceptions."""
    try:
        code = exc.get_codes()
    except Exception:
        return 'warehouse_response_invalid'
    # DRF wraps a scalar ValidationError detail in a singleton list. Unwrap
    # only a single unambiguous code; never persist field names/provider text.
    for _ in range(4):
        if isinstance(code, str):
            break
        if isinstance(code, (list, tuple)) and len(code) == 1:
            code = code[0]
        elif isinstance(code, dict) and len(code) == 1:
            code = next(iter(code.values()))
        else:
            return 'warehouse_response_invalid'
    return code if isinstance(code, str) and code in (WAREHOUSE_INTEGRITY_CODES | FAILURE_CODES | {'WAREHOUSE_READ_WAREHOUSE_MISMATCH'}) else 'warehouse_response_invalid'


def require_access(actor, order, *, permission_cache=None):
    if (not actor or not actor.is_active or actor.tenant_id != order.tenant_id or
            not all(check_user_permission(actor, code, cache=permission_cache) for code in (
                'sales_management.orders.view', 'integrations.run_live_readonly', 'integrations.warehouse.view')) or
            not filter_sales_queryset(actor, 'sales_management.orders.view',
                                      SalesOrder.objects.filter(pk=order.pk, tenant_id=actor.tenant_id),
                                      permission_cache=permission_cache).exists()):
        raise PermissionDenied('需要订单查看、仓库查看及只读查询权限，且订单须在可见范围内。')


def publish_lookup(pk, revision):
    from .warehouse_unified import managed_for_order_id
    if managed_for_order_id(pk):
        return False
    from django.db.models import Q
    from .tasks import synchronize_order_warehouse
    now, delivery = timezone.now(), uuid.uuid4()
    # Pending leases cover delivery only. The worker replaces this deadline
    # with its execution lease when it actually starts. A lost broker message
    # remains recoverable without flooding the queue on every dispatcher tick.
    delivery_until = now + timedelta(minutes=10)
    claimed = OrderWarehouseLookup.objects.filter(pk=pk, revision=revision).filter(
        Q(status='pending') & (Q(lease_until__isnull=True) | Q(lease_until__lte=now))
        | Q(status='running', lease_until__lte=now)
    ).update(status='pending', lease=delivery, lease_until=delivery_until)
    if not claimed:
        return False
    try:
        synchronize_order_warehouse.apply_async(args=[pk, str(revision)], queue='warehouse-orders', retry=False)
    except Exception:
        # The durable pending record survives broker failure; the dispatcher retries delivery.
        OrderWarehouseLookup.objects.filter(pk=pk, revision=revision, status='pending',
                                           lease=delivery).update(lease=None, lease_until=None,
            message='任务尚未送达后台队列；等待调度恢复，也可稍后重试。')
        return False
    return True


def is_platform_cancelled(order):
    return (str(order.normalized_status or '').lower() in {'cancelled', 'canceled'}
            and str(order.raw_status or '').upper() in {'CANCELLED', 'CANCELED'}
            and order.platform.platform_type == 'tiktok')


def close_cancelled_lookup(row, status):
    # Invalidate both broker delivery and in-flight claims; keep warehouse evidence intact.
    row.order_status = status
    if row.status != 'cancelled' or row.lease is not None:
        row.revision = uuid.uuid4()
    row.status = 'cancelled'
    row.message = '平台订单已取消，停止自动查询；此前查到的仓库记录保留。'
    row.lease = row.lease_until = row.next_query_at = row.polling_until = None
    row.followup_required = False
    row.save(update_fields=['order_status', 'revision', 'status', 'message', 'lease',
                            'lease_until', 'next_query_at', 'polling_until', 'followup_required'])


@transaction.atomic
def request_lookup(order_id, actor=None, *, manual=False, scheduled=False, all_warehouses=False):
    order = SalesOrder.objects.select_for_update(of=('self',)).select_related(
        'authorization__created_by', 'store').get(pk=order_id)
    if all_warehouses and not manual:
        raise PermissionDenied('全国家仓库复核仅允许有权限的手动请求。')
    if manual:
        require_access(actor, order)
    elif not scheduled and order.authorization_id:
        actor = order.authorization.created_by
    elif not scheduled and order.internal_sync_batch_id:
        actor = order.internal_sync_batch.source.created_by
    status = fingerprint(order)
    now = timezone.now()
    if is_platform_cancelled(order):
        row, _ = OrderWarehouseLookup.objects.select_for_update().get_or_create(order=order)
        close_cancelled_lookup(row, status)
        return row
    if not manual and unpaid(order):
        row = OrderWarehouseLookup.objects.select_for_update().filter(order=order).first()
        if row:
            row.next_query_at, row.polling_until = None, None
            if row.status in {'pending', 'running'}:
                row.status, row.revision = 'deferred', uuid.uuid4()
                row.lease, row.lease_until, row.followup_required = None, None, False
            row.save()
        return row
    row, created = OrderWarehouseLookup.objects.select_for_update().get_or_create(order=order)
    if scheduled and (not row.next_query_at or row.next_query_at > now):
        return row
    changed = row.order_status != status
    if row.status == 'running' and row.lease_until and row.lease_until > now:
        if changed:
            row.order_status, row.followup_required = status, True
            row.polling_until = now + timedelta(days=7)
            row.retry_count = 0
            row.save(update_fields=['order_status', 'followup_required', 'polling_until', 'retry_count'])
        return row
    if not created and not changed and not scheduled:
        if not manual or row.status == 'pending':
            return row
    if not scheduled:
        row.polling_until, row.retry_count = now + timedelta(days=7), 0
    row.next_query_at, row.followup_required = None, False

    row.revision = uuid.uuid4()
    row.order_status = status
    row.requested_by = actor if actor and actor.tenant_id == order.tenant_id else None
    prior_status = row.status
    row.status, row.message, row.checks = 'pending', '', []
    if all_warehouses:
        # This flag lives beside the continuation ledger and is consumed by the worker.
        row.snapshot = {**{k: v for k, v in (row.snapshot or {}).items() if k != '_warehouse_progress_v1'}, '_warehouse_revalidate_all_v1': True}
    elif ((row.snapshot or {}).get('_warehouse_revalidate_all_v1') and prior_status != 'matched') or prior_status == 'conflict':
        row.snapshot = {**(row.snapshot or {}), '_warehouse_revalidate_all_v1': True}
        if changed or prior_status not in {'partial', 'pending'}:
            row.snapshot.pop('_warehouse_progress_v1', None)
    elif changed or prior_status not in {'partial', 'pending'}:
        # A normal refresh starts a fresh cycle; retain the last public snapshot.
        row.snapshot = {k: v for k, v in (row.snapshot or {}).items()
                        if k not in {'_warehouse_progress_v1', '_warehouse_revalidate_all_v1'}}
    row.lease, row.lease_until = None, None
    row.requested_at = timezone.now()
    row.save()
    transaction.on_commit(lambda: publish_lookup(row.pk, row.revision), robust=True)
    return row


def utc_time(value):
    if value in (None, ''):
        return None
    try:
        parsed = parse_datetime(str(value))
    except ValueError:
        parsed = None
    if parsed is None:
        raise ValidationError('仓库返回的时间格式无效。', code='warehouse_time_invalid')
    # Jifeng documents shippedTime as UTC, even when the offset is omitted.
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed.astimezone(dt_timezone.utc).isoformat()


def jifeng_package(data):
    fields = {'warehouse_order_no': 'orderNo', 'erp_no': 'erpNo', 'tracking_no': 'trackingNo',
              'carrier': 'carrier', 'status': 'status'}
    package = {key: data[source] for key, source in fields.items() if source in data}
    if any(value is not None and not isinstance(value, (str, int)) for value in package.values()):
        raise ValidationError('仓库单号或状态格式无效。', code='warehouse_order_status_invalid')
    # Jifeng /api/order/get: status is the warehouse document state.
    package['status_label'] = {'1': '待移货', '2': '待生成', '3': '待拣货', '4': '待包装',
        '5': '包装中', '6': '待发货', '7': '已发货', '8': '异常', '9': '已取消',
        '10': '获取中', '11': '获取失败'}.get(str(data.get('status')), '未提供或未知状态')
    if 'shippedTime' in data:
        package['shipped_at_utc'] = utc_time(data['shippedTime'])
    items = data.get('skuList')
    if items is not None:
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValidationError('仓库商品明细格式无效。', code='warehouse_items_invalid')
        package['items'] = [{key: item[source] for key, source in (
            ('sku', 'sku'), ('warehouse_sku', 'skuNo'), ('quantity', 'num'), ('name', 'platformProductName'))
            if source in item and isinstance(item[source], (str, int, float))} for item in items]
    return package


def fetch_packages(actor, authorization, order, is_current):
    if authorization.provider == 'best_ecapi':
        from .best_warehouse_orders import fetch_packages as fetch_best_packages
        return fetch_best_packages(actor, authorization, order, is_current)
    if authorization.provider != 'jifeng_wms':
        raise ValidationError('该仓库平台的订单查询字段尚未完成适配。', code='warehouse_provider_unsupported')
    # The live API rejects time ranges longer than half a year (10035).
    # Start around platform creation and include later warehouse processing.
    start = order.created_at_utc.astimezone(dt_timezone.utc).replace(microsecond=0) - timedelta(days=1)
    finish = timezone.now().astimezone(dt_timezone.utc).replace(microsecond=0)
    if start > finish:
        raise ValidationError('订单创建时间晚于当前时间，无法确定仓库查询范围。', code='warehouse_order_time_future')
    packages, identities = [], set()
    while start <= finish:
        end = min(start + timedelta(days=180) - timedelta(seconds=1), finish)
        for package in _fetch_packages_window(actor, authorization, order, is_current, start, end):
            identity = package.get('erp_no') or package.get('warehouse_order_no')
            if identity in identities:
                raise ValidationError('仓库包裹跨时间分段重复，请核查。', code='warehouse_segment_package_duplicate')
            identities.add(identity)
            packages.append(package)
        start = end + timedelta(seconds=1)
    return packages


def _fetch_packages_window(actor, authorization, order, is_current, start, end):
    packages, seen, total = [], set(), None
    for page in range(1, 101):
        if not is_current():
            raise ValidationError('订单已变化，本次查询停止。', code='warehouse_order_changed')
        actor.refresh_from_db()
        require_access(actor, order)
        authorization.refresh_from_db()
        # Load fresh related configuration, so revoked bindings/permissions cannot be reused.
        authorization = WarehouseAuthorization.objects.select_related('warehouse', 'integration_config').get(pk=authorization.pk)
        if not authorization.oauth_expires_at or authorization.oauth_expires_at <= timezone.now():
            raise PermissionDenied('仓库令牌已过期或缺少有效期，请刷新仓库授权后重试。',
                                   code='warehouse_token_expired')
        if authorization.warehouse.country_code.upper() != order.store.country_code.upper():
            raise ValidationError('仓库国家与订单店铺国家不一致。', code='warehouse_country_mismatch')
        if not integration_values_allowed(actor, 'integrations.warehouse.view', platform=authorization.provider,
                environment=authorization.integration_config.environment, regions=[authorization.external_warehouse_region],
                config_id=authorization.integration_config_id, warehouse_id=authorization.warehouse_id):
            raise PermissionDenied('仓库不在当前账户查看范围内。')
        result = execute_operation(actor=actor, authorization=authorization, name='order_page', payload={
            'platformOrderNo': order.external_order_id, 'pageNo': page, 'pageSize': 300,
            'beginTime': start.strftime('%Y-%m-%d %H:%M:%S'),
            'endTime': end.strftime('%Y-%m-%d %H:%M:%S')})
        data = result.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('rows'), list):
            raise ValidationError('仓库分页结果不完整。', code='warehouse_page_shape_invalid')
        if (not isinstance(data.get('totalSize'), int) or data['totalSize'] < 0 or
                not isinstance(data.get('totalPage'), int) or data['totalPage'] < 0 or
                data.get('pageNo') != page):
            raise ValidationError('仓库分页计数不完整。', code='warehouse_page_counts_invalid')
        if total is None:
            total = data['totalSize']
        elif total != data['totalSize']:
            raise ValidationError('查询期间仓库订单数量变化，请重试。', code='warehouse_total_changed')
        for item in data['rows']:
            if not isinstance(item, dict) or item.get('platformOrderNo') != order.external_order_id:
                raise ValidationError('仓库响应订单号不一致。', code='warehouse_order_identity_mismatch')
            # A customer credential can see more than one warehouse. Never attach another warehouse's record.
            if not isinstance(item.get('warehouse'), str) or not item['warehouse']:
                raise ValidationError('仓库响应缺少仓库编码。', code='warehouse_code_missing')
            key = item.get('erpNo') or item.get('orderNo')
            if not isinstance(key, str) or not key or key in seen:
                raise ValidationError('仓库包裹标识缺失或分页重复。', code='warehouse_package_identity_invalid')
            seen.add(key)
            if item['warehouse'] == authorization.external_warehouse_code:
                packages.append(jifeng_package(item))
        if page >= data['totalPage']:
            if len(seen) != total:
                raise ValidationError('仓库分页条数不一致。', code='warehouse_row_count_mismatch')
            return packages
        if not data['rows']:
            raise ValidationError('仓库分页提前结束。', code='warehouse_page_ended_early')
    raise ValidationError('仓库返回页数超过单订单查询上限，需核查。', code='warehouse_page_limit_exceeded')


def _cooling_retry_at(exc, *, now=None):
    """Use Redis' actual UTC deadline; unavailable state gets a bounded short retry."""
    retry_at = getattr(exc, 'retry_at', None)
    if retry_at is not None:
        if timezone.is_naive(retry_at):
            retry_at = retry_at.replace(tzinfo=dt_timezone.utc)
        return retry_at.astimezone(dt_timezone.utc)
    return (now or timezone.now()) + timedelta(minutes=5)

def _partial_retry_at(base_due, cooldown_due):
    """Cooling must never be scheduled early; absent cooling keeps the fast retry."""
    if cooldown_due is None:
        return base_due
    if base_due is None:
        return cooldown_due
    return max(base_due, cooldown_due)

def synchronize(pk, revision, *, run_guard=None):
    with transaction.atomic():
        row = OrderWarehouseLookup.objects.select_for_update(of=('self',)).select_related(
            'order__store', 'requested_by').defer('order__source_details').get(pk=pk)
        now = timezone.now()
        if str(row.revision) != str(revision) or row.status not in {'pending', 'running'}:
            return 'superseded'
        if is_platform_cancelled(row.order):
            close_cancelled_lookup(row, fingerprint(row.order))
            return 'cancelled'
        if row.status == 'running' and row.lease_until and row.lease_until > now:
            return 'already_running'
        row.status, row.lease, row.lease_until = 'running', uuid.uuid4(), now + timedelta(minutes=10)
        row.save(update_fields=['status', 'lease', 'lease_until'])
        lease, order, actor = row.lease, row.order, row.requested_by

    current = lambda: (OrderWarehouseLookup.objects.filter(pk=pk, revision=revision, lease=lease).exists()
                       and (run_guard is None or run_guard()))
    checks, matches, state, message = [], [], 'failed', '仓库查询失败，请稍后重试。'
    try:
        require_access(actor, order)
        country = (order.store.country_code or '').upper()
        if not country:
            raise PermissionDenied('订单店铺未配置国家，无法确定仓库查询范围。')
        candidates = WarehouseAuthorization.objects.filter(tenant_id=order.tenant_id, status='active',
            warehouse__tenant_id=order.tenant_id, warehouse__status='active',
            warehouse__country_code__iexact=country).select_related('warehouse', 'integration_config')
        full_revalidate = bool((row.snapshot or {}).get('_warehouse_revalidate_all_v1'))
        if row.warehouse_id and not full_revalidate:
            candidates = candidates.filter(warehouse_id=row.warehouse_id)
        candidates = list(candidates.order_by('warehouse_id', 'pk'))
        if not candidates:
            raise PermissionDenied('该国家暂无可用仓库授权，或原关联仓库授权已失效。')
        # Versioned, per-warehouse continuation is stored inside the existing JSON snapshot.
        ledger = dict((row.snapshot or {}).get('_warehouse_progress_v1') or {})
        prior_snapshot = dict(row.snapshot or {})
        cycle_key = f'{order.tenant_id}:{order.pk}:' + str(row.order_status)
        if ledger.get('cycle_key') != cycle_key:
            ledger = {'version': 1, 'cycle_key': cycle_key, 'items': {}}
        ledger.setdefault('items', {})
        cached_success, cooling, any_circuit = [], [], False
        for authorization in candidates:
            if not current():
                owned = OrderWarehouseLookup.objects.filter(pk=pk, revision=revision, lease=lease)
                if owned.exists():
                    owned.update(status='pending', lease=None, lease_until=None)
                    return 'stopped'
                return 'superseded'
            check = {'warehouse_id': authorization.warehouse_id, 'warehouse': authorization.warehouse.code,
                     'authorization_id': authorization.pk}
            cache_key = str(authorization.pk)
            auth_version = str(authorization.pk) + ':' + str(getattr(authorization, 'updated_at', ''))
            config_version = str(authorization.integration_config.pk) + ':' + str(getattr(authorization.integration_config, 'updated_at', ''))
            try:
                _warehouse_preflight(actor, authorization, order)
                config = authorization.integration_config
                auth_version = str(authorization.pk) + ':' + str(getattr(authorization, 'updated_at', ''))
                config_version = str(config.pk) + ':' + str(getattr(config, 'updated_at', ''))
                old = ledger['items'].get(cache_key) or {}
                if _warehouse_cache_valid(old, auth_version, config_version, cycle_key,
                                          full_revalidate=full_revalidate):
                    check = dict(old.get('check') or {})
                    checks.append(check)
                    if check.get('status') == 'matched':
                        matches.append((authorization, list(old.get('packages') or [])))
                    cached_success.append(check)
                    continue
                packages = shared_guard().call(tenant_id=order.tenant_id, warehouse_id=authorization.warehouse_id,
                    authorization_version=auth_version, config_version=config_version,
                    order_id=order.pk, authorize=lambda: require_access(actor, order),
                    operation=lambda: fetch_packages(actor, authorization, order, current),
                    classify_failure=lambda exc: warehouse_validation_code(exc) if isinstance(exc, ValidationError)
                        else 'warehouse_query_exception' if not isinstance(exc, PermissionDenied) else 'permission_denied')
                shipped = shipped_packages(authorization, packages)
                check['status'] = 'matched' if shipped else 'unshipped' if packages else 'not_found'
                check['observed_package_count'] = len(packages)
                check['shipped_package_count'] = len(shipped)
                if shipped:
                    matches.append((authorization, packages))
            except CircuitOpen as exc:
                any_circuit = True
                check.update(status='cooling', message='仓库查询暂处于冷却期，将在后续续跑。',
                             error_code='warehouse_circuit_open')
                try:
                    check['next_query_at'] = _cooling_retry_at(exc).isoformat()
                    cooling.append((check, check['next_query_at']))
                except Exception:
                    cooling.append((check, None))
            except PermissionDenied as exc:
                check.update(status='blocked', message=(
                    '仓库令牌已过期或缺少有效期，请刷新仓库授权后重试。'
                    if exc.get_codes() == 'warehouse_token_expired'
                    else '仓库授权、只读权限或网络审批未就绪，请检查接入配置。'))
            except ValidationError as exc:
                # Only locally controlled validation messages are persisted, never upstream bodies or tokens.
                error_code = warehouse_validation_code(exc)
                check.update(status='failed', message=('该仓库平台的订单查询尚未适配。'
                    if authorization.provider not in {'jifeng_wms', 'best_ecapi'} else '接口响应未通过订单、包裹或分页完整性核对。'))
                if error_code:
                    check['error_code'] = error_code
            except Exception:
                check.update(status='failed', message='仓库查询异常，请稍后重试。')
                check['error_code'] = 'warehouse_query_exception'
            checks.append(check)
            checked_at = timezone.now().isoformat()
            if check.get('status') in {'matched', 'unshipped', 'not_found'}:
                ledger['items'][cache_key] = {'authorization_version': auth_version,
                    'config_version': config_version, 'order_fingerprint': cycle_key,
                    'status': check['status'], 'check': check, 'checked_at': checked_at,
                    'packages': packages}
            elif check.get('status') in {'failed', 'blocked', 'cooling'}:
                ledger['items'][cache_key] = {'authorization_version': auth_version,
                    'config_version': config_version, 'order_fingerprint': cycle_key,
                    'status': check['status'], 'check': check, 'checked_at': checked_at,
                    'next_query_at': check.get('next_query_at')}
            # Fence every incremental commit with both revision and execution lease.
            with transaction.atomic():
                latest = OrderWarehouseLookup.objects.select_for_update().filter(
                    pk=pk, revision=revision, lease=lease).first()
                if latest is None:
                    return 'superseded'
                if latest.followup_required:
                    latest.status, latest.revision = 'pending', uuid.uuid4()
                    latest.lease, latest.lease_until, latest.next_query_at = None, None, None
                    latest.followup_required = False
                    latest.save()
                    transaction.on_commit(lambda: publish_lookup(pk, latest.revision), robust=True)
                    return 'superseded'
                order.refresh_from_db()
                authorization.refresh_from_db()
                authorization.integration_config.refresh_from_db()
                actor.refresh_from_db()
                response_current = (
                    not latest.followup_required and fingerprint(order) == latest.order_status
                    and auth_version == str(authorization.pk) + ':' + str(authorization.updated_at)
                    and config_version == str(authorization.integration_config.pk) + ':' + str(authorization.integration_config.updated_at)
                )
                try:
                    require_access(actor, order)
                    if check.get('status') in {'matched', 'unshipped', 'not_found'}:
                        _warehouse_preflight(actor, authorization, order)
                except (PermissionDenied, ValidationError):
                    response_current = False
                if not response_current:
                    latest.status, latest.lease, latest.lease_until = 'pending', None, None
                    latest.save(update_fields=['status', 'lease', 'lease_until'])
                    return 'stopped'
                if run_guard is not None and not run_guard():
                    latest.status, latest.lease, latest.lease_until = 'pending', None, None
                    latest.save(update_fields=['status', 'lease', 'lease_until'])
                    return 'stopped'
                snap = dict(latest.snapshot or {})
                snap['_warehouse_progress_v1'] = ledger
                if full_revalidate:
                    snap['_warehouse_revalidate_all_v1'] = True
                latest.snapshot = snap
                latest.save(update_fields=['snapshot'])
        if len(matches) > 1:
            state, message = 'conflict', '多个仓库具有实际发货证据，未自动关联。'
        elif any(check['status'] in {'blocked', 'failed', 'cooling'} for check in checks):
            state, message = 'partial', '部分仓库未完成查询，暂不能确认唯一匹配；原有快照保留。'
        elif matches:
            state, message = 'matched', '已唯一匹配仓库，包裹明细按接口返回保存。'
        else:
            state, message = 'not_found', '本次未查到可确认的发货记录，不代表订单未发货。'
    except CircuitOpen:
        state, message = 'partial', '仓库查询处于冷却期，本轮未完成；可稍后继续查询。'
    except PermissionDenied:
        state, message = 'blocked', '订单查询权限、店铺国家或仓库授权未就绪，请检查后重试。'
    except Exception:
        pass
    changes = dict(status=state, message=message, checks=checks, checked_at=timezone.now(), lease=None, lease_until=None)
    if state == 'matched':
        authorization, packages = matches[0]
        warehouse = authorization.warehouse
        changes.update(warehouse=warehouse, snapshot={'authorization_id': authorization.pk, 'warehouse_code': warehouse.code,
            'site_code': country,
            'warehouse_name': warehouse.name, 'packages': packages,
            '_warehouse_progress_v1': ledger}, snapshot_at=timezone.now())
    with transaction.atomic():
        latest = OrderWarehouseLookup.objects.select_for_update().get(pk=pk)
        if str(latest.revision) != str(revision) or latest.lease != lease:
            return 'superseded'
        if run_guard is not None and not run_guard():
            latest.status, latest.lease, latest.lease_until = 'pending', None, None
            latest.message = '统一任务已暂停或权限范围改变；本次响应未提交，保留待处理状态。'
            latest.save(update_fields=['status', 'lease', 'lease_until', 'message'])
            return 'stopped'
        if latest.followup_required:
            latest.status, latest.revision = 'pending', uuid.uuid4()
            latest.lease, latest.lease_until, latest.next_query_at = None, None, None
            latest.followup_required = False
            latest.save()
            transaction.on_commit(lambda: publish_lookup(pk, latest.revision), robust=True)
            return 'superseded'
        if state in {'matched', 'conflict', 'not_found'} and not _warehouse_commit_ready(
                actor, order, latest.warehouse_id, full_revalidate, candidates, ledger):
            state = 'partial'
            changes.update(status=state, message='仓库授权、配置或可用范围已变化；保留旧快照并等待重新核验。',
                snapshot=dict(latest.snapshot or {}))
            changes.pop('warehouse', None)
            changes.pop('snapshot_at', None)
        order.refresh_from_db(fields=['normalized_status', 'raw_status', 'paid_at_utc'])
        changes['next_query_at'], changes['retry_count'] = next_refresh(latest, order, state, checks, matches[0][1] if state == 'matched' else [])
        if state == 'partial' and changes['next_query_at'] is not None:
            cooldowns = [parse_datetime(c['next_query_at']) for c in checks if c.get('status') == 'cooling' and c.get('next_query_at')]
            progress_due = max(cooldowns) if cooldowns else timezone.now() + timedelta(minutes=5)
            changes['next_query_at'] = (_partial_retry_at(changes['next_query_at'], progress_due)
                                        if cooldowns else min(changes['next_query_at'], progress_due))
        OrderWarehouseLookup.objects.filter(pk=pk).update(**changes)
        if state == 'matched':
            from .outbound_movements import replace_shipment_lines
            diagnostics = replace_shipment_lines(pk, order.tenant_id, warehouse.pk, shipped_packages(authorization, packages), site_code=country)
            if diagnostics:
                snapshot = dict(changes.get('snapshot') or latest.snapshot or {})
                snapshot['projection_diagnostics'] = diagnostics
                latest.snapshot = snapshot
                latest.save(update_fields=['snapshot'])
            from .aftersales import track_source
            from apps.commerce.models import RefundReturn
            track_source(order)
            for refund in RefundReturn.objects.filter(tenant_id=order.tenant_id, sales_order=order):
                track_source(refund)
    return state



def lookup_data(order):
    if not getattr(settings, 'SALES_ORDER_WAREHOUSE_SYNC_ENABLED', False):
        return {'status': 'disabled', 'status_label': '自动查询未启用', 'message': '仓库查询功能尚未启用。'}
    row = OrderWarehouseLookup.objects.filter(order_id=order.pk).first()
    if row is None:
        return {'status': 'not_requested', 'status_label': LABELS['not_requested'],
                'message': '首次同步或状态变化后查询；历史订单未自动补采。'}
    snapshot = _public_snapshot(row.snapshot)
    ledger = (row.snapshot or {}).get('_warehouse_progress_v1', {})
    progress = []
    for item in (ledger.get('items') or {}).values():
        check = item.get('check') or {}
        progress.append({'authorization_id': check.get('authorization_id'),
            'warehouse_code': check.get('warehouse'), 'status': check.get('status'),
            'checked_at': item.get('checked_at'), 'next_query_at': item.get('next_query_at'),
            'cached': item.get('status') in {'matched', 'unshipped', 'not_found'}})
    return {'status': row.status, 'status_label': LABELS.get(row.status, row.status), 'message': row.message,
            'snapshot': snapshot, 'warehouse_progress': progress, 'revision': str(row.revision),
            'checks': row.checks, 'checked_at': row.checked_at,
            'snapshot_at': row.snapshot_at, 'requested_at': row.requested_at,
            'next_query_at': row.next_query_at, 'retry_count': row.retry_count,
            'stale': bool(row.snapshot) and row.status != 'matched'}


def scheduled_ready(row, *, readiness=None, permission_cache=None):
    """Always check this order's visibility; share only the local warehouse gate."""
    try:
        require_access(row.requested_by, row.order, permission_cache=permission_cache)
    except Exception:
        return False
    scope = (row.order.tenant_id, row.requested_by_id,
             row.order.store.country_code, row.warehouse_id, bool((row.snapshot or {}).get('_warehouse_revalidate_all_v1')))
    if readiness is not None and scope in readiness:
        return readiness[scope]
    ready = _scheduled_scope_ready(row)
    if readiness is not None:
        readiness[scope] = ready
    return ready


def _scheduled_scope_ready(row):
    """A failed warehouse does not suppress the other live same-country source."""
    order, actor = row.order, row.requested_by
    candidates = WarehouseAuthorization.objects.filter(tenant_id=order.tenant_id, status='active',
        warehouse__tenant_id=order.tenant_id, warehouse__status='active',
        warehouse__country_code__iexact=order.store.country_code).select_related('warehouse', 'integration_config')
    if row.warehouse_id and not (row.snapshot or {}).get('_warehouse_revalidate_all_v1'):
        candidates = candidates.filter(warehouse_id=row.warehouse_id)
    for authorization in candidates:
        try:
            _warehouse_preflight(actor, authorization, order)
            return True
        except Exception:
            continue
    return False


def _warehouse_cache_valid(entry, authorization_version, config_version, order_fingerprint, *, full_revalidate=False):
    try:
        checked_at = parse_datetime(entry.get('checked_at') or '')
        age = (timezone.now() - checked_at).total_seconds() if checked_at and timezone.is_aware(checked_at) else -1
    except (TypeError, ValueError):
        return False
    return (not full_revalidate and 0 <= age < 1800 and
            entry.get('authorization_version') == authorization_version and
            entry.get('config_version') == config_version and entry.get('order_fingerprint') == order_fingerprint and
            entry.get('status') in {'matched', 'unshipped', 'not_found'})

def _public_snapshot(snapshot):
    result = dict(snapshot or {})
    result.pop('_warehouse_progress_v1', None)
    result.pop('_warehouse_revalidate_all_v1', None)
    return result

def shipped_packages(authorization, packages):
    """Only explicit provider shipment state plus an actual shipment timestamp."""
    if authorization.provider == 'jifeng_wms':
        shipped_status = {'7'}
    elif authorization.provider == 'best_ecapi':
        shipped_status = {'SHIPPED'} if getattr(authorization.integration_config, 'contract_version', '') == 'glink' else {'DELIVERED'}
    else:
        return []
    return [package for package in packages if str(package.get('status')) in shipped_status
            and package.get('shipped_at_utc')]

def _warehouse_preflight(actor, authorization, order):
    from apps.integrations.warehouse_api_service import execution_gate
    from apps.integrations.warehouse_api_contract import operation_for
    from apps.integrations.warehouse_credential_service import require_verified_warehouse
    actor.refresh_from_db()
    require_access(actor, order)
    authorization.refresh_from_db()
    authorization.warehouse.refresh_from_db()
    if (authorization.tenant_id != order.tenant_id or authorization.warehouse.tenant_id != order.tenant_id
            or authorization.status != 'active' or authorization.warehouse.status != 'active'
            or authorization.warehouse.country_code.upper() != order.store.country_code.upper()):
        raise PermissionDenied('仓库授权或国家范围已变化。')
    execution_gate(operation_for('order_page'))
    for code in ('integrations.warehouse.view', 'integrations.run_live_readonly'):
        if not integration_values_allowed(actor, code, platform=authorization.provider,
                environment=authorization.integration_config.environment, regions=[authorization.external_warehouse_region],
                config_id=authorization.integration_config_id, warehouse_id=authorization.warehouse_id):
            raise PermissionDenied('当前账号无权查询该仓库。')
    require_verified_warehouse(authorization)
    if authorization.provider == 'best_ecapi':
        if getattr(authorization.integration_config, 'contract_version', '') == 'glink':
            from apps.integrations.best_glink import BestGlinkClient as BestClient
        else:
            from apps.integrations.best_ecapi import BestEcapiClient as BestClient
        BestClient(authorization.integration_config, authorization).preflight()
    elif authorization.provider == 'jifeng_wms':
        from apps.integrations.readonly_clients import JifengWmsReadonlyClient
        if not authorization.oauth_expires_at or authorization.oauth_expires_at <= timezone.now():
            raise PermissionDenied('仓库令牌已过期。', code='warehouse_token_expired')
        JifengWmsReadonlyClient(authorization.integration_config, authorization).preflight()
    else:
        raise ValidationError('该仓库平台的订单查询尚未适配。', code='warehouse_provider_unsupported')

def _warehouse_commit_ready(actor, order, bound_warehouse_id, full_revalidate, candidates, ledger):
    current = WarehouseAuthorization.objects.select_for_update(of=('self',)).filter(
        tenant_id=order.tenant_id, status='active', warehouse__tenant_id=order.tenant_id,
        warehouse__status='active', warehouse__country_code__iexact=order.store.country_code
    ).select_related('warehouse', 'integration_config')
    if bound_warehouse_id and not full_revalidate:
        current = current.filter(warehouse_id=bound_warehouse_id)
    current = list(current.order_by('warehouse_id', 'pk'))
    if {a.pk for a in current} != {a.pk for a in candidates}:
        return False
    for auth in current:
        try:
            _warehouse_preflight(actor, auth, order)
            item = (ledger.get('items') or {}).get(str(auth.pk)) or {}
            if (item.get('authorization_version') != str(auth.pk) + ':' + str(getattr(auth, 'updated_at', ''))
                    or item.get('config_version') != str(auth.integration_config.pk) + ':' + str(getattr(auth.integration_config, 'updated_at', ''))):
                return False
        except Exception:
            return False
    return True
