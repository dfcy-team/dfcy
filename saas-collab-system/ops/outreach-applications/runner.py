"""Run the pending snapshot reconciliation against the current backend."""
import os
import subprocess
from pathlib import Path

os.umask(0o077)
root = Path(__file__).resolve().parent
source = root / "refresh_outreach_applications.py"
container = subprocess.check_output(["docker", "inspect", "-f", "{{.Id}}", "production-backend-1"],
                                    text=True).strip()
entry = """import sys, django
django.setup()
ns = {"__file__": "/app/apps/influencers/management/commands/refresh_outreach_applications.py"}
exec(compile(sys.stdin.buffer.read(), ns["__file__"], "exec"), ns)
print(ns["Command"]().handle(tenant_id=1, actor_id=1, commit=True))
"""
subprocess.run(["docker", "exec", "-i", container, "timeout", "300", "python", "-c",
                'import os; os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings.dev")\n' + entry],
               input=source.read_bytes(), check=True)
