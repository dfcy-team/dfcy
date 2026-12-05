import ast
import datetime as dt
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

def extracted(path, name, globals_):
    tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(module, str(ROOT / path), 'exec'), globals_)
    return globals_[name]


class GuardOpen(Exception):
    pass


class GuardStub:
    before_call = extracted('apps/sales_management/warehouse_failure_guard.py', 'before_call', {
        'CircuitOpen': GuardOpen, 'uuid': __import__('uuid'), 'datetime': dt.datetime, 'dt_timezone': dt.timezone})

    def _key(self, *args):
        return 'key'

    def _call(self, *args, **kwargs):
        return ['open', str(self.until_epoch)]


class CoolingScheduleTests(unittest.TestCase):
    def test_open_guard_exposes_actual_400_second_deadline(self):
        now = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        guard = GuardStub()
        guard.until_epoch = now.timestamp() + 400
        with self.assertRaises(GuardOpen) as caught:
            guard.before_call(tenant_id=1, warehouse_id=2, authorization_version='a',
                config_version='c', order_id=3, authorize=lambda: None)
        self.assertEqual(caught.exception.retry_at, now + dt.timedelta(seconds=400))

    def test_partial_schedule_never_precedes_cooling_deadline(self):
        partial = extracted('apps/sales_management/warehouse_orders.py', '_partial_retry_at', {})
        base = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        deadline = base + dt.timedelta(seconds=400)
        self.assertEqual(partial(base + dt.timedelta(minutes=5), deadline), deadline)

    def test_deadline_is_not_extended_by_fixed_ten_minutes(self):
        cool = extracted('apps/sales_management/warehouse_orders.py', '_cooling_retry_at', {
            'timezone': type('TZ', (), {'is_naive': staticmethod(lambda _: False), 'now': staticmethod(lambda: None)})(),
            'dt_timezone': dt.timezone, 'timedelta': dt.timedelta})
        base = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        err = GuardOpen()
        err.retry_at = base + dt.timedelta(seconds=400)
        self.assertEqual(cool(err, now=base), base + dt.timedelta(seconds=400))

    def test_cached_success_evidence_remains_eligible(self):
        valid = extracted('apps/sales_management/warehouse_orders.py', '_warehouse_cache_valid', {
            'parse_datetime': lambda value: dt.datetime.fromisoformat(value),
            'timezone': type('TZ', (), {'now': staticmethod(lambda: dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)),
                                        'is_aware': staticmethod(lambda value: value.tzinfo is not None)})()})
        entry = {'checked_at': '2026-12-04T00:00:00+00:00', 'authorization_version': 'a',
                 'config_version': 'c', 'order_fingerprint': 'f', 'status': 'matched',
                 'check': {'observed_package_count': 2}}
        self.assertTrue(valid(entry, 'a', 'c', 'f'))
        self.assertEqual(entry['check']['observed_package_count'], 2)


if __name__ == '__main__':
    unittest.main()
