"""Issue one bounded request to an independently provisioned production broker."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = "dfcy-team/dfcy"
HEADS = {
    "755": "be62172dd0b824b41fa6a6283f3589ebb4426666",
    "756": "f5e9dc71ee9bdf21ead6aa61e16bb5da262cdd34",
    "768": "4706c543617e0d2f7000c075d1bab8ac43bf82fb",
    "767": "1d51cdce404d462bee43d7aa86806ea247627495",
}
CHECKS = {
    "Docker Compose placeholder configuration",
    "Repository safety and forbidden file guard",
    "Docker Compose configuration",
    "Frontend build without dependency lifecycle scripts",
    "RPA samples and Phase 3 documents",
    "Frontend build observation gate",
    "RPA samples and required documents",
    "Django and pytest",
    "Phase 3 Django, data quality, and pytest",
    "Repository safety and file guard",
}
BROKER = "/usr/local/libexec/dfcy-dev-b-release"
TARGETS = [
    "backend/apps/influencers/" + name + ".py"
    for name in ("services", "serializers", "views", "sample_import", "outreach_core")
] + [
    "outreach-applications/refresh_outreach_applications.py",
    "frontend/SampleFulfillmentList", "frontend/BdPerformanceConfig",
    "frontend/OutreachTaskList",
]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def api(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "repos/" + REPO + "/" + path], timeout=30
    ))


def verify(number, sha):
    route = "pulls/" + number
    pr = api(route)
    require(pr["state"] == "open" and not pr["draft"] and pr["head"]["sha"] == sha
            and pr["head"]["repo"]["full_name"] == REPO, "PR changed: " + number)
    reviews = api(route + "/reviews?per_page=100")
    require(len(reviews) < 100, "Review history requires manual inspection")
    decisions = {}
    for review in reviews:
        login = review["user"]["login"]
        if review["state"] in ("APPROVED", "DISMISSED", "CHANGES_REQUESTED"):
            decisions[login] = review
    approved = []
    for login, review in decisions.items():
        require(review["state"] != "CHANGES_REQUESTED", "Outstanding review")
        if (review["state"] == "APPROVED" and review["commit_id"] == sha
                and login != pr["user"]["login"] and review["user"]["type"] == "User"):
            role = api("collaborators/" + login + "/permission")
            if role["permission"] in ("admin", "maintain", "write"):
                approved.append(review["id"])
    require(approved, "No current authorized approval: " + number)
    runs = api("commits/" + sha + "/check-runs?per_page=100")
    checks = runs["check_runs"]
    require(len(checks) == runs["total_count"] and CHECKS <= {c["name"] for c in checks}
            and all(c["app"]["slug"] == "github-actions" and c["head_sha"] == sha
                    and c["conclusion"] == "success" for c in checks), "CI not green")
    return approved


def request(env):
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REF"] == "refs/heads/main"
            and env["GITHUB_RUN_ATTEMPT"] == "1"
            and env["GITHUB_EVENT_NAME"] == "workflow_dispatch", "Invalid dispatch")
    digest = env["MANIFEST"]
    require(re.fullmatch("[a-f0-9]{64}", digest), "Invalid manifest")
    approvals = {n: verify(n, h) for n, h in HEADS.items()}
    require(api("commits/main")["sha"] == env["GITHUB_SHA"], "Control branch changed")
    return dict(repository=REPO, control=env["GITHUB_SHA"], run=env["GITHUB_RUN_ID"],
                manifest=digest, heads=HEADS, approvals=approvals, targets=TARGETS)


def validate(receipt, binding, phase):
    require(receipt["binding"] == binding and receipt["phase"] == phase
            and receipt["ok"] is True, "Unverified broker response")
    for key in ("baseline", "rollback"):
        require(re.fullmatch("[a-f0-9]{64}", receipt[key]), "Missing release evidence")
    if phase == "release":
        for key in ("runtime", "health", "permissions", "sample", "DRJL480537", "collector"):
            require(receipt["checks"][key] is True, "Unverified runtime: " + key)


def main():
    binding = request(os.environ)
    if sys.argv[1:] == ["check"]:
        print(json.dumps(binding))
        return
    require(sys.argv[1:] == ["release"], "Unknown operation")
    # No repository code, deployment credentials or free-form commands pass to the broker.
    baseline = None
    for phase in ("preflight", "release"):
        result = subprocess.run(
            [BROKER, phase], input=json.dumps(dict(binding=binding, expected=baseline)),
            capture_output=True, text=True, timeout=420, check=True,
            env={"PATH": "/usr/bin:/bin"},
        )
        receipt = json.loads(result.stdout)
        validate(receipt, binding, phase)
        evidence = {k: receipt[k] for k in ("baseline", "rollback")}
        if phase == "preflight":
            baseline = evidence
            require(request(os.environ) == binding, "Approval or control drift")
        else:
            require(evidence == baseline, "Release binding drift")
        Path(phase + "-receipt.json").write_text(json.dumps(dict(binding=binding, **evidence)))


if __name__ == "__main__":
    main()
