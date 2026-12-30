import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
GUARD = Path("saas-collab-system/deploy/gcash/verify.py")


@pytest.mark.parametrize("workflow,control", [
    ("production-artifacts-build-only", "control"),
    ("developer-a-production-release", ".gcash-control"),
    ("ab-reviewed-delta", ""),
])
def test_guard_precedes_publication(workflow, control):
    config = yaml.safe_load((ROOT / ".github/workflows" / (workflow + ".yml")).read_text(encoding="utf-8"))
    steps = config["jobs"]["build" if control else "package"]["steps"]
    command = "python3 -I " + (Path(control) / GUARD).as_posix()
    command += " saas-collab-system" if control else " --delta reviewed-delta.json"
    gate, = [i for i, step in enumerate(steps) if step.get("run") == command]
    assert "if" not in steps[gate] and "continue-on-error" not in steps[gate]
    assert gate < min(i for i, step in enumerate(steps)
                      if step.get("uses", "").startswith(("docker/login-action@", "docker/build-push-action@",
                                                          "actions/upload-artifact@")))
    if control:
        assert any(s.get("with", {}).get("path") == control and s["with"]["ref"] == "${{ github.sha }}"
                   for s in steps[:gate])
    else:
        assert any(s.get("run") == "python3 -I tools/ab_release/delta.py" for s in steps[:gate])


@pytest.fixture
def package(tmp_path):
    script = tmp_path / "verify.py"
    shutil.copyfile(ROOT / GUARD, script)
    manifest = script.with_name("accepted.sha256")
    names = [line.split("  ")[1] for line in (ROOT / GUARD).with_name(manifest.name).read_text().splitlines()]
    assert len(set(names)) == 15
    digest = hashlib.sha256(b"approved").hexdigest()
    manifest.write_text("".join(f"{digest}  {name}\n" for name in names))
    source = tmp_path / "source"
    for name in names:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"approved\r\n")
    return script, source, names


def run(script, *args):
    return subprocess.run([sys.executable, "-I", script, *args], capture_output=True, text=True)


def test_full_build_checks_all_sources_and_trusted_manifest(package):
    script, source, names = package
    assert run(script, source).returncode == 0
    for name in names:
        (source / name).write_bytes(b"old")
    result = run(script, source)
    assert result.returncode and all(name in result.stderr for name in names)
    for name in names:
        (source / name).unlink()
    assert run(script, source).returncode
    script.with_name("accepted.sha256").write_text("")
    assert run(script, source).returncode


def test_delta_checks_payload_and_allows_unrelated_changes(package):
    script, _, names = package
    delta = script.with_name("reviewed-delta.json")
    files = {"saas-collab-system/backend/apps/other.py": {"content": "YQ=="}}

    def check():
        delta.write_text(json.dumps({"files": files}))
        return run(script, "--delta", delta)

    assert check().returncode == 0
    for name in names:
        files["saas-collab-system/" + name] = {"content": base64.b64encode(b"approved").decode()}
    assert check().returncode == 0
    for name in names:
        files["saas-collab-system/" + name]["content"] = "b2xk"
    result = check()
    assert result.returncode and all(name in result.stderr for name in names)
    files.clear()
    assert check().returncode
