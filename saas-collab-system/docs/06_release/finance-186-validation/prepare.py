"""Build new offline role directories from reviewed source files, never in place."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

here = Path(__file__).resolve().parent
base, output = (Path(arg).resolve() for arg in sys.argv[1:])
pairs = json.loads((here.parent / 'finance-186-readers.json').read_bytes())
output.mkdir(parents=True, exist_ok=False)
for role in ('web', 'worker'):
    name = f'finance-186-{role}.patch'
    old = subprocess.check_output([
        'git', '-C', str(here), 'show',
        f'4cb5c6a270f175783a8fc5c2f62e5f670eca1f69:saas-collab-system/docs/06_release/{name}',
    ])
    for prefix, patch in [('previous-', old), ('', (here.parent / name).read_bytes().replace(b'\r\n', b'\n'))]:
        folder = output / (prefix + role)
        folder.mkdir()
        originals = {}
        for line in patch.decode().splitlines():
            if line.startswith('--- a/'):
                file = Path(line).name
                data = (base / role / file).read_bytes().replace(b'\r\n', b'\n')
                originals[file] = data
                (folder / file).write_bytes(data)
        def apply(*flags):
            subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', '-p5', *flags, '-'],
                           input=patch, cwd=folder, check=True)
        apply()
        apply('-R')
        for file, data in originals.items():
            if (folder / file).read_bytes() != data:
                raise ValueError(f'{role}/{file} did not round-trip')
        apply()
        for path in folder.glob('*.py'):
            ast.parse(path.read_bytes())
        for path in folder.glob('*.cjs'):
            subprocess.run(['node', '--check', str(path)], check=True)
    archive = folder / 'published_read_baseline' / 'finance186'
    archive.mkdir(parents=True)
    for file, expected in pairs[role].items():
        sources = [(output / (prefix + role) / file).read_bytes() for prefix in ('', 'previous-')]
        if [hashlib.sha256(data).hexdigest() for data in sources] != expected:
            raise ValueError(f'{role}/{file} mismatched source')
        (archive / file).write_bytes(sources[1])
    print(role, 'verified offline reader inputs and patch reversal')
for test in ('events.py', 'check186.py', 'test_preview.py'):
    path = output / test
    path.write_bytes((here / test).read_bytes())
    subprocess.run([sys.executable, '-X', 'utf8', str(path)], cwd=output, check=True)
subprocess.run(['node', '--max-old-space-size=32', str(here / 'positions.cjs'),
                str(output / 'worker' / 'summary_ledger_segments.cjs')], cwd=output, check=True)
subprocess.run(['node', '--max-old-space-size=32', str(here / 'spool.cjs'),
                str(output / 'worker' / 'summary_order_ledger.cjs')], cwd=output, check=True)
subprocess.run(['node', '--max-old-space-size=32', str(here / 'cache.cjs'),
                str(output / 'worker' / 'summary_ledger_segments.cjs')], cwd=output, check=True)
