"""Activate the staged Aliyun pilot only after its production preflight passes."""

import argparse
import json
import os
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import preflight_outreach_cycle_pilot as gate


MIGRATIONS = (
    "0054_outreach_cycle_snapshot",
    "0055_outreach_cycle_sent_evidence",
)
STAGE = Path("/opt/saas-collab/production/operations/outreach-cycle-pilot-ab37dc8eb8")
HEALTH = "https://xtsy.dingfengchuangyu.com/api/internal/health/"
PLAN_PROBE = """
import json
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
plan = MigrationExecutor(connection).migration_plan([("influencers", "0055_outreach_cycle_sent_evidence")])
print(json.dumps([[m.app_label, m.name, reverse] for m, reverse in plan]))
"""
CAPTURE = """
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone
from apps.influencers.models import OutreachTask
from apps.influencers.outreach_cycle_storage import outreach_cycle_detail
from apps.influencers.scopes import filter_queryset
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed
import json

t = OutreachTask.objects.get(tenant_id=1, task_no="DRJL480492", store_id=24,
                             external_product_id="1734462937175196934", status="completed", is_deleted=False)
auth = MarketplaceStoreAuthorization.objects.select_related("integration_config").get(
    tenant_id=t.tenant_id, store_id=t.store_id, platform="tiktok", status="active",
)
users = get_user_model().objects.filter(tenant_id=t.tenant_id, is_active=True)
users = (users.filter(pk=t.owner_id) | users.filter(is_superuser=True)).distinct()
allowed = []
for u in users:
    if (check_user_permission(u, "integrations.run_live_readonly")
            and filter_queryset(u, OutreachTask.objects.filter(pk=t.pk), "influencers.outreach.manage").exists()
            and integration_values_allowed(u, "integrations.run_live_readonly", platform="tiktok",
                environment=auth.integration_config.environment, regions=[auth.region],
                config_id=auth.integration_config_id, store_id=auth.store_id)):
        allowed.append(u.pk)
if len(allowed) != 1:
    raise RuntimeError("Expected one eligible pilot credential context")
call_command("capture_outreach_cycle_samples", tenant_id=1, task_id=t.pk, actor_id=allowed[0],
             capture_completed_window=True, commit=True)
verified = outreach_cycle_detail(t)
if not verified or verified.get("source") != "application_create_time" or verified.get("applications") is None:
    raise RuntimeError("No verified task-window observation")
print(json.dumps({"task": t.task_no, "detail": verified}, default=str))
"""


def shell(code, *, timeout=45):
    return gate.docker("exec", "-e", "PYTHONDONTWRITEBYTECODE=1", gate.APP_CONTAINER,
                       "timeout", str(timeout - 5), "python", "manage.py", "shell", "--verbosity", "0", "-c", code,
                       timeout=timeout)


def only_migration_plan(plan):
    return plan == [["influencers", name, False] for name in MIGRATIONS]


def rewritten_index(index, manifest):
    gate.check_import_map(index)
    old = json.dumps(gate.ASSET_KEY).encode() + b":" + json.dumps("/assets/" + gate.FRONTEND_BEFORE).encode()
    new = json.dumps(gate.ASSET_KEY).encode() + b":" + json.dumps("/assets/" + manifest["frontend"]["asset"]).encode()
    if index.count(old) != 1:
        raise ValueError("The exact import-map pair is not unique")
    out = index.replace(old, new, 1)
    if out.count(new) != 1:
        raise ValueError("Pilot import-map entry is ambiguous")
    return out


def install(container, path, candidate, directory, expected_sha):
    if expected_sha is None:
        gate.docker("exec", container, "test", "!", "-e", path)
    elif gate.sha(gate.docker("exec", container, "cat", path)) != expected_sha:
        raise ValueError("Live file changed before installation: " + path)
    stage = path + ".outreach-cycle-next"
    gate.docker("exec", container, "test", "!", "-e", stage)
    local = directory / ("file-" + gate.sha(path.encode())[:16])
    local.write_bytes(candidate)
    local.chmod(0o644)
    gate.docker("cp", str(local), container + ":" + stage)
    if gate.sha(gate.docker("exec", container, "cat", stage)) != gate.sha(candidate):
        raise ValueError("Container staging bytes differ")
    gate.docker(
        "exec", container, "sh", "-ec",
        'test ! -L "$1"; if test -z "$3"; then test ! -e "$1"; else '
        'test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; fi; mv -- "$2" "$1"',
        "activate-if-matching", path, stage, expected_sha or "",
    )


def restore(container, path, before, data, directory):
    if before is None:
        if gate.sha(gate.docker("exec", container, "cat", path)) != gate.sha(data):
            raise ValueError("Cannot restore a changed file")
        gate.docker("exec", container, "rm", "--", path)
    else:
        install(container, path, before, directory, gate.sha(data))


def public_health():
    data = subprocess.check_output(["curl", "--fail", "--silent", "--show-error", "--max-time", "12", HEALTH])
    if json.loads(data).get("success") is not True:
        raise ValueError("Production HTTP health check failed")


def activate(artifact, directory):
    manifest = gate.read_package(artifact)
    result = subprocess.run(
        ["python3", "-B", str(Path(__file__).resolve().with_name("preflight_outreach_cycle_pilot.py")),
         "--artifact", str(artifact)],
        check=True, capture_output=True, timeout=180,
    )
    receipt = json.loads(result.stdout)
    if receipt.get("preflight_ready") is not True:
        raise ValueError("Production preflight did not authorize activation")
    (directory / "preflight.json").write_text(json.dumps(receipt, indent=2) + "\n")
    public_health()
    index_path = gate.WEB_ROOT + "/index.html"
    index = gate.docker("exec", gate.WEB_CONTAINER, "cat", index_path)
    new_index = rewritten_index(index, manifest)
    backend_changes = []
    frontend_changes = []
    schema_attempted = False
    reloaded = False
    capture = None
    with tarfile.open(artifact) as package:
        try:
            for relative, values in manifest["backend"].items():
                path = "/app/" + relative
                candidate = package.extractfile("backend/" + relative).read()
                before_sha = values["before_sha256"]
                before = gate.docker("exec", gate.APP_CONTAINER, "cat", path) if before_sha else None
                if before is not None:
                    (directory / (Path(path).name + ".before")).write_bytes(before)
                install(gate.APP_CONTAINER, path, candidate, directory, before_sha)
                backend_changes.append((path, before, candidate))
            plan = json.loads(shell(PLAN_PROBE).decode().splitlines()[-1])
            if not only_migration_plan(plan):
                raise ValueError("Production migration plan is not limited to the two new pilot tables")
            # Rebind backup freshness immediately before the only schema mutation.
            current_backup = gate.check_backup(json.loads(gate.LATEST_BACKUP.read_text()), datetime.now(timezone.utc))
            if current_backup["run_id"] != receipt["backup"]["run_id"]:
                raise ValueError("Backup changed after preflight")
            schema_attempted = True
            migration = gate.docker("exec", gate.APP_CONTAINER, "timeout", "120", "python", "manage.py",
                                     "migrate", "influencers", MIGRATIONS[-1], "--noinput", timeout=135)
            (directory / "migrate.txt").write_bytes(migration)
            if json.loads(shell(PLAN_PROBE).decode().splitlines()[-1]):
                raise ValueError("Pilot migrations did not complete")
            capture = json.loads(shell(CAPTURE, timeout=125).decode().splitlines()[-1])
            (directory / "capture.json").write_text(json.dumps(capture, indent=2) + "\n")
            gate.docker("kill", "--signal=HUP", gate.APP_CONTAINER)
            reloaded = True
            public_health()
            filename = manifest["frontend"]["asset"]
            frontend = package.extractfile("frontend/" + filename).read()
            asset_path = gate.WEB_ROOT + "/assets/" + filename
            install(gate.WEB_CONTAINER, asset_path, frontend, directory, None)
            frontend_changes.append((asset_path, None, frontend))
            (directory / "index.html.before").write_bytes(index)
            install(gate.WEB_CONTAINER, index_path, new_index, directory, gate.INDEX_SHA)
            frontend_changes.append((index_path, index, new_index))
            url = "https://xtsy.dingfengchuangyu.com/assets/" + filename
            public_frontend = subprocess.check_output(["curl", "--fail", "--silent", "--max-time", "12", url])
            if gate.sha(public_frontend) != manifest["frontend"]["sha256"]:
                raise ValueError("Public bundle hash differs after activation")
            public_health()
        except Exception as error:
            rollback_errors = []
            for path, before, candidate in reversed(frontend_changes):
                try:
                    restore(gate.WEB_CONTAINER, path, before, candidate, directory)
                except Exception as rollback_error:
                    rollback_errors.append(type(rollback_error).__name__ + " " + path)
            for path, before, candidate in reversed(backend_changes):
                if schema_attempted and "/migrations/" in path:
                    continue
                try:
                    restore(gate.APP_CONTAINER, path, before, candidate, directory)
                except Exception as rollback_error:
                    rollback_errors.append(type(rollback_error).__name__ + " " + path)
            if reloaded:
                try:
                    gate.docker("kill", "--signal=HUP", gate.APP_CONTAINER)
                except Exception as rollback_error:
                    rollback_errors.append(type(rollback_error).__name__ + " Gunicorn reload")
            (directory / "failure.json").write_text(json.dumps({
                "failure_type": type(error).__name__, "schema_attempted": schema_attempted,
                "application_rollback_errors": rollback_errors,
            }, indent=2) + "\n")
            (directory / "status").write_text(
                "ROLLBACK_INCOMPLETE_MANUAL_CHECK_REQUIRED\n" if rollback_errors
                else "ROLLED_BACK_APP_KEEP_ADDITIVE_SCHEMA_IF_APPLIED\n"
            )
            raise
    (directory / "status").write_text("ACTIVATED_BROWSER_AND_REVIEW_AUDIT_REQUIRED\n")
    print(json.dumps({"status": "activated", "capture": capture, "public_asset": manifest["frontend"]["asset"]}))


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true", required=True)
    parser.parse_args()
    if os.geteuid() != 0 or STAGE.resolve() != STAGE:
        raise SystemExit("Must run from the reviewed root-owned release directory")
    with (STAGE / "activation.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run = STAGE / ("activation-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        run.mkdir(mode=0o700)
        activate(STAGE / "single-task.tar", run)


if __name__ == "__main__":
    main()
