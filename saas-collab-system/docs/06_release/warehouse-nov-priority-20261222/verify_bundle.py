"""Apply and reverse each PR patch against private, read-only role baselines."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent


def verify(base):
    manifest = json.loads((ROOT / "sha256.json").read_bytes())
    for role, files in manifest.items():
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            patch = work / "role.patch"
            patch.write_bytes((ROOT / f"{role}.patch").read_bytes().replace(b"\r\n", b"\n"))
            for name in files:
                target = work / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((base / role / name).read_bytes())
            for step, index in (("baseline", 0), ("forward", 1), ("reverse", 0)):
                if step != "baseline":
                    flags = ["-R"] if step == "reverse" else []
                    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", *flags, "role.patch"],
                                   cwd=work, check=True, timeout=15)
                for name, expected in files.items():
                    data = (work / name).read_bytes()
                    if hashlib.sha256(data).hexdigest() != expected[index]:
                        raise ValueError(f"{role}: {step} mismatch for {name}")
            print(role, "baseline, forward, reverse passed")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
