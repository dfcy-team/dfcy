import ast
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]

def extracted(path, name, globals_):
    tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), 'exec'), globals_)
    return globals_[name]

class CircuitOpenStub(Exception):
    pass

class FakeGuard:
    def __init__(self, deadline): self.deadline = deadline
    def cooldown_until(self, **kwargs): return self.deadline

class ReadOnlyRedis:
    def __init__(self, value=None, error=None): self.value, self.error, self.calls = value, error, []
    def get(self, key):
        self.calls.append(('get', key))
        if self.error: raise self.error
        return self.value
    def eval(self, *args): self.calls.append(('eval', args)); raise AssertionError('must remain read-only')

class UnifiedCoolingTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        self.gate = extracted('apps/sales_management/warehouse_unified.py', '_raise_if_all_warehouses_cooling', {
            'CircuitOpen': CircuitOpenStub, 'timedelta': dt.timedelta})

    def auth(self, pk):
        return SimpleNamespace(pk=pk, warehouse_id=pk, updated_at='auth', integration_config_id=pk,
            integration_config=SimpleNamespace(updated_at='cfg'))

    def factory(self, deadlines):
        position = iter(deadlines)
        return lambda: FakeGuard(next(position))

    def test_ph_all_cooling_raises_before_downstream_work_with_earliest_expiry(self):
        due = self.now + dt.timedelta(seconds=400)
        later = self.now + dt.timedelta(seconds=600)
        with self.assertRaises(CircuitOpenStub) as caught:
            self.gate([self.auth(1)], tenant_id=1, now=self.now, guard_factory=self.factory([due]))
        self.assertEqual(caught.exception.retry_at, due)
        # The caller's next steps are after the gate; exception means scan/selection/provider path is unreachable.

    def test_my_mixed_cooling_and_healthy_warehouse_continues(self):
        due = self.now + dt.timedelta(seconds=400)
        self.assertIsNone(self.gate([self.auth(1), self.auth(2)], tenant_id=1, now=self.now,
            guard_factory=self.factory([due, None])))

    def test_empty_active_candidate_set_preserves_existing_flow(self):
        self.assertIsNone(self.gate([], tenant_id=1, now=self.now,
            guard_factory=lambda: self.fail('must not inspect guard with no candidates')))

    def test_read_only_guard_uses_get_and_unavailable_state_is_finite(self):
        path = 'apps/sales_management/warehouse_failure_guard.py'
        tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'RedisWarehouseFailureGuard')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'cooldown_until')
        ns = {'CircuitOpen': CircuitOpenStub, 'json': json, 'datetime': dt.datetime,
              'dt_timezone': dt.timezone}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(ROOT / path), 'exec'), ns)
        read = ns['cooldown_until']
        guard = SimpleNamespace(_key=lambda *args: 'k', redis=ReadOnlyRedis(json.dumps({'until_at': self.now.timestamp()+400}),),
            clock=lambda: self.now.timestamp())
        deadline = read(guard, tenant_id=1, warehouse_id=2, authorization_version='a', config_version='c')
        self.assertEqual(deadline, self.now + dt.timedelta(seconds=400))
        self.assertEqual([call[0] for call in guard.redis.calls], ['get'])
        unavailable = SimpleNamespace(_key=lambda *args: 'k', redis=ReadOnlyRedis(error=RuntimeError()),
            clock=lambda: self.now.timestamp())
        with self.assertRaises(CircuitOpenStub) as caught:
            read(unavailable, tenant_id=1, warehouse_id=2, authorization_version='a', config_version='c')
        self.assertEqual(caught.exception.retry_at, self.now + dt.timedelta(minutes=5))

if __name__ == '__main__': unittest.main()
