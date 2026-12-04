"""Search saved identifiers without materializing historical JSON in the API."""
from django.core.exceptions import EmptyResultSet
from django.db import connections
from django.db.models.expressions import RawSQL
from django.db.models import BooleanField, Count, F, Func, Q, Subquery
from apps.commerce.models import SalesOrderItem
from apps.commerce.order_query_expressions import PLATFORM_PACKAGE_IDENTIFIER_PATHS
from apps.masterdata.models import PlatformMaster, StoreMaster


class PackageIdentifierContains(Func):
    output_field = BooleanField()

    def __init__(self, field, search, *, warehouse=False, exact=False):
        super().__init__(F(field))
        escaped=search.replace('!', '!!').replace('%', '!%').replace('_', '!_')
        self.pattern = escaped if exact else '%'+escaped+'%'
        self.warehouse = warehouse
        self.numeric = search.isdecimal()

    @property
    def paths(self):
        if self.warehouse:
            return ['$.packages[*].'+key for key in ('tracking_no','warehouse_order_no','erp_no','booking_no','package_no')] + [
                '$.packages[*].items[*].'+key for key in ('sku','warehouse_sku')]
        return PLATFORM_PACKAGE_IDENTIFIER_PATHS

    def as_mysql(self, compiler, connection, **extra):
        field, params = compiler.compile(self.source_expressions[0])
        paths = ', '.join("'"+path+"'" for path in self.paths)
        pattern = "CONVERT(%s USING utf8mb4) COLLATE utf8mb4_0900_as_ci"
        sql = f"JSON_SEARCH(JSON_EXTRACT({field}, {paths}), 'one', {pattern}, '!') IS NOT NULL"
        values = [*params, self.pattern]
        if self.numeric:
            # JSON_SEARCH ignores numeric scalars; package IDs may be JSON numbers.
            for path in self.paths:
                sql += f" OR EXISTS (SELECT 1 FROM JSON_TABLE({field}, '{path}' COLUMNS (_os_id VARCHAR(255) PATH '$' NULL ON ERROR)) _os_numeric WHERE _os_id COLLATE utf8mb4_0900_as_ci LIKE {pattern} ESCAPE '!')"
                values.extend([*params, self.pattern])
        return '(' + sql + ')', values

    def as_sqlite(self, compiler, connection, **extra):
        field, params = compiler.compile(self.source_expressions[0]); clauses=[];values=[]
        roots = ['$.packages'] if self.warehouse else ['$.packages','$.platform_logistics.packages']
        keys = ('tracking_no','warehouse_order_no','erp_no','booking_no','package_no') if self.warehouse else ('tracking_number','package_number','package_id')
        for root in roots:
            checks = [f"LOWER(JSON_EXTRACT(_os_package.value, '$.{key}')) LIKE LOWER(%s) ESCAPE '!'" for key in keys]
            values.extend([*params,*[self.pattern for _ in keys]])
            if self.warehouse:
                checks.append("EXISTS (SELECT 1 FROM JSON_EACH(_os_package.value, '$.items') _os_item WHERE " +
                    ' OR '.join(f"LOWER(JSON_EXTRACT(_os_item.value, '$.{key}')) LIKE LOWER(%s) ESCAPE '!'" for key in ('sku','warehouse_sku')) + ')')
                values.extend([self.pattern,self.pattern])
            clauses.append(f"EXISTS (SELECT 1 FROM JSON_EACH({field}, '{root}') _os_package WHERE ("+' OR '.join(checks)+'))')
        return '('+' OR '.join(clauses)+')',values


def _bounded_matches(request, key, queryset, field):
    cache = getattr(request, '_order_search_matches', None)
    if cache is None:
        cache = request._order_search_matches = {}
    if key not in cache:
        # Cache a small match set for the count, page and current-page recheck.
        # Large matches stay in SQL; never load an entire order history.
        ids = list(queryset.values_list(field, flat=True)[:4097])
        if len(ids) <= 4096:
            cache[key] = tuple(ids)
        elif queryset.query.combinator:
            sql, params = queryset.values(field).query.sql_with_params()
            cache[key] = RawSQL('SELECT _order_matches.' + field + ' FROM (' + sql + ') _order_matches', params)
        else:
            cache[key] = Subquery(queryset.values(field))
    return cache[key]


def _union_matches(request, key, parts):
    connection = connections[parts[0].db]
    if connection.vendor != 'mysql':
        return _bounded_matches(request, key, parts[0].union(*parts[1:]), 'pk')
    cache = request._order_search_matches
    if key not in cache:
        statements, values = [], []
        for position, part in enumerate(parts):
            try:
                sql, params = part.query.sql_with_params()
            except EmptyResultSet:
                continue
            where = sql.partition(' WHERE ')[2]
            narrow_scope = any('`sales_order`.`' + name + '`' in where for name in
                               ['id', 'store_id', 'platform_id', 'created_at_utc', 'updated_at_utc'])
            narrow_scope = narrow_scope or any(table in where for table in
                                              ['`masterdata_storemaster`.', '`masterdata_platformmaster`.'])
            if position == 2 and not narrow_scope:
                # MySQL otherwise chooses the external-order index and reads
                # every historical JSON row despite the presence predicate.
                sql = sql.replace('FROM `sales_order`',
                                  'FROM `sales_order` FORCE INDEX (`idx_sales_pkg_presence`)', 1)
            statements.append(sql)
            values.extend(params)
        sql = ' UNION '.join(statements)
        with connection.cursor() as cursor:
            cursor.execute(sql + ' LIMIT 4097', values)
            ids = tuple(row[0] for row in cursor.fetchall())
        cache[key] = ids if len(ids) <= 4096 else RawSQL(
            'SELECT _order_matches.pk FROM (' + sql + ') _order_matches', values)
    return cache[key]


def search_orders(request, queryset, lookups, search):
    """A complete order number has priority; the existing unique index needs store/platform prefixes."""
    if queryset.query.is_empty():
        return queryset
    try:
        scope_key_orders = str(queryset.order_by().values('pk').query)
    except EmptyResultSet:
        return queryset.none()
    # Store platform assignments can change after historical facts were saved.
    stores = list(StoreMaster.objects.filter(tenant_id=request.user.tenant_id).order_by().values_list('pk',flat=True))
    platforms = list(PlatformMaster.objects.filter(tenant_id=request.user.tenant_id).order_by().values_list('pk',flat=True))
    exact = queryset.filter(store_id__in=stores,platform_id__in=platforms,external_order_id=search)
    if exact.exists():
        return exact
    # An exact Seller SKU also avoids loading logistics snapshots for an identifier
    # that the platform has already associated with order lines.
    exact_items = (SalesOrderItem.objects.filter(seller_sku=search).order_by().values('sales_order_id')
                   .annotate(lines=Count('sales_order_id')).filter(lines__gt=0).values('sales_order_id'))
    exact_sku = queryset.filter(pk__in=_bounded_matches(request,('sku',search),exact_items,'sales_order_id'))
    if exact_sku.exists():
        return exact_sku
    # Scan permitted warehouse snapshots once, within the requested order scope.
    try:
        scope_key = str(lookups.order_by().values('order_id').query)
    except EmptyResultSet:
        scope_key = 'no_visible_warehouse_lookups'
    partial_warehouse = lookups.filter(PackageIdentifierContains('snapshot',search,warehouse=True))
    warehouse_ids = _bounded_matches(request,('warehouse_partial',search,scope_key),partial_warehouse.order_by(),'order_id')
    warehouse_matches = lookups.filter(order_id__in=warehouse_ids).filter(PackageIdentifierContains('snapshot',search,warehouse=True,exact=True))
    exact_warehouse = queryset.filter(pk__in=_bounded_matches(request,('warehouse_exact',search,scope_key),warehouse_matches.order_by(),'order_id'))
    if exact_warehouse.exists():
        return exact_warehouse
    items = (SalesOrderItem.objects.filter(seller_sku__icontains=search).order_by().values('sales_order_id')
             .annotate(lines=Count('sales_order_id')).filter(lines__gt=0).values('sales_order_id'))
    parts = [queryset.filter(external_order_id__icontains=search).order_by().values('pk'),
             queryset.filter(pk__in=Subquery(items)).order_by().values('pk'),
             queryset.filter(has_platform_package_identifiers=1).filter(
                 PackageIdentifierContains('source_details',search)).order_by().values('pk'),
             queryset.filter(pk__in=warehouse_ids).order_by().values('pk')]
    key = ('all_identifiers', search, scope_key_orders)
    return queryset.filter(pk__in=_union_matches(request, key, parts))
