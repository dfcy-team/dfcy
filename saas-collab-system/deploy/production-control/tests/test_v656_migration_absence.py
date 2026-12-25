import importlib.util
import base64
import hashlib
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

if sys.platform == "win32":
    sys.modules.setdefault("fcntl", types.SimpleNamespace())
path = pathlib.Path(__file__).parents[1] / "ci/v656_runtime.py"
spec = importlib.util.spec_from_file_location("v656_runtime_absence", path)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class MigrationAbsenceTests(unittest.TestCase):
    def invoke(self, stderr, stdout=b"[]", rc=1, name="saas-v656-migrate-47803910894", run=47803910894):
        result = types.SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)
        with patch.object(runtime.subprocess, "run", return_value=result) as mocked:
            accepted = runtime.confirm_migration_absent({"migration_container": name, "official_run": run})
            mocked.assert_called_once_with(["docker", "inspect", name], capture_output=True, timeout=30)
            return accepted

    def test_docker29_case_variant_is_accepted(self):
        for error in (b"error: no such object: saas-v656-migrate-47803910894\n", b"Error: No such object: saas-v656-migrate-47803910894\n"):
            with self.subTest(error=error):self.assertTrue(self.invoke(error))

    def test_known_alternate_form_is_accepted(self):
        self.assertTrue(self.invoke(b"Error response from daemon: No such container: saas-v656-migrate-47803910894"))

    def test_unknown_conditions_fail_closed(self):
        for stderr, stdout, rc, name in [
            (b"permission denied", b"[]", 1, "saas-v656-migrate-47803910894"),
            (b"daemon unavailable", b"[]", 1, "saas-v656-migrate-47803910894"),
            (b"error: no such object: other", b"[]", 1, "saas-v656-migrate-47803910894"),
            (b"error: no such object: saas-v656-migrate-47803910894", b"{}", 1, "saas-v656-migrate-47803910894"),
            (b"error: no such object: saas-v656-migrate-47803910894", b"[]", 0, "saas-v656-migrate-47803910894"),
            (b"error: no such object: saas-v656-migrate-47803910894", b"[]", 1, "saas-v656-migrate-999"),
            (b"", b"[]", 1, "saas-v656-migrate-47803910894"),
            (b"error: no such object: saas-v656-migrate-47803910894", b"[]", 2, "saas-v656-migrate-47803910894"),
            (b"error: no such object: saas-v656-migrate-47803910894\xff", b"[]", 1, "saas-v656-migrate-47803910894"),
        ]:
            with self.subTest(stderr=stderr, stdout=stdout, rc=rc, name=name), self.assertRaises(RuntimeError):
                self.invoke(stderr, stdout, rc, name)


spec_service = importlib.util.spec_from_file_location("v656_service_diagnostics", path.with_name("v656_service.py"))
service = importlib.util.module_from_spec(spec_service)
spec_service.loader.exec_module(service)


class PrivateDiagnosticTests(unittest.TestCase):
    def test_redacts_before_clipping_and_retains_original_hash_and_length(self):
        secret = b"distinct-registry-token-123456789"
        raw = b"prefix" + secret + b"x" * (256 * 1024 - 8)
        result = service._stderr_diagnostics(raw, secret)
        tail = base64.b64decode(result["stderr_tail_b64"], validate=True)
        self.assertLessEqual(len(tail), 256 * 1024)
        self.assertNotIn(secret, tail)
        self.assertNotIn(secret[-8:], tail)
        self.assertTrue(result["stderr_redacted"])
        self.assertEqual(result["stderr_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["stderr_bytes"], len(raw))

    def test_empty_stream_is_valid(self):
        result = service._stderr_diagnostics(b"")
        self.assertEqual(result["stderr_bytes"], 0)
        self.assertEqual(result["stderr_tail_b64"], "")
        self.assertFalse(result["stderr_redacted"])

    def test_oversized_or_nonbytes_stream_is_refused(self):
        for value in ("not bytes", b"x" * (service.MAX_STDERR + 1)):
            with self.assertRaises(RuntimeError):service._stderr_diagnostics(value)


if __name__ == "__main__":
    unittest.main()
