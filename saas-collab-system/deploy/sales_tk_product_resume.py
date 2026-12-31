"""Bounded retries for the host's missing-only TikTok product snapshot job."""
import re
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo


BUSY = re.compile(r"failed [0-9]+ [0-9]{4}-[0-9]{2}-[0-9]{2} other_collection_active [0-9]+")
COVERAGE = re.compile(r"coverage ([0-9]+) ([0-9]+) missing 0")
DELAYS = (300, 600, 900)
# Leave the last hour of the existing three-hour service timeout for collection.
LAST_START = 7200


def collect_once():
    # Each invocation takes the original flock and rebuilds DONE from saved files.
    failures = []
    last = ""
    with subprocess.Popen(
        [sys.executable, "-u", "wrapper4.py"], stdout=subprocess.PIPE, text=True
    ) as process:
        for line in process.stdout:
            last = line.strip()
            if last.startswith(("failed ", "difference ")):
                failures.append(last)
            print(line, end="", flush=True)
    code = process.returncode
    if code == 0:
        coverage = COVERAGE.fullmatch(last)
        if not failures and coverage and int(coverage[1]) == int(coverage[2]) > 0:
            return 0, False
        print("snapshot coverage not confirmed", flush=True)
        return 1, False
    busy = code == 2 and failures == [last] and BUSY.fullmatch(last) is not None
    return (code if code > 0 else 1), busy


def local_day():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def main():
    day = local_day()
    deadline = time.monotonic() + LAST_START
    code, busy = collect_once()
    for delay in DELAYS:
        if not busy or time.monotonic() + delay >= deadline:
            break
        print(f"snapshot busy; retry missing only in {delay}s", flush=True)
        time.sleep(delay)
        if time.monotonic() >= deadline or local_day() != day:
            break
        code, busy = collect_once()
    return code


if __name__ == "__main__":
    sys.exit(main())
