"""Read-only host preflight for the staged Aliyun outreach pilot."""

import argparse
import json
import re
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from prepare_outreach_cycle_pilot import ADD, APP, BASE, FRONTEND_BASE, FRONTEND_BEFORE, REPLACE, sha


STAGED_SHA = "90326bd6a00b4f12b94b126295b958affc6cf5e1d02e20565a6f17d42f31977d"
INDEX_SHA = "eae30888731b87acd7989ec7b7eed972b056f7a3992f7692643c3e22d4e4e0f6"
ASSET_KEY = "/assets/OutreachTaskList---oGAzJE.js"
APP_CONTAINER = "production-backend-1"
WEB_CONTAINER = "production-frontend-1"
WEB_ROOT = "/usr/share/nginx/html"
LATEST_BACKUP = Path("/opt/saas-collab/production/.simple-sql-backup/latest.json")
TIMEZONE = ZoneInfo("Asia/Shanghai")
DB_PROBE = """
import json
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from apps.influencers.models import OutreachTask

applied = MigrationRecorder(connection).applied_migrations()
required = [("influencers", "0053_tiktok_video_evidence_oss"), ("masterdata", "0022_merge_local_fx_vm370"),
            ("tenants", "0002_department_leader_and_more")]
new = [("influencers", "0054_outreach_cycle_snapshot"), ("influencers", "0055_outreach_cycle_sent_evidence")]
new_tables = {"influencers_outreachcyclesnapshot", "influencers_outreachcyclesentevidence"}
task = OutreachTask.objects.filter(tenant_id=1, task_no="DRJL480492", store_id=24,
                                  status="completed", is_deleted=False).first()
print(json.dumps({
    "vendor": connection.vendor,
    "old_dependencies_present": all(key in applied for key in required),
    "new_migrations_absent": not any(key in applied for key in new),
    "new_tables_absent": not (new_tables & set(connection.introspection.table_names())),
    "task_eligible": bool(task and task.external_product_id == "1734462937175196934"
                          and task.started_at and task.finalized_at and task.started_at < task.finalized_at),
}))
"""


def docker(*args, timeout=45):
    result = subprocess.run(["docker", *args], capture_output=True, check=True, timeout=timeout)
    return result.stdout


def check_backup(receipt, now):
    if (receipt.get("status") != "success" or receipt.get("format") != "simple-sql-backup.v1"
            or type(receipt.get("export_exit_code")) is not int or receipt["export_exit_code"] != 0
            or receipt.get("remote_size_confirmed") is not True
            or type(receipt.get("compressed_bytes")) is not int or receipt["compressed_bytes"] <= 0):
        raise ValueError("No successful SQL backup with verified remote size")
    finished = datetime.fromisoformat(receipt["completed_at"])
    if (finished.utcoffset() is None or not timedelta(0) <= now - finished <= timedelta(hours=4)
            or finished.astimezone(TIMEZONE).date() != now.astimezone(TIMEZONE).date()):
        raise ValueError("No fresh same-day production backup")
    if not re.fullmatch(r"\d{8}t\d{6}z-[0-9a-f]{16}", receipt.get("run_id", "")):
        raise ValueError("Invalid backup run identifier")
    return {"run_id": receipt["run_id"], "completed_at": finished.isoformat(),
            "remote_size_confirmed": True, "restore_verified": receipt.get("restore_verified") is True}


def check_import_map(index):
    if sha(index) != INDEX_SHA:
        raise ValueError("Production index differs from the reviewed hotfix state")
    matches = re.findall(rb'<script type="importmap">(.*?)</script>', index, re.S)
    targets = [mapping[ASSET_KEY] for raw in matches
               for mapping in [json.loads(raw).get("imports", {})] if ASSET_KEY in mapping]
    if targets != ["/assets/" + FRONTEND_BEFORE]:
        raise ValueError("The task bundle no longer maps to the approved sample-sender asset")


def read_package(path):
    if sha(path.read_bytes()) != STAGED_SHA:
        raise ValueError("Staged artifact SHA-256 mismatch")
    with tarfile.open(path, mode="r:") as package:
        manifest = json.load(package.extractfile("manifest.json"))
        expected = {APP + suffix for suffix in (*REPLACE, *ADD)}
        if (set(manifest["backend"]) != expected or manifest["task_no"] != "DRJL480492"
                or manifest["base_commit"] != BASE or manifest["frontend"]["before_sha256"] != FRONTEND_BASE):
            raise ValueError("Staged artifact scope mismatch")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True, type=Path)
    options = parser.parse_args()
    manifest = read_package(options.artifact)
    if any(docker("inspect", "-f", '{{index .Config.Labels "org.opencontainers.image.revision"}}', name)
           .decode().strip() != BASE for name in (APP_CONTAINER, WEB_CONTAINER)):
        raise ValueError("The production image revision changed")
    for p, item in manifest["backend"].items():
        if item["before_sha256"] is None:
            docker("exec", APP_CONTAINER, "test", "!", "-e", "/app/" + p)
        elif sha(docker("exec", APP_CONTAINER, "cat", "/app/" + p)) != item["before_sha256"]:
            raise ValueError(f"Live code differs at {p}")
    index = docker("exec", WEB_CONTAINER, "cat", f"{WEB_ROOT}/index.html")
    check_import_map(index)
    if sha(docker("exec", WEB_CONTAINER, "cat", f"{WEB_ROOT}/assets/{FRONTEND_BEFORE}")) != FRONTEND_BASE:
        raise ValueError("The active sample-sender bundle changed")
    raw = docker("exec", "-e", "PYTHONDONTWRITEBYTECODE=1", APP_CONTAINER, "python",
                 "manage.py", "shell", "--verbosity", "0", "-c", DB_PROBE)
    database = json.loads(raw.decode().splitlines()[-1])
    if database.pop("vendor") != "mysql" or not all(database.values()):
        raise ValueError("Production database or pilot task does not match the expected baseline")
    evidence = {"artifact_sha256": STAGED_SHA, "live_files": "match", "database": database}
    try:
        evidence["backup"] = check_backup(json.loads(LATEST_BACKUP.read_text()), datetime.now(timezone.utc))
    except (OSError, KeyError, TypeError, ValueError) as error:
        return report(evidence, ready=False, reason=str(error))
    return report(evidence, ready=True)


def report(evidence, *, ready, reason=None):
    print(json.dumps({**evidence, "preflight_ready": ready, "reason": reason}, indent=2))
    return 0 if ready else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(report({}, ready=False, reason=str(error)))
