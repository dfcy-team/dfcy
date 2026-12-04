from apps.influencers.creator_candidate_fields import creator_candidate_metrics


def test_projects_metrics_with_zero_and_preserves_currency():
    fields = creator_candidate_metrics({
        "avatar": {"url": "https://p16.tiktokcdn.com/avatar.webp"},
        "category_ids": ["60001", "invalid"],
        "avg_ec_video_view_count": 0,
        "avg_ec_live_uv": 56,
        "gmv": {"amount": "120.30", "currency": "MYR"},
        "unrelated": "not retained",
    })
    assert fields == {
        "avatar_url": "https://p16.tiktokcdn.com/avatar.webp",
        "category_ids": ["60001"],
        "avg_ec_video_view_count": 0,
        "avg_ec_live_uv": 56,
        "gmv": {"amount": "120.30", "currency": "MYR"},
    }
    assert creator_candidate_metrics(fields) == fields


def test_missing_invalid_data_is_not_rendered_as_zero():
    missing = creator_candidate_metrics({})
    assert creator_candidate_metrics({
        "avatar": {"url": "https://tiktokcdn.com.example.net/a"},
        "category_ids": [False, {}],
        "avg_ec_video_view_count": True,
        "avg_ec_live_uv": -1,
        "gmv": {"amount": "99"},
    }) == missing
    assert missing["avg_ec_video_view_count"] is None
    assert missing["gmv"] is None
