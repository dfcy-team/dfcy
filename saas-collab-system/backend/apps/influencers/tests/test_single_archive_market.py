from types import SimpleNamespace

import pytest
from rest_framework.exceptions import ValidationError

from apps.influencers import scopes


@pytest.mark.parametrize("market", ["马来西亚、菲律宾", "MY/PH", "PH, Philippines"])
def test_tiktok_new_multi_market_is_rejected_even_with_all_scope(monkeypatch, market):
    monkeypatch.setattr(scopes, "allowed_countries", lambda *_: None)
    with pytest.raises(ValidationError, match="只能选择一个"):
        scopes.validate_market(None, {"platform": "tiktok", "profile": {"market": market}}, "influencers.manage")


def test_tiktok_legacy_market_can_be_left_untouched_or_replaced_with_one_authorized_country(monkeypatch):
    monkeypatch.setattr(scopes, "allowed_countries", lambda *_: {"PH"})
    monkeypatch.setattr(scopes, "require_object", lambda *_: None)
    archive = SimpleNamespace(platform="tiktok", profile=SimpleNamespace(market="马来西亚、菲律宾"))
    for profile in ({"profile_notes": "reviewed"}, {"market": "菲律宾"}):
        scopes.validate_market(None, {"profile": profile}, "influencers.manage", instance=archive)
    with pytest.raises(ValidationError, match="超出范围"):
        scopes.validate_market(None, {"profile": {"market": "MY"}}, "influencers.manage", instance=archive)
    assert archive.profile.market == "马来西亚、菲律宾"


def test_other_platform_keeps_existing_market_rules(monkeypatch):
    monkeypatch.setattr(scopes, "allowed_countries", lambda *_: None)
    scopes.validate_market(None, {"platform": "facebook", "profile": {"market": "MY/PH"}}, "influencers.manage")
