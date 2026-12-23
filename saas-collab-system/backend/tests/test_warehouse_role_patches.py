"""CI for the role-specific diff fragments; no production checkout or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import MagicMock
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2] / "docs/06_release/warehouse-nov-priority-20261222"


def chunks(role):
    result = []
    for line in (ROOT / f"{role}.patch").read_text(encoding="utf8").splitlines():
        if line.startswith("@@ "):
            result.append([])
        elif result and line.startswith((" ", "+")) and not line.startswith("+++ "):
            result[-1].append(line[1:])
    return ["\n".join(lines) + "\n" for lines in result]


def test_retry_and_admission():
    warehouse = chunks("warehouse-orders")
    helpers = warehouse[2].split("def _booked_ids", 1)[1].split("def process_next_lookup", 1)[0]
    retry = next(h for h in warehouse if "retry_scope =" in h)
    start = retry.index("            retry = permitted")
    body = dedent(retry[start:retry.index("            if candidate_ids", start)])
    with TemporaryDirectory() as tmp:
        dst = Path(tmp) / "candidate"
        dst.mkdir()
        (dst / "warehouse_unified.py").write_text("def _booked_ids" + helpers, encoding="utf8")
        (dst / "retry.py").write_text(body, encoding="utf8")
        for role in ("control", "warehouse-orders"):
            first, second = chunks(role)[:2]
            # Supply only the active queryset from the unchanged admission preamble.
            admission = first + "    active = SyncRun.objects.filter()\n" + second[second.index("    dispatches ="):]
            (dst / "warehouse_order_admission.py").write_text(admission, encoding="utf8")
            subprocess.run([sys.executable, "-B", str(ROOT / "verify_priority.py"), "--retry"],
                           cwd=tmp, check=True, timeout=60,
                           env={k: v for k, v in os.environ.items()
                                if k not in ("DJANGO_SETTINGS_MODULE", "PYTHONOPTIMIZE")})


def test_locked_affiliate_skipped():
    fragment, = chunks("affiliate-control")
    code = dedent(fragment[fragment.index("            locked ="):fragment.index("            log =")])
    runs = MagicMock()
    select = runs.objects.select_for_update
    select.return_value.filter.return_value.first.side_effect = [None, "free"]
    scope = dict(SyncRun=runs, rows=[SimpleNamespace(pk=i, tenant_id=1) for i in (1, 2)], seen=[])
    from textwrap import indent
    exec("for run in rows:\n" + indent(code, "    ") + "    seen.append(locked)", scope)
    assert scope["seen"] == ["free"]
    assert all(c.kwargs == {"skip_locked": True} for c in select.call_args_list)


def test_ads_tenant_read_lock():
    fragment, = chunks("ads-worker")
    from django.db import connection
    from unittest.mock import patch
    mapping = MagicMock()
    job = SimpleNamespace(resource_type="gmv_max_report", ads_mapping_id=1,
                          store_authorization_id=None, warehouse_authorization_id=None,
                          tenant_id=42, integration_config_id=2)
    scope = dict(RESOURCE="ads", TikTokAdsAdvertiserMapping=mapping, job=job, lock=True)
    with patch.object(connection, "vendor", "mysql"), patch.object(connection, "cursor") as cursor, \
            patch.object(connection.features, "has_select_for_update_of", True):
        exec(dedent(fragment), scope)
        sql, params = cursor.return_value.__enter__.return_value.execute.call_args.args
        assert sql.endswith("FOR SHARE") and params == [42]
        mapping.objects.select_for_update.assert_called_once_with(
            of=("self", "store", "store__platform", "integration_config"))
