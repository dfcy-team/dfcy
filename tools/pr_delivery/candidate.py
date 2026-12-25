"""Build a non-production review patch. No checkout, build, service or deployment."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def git(*args, index=None, data=None):
    env = os.environ.copy()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.check_output(["git", "--no-replace-objects", *args], input=data,
                                   env=env, timeout=120)


def prepare(base, entries, out):
    if not entries or len(dict(entries)) != len(entries):
        raise ValueError("Expected distinct PRs")
    for oid in [base] + [head for _, head in entries]:
        if not re.fullmatch("[0-9a-f]{40}", oid):
            raise ValueError("Invalid commit")
    with tempfile.TemporaryDirectory() as directory:
        idx = Path(directory) / "index"
        git("read-tree", base, index=idx)
        original = git("write-tree", index=idx)
        patches = []
        manifest = []
        for number, head in entries:
            if not re.fullmatch("[1-9][0-9]{0,7}", number):
                raise ValueError("Invalid PR")
            ancestor = git("merge-base", base, head).decode().strip()
            patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--binary", "--full-index", ancestor, head, "--")
            if not patch or len(patch) > 12 * 1024 * 1024:
                raise ValueError("Empty or oversized change")
            git("apply", "--cached", "--whitespace=nowarn", "-", index=idx, data=patch)
            patches.append(patch)
            manifest.append(dict(pr=int(number), head=head, ancestor=ancestor,
                                 sha256=hashlib.sha256(patch).hexdigest()))
        tree = git("write-tree", index=idx)
        for patch in reversed(patches):
            git("apply", "--cached", "--whitespace=nowarn", "--reverse", "-", index=idx, data=patch)
        if original != git("write-tree", index=idx):
            raise ValueError("Reverse check failed")
    out.mkdir(parents=True, exist_ok=False)
    for item, patch in zip(manifest, patches):
        (out / f"{item['pr']}.patch").write_bytes(patch)
    record = dict(kind="review-only", base=base, changes=manifest,
                  candidate_tree=tree.decode().strip(), reverse_tree=original.decode().strip())
    (out / "manifest.json").write_text(json.dumps(record, indent=2), encoding="utf8")
    return record


if __name__ == "__main__":
    target, destination, *specs = sys.argv[1:]
    prepare(target, [tuple(spec.split(":")) for spec in specs], Path(destination))
