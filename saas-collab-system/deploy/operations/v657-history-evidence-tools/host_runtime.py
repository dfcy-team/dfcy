"""Bounded host adapter for the pure replenishment history controller.

This module deliberately does not construct production locks, proofs, or CLI.
The caller supplies those authorization and admission callbacks.
"""
import copy
import re
import secrets
import time

import controller
from database_guard import baseline_prepare_window

MAX_STEPS = 4096
MAX_SECONDS = 900
MAX_TERMINAL_SECONDS = 120
BATCH_AUDIT_RESERVE = 20 * 16 * 1024
_HEX = re.compile(r"^[0-9a-f]{64}$")


class HostRuntimeError(RuntimeError):
    pass


class _Ops:
    def __init__(self, runtime, digest):
        self.r, self.digest = runtime, digest

    def authorized(self, plan_hash): return self.r.authorized(plan_hash)
    def held(self): return self.r.segment.guard() is True
    def admission(self, plan): return self.r.admission(plan)
    def window_open(self): return self.r.window_open() is True
    def verify_prepare_window(self): return self.r.verify_prepare_window() is True

    def prepare_verification(self, entry):
        if not self.verify_prepare_window(): return False
        if self.r.parent is None and self.r.native is not None:
            raise HostRuntimeError('native_session_attempt_outcome_unknown')
        if self.r.parent is not None and not self.r._terminal():
            raise HostRuntimeError('migration_terminal_unknown_before_verify_intent')
        return (self.verify_prepare_window() and self.r.authorized(controller.plan_sha256(self.r.plan)) is True
                and self.r.control_guard() is True
                and self.r.segment.guard() is True)

    def save(self, state):
        self.digest = self.r.store.save(state, self.digest)
        return self.digest

    def _session(self):
        if self.r.parent is not None and self.r.parent.draining:
            if not self.r._terminal():
                raise HostRuntimeError("draining_session_terminal_unknown")
        if self.r.parent is None:
            if self.r.native is not None:
                raise HostRuntimeError("native_session_attempt_outcome_unknown")
            nonce = self.r.nonce_factory()
            self.r.native = self.r.native_factory(nonce)
            self.r.native.prepare()
            self.r.native.start()
            self.r.parent = self.r.native.parent_session(
                self.r.segment, self.r.control_guard, self.r.journal_tail)
        return self.r.parent

    def prepare_batch(self, entry, cursor):
        if self.r.prewrite_verify is None:
            return True
        job_id = entry['scope']['job_id']
        if job_id in self.r.prewrite_checked:
            return self.r.verify_prepare_window() is True
        # Do this before the controller persists a batch intent. A closed
        # window is a clean wait, never an ambiguous write attempt.
        if self.r.parent is not None and not self.r._terminal():
            raise HostRuntimeError("prewrite_prior_session_not_terminal")
        if self.r.verify_prepare_window() is not True or not self.r._prewrite_gates():
            return False
        check_nonce = self.r.nonce_factory()
        if type(check_nonce) is not str or not _HEX.fullmatch(check_nonce):
            raise HostRuntimeError("prewrite_nonce_invalid_or_reused")
        proof = self.r.prewrite_verify(entry, check_nonce)
        if not controller._valid_proof(proof, self.r.plan, entry):
            raise HostRuntimeError("prewrite_baseline_proof_rejected")
        if self.r.verify_prepare_window() is not True or not self.r._prewrite_gates():
            return False
        self.r.prewrite_checked.add(job_id)
        return True

    def run_batch(self, entry, cursor, nonce):
        if self.r.prewrite_verify is not None and entry['scope']['job_id'] not in self.r.prewrite_checked:
            raise HostRuntimeError("prewrite_check_required_before_batch_intent")
        return self._session().run_batch(entry, cursor, nonce)

    def verify_job(self, entry, nonce):
        if self.r.parent is not None and not self.r._terminal():
            raise HostRuntimeError("session_terminal_unknown_before_independent_verification")
        return self.r.independent_verify(entry, nonce)


class HostRuntime:
    """Use existing durable state/journal and one persistent native child session."""
    def __init__(self, plan, store, segment, native_factory, *, authorized,
                 admission, window_open, control_guard, independent_verify,
                 nonce_factory=None, clock=time.monotonic, sleeper=time.sleep,
                 verify_prepare_window=baseline_prepare_window, prewrite_verify=None):
        controller.validate_plan(plan)
        callbacks = (authorized, admission, window_open, control_guard, independent_verify,
                     native_factory, clock, sleeper, verify_prepare_window)
        if any(not callable(x) for x in callbacks): raise ValueError("callbacks_required")
        self.plan, self.store, self.segment = copy.deepcopy(plan), store, segment
        self.native_factory, self.authorized, self.admission = native_factory, authorized, admission
        self.window_open, self.control_guard = window_open, control_guard
        self.verify_prepare_window = verify_prepare_window
        self.independent_verify = independent_verify
        if prewrite_verify is not None and not callable(prewrite_verify):
            raise ValueError("prewrite_verify_must_be_callable")
        self.prewrite_verify = prewrite_verify
        self.prewrite_checked = set()
        self.nonce_factory = nonce_factory or (lambda: secrets.token_hex(32))
        self.clock, self.sleeper = clock, sleeper
        self.native = self.parent = None

    def journal_tail(self):
        # Segment maintains this acknowledged durable tail incrementally; avoid O(N) rescans.
        self.segment._guard()
        self.segment._pin()
        prev = self.segment.prev if self.segment.seq else None
        if (type(self.segment.seq) is not int or self.segment.seq < 1 or
                (prev is not None and (type(prev) is not str or not _HEX.fullmatch(prev))) or
                type(self.segment.pending) is not dict):
            raise HostRuntimeError("invalid_acknowledged_segment_tail")
        return {"plan_sha256": controller.plan_sha256(self.plan), "last_sha256": prev,
                "pending_intents": len(self.segment.pending), "records": self.segment.seq}

    def _load(self):
        try: return self.store.load()
        except FileNotFoundError:
            state = controller.initial_state(self.plan)
            digest = self.store.save(state, None)
            return state, digest

    def _prewrite_gates(self):
        psha = controller.plan_sha256(self.plan)
        expected = {"status": "verified", "plan_sha256": psha,
            "backup_success_sha256": self.plan["backup_success_sha256"],
            "baseline_sha256": self.plan["baseline_sha256"],
            "application_image": self.plan["application_image"], "backend_id": self.plan["backend_id"]}
        return (self.admission(self.plan) == expected and
                self.authorized(psha) is True and self.control_guard() is True and
                self.segment.guard() is True)

    def _terminal(self):
        if self.parent is None: return True
        # Never infer termination from a timeout. Poll only this exact native exec.
        try: self.parent.finish()
        except Exception: pass
        deadline = self.clock() + MAX_TERMINAL_SECONDS
        while self.clock() < deadline:
            try:
                witness = self.native.engine._request(
                    "GET", "/exec/" + self.native.exec_id + "/json")
                if witness.get("Running") is not False:
                    raise RuntimeError("exec_still_running")
                if type(witness.get("ExitCode")) is not int or witness["ExitCode"] != 0:
                    raise HostRuntimeError("strict_terminal_exit_zero_required")
                proof = self.native.close_terminal()
                if type(proof) is not str or not _HEX.fullmatch(proof):
                    raise HostRuntimeError("strict_terminal_receipt_required")
                self.parent.close()
                self.native.registry.close_registry()
                self.parent = self.native = None
                return True
            except HostRuntimeError:
                raise
            except Exception:
                self.sleeper(min(1, max(0, deadline - self.clock())))
        return False

    def run(self):
        started = self.clock(); count = 0
        state, digest = self._load()
        ops = _Ops(self, digest)
        while count < MAX_STEPS and self.clock() - started < MAX_SECONDS:
            if state.get("inflight") is not None or state.get("status") == "needs_reconciliation":
                break
            if not self.window_open():
                break
            tail=self.journal_tail()
            if tail['pending_intents']:
                state['status']='needs_reconciliation';ops.save(state);break
            remaining=self.segment.remaining_bytes
            if type(remaining)is not int or remaining<0:raise HostRuntimeError('invalid_segment_budget')
            if remaining<BATCH_AUDIT_RESERVE:
                # Do not strand an intent at the fixed segment limit. The next
                # controlled invocation may open a fresh indexed segment only
                # after this session has a durable terminal receipt.
                state['status']='waiting';ops.save(state);break
            before = controller.canonical(state)
            state = controller.advance(self.plan, state, ops, self.nonce_factory)
            count += 1
            if controller.canonical(state) == before: break
            # Admission cutoff stops new batches; draining/finish remains permitted.
            if not self.window_open(): break
            if state.get("status") in ("blocked", "waiting", "migration_finished_post_backup_required"):
                break
        if self.parent is not None:
            try: terminal = self._terminal()
            except HostRuntimeError: terminal = False
            if not terminal:
                state["status"] = "needs_reconciliation"
                try: ops.save(state)
                except Exception: pass
        return state

