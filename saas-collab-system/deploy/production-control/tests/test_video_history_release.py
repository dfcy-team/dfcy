import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASH = (
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
    if os.name == "nt"
    else shutil.which("bash")
)
pytestmark = pytest.mark.skipif(not BASH or not Path(BASH).exists(), reason="Bash required")


@pytest.mark.parametrize(
    ("scenario", "message"),
    [
        ("aligned", ""),
        ("legacy_without_video", ""),
        ("missing_required_role", "missing a required role: celery-history"),
        ("missing_runtime", "runtime is missing: celery-video"),
        ("old_image", "not running the candidate image: celery-control"),
        ("mixed_replica", "not running the candidate image: celery-control"),
        ("overlaid_source", "runtime source differs from the candidate: celery-history"),
    ],
)
def test_video_history_candidate_release_gate(scenario, message):
    script = """
set -eu
source lib/production-common.sh
die() { printf '%s\\n' "$*" >&2; exit 1; }
compose() {
    case "$1" in
        config)
            printf '%s\\n' backend celery-control celery-beat celery-history
            if [[ "$scenario" != legacy_without_video ]]; then printf '%s\\n' celery-video; fi
            ;;
        ps)
            if [[ "$scenario" == missing_runtime && "$3" == celery-video ]]; then return 0; fi
            printf '%s\\n' "$3-container"
            if [[ "$scenario" == mixed_replica && "$3" == celery-control ]]; then
                printf '%s\\n' celery-control-old
            fi
            ;;
        *) return 2 ;;
    esac
}
docker() {
    case "$1" in
        image) printf '%s\\n' sha256:candidate ;;
        run) printf '%s\\n' canonical-sources ;;
        inspect)
            if [[ "$scenario" == old_image && "$4" == celery-control-container ]] ||
               [[ "$4" == celery-control-old ]]; then
                printf '%s\\n' 'true sha256:old'
            else
                printf '%s\\n' 'true sha256:candidate'
            fi
            ;;
        exec)
            if [[ "$scenario" == overlaid_source && "$2" == celery-history-container ]]; then
                printf '%s\\n' patched-sources
            else
                printf '%s\\n' canonical-sources
            fi
            ;;
        *) return 2 ;;
    esac
}
COMPOSE=(compose)
scenario=$1
required=backend,celery-control,celery-beat
if [[ "$scenario" != legacy_without_video ]]; then required+=,celery-video; fi
if [[ "$scenario" != missing_required_role ]]; then required+=,celery-history; fi
roles=$(video_history_release_roles "$required" backend)
verify_video_history_release_runtime candidate "$roles"
"""
    result = subprocess.run(
        [str(BASH), "-c", script, "test", scenario], cwd=ROOT,
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == (1 if message else 0), result.stderr
    assert message in result.stderr
