"""Test-only migration paths added after the frozen build baselines."""

POST_BASELINE_MIGRATIONS = frozenset({
    "apps/influencers/migrations/0044_outreach_cycle_snapshot.py",
    "apps/influencers/migrations/0045_outreach_cycle_sent_evidence.py",
})
