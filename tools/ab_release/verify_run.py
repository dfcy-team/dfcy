"""Trusted release checkout only. No deployment or PR code execution."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta

WORKFLOW = ".github/workflows/ab-reviewed-delta.yml"
LIMIT = 12 * 1024 * 1024


def unpack(raw, digest):
    delta.require(len(raw) <= LIMIT and "sha256:" + hashlib.sha256(raw).hexdigest() == digest, "archive digest")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        delta.require(len(entries) == 1 and entries[0].orig_filename == "reviewed-delta.json"
                      and entries[0].file_size <= LIMIT, "archive layout")
        return z.read(entries[0])


def identity(run, role):
    delta.require(role in ("A", "B") and re.fullmatch("[1-9][0-9]{0,19}", run), "request")
    base = delta.api("git/ref/heads/main")["object"]["sha"]
    workflow = delta.api("actions/workflows/ab-reviewed-delta.yml")
    info = delta.api("actions/runs/" + run)
    delta.require(workflow["path"] == WORKFLOW and workflow["state"] == "active"
                  and info["workflow_id"] == workflow["id"] and info["id"] == int(run)
                  and info["path"] == WORKFLOW and info["event"] == "workflow_dispatch"
                  and info["head_branch"] == "main" and info["head_sha"] == base
                  and info["repository"]["full_name"] == delta.REPO
                  and info["head_repository"]["full_name"] == delta.REPO
                  and info["status"] == "completed" and info["conclusion"] == "success"
                  and info["run_attempt"] == 1, "workflow identity")
    actor = info["actor"]["login"]
    delta.require(actor == "torreydy-doo" or delta.OWNERS.get(actor) == role, "dispatch owner")
    listing = delta.api("actions/runs/" + run + "/artifacts")
    delta.require(listing["total_count"] == len(listing["artifacts"]) == 1, "artifact count")
    item = listing["artifacts"][0]
    delta.require(item["name"] == "reviewed-delta-" + run and item["expired"] is False
                  and item["workflow_run"]["id"] == int(run) and 0 < item["size_in_bytes"] <= LIMIT
                  and type(item["id"]) is int and item["id"] > 0, "artifact identity")
    return base, actor, item["id"], item["digest"]


def verify(run, role, pr, head):
    pin = identity(run, role)
    base, actor, artifact, digest = pin
    url = "repos/" + delta.REPO + "/actions/artifacts/" + str(artifact) + "/zip"
    raw = subprocess.check_output(["gh", "api", url], timeout=60)
    received = unpack(raw, digest)
    env = dict(GITHUB_SHA=base, GITHUB_ACTOR=actor, GITHUB_RUN_ID=run)
    previous = os.environ.copy()
    try:
        os.environ.update(env)
        if json.loads(received).get('schema') == 2:
            expected = delta.package(pr, head, application=True)
        else:
            expected = delta.package(pr, head)
    finally:
        for key in env:
            if key in previous:
                os.environ[key] = previous[key]
            else:
                os.environ.pop(key, None)
    delta.require(delta.OWNERS[expected["author"]] == role, "PR owner")
    delta.require(received == json.dumps(expected, sort_keys=True).encode(), "source mismatch")
    delta.require(identity(run, role) == pin, "run drift")
    return dict(status="SOURCE_VERIFIED_NOT_DEPLOYED", run=run, artifact=artifact, digest=digest,
                pr=pr, head=head, base=base, role=role, review=expected["review"], files=len(expected["files"]))


if __name__ == "__main__":
    print(json.dumps(verify(*sys.argv[1:]), sort_keys=True))
