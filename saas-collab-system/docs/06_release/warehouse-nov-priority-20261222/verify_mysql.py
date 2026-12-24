"""Only use disposable local MySQL with an empty isolated789 schema."""
import ast
from pathlib import Path
from django.conf import settings
settings.configure(DATABASES={'default': dict(ENGINE='django.db.backends.mysql', NAME='isolated789',
                   HOST='127.0.0.1', PORT=33789, USER='root')})
import django
django.setup()
from django.db import connection

source = ast.parse(Path('candidate/warehouse_unified.py').read_text(encoding='utf8'))
for fn in source.body:
    if isinstance(fn, ast.FunctionDef) and fn.name == '_booked_ids':
        exec(ast.unparse(fn), globals())

with connection.cursor() as c:
    for table, columns in {
        'finance_shopeesettlementposting': 'store_id int, external_order_id varchar(20), business_date date, currency char(3)',
        'masterdata_storemaster': 'id int, tenant_id int, platform_id int',
        'sales_order': 'id int, tenant_id int, platform_id int, store_id int, external_order_id varchar(20), created_at_utc datetime',
        'sales_order_warehouse_lookup': 'id int, order_id int, status varchar(20), lease_until datetime, snapshot_at datetime',
        'sales_management_warehouseoutboundline': 'lookup_id int',
        'finance_warehousecostposting': 'order_id int, event varchar(20), void int, amount int',
    }.items():
        c.execute(f'CREATE TEMPORARY TABLE {table} ({columns})')
    c.execute('INSERT INTO masterdata_storemaster VALUES (30,1,2)')
    for i in (8, 2, 5):
        c.execute("INSERT INTO sales_order VALUES (%s,1,2,30,%s,'2026-10-01')", [i, str(i)])
    for i, day in [(8,1),(8,2),(8,3),(5,4),(2,5)]:
        c.execute("INSERT INTO finance_shopeesettlementposting VALUES (30,%s,%s,'PHP')", [str(i), f'2026-11-{day:02}'])
    def page(after):
        return _booked_ids(connection, 30, True, 2, after)
    assert page(0) == [2, 5]
    assert page(5) == [8]
    assert not page(8)
    c.execute("INSERT INTO sales_order VALUES (1,1,2,30,'1','2026-10-01')")
    c.execute("INSERT INTO finance_shopeesettlementposting VALUES (30,'1','2026-11-30','PHP')")
    assert page(0) == [1, 2]
    c.execute("INSERT INTO sales_order_warehouse_lookup VALUES (108,8,'pending',NULL,NULL),(105,5,'pending',NULL,NULL)")
    assert _booked_ids(connection, 30, False, 2, 0) == [105, 108]
    c.execute("INSERT INTO sales_management_warehouseoutboundline VALUES (105)")
    assert _booked_ids(connection, 30, False, 1, 0) == [108]
    c.execute("UPDATE sales_order_warehouse_lookup SET snapshot_at=UTC_TIMESTAMP() WHERE id=108")
    assert not _booked_ids(connection, 30, False, 2, 0)
print('MySQL unordered settlements, duplicate lines and wrap passed')
