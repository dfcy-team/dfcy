"""Run the installed collector against the current backend, retaining a private host copy."""
import json
import os
import subprocess
from pathlib import Path

os.umask(0o077)
root = Path(__file__).resolve().parent
source = root / "refresh_outreach_applications.py"
backup = root / "last-report.json"
container = subprocess.check_output(["docker", "inspect", "-f", "{{.Id}}", "production-backend-1"],
                                    text=True).strip()
app = "/app/apps/influencers/"
path = app + "daily_applications.json"
docker = ["docker", "exec", container]
subprocess.run(docker + ["grep", "-q", "def daily_applications(", app + "outreach_core.py"], check=True)
if subprocess.run(docker + ["test", "-f", path]).returncode:
    json.loads(backup.read_bytes())
    subprocess.run(["docker", "cp", str(backup), container + ":" + path + ".restore"], check=True)
    subprocess.run(docker + ["mv", "-n", path + ".restore", path], check=True)
entry = """import sys, django
django.setup()
ns = {"__file__": "/app/apps/influencers/management/commands/refresh_outreach_applications.py"}
exec(compile(sys.stdin.buffer.read(), ns["__file__"], "exec"), ns)
print(ns["Command"]().handle(tenant_id=1, actor_id=1, commit=True))
"""
subprocess.run(["docker", "exec", "-i", container, "timeout", "300", "python", "-c",
                'import os; os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings.dev")\n' + entry],
               input=source.read_bytes(), check=True)
data = subprocess.check_output(docker + ["cat", path])
if not isinstance(json.loads(data), dict):
    raise ValueError("Invalid report")
temp = backup.with_suffix(".tmp")
temp.write_bytes(data)
temp.replace(backup)
