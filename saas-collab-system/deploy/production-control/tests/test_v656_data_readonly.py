import ast
import decimal
import hashlib
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

MODULE = pathlib.Path(__file__).parents[1] / "ci/v656_data_readonly.py"
spec = importlib.util.spec_from_file_location("v656_data_readonly", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
DB = "production_database"
DB_HASH = hashlib.sha256(DB.encode()).hexdigest()


class DataReadonlyTests(unittest.TestCase):
    def test_embedded_core_hashes_and_snapshot_canonical_functions_unchanged(self):
        snap_raw = m._core(m.SNAPSHOT_B85, m.SNAPSHOT_SHA256)
        cmp_raw = m._core(m.COMPARE_B85, m.COMPARE_SHA256)
        self.assertEqual(hashlib.sha256(snap_raw).hexdigest(), "50042e7a7d9b77cba198341cb573bae951809b3c4056f0cb558fe7f980faeb56")
        self.assertEqual(hashlib.sha256(cmp_raw).hexdigest(), "de4d6a6ad06b90f77c9fd2bc22af923701370a0b8b23d16bf839557d7183522e")
        original = ast.parse(snap_raw)
        transformed = m.adapt_snapshot_tree(snap_raw)
        # These canonical/data-hash semantics must remain structurally byte-for-byte equivalent AST.
        before = {n.name: ast.dump(n, include_attributes=False) for n in original.body if isinstance(n, ast.FunctionDef)}
        after = {n.name: ast.dump(n, include_attributes=False) for n in transformed.body if isinstance(n, ast.FunctionDef)}
        for name in ("norm", "canonical", "digest", "row_hash", "stream_hash"):
            self.assertEqual(before[name], after[name])
        with patch.object(m, "SNAPSHOT_B85", "tampered"):
            with self.assertRaises(Exception): m._core(m.SNAPSHOT_B85, m.SNAPSHOT_SHA256)

    def test_database_hash_rejects_wrong_identity(self):
        with self.assertRaises(ValueError):
            m.normalize_production_snapshots({"database": "wrong"}, {"database": "wrong"}, DB_HASH)

    def test_only_database_and_fk_schema_qualifier_are_normalized(self):
        b = {"database": DB, "schema": {"foreign_key_rules": [["t", "fk", "r", DB, "NO ACTION", "NO ACTION"]]},
             "business": {"value": "untouched"}}
        a = json.loads(json.dumps(b))
        x, y = m.normalize_production_snapshots(b, a, DB_HASH)
        self.assertEqual(x["database"], "rehearsal")
        self.assertEqual(x["schema"]["foreign_key_rules"][0][3], "rehearsal")
        self.assertEqual(x["business"], b["business"])
        self.assertEqual(b["database"], DB)

    def test_snapshot_uses_django_connection_readonly_and_closes_on_error(self):
        class Cursor:
            def __init__(self): self.sql = []
            def execute(self, sql):
                self.sql.append(sql)
                if sql == "SELECT DATABASE()": raise RuntimeError("mock stop")
            def close(self): pass
        class Connection:
            def __init__(self): self.c = Cursor(); self.did_rollback = False; self.did_close = False
            def cursor(self, *args): return self.c
            def rollback(self): self.did_rollback = True
            def close(self): self.did_close = True
        raw = Connection()
        configured = types.SimpleNamespace(connection=raw, settings_dict={"NAME": DB}, ensure_connection=lambda: None)
        django = types.ModuleType("django"); django_db = types.ModuleType("django.db"); django_db.connection = configured
        mysql = types.ModuleType("MySQLdb"); mysql.__path__ = []
        cursors = types.ModuleType("MySQLdb.cursors"); cursors.SSCursor = object
        mysql.cursors = cursors
        with patch.dict(sys.modules, {"django": django, "django.db": django_db, "MySQLdb": mysql, "MySQLdb.cursors": cursors}), patch.dict("os.environ", {"V656_EXPECTED_DATABASE_NAME_SHA256": DB_HASH}):
            ns = {"__name__": "v656_adapted_snapshot"}
            exec(m.adapt_snapshot(m._core(m.SNAPSHOT_B85, m.SNAPSHOT_SHA256)), ns, ns)
            with self.assertRaisesRegex(RuntimeError, "mock stop"):
                ns["snapshot"]()
        self.assertIn("SET SESSION TRANSACTION READ ONLY", raw.c.sql)
        self.assertIn("START TRANSACTION WITH CONSISTENT SNAPSHOT", raw.c.sql)
        self.assertTrue(raw.did_rollback)
        self.assertTrue(raw.did_close)

    def test_cli_forwards_snapshot_projection_and_probe_contract(self):
        with patch.object(m, "run_snapshot") as run:
            with patch.object(sys, "argv", ["adapter", "snapshot", "--output", "/tmp/out", "--projection-before", "/tmp/before", "--column-probes", "/tmp/probes"]):
                m.main()
            run.assert_called_once_with(["--output", "/tmp/out", "--projection-before", "/tmp/before", "--column-probes", "/tmp/probes"])


if __name__ == "__main__":
    unittest.main()
