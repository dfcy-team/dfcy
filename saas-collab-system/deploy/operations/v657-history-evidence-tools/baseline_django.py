"""Read-only, bounded Django source adapter for baseline.py."""
from batch import BatchError, _validate_scope
from django_ops import DjangoOps, _payload_bytes_expression


BUSINESS_FIELDS = ("sku_id", "sku_code", "legacy_sku_code", "product_name",
                   "suggested_quantity", "risk_level", "has_submitted_demand")
PAYLOAD_SUBPAGE_BYTES = 1_048_576


class DjangoBaselineError(ValueError):
    pass


class DjangoBaseline:
    """Reads one exact job scope using bounded metadata and payload pages."""
    def __init__(self, ops, *, page_size=10):
        if not isinstance(ops, DjangoOps):
            raise TypeError("ops must be DjangoOps")
        if type(page_size) is not int or not 0 < page_size <= 10:
            raise ValueError("page_size must be 1..10")
        self.ops, self.scope, self.page_size = ops, dict(ops.scope), page_size

    def _check(self):
        if self.ops.scope != self.scope:
            raise DjangoBaselineError("fixed scope changed")
        if not self.ops._gate():
            raise DjangoBaselineError("held/window gate closed")
        return self.ops._job()  # exact tenant/country/job/status; cancelled opt-in quiescence

    def _aggregate(self):
        self._check()
        _, rows = self.ops._models()
        s = self.scope
        qs = (rows.objects.using(self.ops.using).filter(job_id=s["job_id"], job__tenant_id=s["tenant_id"],
              job__country_id=s["country_id"]))
        agg = qs.aggregate(n=__import__('django.db.models', fromlist=['Count']).Count('pk'),
                           lo=__import__('django.db.models', fromlist=['Min']).Min('pk'),
                           hi=__import__('django.db.models', fromlist=['Max']).Max('pk'))
        if (agg["n"], agg["lo"], agg["hi"]) != (s["rows"], s["min_id"], s["max_id"]):
            raise DjangoBaselineError("exact scope count/min/max mismatch")
        return agg

    def rows(self):
        """Single-use generator compatible with baseline.build_baseline."""
        self._aggregate()
        s, ops = self.scope, self.ops
        cursor, count = s["min_id"] - 1, 0
        try:
            while count < s["rows"]:
                self._check()
                _, model = ops._models()
                base = (model.objects.using(ops.using).filter(job_id=s["job_id"], job__tenant_id=s["tenant_id"],
                    job__country_id=s["country_id"], pk__gte=s["min_id"], pk__lte=s["max_id"], pk__gt=cursor).order_by("pk"))
                metadata = list(base.annotate(_payload_bytes=_payload_bytes_expression())
                                .values("pk", "_payload_bytes")[:self.page_size])
                if not metadata:
                    break
                for item in metadata:
                    length = item["_payload_bytes"]
                    if type(length) is not int or length < 0 or length > ops._max_payload_bytes:
                        raise DjangoBaselineError("payload missing or exceeds SQL byte budget")

                # Greedy subpages bound decoded payload memory. A single row may
                # use the established per-row limit, but is always fetched alone.
                subpages, pending, pending_bytes = [], [], 0
                for item in metadata:
                    pk, length = item["pk"], item["_payload_bytes"]
                    if pending and (len(pending) >= self.page_size or
                                    pending_bytes + length > PAYLOAD_SUBPAGE_BYTES):
                        subpages.append(pending)
                        pending, pending_bytes = [], 0
                    pending.append((pk, length))
                    pending_bytes += length
                    if length > PAYLOAD_SUBPAGE_BYTES:
                        subpages.append(pending)
                        pending, pending_bytes = [], 0
                if pending:
                    subpages.append(pending)

                for subpage in subpages:
                    expected_ids = [pk for pk, _ in subpage]
                    expected_lengths = dict(subpage)
                    budget = sum(expected_lengths.values())
                    if budget > PAYLOAD_SUBPAGE_BYTES and len(subpage) != 1:
                        raise DjangoBaselineError("payload subpage exceeds byte budget")
                    self._check()
                    from django.db.models import Q
                    exact_lengths = Q(pk__in=[])
                    for pk, length in subpage:
                        exact_lengths |= Q(pk=pk, _payload_bytes=length)
                    rows = list(base.filter(pk__in=expected_ids)
                                .annotate(_payload_bytes=_payload_bytes_expression())
                                .filter(exact_lengths, _payload_bytes__lte=ops._max_payload_bytes)
                                .values("id", "job_id", "payload", "_payload_bytes", *BUSINESS_FIELDS)
                                .order_by("pk"))
                    actual_ids = [row["id"] for row in rows]
                    if actual_ids != expected_ids or len(rows) != len(expected_ids):
                        raise DjangoBaselineError("payload subpage ID coverage mismatch")
                    for row in rows:
                        if row["_payload_bytes"] != expected_lengths[row["id"]]:
                            raise DjangoBaselineError("payload length changed during bounded read")
                    # Do not expose any row from a partially verified subpage.
                    for row in rows:
                        self._check()
                        yield {"id": row["id"], "job_id": s["job_id"], "tenant_id": s["tenant_id"],
                               "country_id": s["country_id"], **{k: row[k] for k in BUSINESS_FIELDS},
                               "payload": row["payload"]}
                        cursor, count = row["id"], count + 1
            self._aggregate()
        except DjangoBaselineError:
            raise
        except Exception as exc:
            raise DjangoBaselineError("bounded source baseline read failed") from exc

    def semantic_reader(self, payload):
        job = self._check()
        bridge, reader, _ = self.ops._new_bridge(job)
        if not self.ops._gate():raise DjangoBaselineError('gate closed before semantic read')
        return reader(payload)

    def build(self, *, semantic_reader=None):
        from baseline import build_baseline
        if semantic_reader is None:
            return build_baseline(self.scope,self.rows(),semantic_reader=self.semantic_reader)
        reader = semantic_reader
        def guarded(payload):
            self._check()
            return reader(payload)
        return build_baseline(self.scope, self.rows(),
                              semantic_reader=guarded)

    def verify(self, expected, *, plan_sha256, semantic_reader=None):
        from baseline import verify_baseline
        if semantic_reader is None:
            return verify_baseline(self.scope,self.rows(),expected,plan_sha256=plan_sha256,semantic_reader=self.semantic_reader)
        reader = semantic_reader
        def guarded(payload):
            self._check()
            return reader(payload)
        return verify_baseline(self.scope, self.rows(), expected, plan_sha256=plan_sha256,
                               semantic_reader=guarded)


def build_baseline_django(ops, *, semantic_reader=None, page_size=10):
    return DjangoBaseline(ops, page_size=page_size).build(semantic_reader=semantic_reader)


def verify_baseline_django(ops, expected, *, plan_sha256, semantic_reader=None, page_size=10):
    return DjangoBaseline(ops, page_size=page_size).verify(expected, plan_sha256=plan_sha256,
                                                            semantic_reader=semantic_reader)
