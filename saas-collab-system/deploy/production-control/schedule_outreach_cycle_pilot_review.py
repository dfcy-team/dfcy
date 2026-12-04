"""Register or run one review for the already-active Aliyun outreach pilot."""

import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import activate_outreach_cycle_pilot as activation


UNIT = "saas-outreach-cycle-pilot-drjl480492-review"
TIMEZONE = ZoneInfo("Asia/Shanghai")
TASK_STATE = """
import json
from apps.influencers.models import OutreachTask
task = OutreachTask.objects.get(tenant_id=1, task_no="DRJL480492", store_id=24,
    external_product_id="1734462937175196934", status="completed", is_deleted=False)
assert task.started_at and task.finalized_at and task.started_at < task.finalized_at
print(json.dumps({"completed_at": task.finalized_at.isoformat()}))
"""
STAMP_PATH = Path("/etc/systemd/system")


def parse_completed_at(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("An aware completion timestamp is required")
    return dt.astimezone(timezone.utc)


def review_due(completed):
    return completed + timedelta(days=7)


def render_units(completed, path):
    if not path.is_absolute() or any(c.isspace() or c in "%\\\"'" for c in str(path)):
        raise ValueError("The installed review controller must have a literal, safe absolute path")
    calendar = review_due(completed).astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S Asia/Shanghai")
    # Round up the timer's second so it cannot trigger before a fractional completion cutoff.
    due = review_due(completed)
    if due.microsecond:
        calendar = (due + timedelta(seconds=1)).astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S Asia/Shanghai")
    service = (
        "[Unit]\nDescription=Verify the Aliyun outreach sample pilot after day seven\n"
        "After=docker.service network-online.target\n"
        "[Service]\nType=oneshot\n"
        f"ExecStart=/usr/bin/python3 -B {path} --run --expected-completed-at {completed.isoformat()}\n"
        "TimeoutStartSec=160\n"
    )
    timer = (
        "[Unit]\nDescription=One day-seven outreach pilot review\n"
        "[Timer]\n"
        f"OnCalendar={calendar}\nUnit={UNIT}.service\n"
        "Persistent=true\nAccuracySec=1s\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def require_active():
    valid = [
        run for run in activation.STAGE.glob("activation-*")
        if (run / "status").is_file() and (run / "status").read_text().strip()
        == "ACTIVATED_BROWSER_AND_REVIEW_AUDIT_REQUIRED" and (run / "capture.json").is_file()
    ]
    if len(valid) != 1 or json.loads((valid[0] / "capture.json").read_text()).get("task") != "DRJL480492":
        raise ValueError("The pilot has not been activated with a verified observation")
    return valid[0]


def register(run, completed, now):
    if now >= review_due(completed):
        raise ValueError("Past-due review requires an explicit operator check")
    service, timer = render_units(completed, Path(__file__).resolve())
    paths = [(STAMP_PATH / f"{UNIT}.service", service), (STAMP_PATH / f"{UNIT}.timer", timer)]
    if any(path.exists() or path.is_symlink() for path, _ in paths):
        raise ValueError("Review unit already exists; no overwrite performed")
    for path, content in paths:
        with path.open("x", encoding="ascii") as stream:
            stream.write(content)
        path.chmod(0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", f"{UNIT}.timer"], check=True)
    active = subprocess.run(
        ["systemctl", "show", f"{UNIT}.timer", "-p", "ActiveState", "-p", "NextElapseUSecRealtime"],
        check=True, capture_output=True, text=True,
    ).stdout
    if "ActiveState=active" not in active:
        raise ValueError("Review timer was not activated")
    report = {"unit": f"{UNIT}.timer", "review_due_at": review_due(completed).astimezone(TIMEZONE).isoformat(),
              "registered_at": now.isoformat(), "systemd": active.strip()}
    (run / "review-schedule.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


def run_review(run, completed):
    # Check the current task again in the same process that writes the review.
    guard = (
        "from datetime import datetime, timedelta\n"
        f"expected_completed = datetime.fromisoformat({completed.isoformat()!r})\n"
        "if (t.finalized_at != expected_completed or not expected_completed + timedelta(days=7)"
        " <= timezone.now() < expected_completed + timedelta(days=8)):\n"
        '    raise RuntimeError("Task completion or review window changed; no review written")\n'
    )
    anchor = 'call_command("capture_outreach_cycle_samples"'
    if activation.CAPTURE.count(anchor) != 1:
        raise ValueError("Capture command anchor changed")
    code = activation.CAPTURE.replace(anchor, guard + anchor, 1)
    data = json.loads(activation.shell(code, timeout=125).decode().splitlines()[-1])
    if not data.get("detail", {}).get("reviewed"):
        raise ValueError("Did not obtain a verified day-seven observation")
    with (run / "review.json").open("x") as stream:
        json.dump(data, stream)
    print(json.dumps({"task": data["task"], "reviewed": True}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--register", action="store_true")
    modes.add_argument("--run", action="store_true")
    parser.add_argument("--expected-completed-at")
    options = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Requires the release operator on the production host")
    run = require_active()
    data = json.loads(activation.shell(TASK_STATE).decode().splitlines()[-1])
    completed = parse_completed_at(data["completed_at"])
    if options.run:
        if completed != parse_completed_at(options.expected_completed_at or ""):
            raise SystemExit("Pilot task completion changed")
        run_review(run, completed)
    else:
        register(run, completed, datetime.now(timezone.utc))


if __name__ == "__main__":
    main()
