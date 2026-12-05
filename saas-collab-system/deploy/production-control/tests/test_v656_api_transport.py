import importlib.util
import base64
import hashlib
import json
import pathlib
import urllib.error
import unittest
from unittest.mock import Mock, patch


SOURCE = pathlib.Path(__file__).parents[1] / "ci/verify_v656_cumulative_source.py"
SPEC = importlib.util.spec_from_file_location("verify656_transport", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ApiTransportTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {"GH_TOKEN": "secret-test-token", "GITHUB_TOKEN": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def opener(self, outcomes):
        opener = Mock()
        opener.open.side_effect = outcomes
        build = patch.object(MODULE.urllib.request, "build_opener", return_value=opener)
        build.start()
        self.addCleanup(build.stop)
        return opener

    def response(self, payload=b'{"ok":true}', status=200):
        response = Mock()
        response.status = status
        response.read.return_value = payload
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_success_uses_stdlib_get_fixed_url_and_bearer_without_gh(self):
        opener = self.opener([self.response()])
        with patch.object(MODULE.time, "sleep") as sleep, patch.object(MODULE.subprocess, "check_output", side_effect=AssertionError("subprocess/gh used")):
            self.assertEqual(MODULE.api("actions/runs/123"), {"ok": True})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/dfcy-team/dfcy/actions/runs/123")
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-test-token")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 45)
        sleep.assert_not_called()

    def test_rejects_external_origin_traversal_and_unapproved_paths_before_open(self):
        opener = self.opener([])
        for path in ("https://evil.test/actions/runs/1", "../actions/runs/1", "actions/runs/1?x=1", "repos/other/actions/runs/1", "actions/runs/1/jobs"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "fixed read-only"):
                MODULE.api(path)
        opener.open.assert_not_called()

    def test_redirects_are_disabled(self):
        opener = self.opener([self.response()])
        MODULE.api("actions/runs/1")
        handler = MODULE.urllib.request.build_opener.call_args.args[0]
        self.assertIsNone(handler.redirect_request(None, None, None, None, None))

    def test_http_401_and_403_fail_without_retry_and_sanitize_token(self):
        for code in (401, 403):
            with self.subTest(code=code):
                error = urllib.error.HTTPError("url", code, "secret-test-token denied", {}, None)
                opener = self.opener([error])
                with patch.object(MODULE.time, "sleep") as sleep:
                    with self.assertRaises(RuntimeError) as caught:
                        MODULE.api("actions/runs/1")
                self.assertEqual(opener.open.call_count, 1)
                sleep.assert_not_called()
                self.assertNotIn("secret-test-token", str(caught.exception))

    def test_transient_http_and_url_errors_retry_with_bounded_backoff(self):
        opener = self.opener([
            urllib.error.HTTPError("url", 502, "bad gateway", {}, None),
            urllib.error.URLError("offline"),
            self.response(),
        ])
        with patch.object(MODULE.time, "sleep") as sleep:
            self.assertEqual(MODULE.api("actions/runs/1"), {"ok": True})
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    def test_http_500_family_retries_at_most_three_attempts(self):
        errors = [urllib.error.HTTPError("url", 503, "unavailable", {}, None) for _ in range(3)]
        opener = self.opener(errors)
        with patch.object(MODULE.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                MODULE.api("actions/runs/1")
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    def test_response_size_and_json_object_are_enforced(self):
        for payload, message in ((b"x" * (16 * 1024 * 1024 + 1), "response bound"), (b"[]", "JSON object")):
            with self.subTest(message=message):
                self.opener([self.response(payload)])
                with patch.object(MODULE.time, "sleep"):
                    with self.assertRaisesRegex(ValueError, message):
                        MODULE.api("actions/runs/1")

    def test_missing_token_fails_before_open(self):
        opener = self.opener([])
        with patch.dict("os.environ", {"GH_TOKEN": "", "GITHUB_TOKEN": ""}):
            with self.assertRaisesRegex(ValueError, "GitHub token"):
                MODULE.api("actions/runs/1")
        opener.open.assert_not_called()

    def test_installed_files_runs_through_exact_commit_and_contents_api_allowlist(self):
        identity = json.loads(MODULE.IDENTITY.read_bytes())
        control = "c" * 40
        paths = identity["server_control_paths"]
        records = [{"sha": control}]
        expected = {}
        for index, rel in enumerate(paths):
            raw = ("verified-v656-file-%d\n" % index).encode()
            expected[rel] = hashlib.sha256(raw).hexdigest()
            blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            records.append({"type": "file", "encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": blob})
        opener = self.opener([self.response(json.dumps(record).encode()) for record in records])
        with patch.object(MODULE.subprocess, "check_output", side_effect=AssertionError("subprocess/gh used")):
            self.assertEqual(MODULE.installed_files(identity, control, MODULE.api), expected)
        self.assertEqual(opener.open.call_count, len(paths) + 1)
        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(requests[0].full_url, "https://api.github.com/repos/dfcy-team/dfcy/commits/" + control)
        self.assertEqual(requests[1].full_url, "https://api.github.com/repos/dfcy-team/dfcy/contents/saas-collab-system/deploy/production-control/" + paths[0] + "?ref=" + control)
        for request in requests:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.get_header("Authorization"), "Bearer secret-test-token")
            self.assertEqual(request.full_url.split("/repos/dfcy-team/dfcy/", 1)[0], "https://api.github.com")

    def test_commit_contents_reject_bad_refs_unlisted_files_and_config_paths_before_transport(self):
        identity = json.loads(MODULE.IDENTITY.read_bytes())
        listed = identity["server_control_paths"][0]
        unlisted = "ci/v656-unlisted.yml"
        config = "ci/v656-secrets.yml"
        paths = (
            "commits/" + "C" * 40,
            "contents/saas-collab-system/deploy/production-control/" + listed + "?ref=" + "g" * 40,
            "contents/saas-collab-system/deploy/production-control/" + unlisted + "?ref=" + "c" * 40,
            "contents/saas-collab-system/deploy/production-control/" + config + "?ref=" + "c" * 40,
            "contents/saas-collab-system/deploy/production-control/ci/../../config.yml?ref=" + "c" * 40,
        )
        opener = self.opener([])
        for path in paths:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "fixed read-only"):
                MODULE.api(path)
        opener.open.assert_not_called()

    def test_installed_files_rejects_commit_response_identity_mismatch(self):
        identity = json.loads(MODULE.IDENTITY.read_bytes())
        control = "c" * 40
        self.opener([self.response(b'{"sha":"' + ("d" * 40).encode() + b'"}')])
        with self.assertRaisesRegex(ValueError, "merged control commit identity"):
            MODULE.installed_files(identity, control, MODULE.api)

    def test_installed_files_rejects_non_base64_content_encoding(self):
        identity = json.loads(MODULE.IDENTITY.read_bytes())
        control = "c" * 40
        self.opener([
            self.response(json.dumps({"sha": control}).encode()),
            self.response(b'{"type":"file","encoding":"utf-8","content":"x","sha":"0000000000000000000000000000000000000000"}'),
        ])
        with self.assertRaisesRegex(ValueError, "merged control blob encoding"):
            MODULE.installed_files(identity, control, MODULE.api)


if __name__ == "__main__":
    unittest.main()
