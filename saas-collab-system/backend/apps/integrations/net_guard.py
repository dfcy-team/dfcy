"""Bounded HTTPS transport for approved marketplace and custody hosts."""

import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import stat
import time
import urllib.parse
from dataclasses import dataclass

from django.conf import settings

from .oauth_errors import (
    OAUTH_AUTH_REJECTED,
    OAUTH_PROVIDER_ERROR,
    OAUTH_PROVIDER_UNAVAILABLE,
    OAUTH_RATE_LIMITED,
    OAuthFlowError,
)
from .production_settings import get_runtime_setting
from .oauth_diagnostics import response_metadata

MAX_RESPONSE_BYTES = 1024 * 1024


@dataclass
class HttpResponse:
    status_code: int
    headers: dict
    text: str

    def json(self):
        return json.loads(self.text)


def get_allowed_hosts():
    # The root-owned deployment allowlist is a security approval in its own
    # right.  An older effective database snapshot may extend or narrow the
    # runtime configuration, but it must not accidentally hide hosts that are
    # explicitly pinned by the immutable deployment manifest.
    hosts = {
        str(host).strip().lower()
        for host in (
            list(getattr(settings, "LIVE_PLATFORM_ALLOWED_HOSTS", []) or [])
            + list(get_runtime_setting("network", "allowed_hosts", default=[]) or [])
        )
        if str(host).strip()
    }
    custody = str(get_runtime_setting("custody", "service_host", default="") or "").lower()
    if custody:
        hosts.add(custody)
    custody_url = str(get_runtime_setting("custody", "service_url", default="") or "").strip()
    try:
        custody_parsed = urllib.parse.urlparse(custody_url)
    except (TypeError, ValueError):
        custody_parsed = None
    if custody_parsed is not None and custody_parsed.hostname:
        hosts.add(custody_parsed.hostname.lower())
    return hosts


def _configured_custody_endpoint():
    """Return the exact custody host/port tuple allowed for non-443 traffic."""
    raw_url = str(get_runtime_setting("custody", "service_url", default="") or "").strip()
    if not raw_url:
        return None
    try:
        parsed = urllib.parse.urlparse(raw_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            return None
        return parsed.hostname.lower(), parsed.port or 443
    except (TypeError, ValueError):
        return None


def _is_configured_custody_destination(parsed):
    endpoint = _configured_custody_endpoint()
    if endpoint is None or not parsed.hostname:
        return False
    try:
        port = parsed.port or 443
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname.lower(), port) == endpoint


def _configured_https_proxy(raw_url=None):
    raw_url = str((getattr(settings, "LIVE_HTTPS_PROXY_URL", "") if raw_url is None else raw_url) or "").strip()
    if not raw_url:
        return None
    try:
        parsed = urllib.parse.urlparse(raw_url)
        port = parsed.port
    except (TypeError, ValueError):
        parsed, port = None, None
    if (
        parsed is None
        or parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or port is None or port < 1
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "HTTPS proxy configuration is not an approved loopback endpoint.")
    return parsed.hostname, port


def _destination_https_proxy(parsed):
    # Shop, token renewal and Ads traffic must not inherit legacy egress proxies.
    # This only selects transport; PlatformHttpClient still enforces approvals.
    if parsed.hostname in {
        "business-api.tiktok.com", "auth.tiktok-shops.com",
        "open-api.tiktokglobalshop.com",
    }:
        if (parsed.scheme != "https" or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None
                or parsed.fragment or parsed.params):
            raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Invalid TikTok destination.")
        return None
    return _configured_https_proxy()


def _validated_custody_ca_file():
    """Validate the optional custody CA path before handing it to SSL."""
    raw_path = str(get_runtime_setting("custody", "ca_file_path", default="") or "").strip()
    if not raw_path:
        return ""
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Custody CA file must be an absolute path.")
    try:
        file_stat = candidate.lstat()
    except OSError:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Custody CA file is unavailable.") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Custody CA file is unavailable.")
    if os.name != "nt":
        mode = stat.S_IMODE(file_stat.st_mode)
        if mode & 0o077 or mode & 0o111 or not mode & 0o400 or mode not in {0o400, 0o600}:
            raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Custody CA file permissions are unsafe.")
    return str(candidate)


def assert_host_allowed(url):
    try:
        parsed = urllib.parse.urlparse(str(url))
    except (TypeError, ValueError):
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Only approved HTTPS destinations are permitted.") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Only approved HTTPS destinations are permitted.")
    try:
        configured_custody = _is_configured_custody_destination(parsed)
        port = parsed.port
    except ValueError:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Only approved HTTPS destinations are permitted.") from None
    # Platform API traffic remains pinned to HTTPS/443.  A non-standard port
    # is permitted only when the complete host/port pair matches the exact
    # independently configured custody URL.
    if port not in (None, 443) and not configured_custody:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Non-standard outbound ports are not permitted.")
    if parsed.hostname.lower() not in get_allowed_hosts():
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Outbound host is not approved.")


def _bounded_float(value, *, minimum, maximum, name):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, f"Invalid {name} configuration.") from exc
    if number < minimum or number > maximum:
        raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, f"{name} is outside the approved bound.")
    return number


def _default_transport(method, url, *, data=None, headers=None, connect_timeout=None, read_timeout=None):
    """Perform one request with independent connect/read timeouts and CA validation."""
    parsed = urllib.parse.urlparse(url)
    tls_context = ssl.create_default_context()
    if _is_configured_custody_destination(parsed):
        ca_file = _validated_custody_ca_file()
        if ca_file:
            # Keep the public system trust store and add the private custody
            # CA only for this exact configured host/port.
            tls_context.load_verify_locations(cafile=ca_file)
    custody_destination = _is_configured_custody_destination(parsed)
    proxy = None if custody_destination else _destination_https_proxy(parsed)
    connection = http.client.HTTPSConnection(
        *(proxy or (parsed.hostname, parsed.port or 443)),
        timeout=connect_timeout,
        context=tls_context,
    )
    if proxy:
        connection.set_tunnel(parsed.hostname, parsed.port or 443)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    try:
        connection.request(method.upper(), path, body=data, headers=headers or {})
        if connection.sock is not None:
            connection.sock.settimeout(read_timeout)
        response = connection.getresponse()
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise OSError("platform response exceeded the approved size limit")
        return HttpResponse(
            status_code=response.status,
            headers={str(key).lower(): value for key, value in response.getheaders()},
            text=body.decode("utf-8", "replace"),
        )
    finally:
        connection.close()


class PlatformHttpClient:
    def __init__(self, transport=None, max_retries=None, backoff_base=None, sleeper=None):
        self._transport = transport or _default_transport
        self.max_retries = int(
            max_retries if max_retries is not None else get_runtime_setting("connection", "max_retries", default=2)
        )
        if self.max_retries < 0 or self.max_retries > 5:
            raise OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Retry count is outside the approved bound.")
        self.backoff_base = _bounded_float(
            backoff_base if backoff_base is not None else get_runtime_setting("connection", "backoff_base_seconds", default=0.5),
            minimum=0.0,
            maximum=5.0,
            name="retry backoff",
        )
        self.max_retry_wait = _bounded_float(
            get_runtime_setting("connection", "max_retry_wait_seconds", default=8), minimum=0.0, maximum=30.0, name="retry wait"
        )
        self.max_total_wait = _bounded_float(
            get_runtime_setting("connection", "max_total_wait_seconds", default=15), minimum=0.0, maximum=60.0, name="total retry wait"
        )
        self._sleep = sleeper or time.sleep

    def _delay(self, attempt, response=None, waited=0.0):
        retry_after = None
        if response is not None:
            retry_after = response.headers.get("retry-after") or response.headers.get("Retry-After")
        try:
            requested = float(retry_after) if retry_after is not None else None
        except (TypeError, ValueError):
            requested = None
        delay = requested if requested is not None and requested >= 0 else self.backoff_base * (2 ** attempt)
        delay = min(delay, self.max_retry_wait)
        return min(delay, max(0.0, self.max_total_wait - waited))

    def request(
        self,
        method,
        url,
        *,
        json_body=None,
        form_body=None,
        raw_body=None,
        headers=None,
        connect_timeout=None,
        read_timeout=None,
        retry=True,
        diagnostic_platform="",
    ):
        assert_host_allowed(url)
        data = None
        request_headers = dict(headers or {})
        if sum(value is not None for value in (json_body, form_body, raw_body)) > 1:
            raise ValueError("Only one request body format is allowed.")
        if raw_body is not None:
            if not isinstance(raw_body, bytes) or len(raw_body) > 10 * 1024 * 1024:
                raise ValueError("Raw request body must be bounded bytes.")
            data = raw_body
        elif json_body is not None:
            data = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        elif form_body is not None:
            data = urllib.parse.urlencode(form_body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

        connect_timeout = _bounded_float(
            connect_timeout if connect_timeout is not None else get_runtime_setting("connection", "connect_timeout_seconds", default=3),
            minimum=0.1,
            maximum=10.0,
            name="connect timeout",
        )
        read_timeout = _bounded_float(
            read_timeout if read_timeout is not None else get_runtime_setting("connection", "read_timeout_seconds", default=8),
            minimum=0.1,
            maximum=30.0,
            name="read timeout",
        )

        waited = 0.0
        last_error = OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Platform request failed.")
        retries = self.max_retries if retry else 0
        for attempt in range(retries + 1):
            response = None
            try:
                response = self._transport(
                    method,
                    url,
                    data=data,
                    headers=request_headers,
                    connect_timeout=connect_timeout,
                    read_timeout=read_timeout,
                )
            except (socket.timeout, TimeoutError):
                last_error = OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Platform request timed out.")
                last_error.category = "timeout_uncertain"
            except ssl.SSLError:
                last_error = OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "TLS validation failed.")
                last_error.category = "tls_failure"
            except (socket.gaierror, ConnectionError, ConnectionResetError, OSError):
                last_error = OAuthFlowError(OAUTH_PROVIDER_UNAVAILABLE, "Platform network request failed.")
                last_error.category = "network_uncertain"
            except OAuthFlowError:
                raise

            if response is not None:
                status = response.status_code
                if 200 <= status < 300:
                    return response
                if status == 429:
                    last_error = OAuthFlowError(OAUTH_RATE_LIMITED, "Platform rate limit reached.")
                    # Durable callers need the full server delay, not the bounded in-worker sleep.
                    from email.utils import parsedate_to_datetime
                    import math
                    raw_delay = response.headers.get("Retry-After") or response.headers.get("retry-after")
                    if diagnostic_platform == "wildberries":
                        raw_delay = response.headers.get("X-Ratelimit-Retry") or response.headers.get("x-ratelimit-retry") or raw_delay
                    try:
                        seconds = float(raw_delay)
                        if seconds < 0:
                            seconds = 300  # Negative delta-seconds is not a valid Retry-After.
                    except (TypeError, ValueError):
                        try:
                            seconds = parsedate_to_datetime(raw_delay).timestamp() - time.time()
                        except (TypeError, ValueError, AttributeError, OverflowError):
                            seconds = 300
                    last_error.retry_after = math.ceil(max(0, seconds)) if math.isfinite(seconds) else 300
                elif 500 <= status <= 599:
                    last_error = OAuthFlowError(OAUTH_PROVIDER_ERROR, "Platform service error.")
                    last_error.category = "service_uncertain"
                elif status in (401, 403):
                    last_error = OAuthFlowError(OAUTH_AUTH_REJECTED, "Platform rejected authorization.")
                    last_error.category = "authentication_rejected"
                else:
                    last_error = OAuthFlowError(OAUTH_PROVIDER_ERROR, "Platform rejected the request.")
                for key, value in response_metadata(response, diagnostic_platform).items():
                    setattr(last_error, key, value)
                if status != 429 and status < 500:
                    raise last_error

            if attempt >= retries or waited >= self.max_total_wait:
                raise last_error
            delay = self._delay(attempt, response=response, waited=waited)
            if delay <= 0:
                raise last_error
            self._sleep(delay)
            waited += delay
        raise last_error
