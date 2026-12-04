import importlib
from types import SimpleNamespace
import pytest

migration = importlib.import_module('apps.commerce.migrations.0022_order_state_search_indexes_vm')


class Cursor:
    def __init__(self, editor): self.editor = editor
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, sql, params=None):
        self.editor.queries.append((sql, params))
        self.rows = self.editor.rows.get(params[0], []) if sql.startswith('SHOW INDEX') else []
    def fetchall(self): return self.rows
    def fetchone(self): return (45, 1048576, 4)


class Editor:
    def __init__(self, rows=None, fail=False):
        self.rows = rows or {}; self.fail = fail; self.ddl = []; self.queries = []
        self.connection = SimpleNamespace(vendor='mysql', cursor=lambda: Cursor(self))
    def quote_name(self, name): return '`' + name + '`'
    def execute(self, sql):
        self.ddl.append(sql)
        if self.fail: raise RuntimeError('synthetic failure')


class Apps:
    def get_model(self, app, name):
        return SimpleNamespace(_meta=SimpleNamespace(db_table={'SalesOrder':'sales_order','SalesOrderItem':'sales_order_item'}[name],
            get_field=lambda f: SimpleNamespace(column={'tenant':'tenant_id','sales_order':'sales_order_id'}.get(f, f))))


def existing_rows():
    return {name: [[None, 1, name, i, {'tenant':'tenant_id','sales_order':'sales_order_id'}.get(field,field), 'A', 0, None, None, '', 'BTREE', '', '', 'YES', None]
                   for i, field in enumerate(fields, 1)] for _, name, fields in migration.INDEXES}


def test_online_indexes_are_bounded_and_session_settings_restored():
    editor = Editor(); migration.forwards(Apps(), editor)
    assert len(editor.ddl) == 2
    assert all(sql.endswith('ALGORITHM=INPLACE, LOCK=NONE') for sql in editor.ddl)
    assert ('SET SESSION innodb_ddl_threads = 1', None) in editor.queries
    assert ('SET SESSION innodb_ddl_buffer_size = 8388608', None) in editor.queries
    assert editor.queries[-3:] == [('SET SESSION '+name+' = %s', [value]) for name,value in
                                 [('lock_wait_timeout',45),('innodb_ddl_buffer_size',1048576),('innodb_ddl_threads',4)]]


def test_online_failure_restores_settings_without_locking_fallback():
    editor = Editor(fail=True)
    with pytest.raises(RuntimeError, match='synthetic failure'): migration.forwards(Apps(),editor)
    assert len(editor.ddl) == 1
    assert editor.queries[-1] == ('SET SESSION innodb_ddl_threads = %s', [4])


def test_exact_existing_indexes_are_accepted_and_drift_fails_before_any_ddl():
    rows = existing_rows(); editor = Editor(rows); migration.forwards(Apps(),editor)
    assert editor.ddl == []
    rows['idx_sales_sku_order'][0][4] = 'wrong_column'
    rows.pop('idx_sales_raw_state_time')
    editor = Editor(rows)
    with pytest.raises(RuntimeError, match='DEFINITION_DRIFT'): migration.forwards(Apps(),editor)
    assert editor.ddl == []


def test_package_presence_index_is_online_and_preserves_json_path_case():
    package = importlib.import_module('apps.commerce.migrations.0023_order_package_presence_index_vm')
    editor = Editor(); package.forwards(Apps(), editor)
    assert len(editor.ddl) == 2 and all(sql.endswith('ALGORITHM=INPLACE, LOCK=NONE') for sql in editor.ddl)
    assert editor.queries[-1] == ('SET SESSION innodb_ddl_threads = %s', [4])
    assert package.normalize(package.EXPRESSION.replace('JSON_CONTAINS_PATH', 'json_contains_path')) == package.normalize(package.EXPRESSION)
    assert package.normalize(package.EXPRESSION.replace("'", "\\'")) == package.normalize(package.EXPRESSION)
    assert package.normalize(package.EXPRESSION.replace('tracking_number', 'TRACKING_NUMBER')) != package.normalize(package.EXPRESSION)
