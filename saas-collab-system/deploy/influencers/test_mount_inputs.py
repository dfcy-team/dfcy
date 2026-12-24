import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import mount_inputs as m


class Bindings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.stage = root / "stage"
        self.source = root / "sample_import.py"
        self.source.write_bytes(b"limit = 1\n")
        self.patch = root / "import.patch"
        self.patch.write_bytes(
            b"--- a/influencers/sample_import.py\n+++ b/influencers/sample_import.py\n"
            b"@@ -1 +1 @@\n-limit = 1\n+limit = 2\n"
        )
        ids = patch.multiple(
            m,
            BASE=m.digest(self.source.read_bytes()),
            RESULT=m.digest(b"limit = 2\n"),
            PATCH=m.digest(self.patch.read_bytes()),
        )
        ids.start()
        self.addCleanup(ids.stop)
        self.db = root / m.NAME
        self.dest = self.stage / "metrics" / m.NAME
        self.now = datetime(2026, 12, 23, 9, 0, tzinfo=m.BJ)
        self.sql("""
            PRAGMA user_version=2;
            CREATE TABLE sync(tenant,captured);
            INSERT INTO sync VALUES(1,'2026-12-22 23:30:00');
            CREATE TABLE totals(tenant,task,store,number,product,start,finish,invite,message,pending,running);
            CREATE UNIQUE INDEX task_key ON totals(tenant,task);
            INSERT INTO totals VALUES(1,17,2,'T17','1111111111111111111','2026-11-01','2026-12-22',NULL,7,2,0);
            CREATE TABLE windows(tenant,task,state,task_start,task_finish,captured,PRIMARY KEY(tenant,task));
            INSERT INTO windows VALUES(1,17,'in_progress','2026-10-30','','2026-12-22 23:30:00');
        """)

    def sql(self, statement):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(statement)

    def prepare(self):
        with patch.object(m, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            return m.prepare(self.stage, self.source, self.patch, self.db, "/opt/staging/review")

    def prepare_sends(self):
        with patch.object(m, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            return m.prepare_sends(self.stage, self.db, "/opt/staging/review")

    def test_independent_source_checks_for_each_mode(self):
        with patch.object(m, "READER_SHA256", m.digest(self.source.read_bytes())):
            sends = m.verify_sources(m.READER_HEAD, self.source)
            self.assertNotIn("import_head", sends)
            both = m.verify_sources(m.READER_HEAD, self.source, m.IMPORT_HEAD, self.patch)
            self.assertEqual(both["patch_sha256"], m.PATCH)
            self.assertEqual(both["status"], "SOURCE_VERIFIED_NOT_DEPLOYED")
        self.assertFalse(self.stage.exists())

    def test_stale_or_incomplete_source_evidence_fails(self):
        with patch.object(m, "READER_SHA256", m.digest(self.source.read_bytes())):
            for args in [
                ("0" * 40, self.source),
                (m.READER_HEAD, self.patch),
                (m.READER_HEAD, self.source, m.IMPORT_HEAD),
                (m.READER_HEAD, self.source, None, self.patch),
                (m.READER_HEAD, self.source, "0" * 40, self.patch),
                (m.READER_HEAD, self.source, m.IMPORT_HEAD, self.source),
            ]:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    m.verify_sources(*args)
        self.assertFalse(self.stage.exists())

    def test_sends_only_does_not_require_an_import_candidate(self):
        with patch.object(m, "materialize", side_effect=AssertionError):
            result = self.prepare_sends()
        self.assertEqual(result["reader_head"], m.READER_HEAD)
        self.assertNotIn("import_head", result)
        self.assertEqual(result["status"], "PREPARED_NOT_DEPLOYED")
        raw = (self.stage / "sends-bindings.json").read_bytes()
        self.assertEqual(m.digest(raw), result["overlay"])
        expected = m.compose("/opt/staging/review")
        expected["services"]["backend"]["volumes"].pop(0)
        self.assertEqual(json.loads(raw), expected)
        self.assertFalse((self.stage / "sample_import.py").exists())
        self.assertFalse((self.stage / "backend-bindings.json").exists())
        with self.assertRaises(FileExistsError):
            self.prepare_sends()

    def test_sends_only_refresh_rejects_drift_and_mixed_stages(self):
        root = "/opt/staging/review"
        self.prepare_sends()
        before = self.dest.read_bytes()
        self.assertFalse(m.refresh_sends(self.stage, self.db, root, self.now)["changed"])
        with self.assertRaises(ValueError):
            m.refresh_sends(self.stage, self.db, root + "2", self.now)
        (self.stage / "sample_import.py").write_bytes(b"limit = 2\n")
        with self.assertRaises(ValueError):
            m.refresh(self.stage, self.db, self.now)
        with self.assertRaises(ValueError):
            m.refresh_sends(self.stage, self.db, root, self.now)
        (self.stage / "sample_import.py").unlink()
        (self.stage / "sends-bindings.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            m.refresh_sends(self.stage, self.db, root, self.now)
        self.assertEqual(before, self.dest.read_bytes())

    def test_sends_only_rejects_combined_stage(self):
        self.prepare()
        with self.assertRaises(ValueError):
            m.refresh_sends(self.stage, self.db, "/opt/staging/review", self.now)

    def test_stale_sends_candidate_has_no_overlay(self):
        self.now = datetime(2026, 12, 26, tzinfo=m.BJ)
        with self.assertRaisesRegex(ValueError, "stale export"):
            self.prepare_sends()
        self.assertFalse(self.dest.exists())
        self.assertFalse((self.stage / "sends-bindings.json").exists())

    def test_sends_refresh_retains_previous_and_rejects_unsealed_export(self):
        root = "/opt/staging/review"
        self.prepare_sends()
        before = self.dest.read_bytes()
        self.sql(
            "UPDATE sync SET captured='2026-12-23 08:00:00';"
            "UPDATE windows SET captured=(SELECT captured FROM sync);"
            "UPDATE totals SET finish='2026-12-23', message=8;"
        )
        for suffix in ("-wal", "-shm", "-journal"):
            file = Path(str(self.db) + suffix)
            file.touch()
            with self.assertRaises(ValueError):
                m.refresh_sends(self.stage, self.db, root, self.now)
            file.unlink()
            self.assertEqual(self.dest.read_bytes(), before)
        self.assertTrue(m.refresh_sends(self.stage, self.db, root, self.now)["changed"])
        self.assertEqual((self.stage / "previous-totals.sqlite3").read_bytes(), before)

    def test_rollback_checks_both_digests_and_holds_replay(self):
        root = "/opt/staging/review"
        baseline = self.prepare_sends()["snapshot"]
        before = self.dest.read_bytes()
        self.sql(
            "UPDATE sync SET captured='2026-12-23 08:00:00';"
            "UPDATE windows SET captured=(SELECT captured FROM sync);"
            "UPDATE totals SET finish='2026-12-23', message=18;"
        )
        update = m.refresh_sends(self.stage, self.db, root, self.now)
        self.assertEqual(update["previous_digest"], baseline["digest"])
        current, previous = update["digest"], update["previous_digest"]
        for a, b in ((current, "bad"), ("bad", previous), (previous, current)):
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                m.rollback_sends(self.stage, root, a, b, self.now)
        with m.feed_lock(self.stage), self.assertRaises(FileExistsError):
            m.rollback_sends(self.stage, root, current, previous, self.now)
        with self.assertRaisesRegex(ValueError, "invalid recovery time"):
            m.rollback_sends(self.stage, root, current, previous, datetime(2026, 12, 24, 7, tzinfo=m.BJ))
        self.assertEqual(self.dest.read_bytes(), self.db.read_bytes())
        result = m.rollback_sends(self.stage, root, current, previous, self.now)
        self.assertEqual(result["status"], "FEED_RESTORED_HELD")
        self.assertEqual(result["digest"], baseline["digest"])
        with self.assertRaisesRegex(ValueError, "held after rollback"):
            m.refresh_sends(self.stage, self.db, root, self.now)
        self.assertEqual(self.dest.read_bytes(), before)

    def test_failed_replace_leaves_hold_and_does_not_overwrite_current(self):
        root = "/opt/staging/review"
        self.prepare_sends()
        self.sql(
            "UPDATE sync SET captured='2026-12-23 08:00:00';"
            "UPDATE windows SET captured=(SELECT captured FROM sync);"
            "UPDATE totals SET finish='2026-12-23';"
        )
        update = m.refresh_sends(self.stage, self.db, root, self.now)
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            m.rollback_sends(self.stage, root, update["digest"], update["previous_digest"], self.now)
        self.assertEqual(self.dest.read_bytes(), self.db.read_bytes())
        with self.assertRaisesRegex(ValueError, "held after rollback"):
            m.refresh_sends(self.stage, self.db, root, self.now)

    def running_backend(self):
        return dict(container_id="1" * 64, config_hash="a" * 64, rendered_hash="a" * 64,
                    image_id="sha256:" + "b" * 64, resolved_image_id="sha256:" + "b" * 64,
                    mounts=[dict(Type="bind", Destination=m.TARGET, Source="/opt/keep.py", RW=False)])

    def test_missing_running_evidence_cannot_fall_back_to_rendered_config(self):
        for live in (None, {}, {"mounts": []}, dict(self.running_backend(), config_hash=None)):
            with self.assertRaisesRegex(ValueError, "missing running backend evidence"):
                m.verify_running_backend({}, live)

    def test_running_configuration_must_match_before_even_when_render_is_reversible(self):
        root = "/opt/staging/review"
        volumes = [dict(type="bind", target=m.TARGET, source="/opt/keep.py", read_only=True)]
        orig = {"services": {"backend": {"volumes": volumes}}}
        desired = m.compose(root, sends_only=True)
        desired["services"]["backend"]["volumes"][:0] = volumes
        for change in (
            lambda live: live["mounts"].append(dict(Type="bind", Destination="/app/other.py", Source="/work", RW=False)),
            lambda live: live["mounts"].clear(),
            lambda live: live["mounts"].append(live["mounts"][0]),
            lambda live: live["mounts"][0].update(RW=True),
            lambda live: live["mounts"][0].update(Source="/different.py"),
            lambda live: live.update(container_id="short"),
            lambda live: live.update(rendered_hash="f" * 64),
            lambda live: live.update(resolved_image_id="sha256:" + "c" * 64),
        ):
            live = self.running_backend()
            change(live)
            with self.assertRaises(ValueError):
                m.verify_sends_config(root, orig, desired, orig, live)

    def test_named_volume_uses_docker_name_and_order_is_irrelevant(self):
        orig = {"services": {"backend": {"volumes": [
            dict(type="bind", target=m.TARGET, source="/opt/keep.py", read_only=True),
            dict(type="volume", target="/cache", source="cache"),
        ]}}, "volumes": {"cache": {"name": "prod_cache"}}}
        live = self.running_backend()
        live["mounts"].insert(0, dict(Type="volume", Destination="/cache", Name="prod_cache", RW=True))
        original = m.verify_running_backend(orig, live)
        live["mounts"].reverse()
        self.assertEqual(original, m.verify_running_backend(orig, live))
        live["mounts"][1]["Name"] = "other_cache"
        with self.assertRaises(ValueError):
            m.verify_running_backend(orig, live)

    def test_compose_roundtrip_and_unrelated_changes(self):
        root = "/opt/staging/review"
        orig = {"services": {"backend": {"image": "test", "volumes": [
            {"type": "bind", "target": m.TARGET, "source": "/opt/keep.py", "read_only": True}
        ]}, "web": {"image": "test-web"}}}
        live = self.running_backend()
        desired = copy.deepcopy(orig)
        delta = m.compose(root, sends_only=True)["services"]["backend"]
        desired["services"]["backend"]["environment"] = delta["environment"]
        desired["services"]["backend"]["volumes"].extend(delta["volumes"])
        result = m.verify_sends_config(root, orig, desired, orig, live)
        self.assertEqual(result["status"], "CONFIG_ROUNDTRIP_VERIFIED")
        self.assertEqual(result["container_id"], live["container_id"])
        self.assertNotIn("/opt/keep.py", json.dumps(result))
        with self.assertRaises(ValueError):
            m.verify_sends_config(root, orig, desired, desired, live)
        for change in (
            lambda b: b["volumes"][0].update(read_only=False),
            lambda b: b["volumes"][1].update(read_only=False),
            lambda b: b["volumes"][1]["bind"].update(create_host_path=True),
            lambda b: b["volumes"][1].update(source="/other"),
            lambda b: b["volumes"].append(b["volumes"][1]),
            lambda b: b["environment"].update(OTHER="mismatch"),
        ):
            drift = copy.deepcopy(desired)
            change(drift["services"]["backend"])
            with self.assertRaises(ValueError):
                m.verify_sends_config(root, orig, drift, orig, live)
        orig["services"]["backend"]["volumes"][0]["target"] = "/run"
        with self.assertRaisesRegex(ValueError, "overlapping"):
            m.verify_sends_config(root, orig, desired, orig, live)

    def test_only_backend_read_only_mounts(self):
        fragment = m.compose("/opt/staging/review")
        self.assertEqual(set(fragment["services"]), {"backend"})
        service = fragment["services"]["backend"]
        self.assertEqual(service["environment"], {"OUTREACH_SEND_DB": m.FEED + "/" + m.NAME})
        self.assertEqual([v["target"] for v in service["volumes"]], [m.TARGET, m.FEED])
        for v in service["volumes"]:
            self.assertTrue(v["read_only"])
            self.assertFalse(v["bind"]["create_host_path"])
        for bad in ("relative", "/a/../b", "/a//b", "/a/$x"):
            with self.assertRaises(ValueError):
                m.compose(bad)

    def test_pinned_source_and_patch(self):
        for source, change in (
            (b"drift", self.patch.read_bytes()),
            (self.source.read_bytes(), b"drift"),
        ):
            with self.assertRaises(ValueError):
                m.materialize(source, change)
        self.assertEqual(self.prepare()["status"], "PREPARED_NOT_DEPLOYED")
        self.assertEqual(self.source.read_bytes(), b"limit = 1\n")
        self.assertEqual((self.stage / "sample_import.py").read_bytes(), b"limit = 2\n")
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_atomic_refresh_and_retained_previous(self):
        self.prepare()
        original = self.dest.read_bytes()
        self.assertFalse(m.refresh(self.stage, self.db, self.now)["changed"])
        self.sql(
            "UPDATE sync SET captured='2026-12-23 08:00:00';"
            "UPDATE windows SET captured=(SELECT captured FROM sync);"
            "UPDATE totals SET finish='2026-12-23', message=8;"
        )
        self.assertTrue(m.refresh(self.stage, self.db, self.now)["changed"])
        self.assertEqual((self.stage / "previous-totals.sqlite3").read_bytes(), original)
        self.assertEqual(self.dest.read_bytes(), self.db.read_bytes())
        self.db.write_bytes(original)
        with self.assertRaises(ValueError):
            m.refresh(self.stage, self.db, self.now)
        self.assertNotEqual(self.dest.read_bytes(), original)

    def test_invalid_exports_cannot_replace_last_good(self):
        self.prepare()
        good = self.dest.read_bytes()
        for sql in (
            "UPDATE totals SET message=8",
            "CREATE TABLE source(payload)",
            "UPDATE windows SET tenant=2",
            "DELETE FROM windows",
            "UPDATE totals SET invite=-1",
            "UPDATE totals SET start='2026-10-30'",
            "UPDATE windows SET state='pending'",
            "UPDATE windows SET state='cancelled'",
            "UPDATE sync SET captured='2026-12-24 12:00:00'",
            "PRAGMA user_version=0",
        ):
            with self.subTest(sql=sql):
                self.db.write_bytes(good)
                self.sql(sql)
                with self.assertRaises(ValueError):
                    m.refresh(self.stage, self.db, self.now)
                self.assertEqual(self.dest.read_bytes(), good)

    def test_stale_or_busy(self):
        self.prepare()
        with m.feed_lock(self.stage), self.assertRaises(FileExistsError):
            m.refresh(self.stage, self.db, self.now)
        with self.assertRaises(ValueError):
            m.refresh(self.stage, self.db, datetime(2026, 12, 26, tzinfo=m.BJ))

    def test_frozen_paused_and_finished_rows(self):
        self.sql(
            "UPDATE windows SET state='paused',captured='2026-12-21 09:00:00';"
            "UPDATE totals SET finish='2026-12-20';"
        )
        self.assertEqual(m.check_snapshot(self.db, self.now)[1], 1)
        self.sql("UPDATE windows SET state='completed',task_finish='2026-12-20';")
        self.assertEqual(m.check_snapshot(self.db, self.now)[1], 1)
        self.sql("UPDATE windows SET state='cancelled',task_finish='2026-12-19';")
        with self.assertRaises(ValueError):
            m.check_snapshot(self.db, self.now)


if __name__ == "__main__":
    unittest.main()
