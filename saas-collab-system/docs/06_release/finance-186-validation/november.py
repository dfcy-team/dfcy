"""Apply the two role overlays after prepare.py and rehearse reversal in a new directory."""
import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

here = Path(__file__).resolve().parent
base, prepared, output = [Path(p).resolve() for p in sys.argv[1:]]
output.mkdir(parents=True, exist_ok=False)
for role, files in json.loads((here / 'november.json').read_bytes()).items():
    folder = output / role
    shutil.copytree(base / role, folder)
    shutil.copytree(prepared / role, folder, dirs_exist_ok=True)
    patch = (here / (role + '-november.patch')).read_bytes().replace(b'\r\n', b'\n')

    def check(index):
        for name, pair in files.items():
            path = folder / name
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if actual != pair[index]:
                raise ValueError(f'{role}/{name} unexpected fingerprint')
            if index and path.suffix == '.py':
                ast.parse(path.read_bytes())

    check(0)
    originals = {name: (folder / name).read_bytes() for name in files if (folder / name).exists()}
    for reverse in (False, True, False):
        if not reverse:
            for name, original in originals.items():
                (folder / name).write_bytes(original.replace(b'\r\n', b'\n'))
        subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', '-p1',
                        *(['-R'] if reverse else []), '-'], cwd=folder, input=patch, check=True)
        if reverse:
            for name, original in originals.items():
                if (folder / name).read_bytes() != original.replace(b'\r\n', b'\n'):
                    raise ValueError('reverse mismatch')
                (folder / name).write_bytes(original)
        check(0 if reverse else 1)
    subprocess.run(['node', '--max-old-space-size=64', str(here / 'single-item.cjs'),
                    str(folder / 'summary_order_ledger.cjs')], check=True)
    print(role, 'offline patch reversal passed')
