"""Unbuffered child stdin reader and fail-closed parent-pipe liveness gate."""
import os
import select
import time
import math


class PipeLost(RuntimeError):
    pass


class PipeInput:
    """Sole reader of this FD. No pipelining: buffered or readable input denies work."""
    def __init__(self, fd, *, timeout_ms=30000, clock=time.monotonic):
        if type(fd) is not int or fd < 0 or type(timeout_ms) is not int or not 1 <= timeout_ms <= 120000:
            raise ValueError('invalid_pipe_input')
        self.fd, self.timeout = fd, timeout_ms
        if not callable(clock):raise ValueError('clock_required')
        self.clock = clock
        self.buffer = bytearray()
        self.poisoned = False
        self.poll = select.poll()
        self.poll.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR | select.POLLNVAL)

    def _lost(self):
        self.poisoned = True
        raise PipeLost('parent_pipe_outcome_unknown') from None

    def alive(self):
        if self.poisoned:
            return False
        try:
            # Any input at a work gate is EOF/error or an illegal pipelined command.
            if self.buffer or self.poll.poll(0):
                self.poisoned = True
                return False
            return True
        except Exception:
            self.poisoned = True
            return False

    def readline(self, limit):
        return self.readline_until(limit, self.clock() + self.timeout/1000)

    def readline_until(self, limit, deadline):
        if self.poisoned:
            self._lost()
        if type(limit) is not int or not 1 <= limit <= 16385:
            raise ValueError('invalid_pipe_line_bound')
        if type(deadline) not in (int,float) or not math.isfinite(deadline):
            raise ValueError('invalid_pipe_deadline')
        deadline = min(deadline, self.clock() + self.timeout/1000)
        try:
            while b'\n' not in self.buffer:
                if len(self.buffer) >= limit:
                    self._lost()
                remaining = deadline - self.clock()
                if remaining <= 0:self._lost()
                events = self.poll.poll(max(1,int(remaining*1000)))
                if not events or any(bits & (select.POLLERR | select.POLLNVAL) for _, bits in events):
                    self._lost()
                raw = os.read(self.fd, min(4096, limit-len(self.buffer)))
                if not raw:
                    self._lost()
                self.buffer.extend(raw)
            at = self.buffer.index(b'\n') + 1
            if at > limit:
                self._lost()
            result = bytes(self.buffer[:at])
            del self.buffer[:at]
            return result
        except Exception:
            self._lost()

