import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

MODULE = pathlib.Path(__file__).parents[1] / "ci/v656_service.py"
spec = importlib.util.spec_from_file_location("v656_service", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def config(root):
    return {"operation_root": str(root), "official_run": 12345, "attempt": 1,
            "source": "s" * 40, "control_sha": "c" * 40, "manifest_sha256": "m" * 64,
            "runtime_program": "/opt/v656_runtime.py", "files": {"/opt/v656_runtime.py": "r" * 64}}


class ServiceTests(unittest.TestCase):
    def setup_case(self, root, action="deploy"):
        c = config(root)
        initial = {"LoadState": "not-found"}
        terminal = {"LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
                    "InvocationID": "i" * 32, "ExecMainCode": "1", "ExecMainStatus": "0",
                    "Result": "success", "MainPID": "0"}
        systemctl = Mock(side_effect=[initial, terminal])
        result = {"state": "complete", "exit_code": 0, "invocation_id": "i" * 32, "stdout": b""}
        runner = Mock(return_value=result)
        receipt = {"status": "RUNTIME_SWITCHED_PENDING_DATA_UI_LEDGER" if action == "deploy" else "PARENT_APPLICATION_RESTORED_NO_REVERSE_MIGRATION",
                   "official_run": 12345, "source": "s" * 40, "control_sha": "c" * 40,
                   "manifest_sha256": "m" * 64}
        return c, systemctl, runner, receipt

    def execute(self, c, action, systemctl, runner, receipt, token=b"secret-token", timeout=6600):
        def mock_write(path, value):
            with open(path, "xb") as f:
                f.write(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
        with patch.object(m, "validate_binding", return_value=pathlib.Path("/opt/v656_runtime.py")), \
             patch.object(m, "_private_root", return_value=pathlib.Path(c["operation_root"])), \
             patch.object(m, "_receipt", return_value=receipt), patch.object(m, "_write_private", side_effect=mock_write):
            return m.execute(c, action, str(m.BINDING), "b" * 64,
                             token if action == "deploy" else None,
                             runner=runner, systemctl=systemctl, timeout=timeout)

    def test_single_use_deploy_exact_command_stdin_and_bound_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d))
            result = self.execute(c, "deploy", show, runner, receipt)
            argv, token, unit, observe = runner.call_args.args
            self.assertEqual(unit, "saas-v656-official-12345-deploy.service")
            self.assertEqual(argv[0:2], ["systemd-run", "--unit=" + unit])
            self.assertIn("--property=KillMode=process", argv)
            self.assertIn("--property=SendSIGKILL=no", argv)
            self.assertEqual(argv[-1], "--registry-token-stdin")
            self.assertEqual(token, b"secret-token")
            self.assertNotIn(b"secret-token", repr(argv).encode())
            self.assertEqual(result["systemd_invocation_id"], "i" * 32)
            intent = json.loads((pathlib.Path(d) / "official-deploy-launch-request.json").read_text())
            self.assertNotIn("secret", json.dumps(intent))

    def test_rollback_has_no_token_and_uses_own_unit(self):
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d), "rollback")
            result = self.execute(c, "rollback", show, runner, receipt)
            argv, token, unit, _ = runner.call_args.args
            self.assertEqual(token, None)
            self.assertEqual(unit, "saas-v656-official-12345-rollback.service")
            self.assertNotIn("--registry-token-stdin", argv)
            self.assertEqual(result["status"], "PARENT_APPLICATION_RESTORED_NO_REVERSE_MIGRATION")

    def test_diagnostic_write_failure_preserves_success_and_unit_reference_cleanup(self):
        for action in ("deploy", "rollback"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                c, show, runner, receipt = self.setup_case(pathlib.Path(d), action)
                ref = Mock()
                runner.return_value["_unit_ref"] = ref
                runner.return_value["stderr"] = b"diagnostic warning"
                def write(path, value):
                    if path.name.endswith("client-diagnostics.json"):
                        raise OSError("diagnostic filesystem unavailable")
                    with path.open("xb") as f:f.write(json.dumps(value).encode())
                with patch.object(m, "validate_binding", return_value=pathlib.Path("/opt/v656_runtime.py")), \
                     patch.object(m, "_private_root", return_value=pathlib.Path(d)), \
                     patch.object(m, "_receipt", return_value=receipt) as read_receipt, \
                     patch.object(m, "_write_private", side_effect=write):
                    result = m.execute(c, action, str(m.BINDING), "b" * 64,
                                       b"token" if action == "deploy" else None,
                                       runner=runner, systemctl=show)
                self.assertEqual(result["status"], receipt["status"])
                read_receipt.assert_called_once()
                ref.close.assert_called_once()
                self.assertTrue((pathlib.Path(d)/f"official-{action}-terminal-observation.json").is_file())

    def test_optional_stderr_seek_or_read_failure_keeps_known_client_result(self):
        for fault in ("seek", "read"):
            with self.subTest(fault=fault):
                stdout, stderr = tempfile.TemporaryFile(), tempfile.TemporaryFile()
                class BadDiagnostic:
                    def __enter__(self):return self
                    def __exit__(self, *args):stderr.close()
                    def fileno(self):return stderr.fileno()
                    def seek(self, offset):
                        if fault == "seek":raise OSError("diagnostic seek unavailable")
                        return stderr.seek(offset)
                    def read(self, limit):raise OSError("diagnostic read unavailable")
                proc = Mock(returncode=0, stdin=io.BytesIO())
                proc.poll.return_value = 0
                reference = Mock()
                with patch.object(m.tempfile, "TemporaryFile", side_effect=[stdout, BadDiagnostic()]), \
                     patch.object(m.subprocess, "Popen", return_value=proc), \
                     patch.object(m, "_UnitReference", return_value=reference):
                    result = m._client(["systemd-run"], b"", "u.service",
                                       lambda _: {"LoadState":"loaded", "InvocationID":"i" * 32})
                self.assertEqual(result["state"], "complete")
                self.assertEqual(result["exit_code"], 0)
                self.assertIsNone(result["stderr"])
                self.assertIs(result["_unit_ref"], reference)
                proc.kill.assert_not_called()
                reference.close()

    def test_existing_unit_fails_closed_without_launch(self):
        with tempfile.TemporaryDirectory() as d:
            c = config(pathlib.Path(d)); show = Mock(return_value={"LoadState": "loaded"}); runner = Mock()
            with patch.object(m, "validate_binding", return_value=pathlib.Path("/opt/v656_runtime.py")), patch.object(m, "_private_root", return_value=pathlib.Path(d)):
                with self.assertRaisesRegex(RuntimeError, "no retry"):
                    m.execute(c, "deploy", str(m.BINDING), "b" * 64, b"token", runner=runner, systemctl=show)
            runner.assert_not_called()

    def test_existing_intent_refuses_a_second_launch(self):
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d))
            intent = pathlib.Path(d) / "official-deploy-launch-request.json"
            intent.write_text("prior intent")
            def exclusive_write(path, value):
                with open(path, "xb") as f:
                    f.write(json.dumps(value).encode())
            with patch.object(m, "validate_binding", return_value=pathlib.Path("/opt/v656_runtime.py")), \
                 patch.object(m, "_private_root", return_value=pathlib.Path(d)), patch.object(m, "_write_private", side_effect=exclusive_write):
                with self.assertRaises(FileExistsError):
                    m.execute(c, "deploy", str(m.BINDING), "b" * 64, b"token", runner=runner, systemctl=show)
            runner.assert_not_called()
            self.assertEqual(intent.read_text(), "prior intent")

    def test_unknown_client_result_is_persisted_without_retry(self):
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d))
            runner.return_value = {"state": "unknown", "invocation_id": "i" * 32}
            with self.assertRaisesRegex(RuntimeError, "no retry"):
                self.execute(c, "deploy", show, runner, receipt, timeout=1)
            terminal = json.loads((pathlib.Path(d) / "official-deploy-terminal-observation.json").read_text())
            self.assertEqual(terminal["status"], "CLIENT_OUTCOME_UNKNOWN")
            self.assertEqual(terminal["invocation_id"], "i" * 32)

    def test_nonzero_and_receipt_identity_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d)); runner.return_value = {"state": "complete", "exit_code": 7, "invocation_id": "i" * 32}
            with self.assertRaisesRegex(RuntimeError, "no retry"):
                self.execute(c, "deploy", show, runner, receipt)
        with tempfile.TemporaryDirectory() as d:
            c, show, runner, receipt = self.setup_case(pathlib.Path(d)); receipt["manifest_sha256"] = "x" * 64
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                self.execute(c, "deploy", show, runner, receipt)

    def test_only_deploy_rollback_and_fixed_flags_contract(self):
        for action in ("ready", "health"):
            with self.assertRaises(ValueError): m.validate_binding(config(pathlib.Path("/tmp")), action, m.BINDING, "b" * 64, None)
        with self.assertRaises(ValueError): m.validate_binding(config(pathlib.Path("/tmp")), "rollback", m.BINDING, "b" * 64, b"secret")

    def test_systemctl_absent_rc4_is_only_accepted_with_not_found(self):
        absent = type("Result", (), {"returncode": 4, "stdout": b"LoadState=not-found\n", "stderr": b""})()
        with patch.object(m.subprocess, "run", return_value=absent):
            self.assertEqual(m._systemctl_show("u.service")["LoadState"], "not-found")
        unknown = type("Result", (), {"returncode": 4, "stdout": b"LoadState=loaded\n", "stderr": b""})()
        with patch.object(m.subprocess, "run", return_value=unknown), self.assertRaises(RuntimeError):
            m._systemctl_show("u.service")

    def test_transient_reference_released_after_success_and_unknown(self):
        class Ref:
            def __init__(self): self.closed = False
            def close(self): self.closed = True
        for state in ("complete", "unknown"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as d:
                c, show, runner, receipt = self.setup_case(pathlib.Path(d)); ref = Ref()
                runner.return_value = {"state": state, "exit_code": 0 if state == "complete" else None,
                                       "invocation_id": "i" * 32, "_unit_ref": ref}
                def write(path, value):
                    with open(path, "xb") as f: f.write(json.dumps(value).encode())
                with patch.object(m, "validate_binding", return_value=pathlib.Path("/opt/v656_runtime.py")), \
                     patch.object(m, "_private_root", return_value=pathlib.Path(d)), \
                     patch.object(m, "_receipt", return_value=receipt), patch.object(m, "_write_private", side_effect=write):
                    if state == "complete":
                        m.execute(c, "deploy", str(m.BINDING), "b" * 64, b"token", runner=runner, systemctl=show)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "no retry"):
                            m.execute(c, "deploy", str(m.BINDING), "b" * 64, b"token", runner=runner, systemctl=show)
                self.assertTrue(ref.closed)

    def test_mismatched_invocation_and_signaled_exit_are_rejected(self):
        for mismatch, code, result in [(True, "1", "success"), (False, "2", "signal")]:
            with self.subTest(mismatch=mismatch, code=code), tempfile.TemporaryDirectory() as d:
                c, show, runner, receipt = self.setup_case(pathlib.Path(d))
                if mismatch:
                    show.side_effect = [{"LoadState": "not-found"}, {"LoadState": "loaded", "ActiveState": "inactive",
                        "InvocationID": "j" * 32, "ExecMainCode": "1", "ExecMainStatus": "0", "Result": "success", "MainPID": "0"}]
                else:
                    terminal = {"LoadState": "loaded", "ActiveState": "inactive", "InvocationID": "i" * 32,
                                "ExecMainCode": code, "ExecMainStatus": "0", "Result": result, "MainPID": "0"}
                    show.side_effect = [{"LoadState": "not-found"}, terminal]
                with self.assertRaisesRegex(RuntimeError, "invocation identity changed|terminal state"):
                    self.execute(c, "deploy", show, runner, receipt)

    def test_bounded_token_writer_stops_when_pipe_never_accepts_more(self):
        written = bytearray()
        def writer(chunk):
            n = min(4, len(chunk)); written.extend(chunk[:n]); return n
        waits = iter([True, False])
        self.assertFalse(m._send_token_bounded(b"0123456789", writer, lambda _: next(waits), timeout=30))
        self.assertEqual(written, b"0123")


if __name__ == "__main__":
    unittest.main()
