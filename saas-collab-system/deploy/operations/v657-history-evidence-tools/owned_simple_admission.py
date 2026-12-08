"""Bind a real simple-SQL receipt admission to one immutable migration plan."""
import copy
import hashlib
import json
import os
import stat

import controller
from atomic_metadata import publish_noreplace
from simple_history_backup_admission import canonical

ROOT = "/opt/saas-collab/production/.replenishment-owned-migration-v1/jobs"
ANCHOR = "prior-backup-anchor.json"
MAX_ANCHOR = 16 * 1024


class OwnedSimpleAdmission:
    """Controller admission callback; persistence precedes any mutation admission."""
    def __init__(self, plan, provider, directory_fd, *, guard, baseline_guard):
        controller.validate_plan(plan)
        if (not callable(guard) or not callable(baseline_guard) or
                type(directory_fd) is not int or directory_fd < 0 or
                type(provider.image) is not str or
                provider.image != plan["application_image"]):
            raise ValueError("actual_provider_plan_and_guards_required")
        directory = os.fstat(directory_fd)
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or
                directory.st_mode & 0o077 or
                os.path.realpath("/proc/self/fd/" + str(directory_fd)) != ROOT + "/" + controller.plan_sha256(plan)):
            raise ValueError("root_owned_private_state_directory_required")
        self.plan = copy.deepcopy(plan)
        self.plan_sha = controller.plan_sha256(plan)
        self.provider, self.dfd = provider, directory_fd
        self.guard, self.baseline_guard = guard, baseline_guard

    def _read_anchor(self):
        fd = os.open(ANCHOR, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=self.dfd)
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or
                    before.st_nlink != 1 or stat.S_IMODE(before.st_mode) != 0o600 or
                    before.st_size > MAX_ANCHOR):
                raise ValueError("unsafe_prior_backup_anchor")
            raw = os.read(fd, MAX_ANCHOR + 1)
            after = os.fstat(fd)
            current = os.stat(ANCHOR, dir_fd=self.dfd, follow_symlinks=False)
            identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns,
                                  s.st_ctime_ns, s.st_nlink)
            if (len(raw) != before.st_size or identity(before) != identity(after) or
                    identity(after) != identity(current)):
                raise ValueError("prior_backup_anchor_changed")
            value = json.loads(raw)
            if canonical(value) != raw:
                raise ValueError("prior_backup_anchor_not_canonical")
            return value
        finally:
            os.close(fd)

    def __call__(self, plan):
        controller.validate_plan(plan)
        if controller.plan_sha256(plan) != self.plan_sha or plan != self.plan:
            raise ValueError("admission_plan_changed")
        if self.guard() is not True or self.baseline_guard(copy.deepcopy(plan)) is not True:
            raise ValueError("admission_guard_or_actual_baseline_failed")
        try:
            previous = self._read_anchor()
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if (type(previous) is not dict or set(previous) != {
                    "format", "plan_sha256", "anchor"} or
                    previous["format"] != "replenishment-simple-prior-backup-anchor.v1" or
                    previous["plan_sha256"] != self.plan_sha):
                raise ValueError("prior_backup_anchor_plan_mismatch")
        result = self.provider.admit(None if previous is None else previous["anchor"])
        if self.guard() is not True or self.baseline_guard(copy.deepcopy(plan)) is not True:
            raise ValueError("admission_guard_or_actual_baseline_changed")
        if (type(result) is not dict or set(result) != {
                "anchor", "proof", "requires_durable_anchor_before_mutation"} or
                result["requires_durable_anchor_before_mutation"] is not True):
            raise ValueError("actual_simple_sql_admission_required")
        anchor, proof = result["anchor"], result["proof"]
        if (type(anchor) is not dict or
                anchor.get("success_raw_sha256") != plan["backup_success_sha256"] or
                anchor.get("consumer_image") != plan["application_image"] or
                type(proof) is not dict or proof.get("restore_verified") is not False or
                proof.get("full_readback_performed") is not False or
                proof.get("raw_database_sha256") is not None):
            raise ValueError("backup_anchor_or_metadata_only_proof_mismatch")
        bound = {"format": "replenishment-simple-prior-backup-anchor.v1",
                 "plan_sha256": self.plan_sha, "anchor": anchor}
        raw = canonical(bound)
        if len(raw) > MAX_ANCHOR:
            raise ValueError("prior_backup_anchor_too_large")
        if previous is None:
            try:
                publish_noreplace(self.dfd, ANCHOR, raw, self.guard,
                                  max_bytes=MAX_ANCHOR)
            except FileExistsError:
                previous = self._read_anchor()
            else:
                previous = bound
        if previous != bound or self._read_anchor() != bound:
            raise ValueError("durable_prior_backup_anchor_mismatch")
        if self.guard() is not True or self.baseline_guard(copy.deepcopy(plan)) is not True:
            raise ValueError("admission_guard_lost_after_anchor")
        return {"status": "verified", "plan_sha256": self.plan_sha,
                "backup_success_sha256": plan["backup_success_sha256"],
                "baseline_sha256": plan["baseline_sha256"],
                "application_image": plan["application_image"],
                "backend_id": plan["backend_id"]}
