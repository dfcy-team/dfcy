import importlib.util
import pathlib
import os,json,hashlib,stat,tempfile,types,sys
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

    @unittest.skipUnless(os.name=='posix'and os.geteuid()==0,'Linux root private-file semantics')
    def test_trusted_operator_ancestor_allowed_but_control_owner_must_be_root(self):
        with tempfile.TemporaryDirectory()as td:
            outer=pathlib.Path(td);control=outer/'control';private=control/'v656';private.mkdir(parents=True,mode=0o700)
            binding=private/'runtime-binding.json';raw=json.dumps(BINDING).encode();binding.write_bytes(raw);binding.chmod(0o600)
            original=os.lstat
            def info(path,*a,**kw):
                p=pathlib.Path(path);s=original(path,*a,**kw)
                if p==outer:return types.SimpleNamespace(st_mode=stat.S_IFDIR|0o750,st_uid=1000)
                if p==outer.parent:return types.SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0)
                return s
            fakepwd=types.SimpleNamespace(getpwnam=lambda name:types.SimpleNamespace(pw_uid=1000))
            with patch.object(m,'BINDING',binding),patch.object(m,'CONTROL',control),patch.object(m.os,'lstat',side_effect=info),patch.object(m.subprocess,'run',return_value=types.SimpleNamespace(returncode=1)),patch.dict(sys.modules,{'pwd':fakepwd}):
                self.assertEqual(m.read_binding(binding,hashlib.sha256(raw).hexdigest()),BINDING)
                def untrusted(path,*a,**kw):
                    if pathlib.Path(path)==control:return types.SimpleNamespace(st_mode=stat.S_IFDIR|0o750,st_uid=1000)
                    return info(path,*a,**kw)
                with patch.object(m.os,'lstat',side_effect=untrusted):
                    with self.assertRaisesRegex(ValueError,'directory ownership'):m.read_binding(binding,hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    unittest.main()
