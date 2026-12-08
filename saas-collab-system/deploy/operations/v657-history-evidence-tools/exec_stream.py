"""Single-attempt Docker exec start/attach; bounded, non-TTY metadata transport."""
import json
import re
import socket
import time
import math

MAX_LINE = 16 * 1024
MAX_FRAME = 64 * 1024
MAX_STDERR = 64 * 1024


class StreamUnknown(RuntimeError):
    """Start or transport outcome is unknown; inspect the same exec, never retry."""


class ExecStream:
    def __init__(self, exec_id, *, socket_factory=None, timeout=30, clock=time.monotonic,start_guard=None):
        if type(exec_id) is not str or not re.fullmatch('[0-9a-f]{64}', exec_id):
            raise ValueError('invalid_exec_id')
        if type(timeout) is not int or not 1 <= timeout <= 120:
            raise ValueError('invalid_transport_timeout')
        self.exec_id, self.timeout = exec_id, timeout
        if not callable(clock):raise ValueError('clock_required')
        self.clock = clock
        if start_guard is not None and not callable(start_guard):raise ValueError('start_guard_required')
        self.start_guard=start_guard
        self.factory = socket_factory or (lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        self.sock = None
        self.started = False
        self.poisoned = False
        self.wire = bytearray()
        self.output = bytearray()
        self.stderr_bytes = 0

    def _fail(self):
        self.poisoned = True
        raise StreamUnknown('exec_transport_unknown_inspect_same_handle') from None

    def _remaining(self, deadline):
        remaining = deadline - self.clock()
        if not math.isfinite(remaining) or remaining <= 0:self._fail()
        self.sock.settimeout(remaining)

    def _recv(self, size, deadline):
        self._remaining(deadline)
        return self.sock.recv(size)

    def start(self):
        if self.started or self.poisoned:
            raise StreamUnknown('exec_start_already_attempted')
        self.started = True  # Set before any socket operation; never replay this POST.
        try:
            deadline = self.clock() + self.timeout
            self.sock = self.factory()
            self._remaining(deadline)
            self.sock.connect('/var/run/docker.sock')
            body = json.dumps({'Detach': False, 'Tty': False}, separators=(',', ':')).encode()
            head = ('POST /v1.52/exec/' + self.exec_id + '/start HTTP/1.1\r\n'
                    'Host: localhost\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n'
                    'Content-Type: application/json\r\nContent-Length: ' + str(len(body)) + '\r\n\r\n').encode()
            self._remaining(deadline)
            if self.start_guard is not None and self.start_guard()is not True:self._fail()
            self.sock.sendall(head + body)
            while b'\r\n\r\n' not in self.wire:
                if len(self.wire) >= 16384:
                    self._fail()
                chunk = self._recv(min(4096, 16384-len(self.wire)), deadline)
                if not chunk:
                    self._fail()
                self.wire.extend(chunk)
            raw, remaining = bytes(self.wire).split(b'\r\n\r\n', 1)
            lines = raw.decode('ascii').split('\r\n')
            if lines[0] != 'HTTP/1.1 101 UPGRADED':
                # Require the actually exercised upgrade mode, never guess framing.
                if not re.fullmatch(r'HTTP/1\.1 101 [A-Za-z ]+', lines[0]):
                    self._fail()
            headers = {}
            for line in lines[1:]:
                key, value = line.split(':', 1)
                key = key.strip().lower()
                if key in headers:
                    self._fail()
                headers[key] = value.strip().lower()
            if (headers.get('upgrade') != 'tcp' or headers.get('connection') != 'upgrade'
                    or 'content-length' in headers or 'transfer-encoding' in headers):
                self._fail()
            self.wire = bytearray(remaining)
            return self
        except Exception:
            self._fail()

    def _exact(self, size, deadline):
        while len(self.wire) < size:
            chunk = self._recv(min(MAX_FRAME + 8, size-len(self.wire)), deadline)
            if not chunk:
                self._fail()
            self.wire.extend(chunk)
        result = bytes(self.wire[:size])
        del self.wire[:size]
        return result

    def readline(self, limit):
        if self.poisoned or not self.started or self.sock is None:
            self._fail()
        if type(limit) is not int or not 1 <= limit <= MAX_LINE + 1:
            raise ValueError('invalid_line_bound')
        try:
            deadline = self.clock() + self.timeout
            while b'\n' not in self.output:
                self._remaining(deadline)
                header = self._exact(8, deadline)
                stream = header[0]
                size = int.from_bytes(header[4:], 'big')
                if stream not in (1, 2) or header[1:4] != b'\0\0\0' or size > MAX_FRAME:
                    self._fail()
                data = self._exact(size, deadline)
                if stream == 2:
                    self.stderr_bytes += len(data)
                    if self.stderr_bytes > MAX_STDERR:
                        self._fail()
                else:
                    self.output.extend(data)
                    if len(self.output) > MAX_FRAME + MAX_LINE:
                        self._fail()
                if b'\n' not in self.output and len(self.output) >= limit:
                    self._fail()
            at = self.output.index(b'\n') + 1
            if at > limit:
                self._fail()
            line = bytes(self.output[:at])
            del self.output[:at]
            return line
        except Exception:
            self._fail()

    def write(self, raw):
        if self.poisoned or not self.started or self.sock is None:
            self._fail()
        if type(raw) is not bytes or len(raw) > MAX_LINE:
            raise ValueError('invalid_write_bound')
        try:
            self.sock.settimeout(self.timeout)
            self.sock.sendall(raw)
            return len(raw)
        except Exception:
            self._fail()

    def flush(self):
        if self.poisoned:
            self._fail()

    def close(self):
        # Closing transport is not evidence that the Docker exec terminated.
        if self.sock is not None:
            self.sock.close()
            self.sock = None

