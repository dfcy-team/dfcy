"""Bounded read-only Shopee sync checkpoints, scoped to one existing attempt."""
import json
import hashlib
from datetime import timedelta

from django.db import connections
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .domain import digest
from .provider import MAX_ITEMS, MAX_PAGES, PlatformFailure, normalized_activity


class SyncSliceExpired(PlatformFailure):
    pass


class SyncCheckpoint:
    def __init__(self, attempt):
        self.attempt = attempt
        self._saved_signature = None
        self.state = attempt.target.setdefault("checkpoint", {"created_at": timezone.now().isoformat(), "page": 1, "index": 0, "seen": []})
        if timezone.now() - timezone.datetime.fromisoformat(self.state["created_at"]) > timedelta(hours=24):
            raise PlatformFailure("同步检查点已超过24小时，请重新发起完整同步。")

    def save(self):
        # One list page and one activity only; never keep a whole shop in memory.
        detail = self.state.get("detail") or {}
        if len(detail.get("items", [])) > MAX_ITEMS or len(self.state["seen"]) > 10000:
            raise ValidationError("同步检查点超过安全上限。")
        serialized = json.dumps(self.state, ensure_ascii=False)
        checksum = hashlib.sha256()
        size = 0
        for start in range(0, len(serialized), 65536):
            chunk = serialized[start:start + 65536].encode()
            size += len(chunk)
            if size > 8 * 1024 * 1024:
                raise ValidationError("同步检查点超过8MiB安全上限。")
            checksum.update(chunk)
        del serialized
        signature = (checksum.digest(), digest({k: v for k, v in self.attempt.target.items() if k != "checkpoint"}))
        alias = getattr(getattr(self.attempt, "_state", None), "db", None) or "default"
        in_transaction = connections[alias].in_atomic_block
        if not in_transaction and signature == self._saved_signature:
            return
        type(self.attempt).objects.filter(pk=self.attempt.pk).update(target=self.attempt.target)
        self._saved_signature = None if in_transaction else signature

    def activities(self, adapter):
        state = self.state
        while state["page"] <= MAX_PAGES:
            if "rows" not in state:
                data = adapter.call("/api/v2/discount/get_discount_list", query={"discount_status": "all", "page_no": state["page"], "page_size": 100})
                rows, more = data.get("discount_list"), data.get("more")
                if not isinstance(rows, list) or len(rows) > 100 or type(more) is not bool or (more and not rows):
                    raise ValidationError("平台列表分页不完整。")
                state.update(rows=[normalized_activity(row, "shopee") for row in rows], more=more)
                self.save()
            while state["index"] < len(state["rows"]):
                metadata = state["rows"][state["index"]]
                key = metadata["external_id"]
                if not key or key == "None" or key in state["seen"]:
                    raise ValidationError("平台返回重复或无效活动；同步不完整。")
                state.setdefault("detail", {"external_id": key, "page": 1, "items": [], "complete": False})
                adapter.detail_checkpoint = state["detail"]
                yield adapter.detail(key)
                # Advance only after the caller has committed a complete activity.
                state["seen"].append(key)
                state["index"] += 1
                state.pop("detail", None)
                adapter.detail_checkpoint = None
                self.save()
            if not state["more"]:
                return
            state["page"] += 1
            state["index"] = 0
            state.pop("rows")
            self.save()
        raise ValidationError("分页超过安全上限；未标记为同步完成。")
