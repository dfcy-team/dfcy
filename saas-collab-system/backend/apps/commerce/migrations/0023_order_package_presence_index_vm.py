"""Skip orders without saved platform identifiers during historical searches."""
import re
from django.db import migrations, models
from apps.commerce.order_query_expressions import HasPlatformPackageIdentifiers

PATHS = ('$.packages[*].tracking_number', '$.packages[*].package_number', '$.packages[*].package_id',
         '$.platform_logistics.packages[*].tracking_number', '$.platform_logistics.packages[*].package_number', '$.platform_logistics.packages[*].package_id')
NAME = 'idx_sales_pkg_presence'
COLUMN = 'has_platform_package_identifiers'
EXPRESSION = "JSON_CONTAINS_PATH(`source_details`, 'one', " + ', '.join("'" + p + "'" for p in PATHS) + ')'


def normalize(expression):
    # Preserve JSON path case while allowing MySQL's canonical SQL formatting.
    expression = expression.replace("\\'", "'")
    return ''.join(part if i % 2 else re.sub(r'\s+|`|_utf8mb4', '', part.lower())
                   for i, part in enumerate(re.split(r"('(?:''|\\.|[^'])*')", expression)))


def change(apps, editor, reverse=False):
    if editor.connection.vendor != 'mysql':
        if reverse:
            editor.execute('DROP INDEX ' + NAME)
            editor.execute('ALTER TABLE sales_order DROP COLUMN ' + COLUMN)
        else:
            editor.execute('ALTER TABLE sales_order ADD COLUMN ' + COLUMN + " INTEGER GENERATED ALWAYS AS (JSON_TYPE(source_details, '$.packages') IS NOT NULL OR JSON_TYPE(source_details, '$.platform_logistics.packages') IS NOT NULL) VIRTUAL")
            editor.execute('CREATE INDEX ' + NAME + ' ON sales_order (tenant_id, ' + COLUMN + ')')
        return
    with editor.connection.cursor() as cursor:
        cursor.execute('SELECT COLUMN_TYPE, IS_NULLABLE, EXTRA, GENERATION_EXPRESSION FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME=%s', ['sales_order', COLUMN])
        columns = cursor.fetchall()
        cursor.execute('SHOW INDEX FROM `sales_order` WHERE Key_name = %s', [NAME])
        rows = sorted(cursor.fetchall(), key=lambda row: row[3])
    if columns and not (len(columns) == 1 and columns[0][0] == 'int' and columns[0][1] == 'YES'
                        and 'VIRTUAL GENERATED' in columns[0][2].upper() and normalize(columns[0][3]) == normalize(EXPRESSION)):
        raise RuntimeError('ORDER_PACKAGE_COLUMN_DEFINITION_DRIFT')
    if rows:
        valid = (bool(columns) and len(rows) == 2 and [row[4] for row in rows] == ['tenant_id', COLUMN]
                 and all(row[1] == 1 and row[5] == 'A' and row[7] is None and row[10] == 'BTREE' and row[13] == 'YES' for row in rows))
        if not valid: raise RuntimeError('ORDER_PACKAGE_INDEX_DEFINITION_DRIFT')
    operations = []
    if reverse:
        if rows: operations.append('DROP INDEX `' + NAME + '`')
        if columns: operations.append('DROP COLUMN `' + COLUMN + '`')
    else:
        if not columns: operations.append('ADD COLUMN `' + COLUMN + '` INT GENERATED ALWAYS AS (' + EXPRESSION + ') VIRTUAL')
        if not rows: operations.append('ADD INDEX `' + NAME + '` (`tenant_id`, `' + COLUMN + '`)')
    if not operations: return
    with editor.connection.cursor() as cursor:
        cursor.execute('SELECT @@SESSION.lock_wait_timeout, @@SESSION.innodb_ddl_buffer_size, @@SESSION.innodb_ddl_threads')
        previous = cursor.fetchone()
        cursor.execute('SET SESSION lock_wait_timeout = 5')
        cursor.execute('SET SESSION innodb_ddl_buffer_size = 8388608')
        cursor.execute('SET SESSION innodb_ddl_threads = 1')
    try:
        # Combining the virtual column and index forces LOCK=SHARED in MySQL.
        # Separate metadata/index operations keep concurrent reads and writes.
        for operation in operations:
            editor.execute('ALTER TABLE `sales_order` ' + operation + ', ALGORITHM=INPLACE, LOCK=NONE')
    finally:
        with editor.connection.cursor() as cursor:
            for variable, value in zip(['lock_wait_timeout', 'innodb_ddl_buffer_size', 'innodb_ddl_threads'], previous):
                cursor.execute('SET SESSION ' + variable + ' = %s', [value])


def forwards(apps, editor): change(apps, editor)
def backwards(apps, editor): change(apps, editor, True)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('commerce', '0022_order_state_search_indexes_vm')]
    operations = [migrations.SeparateDatabaseAndState(
        database_operations=[migrations.RunPython(forwards, backwards)],
        state_operations=[
            migrations.AddField(model_name='salesorder', name=COLUMN, field=models.GeneratedField(
                expression=HasPlatformPackageIdentifiers('source_details', paths=PATHS), output_field=models.IntegerField(), db_persist=False, null=True)),
            migrations.AddIndex(model_name='salesorder', index=models.Index(fields=['tenant', COLUMN], name=NAME)),
        ],
    )]
