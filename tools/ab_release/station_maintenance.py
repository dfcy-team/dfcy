"""Evidence and maintenance hooks for the trusted station. No privileged CLI."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import delta
from delta import require
from verify_run import LIMIT, WORKFLOW, unpack


def digest(data):
    return hashlib.sha256(data).hexdigest()


def binding(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def inspect_bundle(objects, bundle, before, after):
    """Read the candidate in a scratch object store. Never write to the donor repository."""
    require(before != after and all(re.fullmatch("[a-f0-9]{40}", x) for x in (before, after)), "commits")
    require(0 < len(bundle) <= 128 * 1024**2, "bundle size")
    objects = Path(objects).resolve(strict=True)
    require(objects.name == "objects" and os.pathsep not in str(objects).replace(objects.drive, ""), "objects")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects),
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="")
    with tempfile.TemporaryDirectory() as temp:
        def git(*args):
            return subprocess.check_output(["git", "-c", "core.hooksPath=" + os.devnull,
                                            "-c", "transfer.fsckObjects=true", *args],
                                           cwd=temp, env=env, timeout=120, stderr=subprocess.PIPE)

        git("init", "--bare", "--template=", ".")
        path = Path(temp) / "candidate.bundle"
        path.write_bytes(bundle)
        git("bundle", "verify", str(path))
        require(git("bundle", "list-heads", str(path)).splitlines() ==
                [f"{after} refs/remotes/origin/main".encode()], "bundle ref")
        git("bundle", "unbundle", str(path))
        git("merge-base", "--is-ancestor", before, after)
        commits = git("rev-list", "--reverse", before + ".." + after).decode().splitlines()
        changes = git("diff-tree", "--no-ext-diff", "-r", "--no-renames", "--no-abbrev",
                      "--raw", "-z", before, after)
        files = git("diff-tree", "--name-only", "-r", "--no-renames", "-z", before, after).split(b"\0")[:-1]
        require(commits and files and changes, "empty update")
        def tree(sha):
            return git("rev-parse", sha + "^{tree}").decode().strip()
        return dict(repo=delta.REPO, before=before, after=after, before_tree=tree(before),
                    after_tree=tree(after), commits=commits, bundle=digest(bundle),
                    delta=digest(changes), files=[x.decode("utf8") for x in files])


def archive(artifact_id):
    return subprocess.check_output(["gh", "api", f"repos/{delta.REPO}/actions/artifacts/{artifact_id}/zip"],
                                   timeout=60)


def inspect_hold(receipt, role, read=delta.api, download=archive):
    """Identify a historical hold, not a substitute for verify_run.verify or a seal."""
    run = receipt["run"]
    reason = receipt["result"]
    require(role in ("A", "B") and receipt["role"] == role and re.fullmatch("[1-9][0-9]{0,19}", run)
            and receipt["publish"] is False and receipt["verdict"] == "HOLD_NO_RETRY"
            and reason["action"] == "REFRESH_STATION_NO_RETRY" and reason["kind"] == "MainBindingConflict"
            and reason["reason"] == "MAIN_RELEASE_INPUTS_CHANGED", "not a baseline hold")
    workflow = read("actions/workflows/ab-reviewed-delta.yml")
    info = read("actions/runs/" + run)
    require(workflow["path"] == WORKFLOW and workflow["state"] == "active"
            and info["workflow_id"] == workflow["id"] and info["path"] == WORKFLOW
            and info["repository"]["full_name"] == info["head_repository"]["full_name"] == delta.REPO
            and info["id"] == int(run) and info["run_attempt"] == 1
            and info["head_branch"] == "main" and info["event"] == "workflow_dispatch"
            and info["status"] == "completed" and info["conclusion"] == "success", "historical run")
    listing = read("actions/runs/" + run + "/artifacts")
    require(listing["total_count"] == len(listing["artifacts"]) == 1, "artifact count")
    item = listing["artifacts"][0]
    require(item["name"] == "reviewed-delta-" + run and item["expired"] is False
            and item["workflow_run"]["id"] == int(run) and 0 < item["size_in_bytes"] <= LIMIT
            and type(item["id"]) is int and item["id"] > 0, "historical artifact")
    data = json.loads(unpack(download(item["id"]), item["digest"]))
    require(data["schema"] in (1, 2) and data["repo"] == delta.REPO and data["run"] == run
            and data["base"] == info["head_sha"] and delta.OWNERS.get(data["author"]) == role
            and info["actor"]["login"] in (data["author"], "torreydy-doo")
            and type(data["pr"]) is int and 0 < data["pr"] < 10**8
            and all(re.fullmatch("[a-f0-9]{40}", data[k]) for k in ("base", "head")), "source mismatch")
    pr = read("pulls/" + str(data["pr"]))
    require(pr["number"] == data["pr"] and pr["user"]["login"] == data["author"]
            and pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == delta.REPO
            and pr["base"]["ref"] == "main", "PR mismatch")
    main = read("git/ref/heads/main")["object"]["sha"]
    require(all(re.fullmatch("[a-f0-9]{40}", sha) for sha in (main, pr["head"]["sha"], pr["base"]["sha"])),
            "current refs")
    return dict(role=role, run=run, receipt=binding(receipt), artifact=item["digest"],
                pr=data["pr"], head=data["head"], base=data["base"], current_head=pr["head"]["sha"],
                pr_base=pr["base"]["sha"], current_base=main, needs_rebuild=True, publish=False)


def maintain(peer_uid, ticket, station):
    """Server callback. The only request parameter is an existing station ticket ID."""
    require(re.fullmatch("[0-9a-f]{32}", ticket), "ticket")
    with station.production_lock():
        # No paths, commands, policy flags, or client-selected identities cross this boundary.
        grant = station.read_verified_maintenance_ticket(peer_uid, ticket)
        require(grant["id"] == ticket and grant["action"] == "station-refresh"
                and grant["repo"] == delta.REPO, "ticket binding")
        old, new = station.active_version(), station.main_sha()
        require(old["commit"] == grant["before"] and new == grant["after"], "ticket versions")
        plan = inspect_bundle(station.objects, station.verified_bundle(ticket), old["commit"], new)
        require(old["tree"] == plan["before_tree"] and old["commit"] == plan["before"]
                and plan["after"] == new and binding(plan) == grant["plan"], "baseline drift")
        restore = station.capture_verified_recovery(old)
        require(re.fullmatch("[0-9a-f]{64}", restore), "recovery")
        target = dict(commit=new, tree=plan["after_tree"])
        candidate = station.prepare_verified_station(ticket, plan)
        require(candidate == grant["candidate"] and re.fullmatch("[0-9a-f]{64}", candidate), "candidate")
        require(station.active_version() == old and station.main_sha() == new
                and station.authorize_refresh(peer_uid, ticket, binding(plan), candidate, restore) is True,
                "refresh denied")
        # Claim must be durable before switching. Unknown outcomes stay pending; never resubmit.
        require(station.claim_once(ticket, old, target, candidate, restore) is True, "pending or duplicate")
        require(station.activate_if_current(old, candidate) is True, "unknown switch")
        require(station.active_version() == target, "unknown version")
        healthy = station.healthy(target)
        if healthy is False:
            require(station.restore_if_current(target, restore) is True
                    and station.active_version() == old and station.healthy(old) is True, "unknown recovery")
        else:
            require(healthy is True and station.active_version() == target, "unknown health")
        return station.record_result(ticket, "UPDATED" if healthy else "RESTORED", binding(plan))


def reconcile(peer_uid, ticket, station):
    """No retries or ledger rewrites. Reconciliation can only request a fresh preflight."""
    require(re.fullmatch("[0-9a-f]{32}", ticket), "ticket")
    with station.production_lock():
        grant = station.read_verified_maintenance_ticket(peer_uid, ticket)
        require(grant["id"] == ticket and grant["action"] == "reconcile-no-effect"
                and grant["repo"] == delta.REPO, "reconciliation ticket")
        receipt = station.original_result(grant["role"], grant["run"])
        evidence = inspect_hold(receipt, grant["role"], station.read_github, station.download_archive)
        live = station.active_version()
        require(evidence["run"] == grant["run"] and binding(evidence) == grant["evidence"]
                and live == grant["station"] and live["commit"] == evidence["current_base"] == station.main_sha()
                and station.healthy(live) is True, "reconciliation drift")
        require(station.confirm_no_effect(ticket, evidence) is True, "unresolved deployment")
        # In one transaction, check ticket expiry, original receipt, outstanding work and owner.
        require(station.append_recheck_once(peer_uid, ticket, evidence, live) is True, "recheck not recorded")
        return dict(pr=evidence["pr"], run=evidence["run"], verdict="NEEDS_NEW_PREFLIGHT", publish=False)
