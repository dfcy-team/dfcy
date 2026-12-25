import importlib.util
import base64
import hashlib
import json
import os
import pathlib
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

MODULE = pathlib.Path(__file__).parents[1] / "ci/v656_images.py"
spec = importlib.util.spec_from_file_location("v656_images", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def proof(config):
    child=json.dumps({'schemaVersion':2,'mediaType':'application/vnd.oci.image.manifest.v1+json','config':{'digest':config,'size':100,'mediaType':'application/vnd.oci.image.config.v1+json'}}).encode()
    digest=lambda b:'sha256:'+hashlib.sha256(b).hexdigest()
    index=json.dumps({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[{'digest':digest(child),'size':len(child),'mediaType':'application/vnd.oci.image.manifest.v1+json','platform':{'os':'linux','architecture':'amd64'}}]}).encode()
    return digest(index),digest(child),{'index_b64':base64.b64encode(index).decode(),'manifest_b64':base64.b64encode(child).decode()}
BID,BCHILD,BPROOF=proof('sha256:'+'1'*64)
FID,FCHILD,FPROOF=proof('sha256:'+'2'*64)
BACK='ghcr.io/example/backend@'+BID
FRONT='ghcr.io/example/frontend@'+FID
REDIS = "ghcr.io/example/redis@sha256:" + "c" * 64


def contract():
    apps = ["backend", "frontend"] + ["worker-%02d" % n for n in range(14)]
    files = ["compose-%02d.yml" % n for n in range(95)] + ["production-inventory-v656.yml", "production-sales-exports-v656.yml", "production-images-v656.json"]
    return {'oci_image_proofs':{'backend':BPROOF,'frontend':FPROOF},'candidate_platform_images':{'backend':BCHILD,'frontend':FCHILD},'candidate_config_images':{'backend':'sha256:'+'1'*64,'frontend':'sha256:'+'2'*64},"app_services": apps, "parent_app_services": apps[:13],
            "candidate_refs": {s: (BACK if s == "backend" else FRONT) for s in apps},
            "candidate_images": {s: (BID if s == "backend" else FID) for s in apps},
            "parent_refs": {s: (BACK if s == "backend" else FRONT) for s in apps[:13]},
            "parent_images": {s: (BID if s == "backend" else FID) for s in apps[:13]},
            "protected_roles": ["db", "redis", "vault", "proxy"],
            "protected_services": ["redis"], "protected_refs": {"db": REDIS, "redis": REDIS,
                                                                    "vault": REDIS, "proxy": REDIS},
            "registry_user": "ci-user", "compose_files": files,
            "parent_compose_files": files[:95]+['production-parent-images-v629.json'], "env_file": "/run/private/v656.env",
            "parent_env_file": "/run/private/parent.env",
            "rendered_services": apps + ["redis"], "parent_rendered_services": apps[:13] + ["redis"]}


class Runner:
    def __init__(self, fail=False, revision=m.SOURCE, repo_digest=None):
        self.calls = []
        self.fail = fail
        self.revision = revision
        self.repo_digest = repo_digest
        self.config_path = None

    def __call__(self, args, input=None, timeout=None, env=None):
        self.calls.append((args, input, timeout, env))
        if env and "DOCKER_CONFIG" in env:
            self.config_path = env["DOCKER_CONFIG"]
        if self.fail:
            raise RuntimeError("mock failure")
        if args[:3] == ["docker", "image", "inspect"]:
            ref = args[-1]
            image_id = BID if ref == BACK else FID
            if '--platform' in args: image_id = BCHILD if ref == BACK else FCHILD
            digest = self.repo_digest or ref
            return json.dumps([{"Id": image_id, "Descriptor":{"digest":image_id}, "Architecture":"amd64", "Os":"linux", "RepoDigests": [digest],
                                "Config": {"Labels": {"org.opencontainers.image.revision": self.revision}}}]).encode()
        if args[-3:] == ["config", "--format", "json"]:
            c = self.contract
            return json.dumps({"services": {s: {"image": (c["candidate_refs"].get(s) or c["protected_refs"].get(s) or FRONT), "platform":"linux/amd64"}
                                                   for s in c["rendered_services"]}}).encode()
        return b"{}"


class ImageTests(unittest.TestCase):
    def test_pull_distinguishes_pinned_refs_from_local_ids(self):
        c = contract(); runner = Runner()
        with patch.object(m.os, "geteuid", create=True, return_value=0), patch.object(m.os, "stat", return_value=SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)):
            result = m.pull_and_verify(c, b"test-token", runner)
        self.assertEqual(set(result["candidate_refs"]), {BACK, FRONT})
        self.assertEqual(set(result["candidate_image_ids"]), {BID, FID})
        self.assertEqual(sum(x[0][:2] == ["docker", "pull"] for x in runner.calls), 2)
        login = runner.calls[0]
        self.assertEqual(login[1], b"test-token")
        self.assertFalse(pathlib.Path(runner.config_path).exists())

    def test_wrong_revision_and_repo_digest_rejected_and_credentials_removed(self):
        for runner in [Runner(revision="wrong"), Runner(repo_digest="ghcr.io/elsewhere/backend@sha256:" + "d" * 64), Runner(fail=True)]:
            with self.subTest(runner=runner), patch.object(m.os, "geteuid", create=True, return_value=0), patch.object(m.os, "stat", return_value=SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)), self.assertRaises((ValueError, RuntimeError)):
                m.pull_and_verify(contract(), b"test-token", runner)
            if runner.config_path:
                self.assertFalse(pathlib.Path(runner.config_path).exists())

    def test_mutable_ref_and_wrong_local_id_rejected(self):
        c = contract(); c["candidate_refs"]["backend"] = "ghcr.io/example/backend:latest"
        with patch.object(m.os, "geteuid", create=True, return_value=0), patch.object(m.os, "stat", return_value=SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)), self.assertRaises(ValueError): m.pull_and_verify(c, b"token", Runner())
        c = contract(); c["candidate_images"]["backend"] = "sha256:" + "9" * 64; runner = Runner()
        with patch.object(m.os, "geteuid", create=True, return_value=0), patch.object(m.os, "stat", return_value=SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)), self.assertRaises(ValueError):
            m.pull_and_verify(c, b"token", runner)

    def test_rendered_compose_exact_images_and_service_allowlist(self):
        c = contract(); runner = Runner(); runner.contract = c
        argv = ["docker", "compose", "--env-file", c["env_file"]]
        for f in c["compose_files"]: argv += ["-f", f]
        result = m.verify_rendered(c, argv, runner)
        self.assertEqual(result["rendered_services"], sorted(c["rendered_services"]))
        self.assertEqual(runner.calls[0][0][-3:], ["config", "--format", "json"])

    def test_wrong_rendered_image_or_service_rejected(self):
        c = contract(); runner = Runner(); runner.contract = c
        argv = ["docker", "compose", "--env-file", c["env_file"]]
        for f in c["compose_files"]: argv += ["-f", f]
        original = runner
        bad = Runner(); bad.contract = c
        def wrong_image(args, **kwargs):
            obj = json.loads(original(args, **kwargs)); obj["services"]["backend"]["image"] = "backend:latest"; return json.dumps(obj).encode()
        with self.assertRaises(ValueError): m.verify_rendered(c, argv, wrong_image)
        def extra_service(args, **kwargs):
            obj = json.loads(original(args, **kwargs)); obj["services"]["rogue"] = {"image": BACK}; return json.dumps(obj).encode()
        with self.assertRaises(ValueError): m.verify_rendered(c, argv, extra_service)


if __name__ == "__main__":
    unittest.main()
