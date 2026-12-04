"""Create a local, non-executing package for the Aliyun outreach pilot."""

import argparse
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path


BASE = "140bfeac68dbafe61d88aef224d41dc735791407"
APP = "apps/influencers/"
REPLACE = ("models.py", "views.py")
ADD = (
    "outreach_cycle_metrics.py",
    "outreach_cycle_sent.py",
    "outreach_cycle_storage.py",
    "management/commands/capture_outreach_cycle_samples.py",
    "management/commands/import_outreach_cycle_sent_evidence.py",
    "migrations/0054_outreach_cycle_snapshot.py",
    "migrations/0055_outreach_cycle_sent_evidence.py",
)
FRONTEND_BASE = "da2ae1b4ade713cee43348e0e07f591a29527f98e4d42393ac34b96eccec99c0"
FRONTEND_BEFORE = "OutreachTaskList-sample-sender-da2ae1b4ade7.js"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *command):
    return subprocess.check_output(["git", "-C", str(root), *command])


def source(root, commit, path):
    return git(root, "show", f"{commit}:saas-collab-system/backend/{path}")


def build(root, revision, live_asset, destination):
    commit = git(root, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    if sha(live_asset.read_bytes()) != FRONTEND_BASE:
        raise ValueError("Unverified sample-sender asset")
    script_path = "saas-collab-system/frontend/scripts/prepare-outreach-cycle-live-overlay.mjs"
    script = root / script_path
    if script.read_bytes().replace(b"\r\n", b"\n") != git(root, "show", f"{commit}:{script_path}"):
        raise ValueError("The local renderer differs from the selected revision")

    payload = {}
    details = {}
    for suffix in (*REPLACE, *ADD):
        path = APP + suffix
        raw = source(root, commit, path)
        compile(raw, path, "exec")
        payload[f"backend/{path}"] = raw
        details[path] = {
            "before_sha256": sha(source(root, BASE, path)) if suffix in REPLACE else None,
            "candidate_sha256": sha(raw),
        }

    # Stage the exact active bundle, not a rebuild of the old image's frontend.
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        overlay = Path(folder) / "pilot.mjs"
        subprocess.run(["node", str(script), str(live_asset), str(overlay)], check=True)
        subprocess.run(["node", "--check", str(overlay)], check=True)
        front = overlay.read_bytes()
    name = f"OutreachTaskList-cycle-pilot-{sha(front)[:12]}.js"
    payload[f"frontend/{name}"] = front
    manifest = {
        "release_scope": "ali-outreach-single-task-pilot",
        "source_commit": commit,
        "base_commit": BASE,
        "task_no": "DRJL480492",
        "backend": details,
        "frontend": {"before": FRONTEND_BEFORE, "before_sha256": FRONTEND_BASE, "asset": name, "sha256": sha(front)},
        "required_forward_plan": ["influencers.0054_outreach_cycle_snapshot", "influencers.0055_outreach_cycle_sent_evidence"],
        "retained_runtime": ["settings", "scheduler", "container images", "all unrelated frontend mappings"],
        "activation_requires": ["fresh successful backup", "live hash and migration gate", "scoped authorized pilot operator"],
    }
    payload["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()

    with destination.open("xb") as stream, tarfile.open(fileobj=stream, mode="w") as package:
        for path, contents in sorted(payload.items()):
            item = tarfile.TarInfo(path)
            item.size = len(contents)
            item.mode = 0o644
            package.addfile(item, io.BytesIO(contents))
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--live-asset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    manifest = build(root, options.revision, options.live_asset.resolve(), options.output.resolve())
    print(json.dumps({"artifact_sha256": sha(options.output.read_bytes()), **manifest}, indent=2))


if __name__ == "__main__":
    main()
