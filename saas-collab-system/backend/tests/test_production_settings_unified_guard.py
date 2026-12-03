import pytest
from apps.common.exceptions import BusinessRuleViolation
from apps.configcenter.views import _require_generic_mutation

@pytest.mark.parametrize("key", ["integrations.production.runtime", "integrations.hualei.contract_approved"])
def test_runtime_mutation_requires_unified_review_payload(key):
    with pytest.raises(BusinessRuleViolation):
        _require_generic_mutation(key)

def test_other_configuration_stays_available():
    _require_generic_mutation("unrelated.setting")
