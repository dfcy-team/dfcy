"""Candidate shared warehouse circuit guard. Caller supplies the dedicated Redis client."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone as dt_timezone
import json
import time
import uuid


FAILURE_CODES = frozenset({"warehouse_response_invalid", "warehouse_query_exception", "WAREHOUSE_READ_ENVELOPE_INVALID", "WAREHOUSE_READ_PROVIDER_REJECTED", "WAREHOUSE_READ_UNCONFIRMED", "WAREHOUSE_READ_AUDIT_FAILED"})
THRESHOLD = 3
COOLDOWN_SECONDS = 600
STATE_TTL_SECONDS = 86400

_LUA = r"""
local raw = redis.call('GET', KEYS[1])
local s = raw and cjson.decode(raw) or {orders={}, code='', until_at=0, probe_until=0}
s.generation = s.generation or 0
local now = tonumber(ARGV[1])
local op, order, code = ARGV[2], ARGV[3], ARGV[4]
if op == 'check' then
  if s.until_at > now then return {'open', tostring(s.until_at)} end
  if s.until_at > 0 then
    if s.probe_until > now then return {'open', tostring(s.until_at)} end
    s.probe_until = now + 45; s.token=ARGV[8]
    redis.call('SET', KEYS[1], cjson.encode(s), 'EX', tonumber(ARGV[5]))
    return {'probe', tostring(s.generation)}
  end
  return {'allow', tostring(s.generation)}
elseif tonumber(ARGV[9]) ~= s.generation or (s.until_at > 0 and s.token ~= ARGV[8]) then
  return {'stale', tostring(s.until_at)}
elseif op == 'success' or op == 'nonerror' then
  s = {orders={}, code='', until_at=0, probe_until=0, generation=s.generation + (s.until_at > 0 and 1 or 0)}
elseif op == 'failure' then
  if s.until_at > 0 then
    s.generation=s.generation+1; s.token=''; s.until_at = now + tonumber(ARGV[6]); s.probe_until = 0; s.orders={}; s.code=code
  else
    if s.code ~= code then s.orders={}; s.code=code end
    local found=false
    for _,v in ipairs(s.orders) do if v == order then found=true end end
    if not found then table.insert(s.orders, order) end
    if #s.orders >= tonumber(ARGV[7]) then
      s.generation=s.generation+1; s.token=''; s.until_at = now + tonumber(ARGV[6]); s.probe_until=0; s.orders={}
    end
  end
end
redis.call('SET', KEYS[1], cjson.encode(s), 'EX', tonumber(ARGV[5]))
return {'ok', tostring(s.until_at)}
"""


class CircuitOpen(RuntimeError):
    """Current bounded cycle must stop; its outstanding rows remain unfinished."""
    code = "circuit_open"


class RedisWarehouseFailureGuard:
    """Cross-worker guard; `redis` must be a shared Redis client, never LocMemCache."""
    def __init__(self, redis, *, clock=time.time, threshold=THRESHOLD,
                 cooldown=COOLDOWN_SECONDS, ttl=STATE_TTL_SECONDS):
        self.redis, self.clock = redis, clock
        self.threshold, self.cooldown, self.ttl = threshold, cooldown, ttl

    def _key(self, tenant_id, warehouse_id, authorization_version, config_version):
        identity = json.dumps([str(tenant_id), str(warehouse_id), str(authorization_version), str(config_version)],
                              separators=(",", ":"), ensure_ascii=True).encode()
        return "warehouse:circuit:" + hashlib.sha256(identity).hexdigest()

    def _call(self, key, op, order_id="", code="", token="", generation=0):
        result = self.redis.eval(_LUA, 1, key, str(self.clock()), op, str(order_id), code,
                                 str(self.ttl), str(self.cooldown), str(self.threshold), token, str(generation))
        return [x.decode() if isinstance(x, bytes) else str(x) for x in result]

    def cooldown_until(self, *, tenant_id, warehouse_id, authorization_version, config_version):
        """Read active cooldown without acquiring a probe or changing shared state."""
        key = self._key(tenant_id, warehouse_id, authorization_version, config_version)
        try:
            raw = self.redis.get(key)
            if raw is None:
                return None
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8')
            until_at = float(json.loads(raw).get('until_at', 0))
            if not (until_at > self.clock()):
                return None
            return datetime.fromtimestamp(until_at, tz=dt_timezone.utc)
        except Exception as exc:
            stopped = CircuitOpen('state_unavailable: warehouse cycle unfinished')
            stopped.error_code = 'state_unavailable'
            stopped.retry_at = datetime.fromtimestamp(self.clock() + 300, tz=dt_timezone.utc)
            raise stopped from exc

    def before_call(self, *, tenant_id, warehouse_id, authorization_version, config_version,
                    order_id, authorize):
        # Always revalidate ACL, country, authorization and revocation immediately before admission.
        authorize()
        key = self._key(tenant_id, warehouse_id, authorization_version, config_version)
        token = uuid.uuid4().hex
        try:
            state, generation = self._call(key, "check", order_id, token=token)
        except Exception as exc:
            stopped = CircuitOpen('state_unavailable: warehouse cycle unfinished')
            stopped.error_code = 'state_unavailable'
            raise stopped from exc
        if state == "open":
            stopped = CircuitOpen("circuit_open: unfinished work remains for this bounded cycle")
            try:
                stopped.retry_at = datetime.fromtimestamp(float(generation), tz=dt_timezone.utc)
            except (TypeError, ValueError, OverflowError):
                pass
            raise stopped
        return (key, token, int(generation)), state == "probe"

    def record(self, key, *, order_id, error_code=None):
        if error_code in FAILURE_CODES:
            order_hash = hashlib.sha256(str(order_id).encode()).hexdigest()
            self._call(key[0], "failure", order_hash, error_code, key[1], key[2])
        else:
            # not_found/unshipped and any other non-error outcome reset consecutive interface failures.
            self._call(key[0], "nonerror", order_id, token=key[1], generation=key[2])

    def success(self, key):
        self._call(key[0], "success", token=key[1], generation=key[2])

    def call(self, *, tenant_id, warehouse_id, authorization_version, config_version,
             order_id, authorize, operation, classify_failure=None):
        key, probe = self.before_call(tenant_id=tenant_id, warehouse_id=warehouse_id,
                                      authorization_version=authorization_version,
                                      config_version=config_version, order_id=order_id, authorize=authorize)
        try:
            value = operation()
        except Exception as exc:
            code = classify_failure(exc) if classify_failure else getattr(exc, "error_code", None)
            try:
                self.record(key, order_id=order_id, error_code=code)
            except Exception:
                stopped = CircuitOpen('state_unavailable: warehouse cycle unfinished')
                stopped.provider_error_code = code
                stopped.error_code = 'state_unavailable'
                raise stopped from exc
            raise
        try:
            self.success(key)
        except Exception as exc:
            stopped = CircuitOpen('state_unavailable: warehouse cycle unfinished')
            stopped.error_code = 'state_unavailable'
            raise stopped from exc
        return value


def shared_guard():
    try:
        from django.conf import settings
        from urllib.parse import urlsplit
        import redis
        url = settings.CELERY_BROKER_URL
        if urlsplit(url).scheme not in {'redis', 'rediss'}:
            raise ValueError('Shared warehouse guard requires Redis')
        return RedisWarehouseFailureGuard(redis.Redis.from_url(url,
            socket_timeout=2, socket_connect_timeout=2, retry_on_timeout=False))
    except Exception as exc:
        stopped = CircuitOpen('state_unavailable: warehouse cycle unfinished')
        stopped.error_code = 'state_unavailable'
        raise stopped from exc
