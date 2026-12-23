"""Check the assembled Aliyun source tree or the files shipped in a reviewed delta."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path


def verify(root=None, *, delta=None):
    baseline = Path(__file__).with_name("accepted.sha256")
    lines = baseline.read_text(encoding="utf-8").splitlines()
    expected = {}
    for line in lines:
        digest, name = line.split("  ", 1)
        if len(digest) != 64 or len(bytes.fromhex(digest)) != 32 or name in expected:
            raise SystemExit("Invalid GCash baseline")
        expected[name] = digest
    if len(expected) != 15:
        raise SystemExit("Incomplete GCash baseline")

    files = None
    if delta is not None:
        files = json.loads(delta.read_bytes())["files"]
        if not isinstance(files, dict) or not files:
            raise SystemExit("Invalid reviewed delta")

    mismatches = []
    checked = 0
    for name, digest in expected.items():
        if files is None:
            path = root / name
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                mismatches.append(name)
                continue
            data = path.read_bytes()
        else:
            key = "saas-collab-system/" + name
            if key not in files:
                continue
            data = base64.b64decode(files[key]["content"], validate=True)
        checked += 1
        if sha256(data.replace(b"\r\n", b"\n").rstrip()).hexdigest() != digest:
            mismatches.append(name)
    if mismatches:
        raise SystemExit("GCash source differs from accepted baseline:\n" + "\n".join(mismatches))
    print(f"GCash source verification passed ({checked} protected files checked)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("root", nargs="?", type=Path)
    source.add_argument("--delta", type=Path)
    args = parser.parse_args()
    verify(args.root, delta=args.delta)
