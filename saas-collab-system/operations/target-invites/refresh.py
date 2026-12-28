"""Run as a host oneshot. Publish only aggregate data on the read-only metrics mount."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

tenant = int(sys.argv[1])
container = sys.argv[2]
mounts = json.loads(subprocess.check_output(["docker", "inspect", "-f", "{{json .Mounts}}", container]))
folder, = [Path(m["Source"]) for m in mounts if m["Destination"] == "/run/saas-outreach" and not m["RW"]]
source = f"""
import django
django.setup()
from django.db import connection
from django.utils import timezone
from apps.influencers.target_invites import collect
import json
with connection.cursor() as cursor:
    cursor.execute("SET SESSION TRANSACTION READ ONLY")
print(json.dumps(collect({tenant}, timezone.now())))
"""
data = subprocess.check_output(["docker", "exec", "-i", container, "python", "-B", "-"],
                               input=source.encode(), timeout=3000)
report = json.loads(data)
if report["tenant"] != tenant or not (report["results"] or report["failed"]):
    raise RuntimeError("unexpected tenant or empty task scope")
dest = folder / f"target-invites-{tenant}.json"
if dest.exists() and json.loads(dest.read_bytes())["captured"] >= report["captured"]:
    raise RuntimeError("stale snapshot")
base = folder / "outreach-totals.sqlite3"
with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
    output.write(data)
    os.fchown(output.fileno(), base.stat().st_uid, base.stat().st_gid)
    os.fchmod(output.fileno(), base.stat().st_mode & 0o444)
os.replace(output.name, dest)
print(report["captured"], "ok", len(report["results"]), "failed", report["failed"])
sys.exit(int(bool(report["failed"])))
