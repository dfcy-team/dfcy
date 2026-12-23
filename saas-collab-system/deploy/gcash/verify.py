"""Check the offline, assembled Aliyun source tree before building the GCash package."""
from hashlib import sha256
from pathlib import Path
import sys


def verify(root):
    mismatches = []
    for line in Path(__file__).with_name("accepted.sha256").read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", 1)
        path = root / name
        if not path.is_file() or sha256(path.read_bytes().replace(b"\r\n", b"\n").rstrip()).hexdigest() != expected:
            mismatches.append(name)
    if mismatches:
        raise SystemExit("GCash source differs from accepted baseline:\n" + "\n".join(mismatches))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python verify.py <assembled-saas-collab-system>")
    verify(Path(sys.argv[1]))
    print("GCash source verification passed")
