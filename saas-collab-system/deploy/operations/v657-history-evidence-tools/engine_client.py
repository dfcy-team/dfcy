"""Single-attempt client for the local Docker Engine Unix socket."""
import http.client
import json
import re
import socket
from urllib.parse import quote

SOCKET_PATH = "/var/run/docker.sock"
API_PREFIX = "/v1.52"
MAX_RESPONSE_BYTES = 1024 * 1024
_ID = re.compile(r"^[0-9a-fA-F]{64}$")
_IMAGE = re.compile(r"^sha256:[0-9a-f]{64}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class EngineError(Exception):
    """Sanitized Engine client failure."""


class OutcomeUnknown(EngineError):
    """Request outcome cannot be determined; caller must inspect state."""


class ContainerMissing(EngineError):
    """Engine returned 404 for a container lookup or operation."""


class EngineRejected(EngineError):
    """Engine rejected a request; only the HTTP status is retained."""


class _UnixHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET_PATH)


def _default_connection_factory(path=SOCKET_PATH, timeout=10):
    if path != SOCKET_PATH:
        raise ValueError("socket path is fixed")
    return _UnixHTTPConnection("localhost", timeout=timeout)


class EngineClient:
    def __init__(self, connection_factory=None, timeout=10, max_response_bytes=MAX_RESPONSE_BYTES):
        self._factory = connection_factory or _default_connection_factory
        self._timeout = timeout
        if type(max_response_bytes) is not int or max_response_bytes < 1:
            raise ValueError("invalid response limit")
        self._limit = max_response_bytes

    @staticmethod
    def _container_ref(value):
        if isinstance(value, str) and (_ID.fullmatch(value) or _NAME.fullmatch(value)):
            return quote(value, safe="")
        raise ValueError("invalid container reference")

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError("invalid container ID")
        return value

    def _request(self, method, path, payload=None, expected=200, container_operation=False):
        conn = None
        try:
            conn = self._factory(SOCKET_PATH, self._timeout)
            body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers = {} if body is None else {"Content-Type": "application/json"}
            conn.request(method, API_PREFIX + path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(self._limit + 1)
            if len(raw) > self._limit:
                raise OutcomeUnknown("Engine response exceeded size limit")
            if response.status == 404 and container_operation:
                raise ContainerMissing("Container is missing (HTTP 404)")
            if response.status >= 500:
                raise OutcomeUnknown("Engine server failure; request outcome is unknown")
            allowed = (expected,) if isinstance(expected, int) else expected
            if response.status not in allowed:
                raise EngineRejected("Engine rejected request (HTTP %d)" % response.status)
            if not raw:
                return None
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                raise OutcomeUnknown("Engine returned invalid JSON") from None
        except (ContainerMissing, EngineRejected, OutcomeUnknown):
            raise
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            raise OutcomeUnknown("Engine request outcome is unknown") from None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def inspect_container(self, container):
        result = self._request("GET", "/containers/%s/json" % self._container_ref(container), container_operation=True)
        if (not isinstance(result, dict) or not isinstance(result.get("Id"), str)
                or not _ID.fullmatch(result["Id"]) or not isinstance(result.get("State"), dict)
                or type(result["State"].get("Running")) is not bool
                or type(result["State"].get("Pid")) is not int
                or not isinstance(result["State"].get("Status"), str)
                or (_ID.fullmatch(container) and result["Id"].lower() != container.lower())
                or (not _ID.fullmatch(container) and result.get("Name") != "/" + container)):
            raise OutcomeUnknown("Engine container inspect receipt is inconclusive")
        return result

    def inspect_image(self, digest):
        if not isinstance(digest, str) or not _IMAGE.fullmatch(digest):
            raise ValueError("invalid image digest")
        return self._request("GET", "/images/%s/json" % quote(digest, safe=""))

    def create(self, name, payload):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError("invalid container name")
        result = self._request("POST", "/containers/create?name=" + quote(name, safe=""), payload, 201)
        if not isinstance(result, dict) or not isinstance(result.get("Id"), str) or not _ID.fullmatch(result["Id"]):
            raise OutcomeUnknown("Create response did not contain a valid container ID")
        return result["Id"]

    def start(self, container_id):
        return self._request("POST", "/containers/%s/start" % self._id(container_id), expected=(204, 304), container_operation=True)

    def rename(self, container_id, new_name):
        if not isinstance(new_name, str) or not _NAME.fullmatch(new_name):
            raise ValueError("invalid container name")
        return self._request("POST", "/containers/%s/rename?name=%s" % (self._id(container_id), quote(new_name, safe="")), expected=204, container_operation=True)

    def signal_term(self, container_id):
        return self._request("POST", "/containers/%s/kill?signal=TERM" % self._id(container_id), expected=204, container_operation=True)
