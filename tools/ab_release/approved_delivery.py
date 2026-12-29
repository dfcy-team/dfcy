"""Trusted-host adapter only. Never load from a pull request checkout."""
import re
import time
from functools import partial

import delta


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def github_snapshot(number, head, read=None, *, automated=False):
    if read is None:
        read = delta.api
    pr = read(f"pulls/{number}")
    author = pr["user"]["login"]
    base = read("git/ref/heads/main")["object"]["sha"]
    require(pr["state"] == "open" and not pr["draft"] and pr["number"] == number
            and pr["mergeable"] is True and pr["auto_merge"] is None
            and all(pr[k]["repo"]["full_name"] == delta.REPO for k in ("base", "head"))
            and pr["base"]["ref"] == "main" and pr["base"]["sha"] == base
            and pr["head"]["sha"] == head, "stale PR")
    require(read(f"compare/{base}...{head}?per_page=1")["status"] == "ahead", "refresh base")
    reviews = read(f"pulls/{number}/reviews?per_page=100")
    require(len(reviews) < 100, "review overflow")
    latest = {r["user"]["login"]: r for r in reviews if r["state"] != "COMMENTED"}
    approvals = [r["id"] for name, r in latest.items() if name == "torreydy-doo"
                 and name != author and r["state"] == "APPROVED" and r["commit_id"] == head]
    require(not any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()), "changes requested")
    if automated:
        # The independent decision comes from the station, not the CI event.
        require(pr["mergeable_state"] == "clean", "branch protection")
    else:
        require(len(approvals) == 1, "independent approval required")
    runs = read(f"commits/{head}/check-runs?per_page=100")
    checks = runs["check_runs"]
    require(len(checks) == runs["total_count"] and delta.CHECKS <= {c["name"] for c in checks}
            and all(c["app"]["slug"] == "github-actions" and c["head_sha"] == head
                    and c["status"] == "completed" and c["conclusion"] == "success"
                    for c in checks), "CI not ready")
    status = read(f"commits/{head}/status")
    require(not status["total_count"] or status["state"] == "success", "status not ready")
    snapshot = dict(author=author, base=base, review=None if automated else approvals[0], head=head, pr=number)
    if automated:
        from ci_delivery import verify_inputs
        snapshot["ci_runs"] = verify_inputs(pr, checks, read)
        fresh = read(f"pulls/{number}")
        require(fresh["head"]["sha"] == head and fresh["base"]["sha"] == base
                and fresh["base"]["ref"] == "main" and fresh["state"] == "open"
                and not fresh["draft"] and fresh["mergeable_state"] == "clean"
                and read("git/ref/heads/main")["object"]["sha"] == base, "PR changed during checks")
    return snapshot


class BoundHost:
    """Recheck the server's seal and live approvals while holding the existing transaction lock."""

    def __init__(self, host, seal, snapshot):
        self.host = host
        self.seal = seal
        self.snapshot = snapshot

    def verify_and_prepare(self, role, number, head, generation):
        plan = self.host.verify_and_prepare(role, number, head, generation)
        for key in ("role", "pr", "head", "generation", "artifact", "before", "after", "recovery"):
            require(plan[key] == self.seal[key], "sealed plan changed")
        return plan

    def ready(self, action, plan):
        require(action == "deploy", "deploy only")
        current = self.snapshot(plan["pr"], plan["head"])
        require(all(current[k] == self.seal[k] for k in ("author", "base", "review", "pr", "head")),
                "review or baseline changed")
        require(self.host.ready(action, plan) is True, "host not ready")
        require(self.host.authorize_auto_delivery(self.seal) is True, "host policy denied")
        if self.seal.get("mode") == "ci":
            from ci_delivery import verify_decision
            require(current["ci_runs"] == self.seal["ci_runs"], "CI runs changed")
            verify_decision(self.host, self.seal)
        require(self.seal["issued_at"] <= time.time() < self.seal["expires_at"], "seal expired")
        return True

    def fingerprint(self):
        return self.host.fingerprint()

    def switch(self, action, plan):
        return self.host.switch(action, plan)

    def healthy(self, action, plan):
        return self.host.healthy(action, plan)


def on_sealed(peer_uid, number, host, *, expected_ci=None):
    """Called by the trusted release service, never with a client-provided seal or uid."""
    import transaction as tx

    require(type(number) is int and 0 < number < 100000000, "invalid PR")
    role = tx.ROLES[peer_uid]
    seal = host.read_verified_seal(role, number)
    if expected_ci is not None and seal is None:
        from ci_delivery import request_candidate
        return request_candidate(host, role, number, *expected_ci)
    require(seal["verdict"] == "CHECKED_NOT_DEPLOYED" and seal["publish"] is True
            and seal["role"] == role and seal["pr"] == number
            and re.fullmatch("[a-f0-9]{40}", seal["head"])
            and re.fullmatch("[a-f0-9]{32}", seal["generation"])
            and 0 < seal["expires_at"] - seal["issued_at"] <= 900
            and seal["issued_at"] <= time.time() < seal["expires_at"], "not sealed")
    if expected_ci is not None:
        head, base, run = expected_ci
        require(seal.get("mode") == "ci" and (seal["head"], seal["base"]) == (head, base)
                and run in seal["ci_runs"], "event and seal differ")
    require(seal.get("mode", "review") in ("ci", "review"), "unknown policy")
    snapshot = github_snapshot
    if seal.get("mode") == "ci":
        from ci_delivery import verify_decision
        verify_decision(host, seal)
        snapshot = partial(github_snapshot, automated=True)
    require(host.authorize_auto_delivery(seal) is True, "not authorized")
    command = f"deploy {number} {seal['head']} {seal['generation']}"
    return tx.execute(peer_uid, command, BoundHost(host, seal.copy(), snapshot))
