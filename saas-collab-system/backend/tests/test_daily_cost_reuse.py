from types import SimpleNamespace as NS

import pytest
from apps.supply_chain import monthly_cost_jobs as jobs


def version(key, fingerprint='same', issues=None):
    return NS(creation_key=key, input_fingerprint=fingerprint, issues=issues or [],
              tenant_id=3, batch_id=7, sequence=9)


def audit():
    return version(f'{jobs.COST_RULE_VERSION}-{jobs.PAYMENT_AUDIT_RULE_VERSION}-7-9-audit')


def source_manager(monkeypatch, source):
    class Query:
        def filter(self, **kwargs):
            assert kwargs == {'tenant_id': 3, 'batch_id': 7, 'sequence__lt': 9}
            return self

        def exclude(self, **kwargs):
            assert kwargs == {'creation_key__startswith': f'{jobs.COST_RULE_VERSION}-{jobs.PAYMENT_AUDIT_RULE_VERSION}-'}
            return self

        def order_by(self, *args):
            assert args == ('-sequence',)
            return self

        def first(self):
            return source

    monkeypatch.setattr(jobs, 'CostVersion', NS(objects=Query()))


def test_actual_daily_calculation_is_reused():
    assert jobs._reusable_daily_cost(version(f'{jobs.COST_RULE_VERSION}-7-result'), 'same')


def test_payment_audit_of_real_daily_calculation_is_reused(monkeypatch):
    source_manager(monkeypatch, version(f'{jobs.COST_RULE_VERSION}-7-result'))
    assert jobs._reusable_daily_cost(audit(), 'same')


@pytest.mark.parametrize('source', [None, version('automatic-inbound-estimate'),
    version('manual-calculation'), version(f'{jobs.COST_RULE_VERSION}-7-result', 'changed'),
    version(f'{jobs.COST_RULE_VERSION}-7-result', issues=['费用重新计量失败：historical snapshot'])])
def test_audit_never_promotes_missing_old_manual_or_failed_calculation(monkeypatch, source):
    source_manager(monkeypatch, source)
    assert not jobs._reusable_daily_cost(audit(), 'same')


def test_changed_inputs_are_not_reused():
    assert not jobs._reusable_daily_cost(version(f'{jobs.COST_RULE_VERSION}-7-result'), 'different')


def test_missing_previous_is_not_reused():
    assert not jobs._reusable_daily_cost(None, 'same')
