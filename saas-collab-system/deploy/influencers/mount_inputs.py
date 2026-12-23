"""Prepare reviewable inputs for the backend executor. Never touch a running container."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


IMPORT_HEAD = "6e7821a291b9d53d3d4c09802943de057473b5d8"
READER_HEAD = "e129df6e4437ba2fad888403fa8386e343a80bcf"
BASE = "f4026e067ef36f709188314931fbd05e66ec4dc42aaacbf7c65b2d31e38701b0"
PATCH = "e9c1f501d4fd81b565ae4f23ebf52daf9ca9663d426597dd049e36e3d29f08f7"
RESULT = "55f3015df35e14dcfe979dff3b369a6dcc8d8979aa309bd755ff41b32c7df73c"
TARGET = "/app/apps/influencers/sample_import.py"
FEED = "/run/saas-outreach"
NAME = "outreach-totals.sqlite3"
BJ = timezone(timedelta(hours=8))
FIRST, LAST = date(2026, 11, 1), date(2026, 12, 31)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def materialize(source, patch):
    require(digest(source) == BASE and digest(patch) == PATCH, "source or PR patch drift")
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "influencers" / "sample_import.py"
        target.parent.mkdir()
        target.write_bytes(source)

        def apply(*args):
            subprocess.run(
                ["git", "-c", "core.autocrlf=false", "apply", "--no-index", *args, "-"],
                input=patch,
                cwd=temp,
                check=True,
                timeout=15,
            )

        apply()
        result = target.read_bytes()
        require(digest(result) == RESULT, "unexpected patch output")
        compile(result, TARGET, "exec")
        apply("--reverse")
        require(target.read_bytes() == source, "reverse mismatch")
        return result


def timestamp(text):
    value = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    require(value.strftime("%Y-%m-%d %H:%M:%S") == text, "invalid capture time")
    return value


def check_snapshot(path, now):
    require(
        path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 16 * 1024 * 1024,
        "invalid snapshot file",
    )
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        require(db.execute("PRAGMA user_version").fetchone() == (2,), "need v2 snapshot")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "invalid snapshot")
        objects = set(db.execute("SELECT type,name FROM sqlite_master"))
        require(
            objects
            == {("table", k) for k in ("sync", "totals", "windows")}
            | {("index", "task_key"), ("index", "sqlite_autoindex_windows_1")},
            "unexpected schema",
        )
        columns = {
            "sync": "tenant captured",
            "totals": "tenant task store number product start finish invite message pending running",
            "windows": "tenant task state task_start task_finish captured",
        }
        for name, expected in columns.items():
            actual = [r[1] for r in db.execute("PRAGMA table_xinfo(" + name + ")")]
            require(actual == expected.split(), "unexpected columns")
        stamps = db.execute("SELECT * FROM sync").fetchall()
        require(len(stamps) == 1 and stamps[0][0] == 1, "invalid sync scope")
        captured = timestamp(stamps[0][1])
        require(
            FIRST <= captured.date() <= LAST + timedelta(days=1) and captured <= now, "invalid sync time"
        )
        rows = db.execute("""SELECT t.*,w.state,w.task_start,w.task_finish,w.captured
                             FROM totals t JOIN windows w USING(tenant,task)""").fetchall()
        require(
            len(rows)
            and len(rows)
            == len({r[1] for r in rows})
            == db.execute("SELECT COUNT(*) FROM totals").fetchone()[0]
            == db.execute("SELECT COUNT(*) FROM windows").fetchone()[0],
            "missing task binding",
        )
        for row in rows:
            (
                tenant,
                task,
                store,
                number,
                product,
                start,
                end,
                inv,
                msg,
                pending,
                running,
                state,
                a,
                b,
                stamp,
            ) = row
            require(
                tenant == 1
                and all(type(i) is int and i > 0 for i in (task, store))
                and number
                and re.search(r"(?<![0-9])[0-9]{15,22}(?![0-9])", product),
                "task identity",
            )
            require(
                all(type(i) is int and i >= 0 for i in (pending, running))
                and all(i is None or (type(i) is int and i >= 0) for i in (inv, msg)),
                "invalid count",
            )
            last = timestamp(stamp)
            require(
                last <= captured
                and max(FIRST, date.fromisoformat(a))
                == date.fromisoformat(start)
                <= date.fromisoformat(end)
                <= min(last.date(), LAST),
                "invalid task dates",
            )
            if state in ("completed", "cancelled"):
                require(
                    date.fromisoformat(end) == min(LAST, date.fromisoformat(b)), "finalization drift"
                )
            else:
                require(not b and state in ("in_progress", "paused"), "unexpected state")
                if state == "in_progress":
                    require(
                        last == captured and date.fromisoformat(end) == min(LAST, captured.date()),
                        "incomplete daily coverage",
                    )
        return captured, len(rows)


@contextmanager
def feed_lock(stage):
    lock = stage / ".feed-writing"
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


def _publish_metrics(stage, source, now):
    folder = stage / "metrics"
    target = folder / NAME
    require(
        folder.is_dir()
        and not stage.is_symlink()
        and not folder.is_symlink()
        and not target.is_symlink(),
        "unsafe feed",
    )
    require(
        source.name == NAME
        and source.is_file()
        and not source.is_symlink()
        and source.stat().st_size <= 16 * 1024 * 1024
        and not any(os.path.lexists(str(source) + ext) for ext in ("-wal", "-shm", "-journal")),
        "only use the exported totals file",
    )
    with feed_lock(stage), tempfile.TemporaryDirectory(dir=stage) as work:
        new = Path(work) / NAME
        new.write_bytes(source.read_bytes())
        stamp, count = check_snapshot(new, now)
        require(now - stamp <= timedelta(hours=30), "stale export")
        info = dict(captured=stamp.isoformat(), rows=count, digest=digest(new.read_bytes()))
        if target.exists():
            old, _ = check_snapshot(target, now)
            if old == stamp and digest(target.read_bytes()) == info["digest"]:
                return dict(info, changed=False)
            require(stamp > old, "older or conflicting export")
            backup = Path(work) / "previous"
            backup.write_bytes(target.read_bytes())
            backup.replace(stage / "previous-totals.sqlite3")
        if os.name == "posix":
            new.chmod(0o440)
        new.replace(target)
        return dict(info, changed=True)


def refresh(stage, source, now):
    candidate = stage / "sample_import.py"
    require(
        not stage.is_symlink()
        and not os.path.lexists(stage / "sends-bindings.json")
        and candidate.is_file()
        and not candidate.is_symlink()
        and digest(candidate.read_bytes()) == RESULT,
        "import candidate drift",
    )
    return _publish_metrics(stage, source, now)


def compose(root, *, sends_only=False):
    require(
        re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)+", root)
        and not set(root.split("/")) & {".", ".."},
        "invalid executor stage",
    )
    mounts = [("metrics", FEED)]
    if not sends_only:
        mounts.insert(0, ("sample_import.py", TARGET))
    volumes = [
        dict(
            type="bind",
            source=root + "/" + name,
            target=target,
            read_only=True,
            bind={"create_host_path": False},
        )
        for name, target in mounts
    ]
    return {
        "services": {
            "backend": {"volumes": volumes, "environment": {"OUTREACH_SEND_DB": FEED + "/" + NAME}}
        }
    }


def sends_overlay(mount_root):
    return json.dumps(compose(mount_root, sends_only=True), sort_keys=True, indent=2).encode()


def prepare_sends(stage, snapshot, mount_root):
    raw = sends_overlay(mount_root)
    stage.mkdir(mode=0o700, exist_ok=False)
    (stage / "metrics").mkdir(mode=0o750)
    data = _publish_metrics(stage, snapshot, datetime.now(BJ))
    (stage / "sends-bindings.json").write_bytes(raw)
    return dict(
        status="PREPARED_NOT_DEPLOYED",
        scope="outreach_sends_only",
        reader_head=READER_HEAD,
        overlay=digest(raw),
        snapshot=data,
    )


def refresh_sends(stage, snapshot, mount_root, now):
    overlay = stage / "sends-bindings.json"
    require(
        not stage.is_symlink()
        and not os.path.lexists(stage / "sample_import.py")
        and not os.path.lexists(stage / "backend-bindings.json")
        and overlay.is_file()
        and not overlay.is_symlink()
        and overlay.read_bytes() == sends_overlay(mount_root),
        "sends-only candidate drift",
    )
    return _publish_metrics(stage, snapshot, now)


def prepare(stage, source, patch, snapshot, mount_root):
    overlay = compose(mount_root)
    output = materialize(source.read_bytes(), patch.read_bytes())
    stage.mkdir(mode=0o700, exist_ok=False)
    (stage / "metrics").mkdir(mode=0o750)
    (stage / "sample_import.py").write_bytes(output)
    if os.name == "posix":
        (stage / "sample_import.py").chmod(0o444)
    data = refresh(stage, snapshot, datetime.now(BJ))
    # Only a complete candidate receives a Compose fragment.
    raw = json.dumps(overlay, sort_keys=True, indent=2).encode()
    (stage / "backend-bindings.json").write_bytes(raw)
    return dict(
        status="PREPARED_NOT_DEPLOYED",
        import_head=IMPORT_HEAD,
        reader_head=READER_HEAD,
        before=BASE,
        after=RESULT,
        overlay=digest(raw),
        snapshot=data,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "refresh", "prepare-sends", "refresh-sends"):
        cmd = sub.add_parser(action)
        cmd.add_argument("stage", type=Path)
        cmd.add_argument("snapshot", type=Path)
        if action == "prepare":
            cmd.add_argument("source", type=Path)
            cmd.add_argument("patch", type=Path)
        if action != "refresh":
            cmd.add_argument("mount_root")
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare(args.stage, args.source, args.patch, args.snapshot, args.mount_root)
    elif args.action == "prepare-sends":
        result = prepare_sends(args.stage, args.snapshot, args.mount_root)
    elif args.action == "refresh-sends":
        result = refresh_sends(args.stage, args.snapshot, args.mount_root, datetime.now(BJ))
    else:
        result = refresh(args.stage, args.snapshot, datetime.now(BJ))
    print(json.dumps(result, sort_keys=True))
