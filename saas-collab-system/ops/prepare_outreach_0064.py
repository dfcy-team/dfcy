"""Build an offline 0064 release input. No SSH, installation or production writes."""
import argparse
import ast
import hashlib
import json
from pathlib import Path

BASE = {
    "outreach_core.py": "a2d44544b14aa8e8b7a35d62e0f85eb0e20c110a9c042682d3515a33bd594596",
    "refresh_outreach_applications.py": "8901b590ddba53349d2baa7d71ab8decba3ae7b2afff534b776954c0f187fe3b",
    "runner.py": "a9a04cc73b2451e9e6d47933bc83f37454fc9b5ad32d3b16825f4281ccc17712",
}
APP = Path(__file__).resolve().parents[1] / "backend/apps/influencers"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def reader_span(lines, name="daily_applications"):
    tree = ast.parse(b"".join(lines))
    reader, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return slice(reader.lineno - 1, reader.end_lineno)


def prepare(snapshot, operations, destination):
    original = snapshot.read_bytes()
    actual = {"outreach_core.py": digest(original)}
    for name in ("runner.py", "refresh_outreach_applications.py"):
        actual[name] = digest((operations / name).read_bytes())
    if actual != BASE:
        raise ValueError("0064 baseline drift: " + ", ".join(k for k in BASE if actual[k] != BASE[k]))

    # Keep the live sample counts, evidence lookups and permissions byte-for-byte.
    lines = original.splitlines(keepends=True)
    candidate = (APP / "outreach_core.py").read_bytes().splitlines(keepends=True)
    helpers = ["sample_identity_keys", "application_token", "pending_union", "daily_applications"]
    lines[reader_span(lines)] = [b"\n\n".join(b"".join(candidate[reader_span(candidate, name)]) for name in helpers)]
    core = b"".join(lines).replace(b'"daily_applications": daily_applications(task)',
                                  b'"daily_applications": daily_applications(task, visible_samples)')
    command = "refresh_outreach_applications.py"
    files = {
        "backend/apps/influencers/outreach_core.py": core,
        "operations/outreach-applications/" + command: (APP / "management/commands" / command).read_bytes(),
    }
    for name, data in files.items():
        compile(data, name, "exec")
    manifest = {"required_base": BASE, "outputs": {k: digest(v) for k, v in files.items()}}
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    # A missing manifest denotes an incomplete build.
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--operations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.core, args.operations, args.output)))
