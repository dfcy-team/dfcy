"""Offline only: assemble #783 + #791 without importing or executing the runner."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
BASE = "b1285ffb01854aca6167c84b1f99638da9cc08897bc019442bb7a3e73fc8d4ba"
STEPS = (
    ("lookback.patch", "a61601c8dfe4c07556008d5b5c96422db4c0c415069d77e1ec89d286998b6e39"),
    ("reconcile-bd.patch", "fd38f57a830889cb25da820c0ae46a4d7b4498d550468637ce5e6bef44603014"),
)
MODULES = {
    "sample_reconcile.py": "b69c2ff2d6d7bb15e17209d287150413b73c1d7330a5a50fbbeb77f1ca5d4c1c",
    "sample_import.py": "55f3015df35e14dcfe979dff3b369a6dcc8d8979aa309bd755ff41b32c7df73c",
    "outreach_sends.py": "0c4f3a5a4c7f9dbb556415dfce66a05f3f42a8988da82e511739201f6b984d12",
}


def check(data, expected, name):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("unexpected source: " + name)


def prepare(source, modules, output):
    original = source.read_bytes()
    check(original, BASE, "runner.py")
    for name, expected in MODULES.items():
        check((modules / name).read_bytes(), expected, name)
    with tempfile.TemporaryDirectory() as folder:
        runner = Path(folder) / "runner.py"
        runner.write_bytes(original)
        patches = []
        for name, expected in STEPS:
            patch = (HERE / name).read_bytes().replace(b"\r\n", b"\n")
            subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "-"], input=patch, cwd=folder, check=True)
            candidate = runner.read_bytes()
            check(candidate, expected, name)
            compile(candidate, "runner.py", "exec")
            patches.append(patch)
        for patch in reversed(patches):
            subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "-R", "-"], input=patch, cwd=folder, check=True)
        if runner.read_bytes() != original:
            raise ValueError("rollback mismatch")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(output, flags, 0o600), "wb") as target:
        target.write(candidate)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner_copy", type=Path)
    parser.add_argument("candidate_modules", type=Path)
    parser.add_argument("private_output", type=Path)
    args = parser.parse_args()
    prepare(args.runner_copy, args.candidate_modules, args.private_output)
    print("PREPARED_NOT_DEPLOYED", STEPS[-1][1])
