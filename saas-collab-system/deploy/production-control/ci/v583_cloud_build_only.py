"""Exact V583 cloud artifact identity. Never deploys or accesses production."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import time
import urllib.error
import urllib.request
import zipfile

IDENTITY = Path(__file__).with_name("v583-cloud-build-only-identity.json")
REPOSITORY = "dfcy-team/dfcy"
INTEGRATION_BASE = "933f2ef30f20d94c40806bfcb7a0dabcc880a7bf"
CLOUD_BASELINE_SHA = "2a4c379dd1edd96ee86fb6ad0ebc2d903435948f7093443d2c8ed6bcdd6b95dc"
REDIS = "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
SHA = re.compile(r"^[0-9a-f]{40}$")
HASH = re.compile(r"^[0-9a-f]{64}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
WORKFLOW = ".github/workflows/v583-cloud-artifacts-build-only.yml"
PHASES = {
    "phase2-ci.yml": ["Repository safety and file guard", "Django and pytest",
        "Frontend build observation gate", "Docker Compose configuration",
        "RPA samples and required documents"],
    "phase3-ci.yml": ["Repository safety and forbidden file guard",
        "Phase 3 Django, data quality, and pytest", "Frontend build without dependency lifecycle scripts",
        "Docker Compose placeholder configuration", "RPA samples and Phase 3 documents"],
}

def require(ok, message):
    if not ok:
        raise ValueError(message)

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

def digest(body):
    return hashlib.sha256(body).hexdigest()

def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], encoding="utf-8").strip()

def load_identity(path=IDENTITY):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    require(data.get("status") == data.get("source_approval") == "approved", "identity pending; build refused")
    require(data.get("schema_version") == 1 and data.get("source_pr") == 670, "identity schema/source PR drift")
    require(data.get("integration_base_933") == INTEGRATION_BASE, "integration base drift")
    for key in ("source_sha", "source_tree", "controller_base"):
        require(SHA.fullmatch(data.get(key, "") or ""), "missing frozen " + key)
    for key in ("source_material_sha256", "migration_sha256", "release_notes_sha256",
                "cloud_history_sha256", "source_pr_files_sha256", "cloud_baseline_receipt_sha256"):
        require(HASH.fullmatch(data.get(key, "") or ""), "missing frozen " + key)
    require(data.get("source_ref") == "release/v583-cloud-integrated-20261129", "source branch drift")
    require(type(data.get("source_pr_files_count")) is int and data["source_pr_files_count"] > 0, "PR file count missing")
    require(data.get("strict_ci_checks") == PHASES, "exact ten job names required")
    runs = data.get("strict_ci_runs", {})
    require(set(runs) == set(PHASES) and all(type(v) is int and v > 0 for v in runs.values())
            and len(set(runs.values())) == 2, "two distinct frozen CI runs required")
    require(data.get("migration_files") == 587 and data.get("release_version") == "2.44.583"
            and data.get("redis_image") == REDIS, "migration/version/Redis drift")
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", data.get("release_date", "")), "release date missing")
    require(type(data.get("cloud_history_count")) is int and data["cloud_history_count"] >= 80, "cloud history identity missing")
    require(data.get("production_cutover_authorized") is False
            and data.get("source_pr_do_not_merge") is True, "build cannot authorize deployment/source merge")
    require(data.get("exchange_menu_inactive") is True, "cloud inactive menu policy must be frozen")
    chain = data.get("source_parent_chain")
    require(isinstance(chain, list) and chain, "complete source parent chain required")
    current = data["source_sha"]
    for edge in chain:
        require(isinstance(edge, list) and len(edge) == 2 and edge[0] == current
                and all(isinstance(x, str) and SHA.fullmatch(x) for x in edge), "disconnected parent chain")
        current = edge[1]
    require(current == INTEGRATION_BASE, "parent chain must terminate at fixed integration base")
    return data

def fingerprint_source(root):
    records = []
    for raw in sorted(x for x in subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"]).split(b"\0") if x):
        rel = raw.decode()
        path = root / rel
        require(path.is_file() and not path.is_symlink(), "source path absent or symlink")
        if rel == "saas-collab-system/frontend/src/data/releaseNotes.json":
            continue
        body = path.read_bytes()
        try:
            body.decode("utf-8")
            if b"\0" not in body:
                body = body.replace(b"\r\n", b"\n")
        except UnicodeDecodeError:
            pass
        records.append(raw + b"\0" + digest(body).encode() + b"\n")
    return digest(b"".join(records))

def verify_source(root, identity):
    root = Path(root).resolve()
    require(git(root, "rev-parse", "HEAD") == identity["source_sha"], "source SHA drift")
    require(git(root, "rev-parse", "HEAD^{tree}") == identity["source_tree"], "source tree drift")
    current = identity["source_sha"]
    require(identity["integration_base_933"] == INTEGRATION_BASE, "fixed integration base drift")
    for child, parent in identity["source_parent_chain"]:
        require(child == current and git(root, "rev-list", "--parents", "-n", "1", child).split()
                == [child, parent], "source parent edge drift")
        current = parent
    require(current == INTEGRATION_BASE, "source chain incomplete")
    require(not git(root, "status", "--porcelain", "--untracked-files=normal"), "source checkout dirty")
    require(fingerprint_source(root) == identity["source_material_sha256"], "source material drift")
    backend = root / "saas-collab-system/backend"
    paths = sorted(backend.glob("apps/*/migrations/*.py"))
    h = hashlib.sha256()
    for path in paths:
        require(not path.is_symlink(), "migration symlink")
        h.update(path.relative_to(backend).as_posix().encode())
        h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    require(len(paths) == identity["migration_files"] == 587 and h.hexdigest()
            == identity["migration_sha256"], "actual migration tree drift")
    notes_path = root / "saas-collab-system/frontend/src/data/releaseNotes.json"
    notes_blob = subprocess.check_output(["git", "-C", str(root), "show",
        identity["source_sha"] + ":saas-collab-system/frontend/src/data/releaseNotes.json"])
    require(b"\r\n" not in notes_blob and digest(notes_blob) == identity["release_notes_sha256"]
            and notes_path.read_bytes().replace(b"\r\n", b"\n") == notes_blob,
            "notes Git/LF byte drift")
    notes = json.loads(notes_path.read_text(encoding="utf-8"))
    require(len(notes) == identity["cloud_history_count"] + 1
            and notes[0]["version"] == "2.44.583" and notes[0]["date"] == identity["release_date"],
            "release notes version/date/count drift")
    require(digest(canonical(notes[1:])) == identity["cloud_history_sha256"], "cloud history altered")
    verify_cloud_menu_policy(backend)
    return True

def verify_cloud_menu_policy(backend):
    registry = json.loads((Path(backend) / "apps/permissions/menu_registry.json").read_text(encoding="utf-8"))
    manifest = json.loads((Path(backend) / "apps/permissions/permission_manifest.json").read_text(encoding="utf-8"))
    surface = json.loads((Path(backend) / "apps/permissions/frontend_permission_surface.json").read_text(encoding="utf-8"))
    code = "menu.sales_management.sales_pre_shipment_adjustments.view"
    menus = [r for r in registry["menus"] if r["code"] == code]
    definitions = [r for r in manifest["permissions"] if r["code"] == code]
    require(len(menus) == len(definitions) == 1
        and menus[0]["metadata"].get("status") == "inactive"
        and menus[0]["metadata"].get("registry_status") == "inactive"
        and definitions[0].get("lifecycle") == "inactive", "cloud exchange entry must stay inactive")
    warehouse = [r for r in registry["menus"] if r["code"] == "menu.sales_management.warehouse_details.view"]
    require(len(warehouse) == 1 and warehouse[0]["name"] == "仓库库存明细查询", "cloud warehouse query label drift")
    require(surface["catalog_hash"] == manifest["catalog_hash"], "frontend/backend catalog hash drift")

def verify_cloud_baseline(identity, path=None):
    """Verify frozen read-only evidence, not claim a fresh production probe."""
    path = Path(path) if path is not None else IDENTITY.with_name("v583-cloud-baseline-receipt.json")
    require(path.is_file() and not path.is_symlink(), "frozen cloud baseline evidence missing")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    # The original exclusive receipt has no terminal LF. Git text adds one.
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    require(identity.get("cloud_baseline_receipt_sha256") == CLOUD_BASELINE_SHA
            == digest(raw), "cloud baseline original bytes/hash drift")
    value = json.loads(raw)
    require(set(value) == {"migration_nodes", "source_file_sha256", "cwd", "writes"}
            and type(value["writes"]) is int and value["writes"] == 0 and value["cwd"] == "/app",
            "cloud baseline evidence scope drift")
    nodes, files = value["migration_nodes"], value["source_file_sha256"]
    require(len(nodes) == 566 and len({tuple(n) for n in nodes}) == 566
            and len(files) == 1614 and all(HASH.fullmatch(h) for h in files.values()),
            "cloud baseline inventory drift")
    return {"original_receipt_sha256": CLOUD_BASELINE_SHA, "migration_records": 566,
            "python_files": 1614, "production_probe_performed_by_build": False}

def api(path):
    token = os.environ.get("GH_TOKEN")
    if not token:
        return json.loads(subprocess.check_output(
            ["gh", "api", "--hostname", "github.com", "repos/" + REPOSITORY + "/" + path], encoding="utf-8"))
    req = urllib.request.Request("https://api.github.com/repos/" + REPOSITORY + "/" + path,
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)

def verify_pr_files(identity, pr, fetch=api):
    require(pr.get("state") == "open" and pr.get("draft") is True
            and not pr.get("merged") and pr.get("merged_at") is None, "source PR must remain draft/unmerged")
    require(pr.get("head", {}).get("sha") == identity["source_sha"]
            and pr["head"].get("ref") == identity["source_ref"]
            and pr["head"].get("repo", {}).get("full_name") == REPOSITORY
            and pr.get("base", {}).get("ref") == "main", "source PR identity drift")
    rows = []
    for page in range(1, 33):
        chunk = fetch(f"pulls/670/files?per_page=100&page={page}")
        require(isinstance(chunk, list), "invalid PR file page")
        rows.extend(chunk)
        if len(chunk) < 100:
            break
    else:
        raise ValueError("PR files pagination overflow")
    require(len(rows) == pr.get("changed_files") == identity["source_pr_files_count"], "incomplete PR file evidence")
    records = sorted([{"filename": r["filename"], "status": r["status"], "sha": r["sha"],
        "previous_filename": r.get("previous_filename")} for r in rows], key=lambda r: r["filename"])
    require(len({r["filename"] for r in records}) == len(records), "duplicate PR file")
    require(digest(canonical(records)) == identity["source_pr_files_sha256"], "source PR patch drift")
    return records

def verify_ci(identity, fetch=api):
    for workflow, run_id in identity["strict_ci_runs"].items():
        run = fetch(f"actions/runs/{run_id}")
        data = fetch(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100")
        jobs = data.get("jobs", [])
        require(run.get("id") == run_id and run.get("head_sha") == identity["source_sha"]
                and run.get("path") == ".github/workflows/" + workflow
                and run.get("head_branch") == identity["source_ref"]
                and run.get("event") == "workflow_dispatch" and run.get("run_attempt") == 1
                and run.get("status") == "completed" and run.get("conclusion") == "success",
                "strict run identity/status drift")
        require(data.get("total_count") == len(jobs) == 5
                and sorted(j.get("name", "") for j in jobs) == sorted(PHASES[workflow])
                and all(j.get("status") == "completed" and j.get("conclusion") == "success" for j in jobs),
                "strict named CI checks incomplete or failed")

def verify_github_admission(identity, control_sha, run_id, fetch=api):
    require(SHA.fullmatch(control_sha or ""), "exact controller required")
    branch = fetch("branches/main")
    require(branch.get("protected") is True and branch.get("commit", {}).get("sha") == control_sha,
            "protected main/control drift")
    dispatches = fetch("actions/workflows/v583-cloud-artifacts-build-only.yml/runs?event=workflow_dispatch&head_sha="
                      + control_sha + "&per_page=100")
    runs = dispatches.get("workflow_runs", [])
    require(dispatches.get("total_count") == len(runs) == 1, "single build dispatch required; do not retry")
    run = runs[0]
    require(str(run.get("id")) == str(run_id) and run.get("head_sha") == control_sha
            and run.get("head_branch") == "main" and run.get("path") == WORKFLOW
            and run.get("event") == "workflow_dispatch" and run.get("run_attempt") == 1,
            "build run identity drift")
    verify_pr_files(identity, fetch("pulls/670"), fetch)
    verify_ci(identity, fetch)
    return run

def approval_snapshot(control_sha, source_sha, run_id, fetch=api):
    name = "v583-cloud-build-approval/" + control_sha
    ref = fetch("git/ref/tags/" + name)
    require(ref.get("ref") == "refs/tags/" + name and ref.get("object", {}).get("type") == "tag",
            "annotated run approval required")
    tag_sha = ref["object"].get("sha")
    require(SHA.fullmatch(tag_sha or ""), "invalid approval object")
    tag = fetch("git/tags/" + tag_sha)
    require(tag.get("tag") == name and tag.get("object", {}).get("sha") == control_sha
            and tag["object"].get("type") == "commit", "approval target drift")
    expected = {"scope": "V583_BUILD_ARTIFACTS_ONLY", "source_sha": source_sha, "control_sha": control_sha,
                "run_id": int(run_id), "attempt": 1, "production_cutover_authorized": False}
    require(canonical(json.loads(tag.get("message", ""))) == canonical(expected), "run approval payload drift")
    return tag_sha

def wait_approval(identity, control_sha, run_id, seconds, fetch=api, sleep=time.sleep):
    require(type(seconds) is int and 0 <= seconds <= 600, "approval wait must be bounded")
    deadline = time.monotonic() + seconds
    while True:
        try:
            return approval_snapshot(control_sha, identity["source_sha"], run_id, fetch)
        except urllib.error.HTTPError as exc:
            if exc.code != 404 or time.monotonic() >= deadline:
                raise
        if time.monotonic() >= deadline:
            raise ValueError("approval absent; HOLD, do not retry build")
        sleep(min(5, max(0, deadline - time.monotonic())))

def runtime(identity, source_root, control_root):
    require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "main-only attempt1 required")
    sha = os.environ.get("APPROVED_CONTROL_SHA", "")
    require(SHA.fullmatch(sha) and sha == os.environ.get("OWNER_APPROVED_CONTROL_SHA")
            == os.environ.get("GITHUB_SHA") == git(control_root, "rev-parse", "HEAD"),
            "independent approved control identities differ")
    require(os.environ.get("REQUESTED_SHA") == identity["source_sha"]
            and os.environ.get("REQUESTED_REDIS") == REDIS, "requested inputs drift")
    require(datetime.now(timezone(timedelta(hours=8))).date().isoformat() == identity["release_date"],
            "notes date expired; refreeze required")
    subprocess.run(["git", "-C", str(control_root), "merge-base", "--is-ancestor",
                    identity["controller_base"], sha], check=True)
    verify_cloud_baseline(identity)
    verify_source(source_root, identity)
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "real run required")
    verify_github_admission(identity, sha, run_id)
    return sha, run_id

def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

def manifest_bundle(identity, directory, sha, run_id, backend, frontend, fetch=api):
    require(DIGEST.fullmatch(backend or "") and DIGEST.fullmatch(frontend or ""), "immutable image digests required")
    baseline = verify_cloud_baseline(identity)
    pre = json.loads((directory / "prepublish-admission.json").read_text())
    approval = approval_snapshot(sha, identity["source_sha"], run_id, fetch)
    require(pre == {"status": "PASS_BEFORE_REGISTRY_WRITE", "source_sha": identity["source_sha"],
            "control_sha": sha, "run_id": int(run_id), "attempt": 1, "approval_tag_object_sha": approval},
            "approval or prepublish identity changed")
    readback = json.loads((directory / "image-readback.json").read_text())
    expected = {"status": "PASS_IMMUTABLE_IMAGE_CONTENT_READBACK", "network": "none", "production_used": False,
        "RELEASE_SHA": identity["source_sha"], "RELEASE_MIGRATION_SHA": identity["migration_sha256"],
        "RELEASE_NOTES_SHA": identity["release_notes_sha256"],
        "BACKEND_IMAGE": f"ghcr.io/{REPOSITORY}/saas-collab-backend@{backend}",
        "FRONTEND_IMAGE": f"ghcr.io/{REPOSITORY}/saas-collab-frontend@{frontend}", "REQUESTED_REDIS": REDIS}
    require(readback == expected, "immutable image readback evidence absent or mismatched")
    require(re.match(r"Redis server v=\d+\.\d+\.\d+", (directory / "redis-version.txt").read_text()), "Redis probe missing")
    manifest = {"schema_version": 1, "environment": "production", "repository": REPOSITORY,
        "git_sha": identity["source_sha"], "release_sha": identity["source_sha"],
        "backend_image": expected["BACKEND_IMAGE"], "frontend_image": expected["FRONTEND_IMAGE"],
        "redis_image": REDIS, "migration_sha256": identity["migration_sha256"],
        "compose_sha256": "owner-controlled-on-target"}
    write_json(directory / "release-manifest.json", manifest)
    receipt = {"schema_version": 1, "status": "BUILT_NOT_DEPLOYED", "git_sha": identity["source_sha"],
        "source_tree": identity["source_tree"], "control_sha": sha, "workflow_run_id": int(run_id),
        "workflow_run_attempt": 1, "run_approval_tag_sha": approval,
        "manifest_sha256": digest((directory / "release-manifest.json").read_bytes()),
        "release_notes_sha256": identity["release_notes_sha256"], "cloud_mutated": False,
        "vm_mutated": False, "ledger_mutated": False, "deployment_authorized_by_this_receipt": False,
        "actual_cloud_restore_rehearsal_performed": False, "cloud_baseline": baseline}
    write_json(directory / "build-only-receipt.json", receipt)
    with (directory / "SHA256SUMS.txt").open("x", encoding="utf-8", newline="\n") as stream:
        for path in sorted(directory.rglob("*")):
            if path.is_file() and path.name != "SHA256SUMS.txt":
                require(not path.is_symlink(), "artifact symlink")
                stream.write(digest(path.read_bytes()) + "  " + path.relative_to(directory).as_posix() + "\n")
    return receipt

def verify_completed_bundle(identity, directory, run, control_sha, fetch=api):
    baseline = verify_cloud_baseline(identity)
    require(run.get("status") == "completed" and run.get("conclusion") == "success"
            and run.get("path") == WORKFLOW and run.get("event") == "workflow_dispatch"
            and run.get("head_sha") == control_sha and run.get("head_branch") == "main"
            and run.get("run_attempt") == 1, "completed build not exact terminal success")
    root = Path(directory).resolve()
    require(not any("HOLD" in p.name.upper() for p in root.rglob("*")), "HOLD disposition present")
    entries = {}
    for line in (root / "SHA256SUMS.txt").read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        require(m is not None, "malformed checksum")
        expected, rel = m.groups()
        path = root / rel
        require(rel not in entries and "\\" not in rel and not Path(rel).is_absolute()
                and ".." not in Path(rel).parts and rel != "SHA256SUMS.txt", "unsafe checksum path")
        require(path.resolve().is_relative_to(root) and path.is_file() and not path.is_symlink(), "unsafe bundle file")
        cursor = path.parent
        while cursor != root:
            require(not cursor.is_symlink(), "symlink bundle parent")
            cursor = cursor.parent
        require(digest(path.read_bytes()) == expected, "artifact checksum mismatch")
        entries[rel] = expected
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt"}
    require(set(entries) == actual and {"release-manifest.json", "build-only-receipt.json",
            "prepublish-admission.json", "image-readback.json", "redis-version.txt"} <= actual, "incomplete checksum bundle")
    receipt = json.loads((root / "build-only-receipt.json").read_text())
    manifest = json.loads((root / "release-manifest.json").read_text())
    require(receipt.get("status") == "BUILT_NOT_DEPLOYED" and receipt.get("git_sha") == identity["source_sha"]
            and receipt.get("source_tree") == identity["source_tree"] and receipt.get("control_sha") == control_sha
            and receipt.get("workflow_run_id") == run.get("id") and receipt.get("workflow_run_attempt") == 1
            and receipt.get("manifest_sha256") == entries["release-manifest.json"]
            and receipt.get("release_notes_sha256") == identity["release_notes_sha256"]
            and receipt.get("cloud_mutated") is False and receipt.get("deployment_authorized_by_this_receipt") is False,
            "build receipt identity drift")
    require(approval_snapshot(control_sha, identity["source_sha"], run["id"], fetch)
            == receipt.get("run_approval_tag_sha"), "approval object changed after build")
    for key, value in {"repository": REPOSITORY, "git_sha": identity["source_sha"], "release_sha": identity["source_sha"],
                       "redis_image": REDIS, "migration_sha256": identity["migration_sha256"], "environment": "production"}.items():
        require(manifest.get(key) == value, "manifest field drift: " + key)
    require(set(manifest) == {"schema_version", "environment", "repository", "git_sha", "release_sha",
        "backend_image", "frontend_image", "redis_image", "migration_sha256", "compose_sha256"}
        and type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
        and manifest["compose_sha256"] == "owner-controlled-on-target", "production manifest schema drift")
    require(receipt.get("cloud_baseline") == baseline, "completed baseline evidence binding drift")
    for role in ("backend", "frontend"):
        require(re.fullmatch(re.escape(f"ghcr.io/{REPOSITORY}/saas-collab-{role}@sha256:") + r"[0-9a-f]{64}",
                manifest.get(role + "_image", "")), "mutable/wrong image reference")
    pre = json.loads((root / "prepublish-admission.json").read_text())
    require(pre == {"status": "PASS_BEFORE_REGISTRY_WRITE", "source_sha": identity["source_sha"],
        "control_sha": control_sha, "run_id": run["id"], "attempt": 1,
        "approval_tag_object_sha": receipt["run_approval_tag_sha"]}, "prepublish bundle identity drift")
    readback = json.loads((root / "image-readback.json").read_text())
    require(readback == {"status": "PASS_IMMUTABLE_IMAGE_CONTENT_READBACK", "network": "none",
        "production_used": False, "RELEASE_SHA": identity["source_sha"],
        "RELEASE_MIGRATION_SHA": identity["migration_sha256"],
        "RELEASE_NOTES_SHA": identity["release_notes_sha256"],
        "BACKEND_IMAGE": manifest["backend_image"], "FRONTEND_IMAGE": manifest["frontend_image"],
        "REQUESTED_REDIS": REDIS}, "completed image readback drift")
    require(receipt.get("vm_mutated") is False and receipt.get("ledger_mutated") is False
        and receipt.get("actual_cloud_restore_rehearsal_performed") is False,
        "build receipt overclaims production validation")
    require(re.match(r"Redis server v=\d+\.\d+\.\d+", (root / "redis-version.txt").read_text()),
        "completed Redis probe missing")
    return receipt

def verify_artifact_archive(identity, run, artifact_id, archive_path, directory, fetch=api):
    """Bind extracted bytes to GitHub's unique actual-run ZIP and its API digest."""
    require(type(artifact_id) is int and artifact_id > 0, "actual artifact ID required")
    expected_name = f"production-cloud-v583-build-only-{identity['source_sha']}-{run['id']}-1"
    data = fetch(f"actions/runs/{run['id']}/artifacts?per_page=100")
    rows = data.get("artifacts", [])
    require(data.get("total_count") == len(rows) == 1, "one complete expected run artifact required")
    artifact = rows[0]
    require(artifact.get("id") == artifact_id and artifact.get("name") == expected_name
            and artifact.get("expired") is False and artifact.get("workflow_run", {}).get("id") == run["id"],
            "GitHub artifact name/id/run drift")
    api_digest = artifact.get("digest", "")
    require(isinstance(api_digest, str) and DIGEST.fullmatch(api_digest), "GitHub archive digest missing")
    archive_path, root = Path(archive_path), Path(directory).resolve()
    require(archive_path.is_file() and not archive_path.is_symlink()
            and not archive_path.resolve().is_relative_to(root), "archive must be an external regular file")
    require(archive_path.stat().st_size <= 64 * 1024 * 1024, "artifact archive unexpectedly large")
    require("sha256:" + digest(archive_path.read_bytes()) == api_digest, "download ZIP does not match GitHub digest")
    entries = {}
    with zipfile.ZipFile(archive_path) as archive:
        total = 0
        require(len(archive.infolist()) <= 100, "too many artifact members")
        for info in archive.infolist():
            rel = info.filename
            require("\\" not in rel and not Path(rel).is_absolute() and ".." not in Path(rel).parts
                    and not stat.S_ISLNK(info.external_attr >> 16), "unsafe ZIP member")
            if info.is_dir():
                continue
            total += info.file_size
            require(rel not in entries and 0 <= info.file_size <= 32 * 1024 * 1024
                    and total <= 64 * 1024 * 1024, "duplicate/oversize artifact member")
            target = root / rel
            require(target.resolve().is_relative_to(root) and target.is_file() and not target.is_symlink(),
                    "extracted artifact member missing or unsafe")
            entries[rel] = digest(archive.read(info))
            require(entries[rel] == digest(target.read_bytes()), "extracted bytes differ from GitHub archive")
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(set(entries) == actual, "extracted directory contains extra or missing files")
    return {"artifact_id": artifact_id, "artifact_name": expected_name, "archive_digest": api_digest,
            "workflow_run_id": run["id"], "verified_files": len(entries)}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["validate", "prepublish", "manifest", "admit"])
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--control-root", type=Path, required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--approval-wait-seconds", type=int, default=0)
    parser.add_argument("--build-run-id", type=int)
    parser.add_argument("--approved-control-sha")
    parser.add_argument("--artifact-id", type=int)
    parser.add_argument("--artifact-archive", type=Path)
    args = parser.parse_args()
    identity = load_identity()
    if args.operation == "admit":
        require(args.directory is not None and args.build_run_id and SHA.fullmatch(args.approved_control_sha or "")
                and args.artifact_id and args.artifact_archive is not None,
                "completed run, exact control, GitHub artifact ID/ZIP and directory required")
        require(git(args.control_root, "rev-parse", "HEAD") == args.approved_control_sha
                and not git(args.control_root, "status", "--porcelain", "--untracked-files=normal"),
                "admit control checkout not exact clean approved HEAD")
        require(Path(__file__).resolve().is_relative_to(args.control_root.resolve()),
                "admit must execute approved control checkout helper")
        variable = api("actions/variables/V583_APPROVED_BUILD_CONTROLLER_SHA")
        require(variable.get("name") == "V583_APPROVED_BUILD_CONTROLLER_SHA"
                and variable.get("value") == args.approved_control_sha, "owner-approved control variable drift")
        verify_source(args.source_root, identity)
        run = verify_github_admission(identity, args.approved_control_sha, args.build_run_id)
        provenance = verify_artifact_archive(identity, run, args.artifact_id, args.artifact_archive, args.directory)
        verify_completed_bundle(identity, args.directory, run, args.approved_control_sha)
        print(json.dumps({"status": "PASS_COMPLETED_BUILD_ADMISSION", "deployment_authorized": False,
                          **provenance}, sort_keys=True))
        return
    sha, run_id = runtime(identity, args.source_root, args.control_root)
    if args.operation == "prepublish":
        require(args.directory is not None and args.directory.is_dir(), "evidence directory required")
        approval = wait_approval(identity, sha, run_id, args.approval_wait_seconds)
        write_json(args.directory / "prepublish-admission.json", {"status": "PASS_BEFORE_REGISTRY_WRITE",
            "source_sha": identity["source_sha"], "control_sha": sha, "run_id": int(run_id),
            "attempt": 1, "approval_tag_object_sha": approval})
    elif args.operation == "manifest":
        require(args.directory is not None and args.directory.is_dir(), "evidence directory required")
        manifest_bundle(identity, args.directory, sha, run_id,
                        os.environ.get("BACKEND_DIGEST"), os.environ.get("FRONTEND_DIGEST"))
    print("PASS V583 BUILD ONLY; production not deployed")

if __name__ == "__main__":
    main()
