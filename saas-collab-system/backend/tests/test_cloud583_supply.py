from types import SimpleNamespace

from apps.supply_chain import notifications


class _TerminationQuery:
    def __init__(self, exists):
        self._exists = exists

    def filter(self, **kwargs):
        self.filters = kwargs
        return self

    def exists(self):
        return self._exists


def test_terminated_remainder_blocks_old_notice_before_dispatch_guards(monkeypatch):
    query = _TerminationQuery(True)
    monkeypatch.setattr(notifications, "remainder_terminations", lambda: query)
    old_notice = SimpleNamespace(tenant_id=3, order_id=41, order_version=7)

    assert notifications.guard(old_notice) == "order_remainder_terminated"
    assert query.filters == {
        "tenant_id": 3,
        "aggregate_id": 41,
        "aggregate_version__gt": 7,
    }


def test_non_terminated_notice_still_keeps_source_version_guard(monkeypatch):
    monkeypatch.setattr(notifications, "remainder_terminations", lambda: _TerminationQuery(False))
    notice = SimpleNamespace(
        tenant_id=3,
        order_id=41,
        order_version=7,
        order=SimpleNamespace(version=8),
    )

    assert notifications.guard(notice) == "source_changed"
