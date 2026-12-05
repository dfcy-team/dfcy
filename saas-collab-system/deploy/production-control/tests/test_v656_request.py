import importlib.util
import pathlib
import unittest
from unittest.mock import Mock, patch

MODULE = pathlib.Path(__file__).parents[1] / "ci/v656_request.py"
spec = importlib.util.spec_from_file_location("v656_request", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

GOOD = ["deploy-v656", "--run-id=123", "--attempt=1", "--control-sha=" + "a" * 40,
        "--manifest-sha256=" + "b" * 64, "--binding-sha256=" + "c" * 64]
BINDING = {"official_run": 123, "control_sha": "a" * 40, "manifest_sha256": "b" * 64}


class RequestTests(unittest.TestCase):
    def test_exact_request_routes_to_runtime(self):
        action, values = m.parse_request(GOOD)
        runtime = Mock()
        service = Mock()
        runtime.load.return_value = BINDING
        with patch.object(m, "read_binding", return_value=BINDING):
            m.execute(action, values, runtime, token=b'test-token', service=service)
        runtime.load.assert_called_once_with(str(m.BINDING), "c" * 64)
        runtime.execute.assert_not_called()
        service.execute.assert_called_once_with(BINDING,'deploy',str(m.BINDING),'c'*64,b'test-token')

    def test_arbitrary_path_and_unknown_flag_rejected(self):
        for bad in [GOOD + ["--binding=/tmp/elsewhere"], [*GOOD[:-1], "--unknown=x"]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.parse_request(bad)

    def test_duplicate_flag_rejected(self):
        with self.assertRaises(ValueError):
            m.parse_request(GOOD + ["--run-id=123"])

    def test_run_control_and_manifest_mismatch_rejected(self):
        _, values = m.parse_request(GOOD)
        for field, value in [("official_run", 124), ("control_sha", "d" * 40), ("manifest_sha256", "e" * 64)]:
            bad = dict(BINDING, **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                m.validate_binding(bad, values)

    def test_action_map_is_version_specific(self):
        for command, expected in [("ready-v656", "ready"), ("deploy-v656", "deploy"),
                                  ("health-v656", "health"), ("rollback-v656", "rollback")]:
            request = [command, *GOOD[1:]]
            self.assertEqual(m.parse_request(request)[0], expected)
        for old in ["deploy", "deploy-v629", "check"]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                m.parse_request([old, *GOOD[1:]])

    def test_registry_stdin_option_refused(self):
        with self.assertRaises(ValueError):
            m.parse_request(GOOD + ["--registry-token-stdin"])

    def test_binding_query_has_only_four_identity_flags(self):
        query=['binding-v656',*GOOD[1:-1]]
        action,values=m.parse_request(query)
        self.assertEqual(action,'binding');self.assertNotIn('binding-sha256',values)
        with self.assertRaises(ValueError):m.parse_request(query+[GOOD[-1]])


if __name__ == "__main__":
    unittest.main()
