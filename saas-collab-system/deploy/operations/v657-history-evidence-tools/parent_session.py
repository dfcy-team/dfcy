"""Fail-closed parent side of the persistent history child protocol."""
import json
import re
import copy

from controller import plan_sha256
from receipt_channel import ParentChannel, MAX_FRAME

_HEX = re.compile(r"^[0-9a-f]{64}$")
_JOB = re.compile(r"^[0-9a-f]{32}$")


def _decode(raw, limit=MAX_FRAME):
    if type(raw) is not bytes or len(raw) > limit or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ValueError("invalid_frame")
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out: raise ValueError("duplicate_json_key")
            out[k] = v
        return out
    return json.loads(raw[:-1].decode("utf-8"), object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_constant")))


class ParentSession:
    def __init__(self, plan, session_nonce, stream, segment, guard, control_guard, journal_tail):
        from controller import validate_plan
        validate_plan(plan)
        if type(session_nonce) is not str or not _HEX.fullmatch(session_nonce): raise ValueError("invalid_session_nonce")
        if not all(callable(x) for x in (guard, control_guard, journal_tail)): raise ValueError("required_guards")
        self.plan, self.psha, self.nonce = copy.deepcopy(plan), plan_sha256(plan), session_nonce
        self.stream, self.segment = stream, segment
        self.guard, self.control_guard, self.journal_tail = guard, control_guard, journal_tail
        self.ready = False; self.poisoned = False; self.finished = False
        self.draining = False
        self.used_nonces, self.cursors = set(), {}
        self.jobs = {j["scope"]["job_id"]: j for j in self.plan["jobs"]}

    def _poison(self): self.poisoned = True
    def _read(self): return self.stream.readline(MAX_FRAME + 1)
    def _write(self, raw):
        pos = 0
        while pos < len(raw):
            n = self.stream.write(raw[pos:])
            if type(n) is not int or n <= 0 or n > len(raw)-pos: raise OSError("incomplete_write")
            pos += n
        self.stream.flush()

    def read_ready(self):
        if self.poisoned or self.ready: raise ValueError("session_not_readable")
        try:
            f = _decode(self._read(), 16*1024)
            if (type(f) is not dict or set(f) != {"v","kind","plan_sha256","session_nonce","pid"} or
                type(f["v"]) is not int or f["v"] != 1 or f["kind"] != "child_ready" or
                f["plan_sha256"] != self.psha or f["session_nonce"] != self.nonce or
                type(f["pid"]) is not int or f["pid"] <= 0): raise ValueError("ready_mismatch")
            self.ready = True
            return {"status":"ready", "pid":f["pid"]}
        except Exception:
            self._poison(); raise

    def run_batch(self, entry, cursor, nonce):
        if self.poisoned or not self.ready or self.finished or self.draining: raise ValueError("session_unusable")
        try:
            entry = copy.deepcopy(entry)
            jid = entry["scope"]["job_id"]
            if self.jobs.get(jid) != entry or type(cursor) is not int or not entry["scope"]["min_id"]-1 <= cursor <= entry["scope"]["max_id"]: raise ValueError("invalid_entry_cursor")
            if type(nonce) is not str or not _HEX.fullmatch(nonce) or nonce in self.used_nonces or len(self.used_nonces)>=4096: raise ValueError("nonce_replay")
            if jid in self.cursors and cursor != self.cursors[jid]: raise ValueError("cursor_replay")
            if self.guard() is not True or self.control_guard() is not True: raise ValueError("admission_lost")
            before = self.journal_tail()
            if (type(before) is not dict or set(before) != {"plan_sha256","last_sha256","pending_intents","records"} or
                before["plan_sha256"] != self.psha or type(before["records"]) is not int or before["records"] < 0 or
                type(before["pending_intents"]) is not int or before["pending_intents"] < 0 or
                (before["last_sha256"] is not None and (type(before["last_sha256"]) is not str or not _HEX.fullmatch(before["last_sha256"])) ) or
                before["pending_intents"] != 0): raise ValueError("invalid_durable_tail_before")
            cmd = {"v":1,"kind":"run_batch","plan_sha256":self.psha,"session_nonce":self.nonce,"nonce":nonce,"job_id":jid,"after_id":cursor}
            self._write(json.dumps(cmd,sort_keys=True,separators=(",",":" )).encode()+b"\n")
            self.used_nonces.add(nonce)
            ch = ParentChannel(self._read, self.stream.write, self.stream.flush, self.segment,
                plan_sha256=self.psha, job_id=jid, nonce=nonce, scope=entry["scope"], after_id=cursor,
                guard=lambda: self.guard() is True and self.control_guard() is True)
            result_frame = None
            for _ in range(21):
                raw = self._read(); f = _decode(raw)
                if type(f) is dict and f.get("kind") in ("intent","receipt"):
                    # ParentChannel reads from the stream; replay this already-read exact line once.
                    ch.readline = lambda _limit, line=raw: line
                    ch.serve_one(); ch.readline = self._read
                elif type(f) is dict and f.get("kind") == "batch_result":
                    result_frame = f; break
                else: raise ValueError("unexpected_child_message")
            if result_frame is None: raise ValueError("batch_result_missing")
            if set(result_frame) != {"v","kind","plan_sha256","session_nonce","nonce","job_id","outcome","draining","result","journal"} or type(result_frame["v"]) is not int or result_frame["v"] != 1 or result_frame["plan_sha256"] != self.psha or result_frame["session_nonce"] != self.nonce or result_frame["nonce"] != nonce or result_frame["job_id"] != jid or type(result_frame["draining"]) is not bool: raise ValueError("batch_identity_mismatch")
            summary = ch.summary(); child = result_frame["journal"]
            if child != summary: raise ValueError("journal_summary_mismatch")
            result = result_frame["result"]
            if (type(result) is not dict or set(result) != {"status","last_safe_id","rows","changed","verified"} or
                any(type(result[k]) is not int for k in ("last_safe_id","rows","changed","verified")) or
                not 0 <= result["rows"] <= 10 or result["changed"] != summary["changed_rows"] or
                summary['verified_rows'] + summary['changed_rows'] != summary['acknowledged_rows'] or
                result["verified"] != summary["acknowledged_rows"] or not 0 <= result['verified'] <= result['rows'] or
                result["last_safe_id"] != summary["last_safe_id"] or summary["pending_intents"] != 0): raise ValueError("batch_result_mismatch")
            tail = self.journal_tail()
            if (type(tail) is not dict or set(tail) != {"plan_sha256","last_sha256","pending_intents","records"} or
                tail["plan_sha256"] != self.psha or type(tail["pending_intents"]) is not int or tail["pending_intents"] != 0 or
                type(tail["records"]) is not int or tail["records"] != before["records"] + ch.seq or
                (summary["acknowledged_rows"] and tail["last_sha256"] != summary["last_ack_sha256"]) or
                (not summary["acknowledged_rows"] and (tail["last_sha256"] != before["last_sha256"] or tail["records"] != before["records"]))): raise ValueError("durable_tail_mismatch")
            outcome, draining = result_frame["outcome"], result_frame["draining"]
            if outcome == "not_started":
                if (not draining or summary["acknowledged_rows"] != 0 or summary["last_safe_id"] != cursor or
                    result["status"] != "waiting" or result["rows"] != 0 or result["changed"] != 0 or result["verified"] != 0): raise ValueError("invalid_not_started")
                self.draining = True
                return {"result":result,"journal":{"plan_sha256":self.psha,"job_id":jid,"nonce":nonce,**summary},"draining":True}
            if outcome != "quiescent" or result["status"] not in ("batch_complete","exhausted_observed"):
                raise ValueError("batch_not_quiescent")
            self.cursors[jid] = summary["last_safe_id"]
            self.draining = draining
            return {"result":result, "journal":{"plan_sha256":self.psha,"job_id":jid,"nonce":nonce,**summary},"draining":draining}
        except Exception:
            self._poison(); raise

    def finish(self):
        if self.draining: return {"status":"drain_pending_terminal"}
        if self.poisoned or not self.ready or self.finished: raise ValueError("session_unusable")
        if self.control_guard() is not True: self._poison(); raise ValueError("admission_lost")
        self.finished = True
        try:
            self._write(json.dumps({"v":1,"kind":"finish","plan_sha256":self.psha,"session_nonce":self.nonce},sort_keys=True,separators=(",",":")).encode()+b"\n")
        except Exception:
            self._poison();raise
        return {"status":"finish_requested"}

    def close(self):
        close = getattr(self.stream, "close", None)
        if callable(close): close()
