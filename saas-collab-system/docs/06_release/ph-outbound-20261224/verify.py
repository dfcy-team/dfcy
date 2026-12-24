"""Verify a copy of both original worker modules, without modifying the input."""
from pathlib import Path
import hashlib, json, subprocess, tempfile, sys, ast
base = Path(__file__).resolve().parent
manifest = json.loads((base/'sha256.json').read_text())
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for name, (before, after) in manifest.items():
        src = (Path(sys.argv[1])/name).read_bytes()
        assert hashlib.sha256(src).hexdigest() == before, name
        (root/name).parent.mkdir(parents=True,exist_ok=True)
        (root/name).write_bytes(src)
    subprocess.run(['git','-c','core.autocrlf=false','apply',str(base/'worker.patch')],cwd=root,check=True)
    for name, (_, after) in manifest.items():
        src = (root/name).read_bytes()
        assert hashlib.sha256(src).hexdigest() == after, name
        compile(src,name,'exec')
    src = (root/'apps/sales_management/warehouse_unified.py').read_text('utf8')
    nodes = [n for n in ast.parse(src).body if isinstance(n,ast.FunctionDef) and n.name=='_ph_pick']
    ns = {'Q': lambda **kw: set(kw), '_indexed_values':list}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'quota','exec'),ns)
    class Pool:
        def filter(self,*args,**kw): self.pk=kw.get('pk');return self
        def select_for_update(self,**kw): return self
        def values_list(self,*args,**kw): return self
        def first(self): return self.pk
    for expected in [{'first':80,'partial':15,'retry':5},{'first':100},{'partial':100},{'retry':100}]:
        cache={k:list(range(120)) if k in expected else [] for k in ['first','partial','retry']}
        for slot in range(100):
            assert ns['_ph_pick'](Pool(),cache,slot) is not None
        assert cache['ph_stats']==expected
    print('OK: both SHA256, syntax, quota and fallback')


# Exercise the actual audit loop without Django or a warehouse connection.
from collections import Counter, defaultdict
from decimal import Decimal
audit = ast.parse((base/'audit_changes.py').read_text('utf8'))
loop = next(n for n in ast.walk(audit) if isinstance(n,ast.For) and ast.unparse(n.target)=='(oid, p, wid, ts)')
for parts, sku, qty, result in [
    (None,'B',1,'verified'), ([], 'B',1,'bundle_review'),
    ([{'component_sku_code':'A','quantity':2}], 'B',1,'same_keys_diff_qty'),
    ([{'component_sku_code':'A','quantity':2}], 'A',2,'bundle_equal')]:
    env=dict(Counter=Counter,Decimal=Decimal,aliases=defaultdict(list),maps={},inventory={},
             batch=[(1,[dict(items=[dict(sku=sku,quantity=qty)])],3,None)],
             lines={1:[('B',1,'B',parts,1)]},stats=Counter(),
             _ph_integrity=lambda lines,p: 'verified' if sku=='B' else 'review_items')
    exec(compile(ast.Module(body=[loop],type_ignores=[]),'audit','exec'),env)
    assert env['stats']==Counter({result:1}),env['stats']
print('OK: single SKU, empty snapshot, parent-only and expanded bundles')
