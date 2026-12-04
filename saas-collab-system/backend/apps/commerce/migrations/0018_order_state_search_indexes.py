"""Add read indexes without rebuilding tables or changing order facts."""
from django.db import migrations, models


INDEXES = [
    ('SalesOrder', 'idx_sales_raw_state_time', ['tenant', 'raw_status', 'created_at_utc', 'id']),
    ('SalesOrderItem', 'idx_sales_sku_order', ['seller_sku', 'sales_order']),
]


def change_indexes(apps, editor, reverse=False):
    planned = []
    for model_name, name, fields in INDEXES:
        model = apps.get_model('commerce', model_name)
        index = models.Index(fields=fields, name=name)
        if editor.connection.vendor != 'mysql':
            (editor.remove_index if reverse else editor.add_index)(model, index)
            continue
        quote = editor.quote_name
        with editor.connection.cursor() as cursor:
            cursor.execute('SHOW INDEX FROM ' + quote(model._meta.db_table) + ' WHERE Key_name = %s', [name])
            rows = sorted(cursor.fetchall(), key=lambda row: row[3])
        columns = [model._meta.get_field(f).column for f in fields]
        if rows and ([row[4] for row in rows] != columns or any(
                row[1] != 1 or row[5] != 'A' or row[7] is not None or row[10] != 'BTREE'
                or (len(row) > 13 and row[13] != 'YES') or (len(row) > 14 and row[14] is not None)
                for row in rows)):
            raise RuntimeError('ORDER_SEARCH_INDEX_DEFINITION_DRIFT')
        if bool(rows) == reverse:
            planned.append((model, name, columns))
    for model, name, columns in planned:
        with editor.connection.cursor() as cursor:
            cursor.execute('SELECT @@SESSION.lock_wait_timeout, @@SESSION.innodb_ddl_buffer_size, @@SESSION.innodb_ddl_threads')
            previous = cursor.fetchone()
            cursor.execute('SET SESSION lock_wait_timeout = 5')
            cursor.execute('SET SESSION innodb_ddl_buffer_size = 8388608')
            cursor.execute('SET SESSION innodb_ddl_threads = 1')
        try:
            operation = 'DROP INDEX ' + quote(name) if reverse else 'ADD INDEX ' + quote(name) + ' (' + ', '.join(quote(f) for f in columns) + ')'
            editor.execute('ALTER TABLE ' + quote(model._meta.db_table) + ' ' + operation + ', ALGORITHM=INPLACE, LOCK=NONE')
        finally:
            with editor.connection.cursor() as cursor:
                for variable, value in zip(['lock_wait_timeout', 'innodb_ddl_buffer_size', 'innodb_ddl_threads'], previous):
                    cursor.execute('SET SESSION ' + variable + ' = %s', [value])


def forwards(apps, editor):
    change_indexes(apps, editor)


def backwards(apps, editor):
    change_indexes(apps, editor, reverse=True)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('commerce', '0017_salesorder_tenant_created_id')]
    operations = [migrations.SeparateDatabaseAndState(
        database_operations=[migrations.RunPython(forwards, backwards)],
        state_operations=[migrations.AddIndex(model_name=model.lower(), index=models.Index(fields=fields, name=name))
                          for model, name, fields in INDEXES],
    )]
