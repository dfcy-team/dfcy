import pytest
from apps.sales_management.inventory_age_math import apply_warning_thresholds, estimate_age


def test_configurable_age_boundary_is_strict_and_default_unchanged():
    receipts=[{'inbound_date':'2026-01-01','received_units':2}]
    assert estimate_age(2,receipts,'2026-05-01',warning_days=120)['over180_units']==0
    assert estimate_age(2,receipts,'2026-05-02',warning_days=120)['over180_units']==2
    assert estimate_age(2,receipts,'2026-05-02')['over180_units']==0


def test_projection_reuses_evidence_without_mutating_cache():
    row={'age':{'over180_units':0,'batches':[{'age_days':120,'remaining_units':2},{'age_days':121,'remaining_units':3}]},'on_hand':5}
    result=apply_warning_thresholds(row,120,60)
    assert result['age']['over180_units']==3
    assert result['warning_thresholds']=={'age_warning_days':120,'turnover_warning_days':60}
    assert row['age']['over180_units']==0
    assert 'warning_thresholds' not in row


@pytest.mark.parametrize('invalid',[0,-1,36501,True,1.5,'120',None])
def test_invalid_thresholds_rejected(invalid):
    with pytest.raises(ValueError):apply_warning_thresholds({'age':{}},invalid,90)
    with pytest.raises(ValueError):apply_warning_thresholds({'age':{}},180,invalid)
