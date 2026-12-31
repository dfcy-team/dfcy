import io
import unittest
from unittest.mock import MagicMock, patch

import sales_tk_product_resume as job


BUSY = "failed 8 2026-12-14 other_collection_active 123\n"


def child(code, output):
    process = MagicMock()
    process.__enter__.return_value = process
    process.returncode = code
    process.stdout = io.StringIO(output)
    return process


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        for name, target in [
            ("launch", "subprocess.Popen"), ("sleep", "time.sleep"),
            ("clock", "time.monotonic"), ("day", "local_day"),
        ]:
            context = patch("sales_tk_product_resume." + target)
            setattr(self, name, context.start())
            self.addCleanup(context.stop)
        self.clock.return_value = 0
        self.day.return_value = 1

    def test_partial_then_complete(self):
        self.launch.side_effect = [
            child(2, "saved 19 2026-12-14 5 4\nretry 8 2026-12-14 2\n" + BUSY),
            child(0, "saved 8 2026-12-14 3 2\ncoverage 34 34 missing 0\n"),
        ]
        self.assertEqual(job.main(), 0)
        self.sleep.assert_called_once_with(300)
        self.assertEqual(self.launch.call_count, 2)

    def test_never_retry_unrelated_failures(self):
        for code, output in [
            (2, BUSY.replace("other_collection_active", "rate_limited")),
            (2, "failed 7 2026-12-14 auth_failed 5\n" + BUSY),
            (2, "difference 7\n" + BUSY), (1, BUSY), (2, ""), (-9, BUSY),
            (0, "coverage 1 34 missing 33\n"), (0, "coverage 0 0 missing 0\n"),
            (0, "coverage 1 34 missing 0\n"), (0, ""),
        ]:
            with self.subTest(output=output):
                self.launch.return_value = child(code, output)
                self.assertNotEqual(job.main(), 0)
                self.sleep.assert_not_called()

    def test_retry_bound(self):
        self.launch.side_effect = [child(2, BUSY) for _ in range(4)]
        self.assertEqual(job.main(), 2)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [300, 600, 900])

    def test_deadline(self):
        self.clock.side_effect = [0, job.LAST_START - 100]
        self.launch.return_value = child(2, BUSY)
        self.assertEqual(job.main(), 2)
        self.sleep.assert_not_called()

    def test_date_changed(self):
        self.day.side_effect = [1, 2]
        self.launch.return_value = child(2, BUSY)
        self.assertEqual(job.main(), 2)
        self.assertEqual(self.launch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
