"""Build a reviewed totals export from a fresh Feishu download and API snapshot."""
import json
import subprocess
from pathlib import Path

from dispatch_owner import apply_feed


def prepare(context, supplement=None):
    from outreach_daily_state import reconcile

    code = """
import json
from datetime import datetime
from django.db import connection
from apps.influencers.models import OutreachTask
from apps.influencers.target_invites import BJ, combined_counts
from apps.influencers.outreach_sends import send_counts
with connection.cursor() as cur:cur.execute('SET SESSION TRANSACTION READ ONLY')
q=OutreachTask.objects.filter(tenant_id=1,is_deleted=False,store__platform__platform_type='tiktok',
 started_at__gte=datetime(2026,12,1,tzinfo=BJ),status__in=['completed','in_progress'])
print(json.dumps({t.task_no:[t.pk,t.store_id,t.external_product_id,t.status,t.dispatch_time,
 t.finalized_at,combined_counts(t,send_counts(t))] for t in q},default=str))
"""
    raw = subprocess.check_output(context["ssh"] + [
        "sudo -n docker exec -i production-backend-1 python manage.py shell --verbosity 0 --interface python"
    ], input=code.encode(), timeout=60)
    selected = json.loads(raw)
    tasks = context["tasks"]
    by_no = {t[0]: t for t in tasks}
    invites = {}
    for no, (pk, store, product, state, start, end, data) in selected.items():
        task = by_no[no]
        if [task[i] for i in (7, 8, 2, 5, 3, 4)] != [pk, store, product, state, start, end]:
            raise ValueError("task changed: " + no)
        count = data.get("invite") if data and data.get("invite_source") == "TikTok" else None
        if count is None and supplement and no in supplement:
            row, stop = supplement[no]
            if row["binding"][:6] != [1, pk, store, no, product, start.replace(" ", "T")]:
                raise ValueError("incorrect API binding")
            if state == "completed" and context["fmt"](context["dt"](end)) != stop:
                raise ValueError("incorrect API cutoff")
            count = row["invite"]
        if count is None:
            raise ValueError("API not ready: " + no)
        invites[no] = state, count

    rows = [r for r in context["rows"] if r[0] == 1]
    _, details, ledger, _, _ = reconcile(tasks, rows, context["now"], {})
    for row in context["detail"]:
        if row[6] == 2 and row[1] == "计入" and row[0] not in selected:
            if any(r[-1] == row[-1] and selected.keys() & set(r[0].split(",")) for r in details):
                raise ValueError("already credited to another task")
    changes = apply_feed(Path(context["folder"]) / "outreach-totals.sqlite3",
                         tasks, rows, details, ledger, selected, invites)
    print("tasks", len(selected), "API", sum(x[1] for x in invites.values()),
          "attributed", len(changes), list(changes.values()))


if __name__ == "__main__":
    import runpy
    import sys

    downloader = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(downloader.parent))
    prepare(runpy.run_path(str(downloader)))
