from apps.influencers.outreach_cycle_invites import collect_target_invites


def search(product, status, token):
    assert product == "p"
    rows = {"VALID": [{"id": "one", "create_time": 15}], "CANCELING": [],
            "COMPLETED": [{"id": "two", "create_time": 19}, {"id": "outside", "create_time": 20}]}[status]
    return {"target_collaborations": rows, "total_count": len(rows)}


def detail(key):
    ids = {"one": ["a", "b"], "two": ["a", "c"]}[key]
    return {"id": key, "product_count": 1, "products": [{"id": "p"}],
            "creator_invited_count": len(ids), "creators": [{"creator_open_id": actor} for actor in ids]}


def test_target_invitation_recipient_dedup_and_window():
    result = collect_target_invites(product_id="p", start_epoch=10, end_epoch=20, search=search, detail=detail)
    assert result.complete and result.recipients == {"a", "b", "c"} and result.collaboration_count == 2


def test_missing_total_or_unproven_product_scope_is_not_a_zero():
    def ambiguous(key):
        return {**detail(key), "product_count": 2}

    assert not collect_target_invites(product_id="p", start_epoch=10, end_epoch=20,
                                      search=search, detail=ambiguous).complete
    assert not collect_target_invites(product_id="p", start_epoch=10, end_epoch=20,
                                      search=lambda *_: {"target_collaborations": []}, detail=detail).complete
