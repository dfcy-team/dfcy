"""Authenticated station callbacks only. CI events are hints, never release grants."""
import hmac
import json
import re
import time

import delta
from application_paths import classify
from approved_delivery import github_snapshot, on_sealed, require


WORKFLOWS = {
    310562800: ".github/workflows/phase2-ci.yml",
    311188731: ".github/workflows/phase3-ci.yml",
}
SPECIAL = re.compile(
    r"migration|permission|settings|finance|payment|credential|management|accounts|auth|"
    r"config|celery|__init__|models|schedule|runner|inventory|secret|billing|security",
    re.I,
)


def workflow_run(run_id, read):
    require(type(run_id) is int and run_id > 0, "invalid run")
    run = read(f"actions/runs/{run_id}")
    require(run["id"] == run_id and run["workflow_id"] in WORKFLOWS
            and run["path"] == WORKFLOWS[run["workflow_id"]]
            and run["event"] == "pull_request" and run["run_attempt"] == 1
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == delta.REPO
            and run["status"] == "completed" and run["conclusion"] == "success"
            and len(run["pull_requests"]) == 1, "untrusted CI run")
    pr = run["pull_requests"][0]
    require(pr["base"]["ref"] == "main" and pr["head"]["sha"] == run["head_sha"]
            and all(re.fullmatch("[0-9a-f]{40}", pr[k]["sha"]) for k in ("base", "head")),
            "CI target mismatch")
    return run, pr


def verify_inputs(pr, checks, read):
    number = pr["number"]
    files = read(f"pulls/{number}/files?per_page=100")
    require(0 < len(files) == pr["changed_files"] <= 100, "incomplete file list")
    runtime = False
    for file in files:
        path = file["filename"]
        require(file["status"] in ("added", "modified"), "non-incremental change")
        if classify(path) != "evidence":
            require(not SPECIAL.search(path), "special review")
            runtime = True
    require(runtime, "nothing to deploy")

    seen = set()
    runs = {}
    for c in checks:
        if c["name"] not in delta.CHECKS:
            continue
        url = re.fullmatch(r"https://github\.com/dfcy-team/dfcy/actions/runs/([1-9]\d*)/job/([1-9]\d*)",
                           c["details_url"])
        require(url and int(url[2]) == c["id"] and c["name"] not in seen, "ambiguous check")
        seen.add(c["name"])
        run_id = int(url[1])
        if run_id not in runs:
            runs[run_id] = workflow_run(run_id, read)
        run, source = runs[run_id]
        require(c["check_suite"]["id"] == run["check_suite_id"] and source["number"] == number
                and all(source[k]["sha"] == pr[k]["sha"] for k in ("head", "base")),
                "unrelated CI run")
    require(seen == delta.CHECKS and len(runs) == 2
            and {r["workflow_id"] for r, _ in runs.values()} == set(WORKFLOWS), "CI coverage")
    return sorted(runs)


def verify_decision(host, seal):
    """The installed station independently verifies the grant and current hold ledger."""
    require(seal["review"] is None and re.fullmatch("[0-9a-f]{64}", seal["policy_digest"])
            and isinstance(seal["ci_runs"], list) and len(seal["ci_runs"]) == 2
            and all(type(v) is int and v > 0 for v in seal["ci_runs"])
            and seal["ci_runs"][0] < seal["ci_runs"][1],
            "invalid CI seal")
    active = host.read_verified_ci_authorization(seal["role"], seal["pr"], seal["generation"])
    require(active["verdict"] == "AUTO_APPROVED" and active["risk"] == "ordinary"
            and active["repo"] == delta.REPO and active["held"] is False
            and active["issued_at"] <= time.time() < active["expires_at"] <= seal["expires_at"]
            and active["issued_at"] >= seal["issued_at"]
            and all(active[k] == seal[k] for k in (
                "role", "author", "pr", "base", "head", "generation", "artifact",
                "before", "after", "recovery", "policy_digest", "ci_runs")), "station authorization denied")


def request_candidate(host, role, number, head, base, run):
    """Only the station may admit work and atomically reconcile holds and replays."""
    snapshot = github_snapshot(number, head, read=delta.api, automated=True)
    require(snapshot["base"] == base and run in snapshot["ci_runs"], "stale event")
    require(host.authorize_ci_request(role, snapshot) is True, "identity not authorized")
    verdict = host.enqueue_ci_once(role, snapshot)
    require(verdict in ("QUEUED", "DUPLICATE", "HELD", "NOT_ENABLED"), "unconfirmed admission")
    return dict(pr=number, verdict=verdict, publish=False)


def on_workflow_run(peer_uid, body, signature, host):
    """Trusted station listener: peer_uid and webhook key never come from the request."""
    require(type(body) is bytes and 0 < len(body) <= 2**20
            and isinstance(signature, str) and re.fullmatch("sha256=[a-f0-9]{64}", signature),
            "webhook format")
    key = host.workflow_run_key()
    require(type(key) is bytes and len(key) >= 32, "webhook not enabled")
    expected = "sha256=" + hmac.digest(key, body, "sha256").hex()
    require(hmac.compare_digest(signature, expected), "webhook signature")
    event = json.loads(body)
    require(event["repository"]["full_name"] == delta.REPO, "wrong repository")
    if event["action"] != "completed":
        return None
    hint = event["workflow_run"]
    if (hint["workflow_id"] not in WORKFLOWS or hint["event"] != "pull_request"
            or hint["conclusion"] != "success"):
        return None
    run_id = hint["id"]
    _, pr = workflow_run(run_id, delta.api)
    return on_sealed(peer_uid, pr["number"], host,
                     expected_ci=(pr["head"]["sha"], pr["base"]["sha"], run_id))
