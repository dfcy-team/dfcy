import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


CONTROL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL))
try:
    spec = importlib.util.spec_from_file_location("activate_outreach_pilot", CONTROL / "activate_outreach_cycle_pilot.py")
    activation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(activation)
finally:
    sys.path.remove(str(CONTROL))


def test_no_writes_when_preflight_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(activation.gate, "read_package", lambda _: {})
    monkeypatch.setattr(activation.subprocess, "run", lambda *_, **__: (_ for _ in ()).throw(
        subprocess.CalledProcessError(2, "preflight")))
    monkeypatch.setattr(activation, "install", lambda *args: pytest.fail("live write before backup gate"))
    with pytest.raises(subprocess.CalledProcessError):
        activation.activate(tmp_path / "single-task.tar", tmp_path)
    assert not list(tmp_path.iterdir())


def test_exact_migration_plan_requires_no_extra_or_reverse_operation():
    plan = [["influencers", name, False] for name in activation.MIGRATIONS]
    assert activation.only_migration_plan(plan)
    assert not activation.only_migration_plan(plan + [["commerce", "0021", False]])
    assert not activation.only_migration_plan([["influencers", activation.MIGRATIONS[0], True]])


def test_only_the_outreach_import_map_entry_changes(monkeypatch):
    index = (
        '<script type="importmap">' + json.dumps({"imports": {
            activation.gate.ASSET_KEY: "/assets/" + activation.gate.FRONTEND_BEFORE,
            "/assets/unrelated.js": "/assets/preserved-hotfix.js",
        }}, separators=(",", ":")) + "</script>"
    ).encode()
    monkeypatch.setattr(activation.gate, "INDEX_SHA", activation.gate.sha(index))
    out = activation.rewritten_index(index, {"frontend": {"asset": "pilot.js"}})
    assert out == index.replace(("/assets/" + activation.gate.FRONTEND_BEFORE).encode(), b"/assets/pilot.js")
