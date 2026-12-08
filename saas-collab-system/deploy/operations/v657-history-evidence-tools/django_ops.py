"""Injectable, tightly scoped Django ORM adapter for a history batch."""
import hashlib
import json
import re
from types import SimpleNamespace

from batch import BatchError, _validate_scope
from selective_transform import EVIDENCE_FIELDS

ELIGIBLE_JOB_STATUSES = ("completed", "expired")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UUID32 = re.compile(r"^[0-9a-f]{32}$")


def _canonical(value):
    def visit(item):
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                visit(child)
            return
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise ValueError("non-string JSON key")
            for child in item.values():
                visit(child)
            return
        raise ValueError("non-JSON value")
    visit(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _payload_bytes_expression():
    from django.db.models import BigIntegerField, Func
    class PayloadBytes(Func):
        output_field = BigIntegerField()
        def as_sql(self, compiler, conn, **extra_context):
            lhs, params = compiler.compile(self.source_expressions[0])
            if conn.vendor == "mysql":
                return f"OCTET_LENGTH(CAST({lhs} AS CHAR CHARACTER SET utf8mb4))", params
            if conn.vendor == "sqlite":
                return f"LENGTH(CAST({lhs} AS BLOB))", params
            if conn.vendor == "postgresql":
                return f"OCTET_LENGTH(CAST({lhs} AS TEXT))", params
            raise BatchError("unsupported database for bounded JSON reads")
    return PayloadBytes("payload")


class DjangoOps:
    """Fixed-scope adapter. All DB and bridge dependencies are lazy/injectable."""

    def __init__(self, scope, *, held, window_open, record_intent, record_receipt,
                 job_model=None, row_model=None, atomic=None, bridge_factory=None,
                 max_payload_bytes=33_554_432, using="default", allow_cancelled=False,
                 clock=None, expected_status=None):
        _validate_scope(scope)
        self.scope = dict(scope)
        if type(allow_cancelled) is not bool:
            raise ValueError("allow_cancelled must be a bool")
        self._allow_cancelled = allow_cancelled
        if expected_status is not None and expected_status not in ELIGIBLE_JOB_STATUSES+(("cancelled",)if allow_cancelled else()):
            raise ValueError('invalid exact source status')
        self._expected_status=expected_status
        self._clock = clock
        if type(using)is not str or not using:raise ValueError("invalid database alias")
        self.using=using
        self._held = held
        self._window_open = window_open
        self._record_intent = record_intent
        self._record_receipt = record_receipt
        self._job_model = job_model
        self._row_model = row_model
        self._atomic = atomic
        self._bridge_factory = bridge_factory
        if type(max_payload_bytes) is not int or not 0 < max_payload_bytes <= 33_554_432:
            raise ValueError("invalid payload byte budget")
        self._max_payload_bytes = max_payload_bytes

    def held(self):
        return self._held() is True

    def window_open(self):
        return self._window_open() is True

    def _models(self):
        if self._job_model is None or self._row_model is None:
            from apps.supply_chain.models import ReplenishmentCalculationJob, ReplenishmentCalculationRow
            self._job_model = self._job_model or ReplenishmentCalculationJob
            self._row_model = self._row_model or ReplenishmentCalculationRow
        return self._job_model, self._row_model

    def _transaction(self):
        if self._atomic is None:
            from django.db import transaction
            self._atomic = transaction.atomic
        return self._atomic

    def _job(self, *, lock=False):
        jobs, _ = self._models()
        qs = jobs.objects.using(self.using)
        if lock:
            qs = qs.select_for_update(nowait=True)
        statuses = ELIGIBLE_JOB_STATUSES + (("cancelled",) if self._allow_cancelled else ())
        fields = ["id", "tenant_id", "country_id", "status"]
        if self._allow_cancelled:
            fields.extend(("lease_expires_at", "updated_at"))
        job = qs.only(*fields).get(pk=self.scope["job_id"], tenant_id=self.scope["tenant_id"],
                                  country_id=self.scope["country_id"], status__in=statuses)
        if self._expected_status is not None and job.status!=self._expected_status:
            raise BatchError('job source status changed')
        if job.status == "cancelled":
            from django.utils import timezone
            now = self._clock() if self._clock is not None else timezone.now()
            lease, updated = job.lease_expires_at, job.updated_at
            if (updated is None or not timezone.is_aware(now) or not timezone.is_aware(updated) or
                    (lease is not None and not timezone.is_aware(lease))):
                raise BatchError("cancelled job timestamps must be timezone-aware")
            try:
                idle_before = now - timezone.timedelta(seconds=300)
                if updated > idle_before or (lease is not None and lease > now):
                    raise BatchError("cancelled job is active or recently updated")
            except TypeError as exc:
                raise BatchError("cancelled job timestamps are inconsistent") from exc
        return job

    def _gate(self):
        return self.held() is True and self.window_open() is True

    def read_rows(self, scope, after_id, limit):
        if scope != self.scope or type(scope) is not dict or not self._gate():
            raise BatchError("read outside fixed scope or closed gate")
        if type(after_id) is not int or type(limit) is not int or not 0 < limit <= 10:
            raise BatchError("invalid row query bounds")
        job = self._job()
        _, rows = self._models()
        base = rows.objects.using(self.using).filter(job_id=job.pk, pk__gte=self.scope["min_id"],
                                   pk__lte=self.scope["max_id"], pk__gt=after_id).order_by("pk")
        ids = list(base.values_list("pk", flat=True)[:limit])
        result, used = [], 0
        for pk in ids:
            remaining = self._max_payload_bytes - used
            if not self._gate():
                raise BatchError("gate closed during bounded row read")
            # Bound the same SQL statement that materializes/decodes payload.
            try:
                r = (base.filter(pk=pk).annotate(_payload_bytes=_payload_bytes_expression())
                     .filter(_payload_bytes__lte=remaining)
                     .values("id", "job_id", "payload", "_payload_bytes").get())
            except rows.DoesNotExist as exc:
                raise BatchError("row missing or payload exceeds SQL byte budget") from exc
            measured = r["_payload_bytes"]
            result.append({"id": r["id"], "job_id": str(job.pk).replace("-", ""),
                           "tenant_id": job.tenant_id, "country_id": job.country_id,
                           "payload": r["payload"]})
            used += measured
        return result

    def bridges(self, row):
        if not self._gate():
            raise BatchError("bridge requested outside active gate")
        self._validate_identity({k: row.get(k) for k in ("id", "job_id", "tenant_id", "country_id")})
        job = self._job()
        bridge, reader, writer = self._new_bridge(job)
        if getattr(bridge, "write_enabled", None) is not True:
            raise BatchError("evidence writer is not explicitly write enabled")
        # Never hand callers the mutable source object.
        return reader, writer, self._fresh_reader(job)

    def _new_bridge(self, job):
        if self._bridge_factory is not None:
            bridge, reader, writer = self._bridge_factory(job)
            return bridge, reader, writer
        from apps.supply_chain.django_evidence import for_job
        from apps.supply_chain.evidence_codec import pack_payload, unpack_payload
        bridge = for_job(SimpleNamespace(tenant_id=self.scope["tenant_id"]), job)
        tenant, country = str(self.scope["tenant_id"]), str(self.scope["country_id"])
        return (bridge,
                lambda payload: unpack_payload(payload, bridge, tenant_id=tenant, country_id=country),
                lambda payload: pack_payload(payload, bridge, tenant_id=tenant, country_id=country))

    def _fresh_reader(self, job):
        return self._new_bridge(job)[1]

    def _validate_identity(self, identity):
        if type(identity) is not dict or set(identity) != {"id", "job_id", "tenant_id", "country_id"}:
            raise BatchError("invalid row identity")
        if (type(identity["id"]) is not int or not self.scope["min_id"] <= identity["id"] <= self.scope["max_id"] or
            identity["job_id"] != self.scope["job_id"] or identity["tenant_id"] != self.scope["tenant_id"] or
            identity["country_id"] != self.scope["country_id"]):
            raise BatchError("identity outside fixed scope")

    def compare_and_swap(self, identity, before_sha, new_payload):
        self._validate_identity(identity)
        if type(before_sha) is not str or not _HEX64.fullmatch(before_sha):
            raise BatchError("invalid before digest")
        if type(new_payload) is not dict:
            raise BatchError("payload must be a JSON object")
        new_raw = _canonical(new_payload)
        if len(new_raw) > self._max_payload_bytes:
            raise BatchError("new payload exceeds byte budget")
        if not self._gate():
            return False
        jobs, rows = self._models()
        from django.db import connections
        database=connections[self.using]
        if database.in_atomic_block or database.get_autocommit()is not True:
            raise BatchError("outermost autocommit transaction required")
        with self._transaction()(using=self.using,durable=True):
            if not database.in_atomic_block or database.get_autocommit()is not False:
                raise BatchError("actual managed transaction required")
            if not self._gate():
                return False
            job = self._job(lock=True)
            row = (rows.objects.using(self.using).select_for_update(nowait=True).only("payload", "job_id")
                   .annotate(_payload_bytes=_payload_bytes_expression())
                   .filter(_payload_bytes__lte=self._max_payload_bytes)
                   .get(pk=identity["id"], job_id=job.pk))
            current = row.payload
            if type(current) is not dict or _digest(current) != before_sha:
                return False
            old_business = {k: v for k, v in current.items() if k not in EVIDENCE_FIELDS}
            new_business = {k: v for k, v in new_payload.items() if k not in EVIDENCE_FIELDS}
            if _canonical(old_business) != _canonical(new_business):
                raise BatchError("business payload mutation rejected")
            if not self._gate():
                raise BatchError("gate closed before payload update")
            updated = rows.objects.using(self.using).filter(pk=identity["id"], job_id=job.pk).update(payload=new_payload)
            if updated != 1:
                raise BatchError("payload update affected unexpected row count")
        if database.in_atomic_block or database.get_autocommit()is not True:
            raise BatchError("source commit acknowledgement unproven")
        # Independent post-commit read proves the exact target persisted.
        stored = (rows.objects.using(self.using).filter(pk=identity["id"], job_id=identity["job_id"])
                  .annotate(_payload_bytes=_payload_bytes_expression())
                  .filter(_payload_bytes__lte=self._max_payload_bytes)
                  .values_list("payload", flat=True).get())
        return type(stored) is dict and _digest(stored) == _digest(new_payload)

    def record_intent(self, metadata):
        if not self._gate():
            return None
        ack = self._record_intent(metadata)
        return ack if type(ack) is str and _HEX64.fullmatch(ack) else None

    def record_receipt(self, receipt):
        if not self._gate():
            return None
        ack = self._record_receipt(receipt)
        return ack if type(ack) is str and _HEX64.fullmatch(ack) else None
