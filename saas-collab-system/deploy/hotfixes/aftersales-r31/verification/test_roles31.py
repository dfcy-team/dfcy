from pathlib import Path
from importlib.util import spec_from_file_location, module_from_spec
import pytest
from tests.test_aftersales_actions import example
from tests import test_r29_read, test_r31
from apps.sales_management import services


def load(role, module):
    path = Path('../r31/stage') / role / (module.replace('.', '/') + '.py')
    spec = spec_from_file_location(module + '_r31', path)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize('role',['production-celery-history-1','production-celery-1','production-warehouse-sales-954','production-backend-1'])
def test_role(example,role,monkeypatch):
    adapter = load(role,'apps.integrations.adapters')
    service = load(role,'apps.sales_management.services')
    monkeypatch.setattr(test_r29_read,'M',adapter.MarketplaceRefundAdapter)
    monkeypatch.setattr(test_r29_read,'upsert_normalized_refund',service.upsert_normalized_refund)
    monkeypatch.setattr(services,'upsert_normalized_refund',service.upsert_normalized_refund)
    test_r29_read.test_shopee_summary_without_deadline(example)
    test_r31.test_same_revision_supplement(example)
