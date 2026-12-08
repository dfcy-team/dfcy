"""Fail-closed MySQL session ownership and Shanghai maintenance window guard."""
from datetime import datetime, time
from zoneinfo import ZoneInfo


LOCK_NAME = "dfcy-replenishment-selective-history-v1"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def night_window(clock=None):
    """True from 20:30 inclusive until 05:00 exclusive, Shanghai local time."""
    try:
        now = clock() if clock is not None else datetime.now().astimezone()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            return False
        local = now.astimezone(_SHANGHAI).timetz().replace(tzinfo=None)
        return local >= time(20, 30) or local < time(5, 0)
    except Exception:
        return False


def admission_window(clock=None):
    """Admit a new bounded batch only before04:57, leaving drain time to05:00."""
    try:
        now=clock()if clock is not None else datetime.now().astimezone()
        if not isinstance(now,datetime)or now.tzinfo is None or now.utcoffset()is None:return False
        local=now.astimezone(_SHANGHAI).timetz().replace(tzinfo=None)
        return local>=time(20,30)or local<time(4,57)
    except Exception:return False


def baseline_prepare_window(clock=None):
    """Reserve three minutes for exact exec creation and guardian preparation."""
    try:
        now=clock()if clock is not None else datetime.now().astimezone()
        if not isinstance(now,datetime)or now.tzinfo is None or now.utcoffset()is None:return False
        local=now.astimezone(_SHANGHAI).timetz().replace(tzinfo=None)
        return local>=time(20,30)or local<time(4,54)
    except Exception:return False


class DatabaseGuard:
    """Pins ownership to one physical MySQL driver connection for its lifetime."""

    def __init__(self, connection, *, pipe_alive):
        if not callable(pipe_alive):
            raise ValueError("pipe_alive_required")
        self.connection = connection
        self.pipe_alive = pipe_alive
        self._driver = None
        self._connection_id = None
        self._acquired = False
        self._poisoned = False
        self._released = False

    def _poison(self):
        self._poisoned = True
        return False

    def _alive(self):
        try:
            return self.pipe_alive() is True
        except Exception:
            return False

    @staticmethod
    def _strict_int(value):
        return type(value) is int

    def acquire(self):
        if self._poisoned or self._acquired or self._released:
            return False
        if getattr(self.connection, "vendor", None) != "mysql":
            return self._poison()
        try:
            if self.connection.get_autocommit() is not True or self.connection.in_atomic_block:
                return self._poison()
            if not self._alive():
                return self._poison()
            self.connection.ensure_connection()
            driver = self.connection.connection
            if driver is None or not self._alive():
                return self._poison()
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT GET_LOCK(%s, 0)", [LOCK_NAME])
                result = cursor.fetchone()
                if not result or not self._strict_int(result[0]) or result[0] != 1:
                    return self._poison()
                cursor.execute("SELECT CONNECTION_ID()")
                row = cursor.fetchone()
                if not row or not self._strict_int(row[0]) or row[0] <= 0:
                    return self._poison()
                connection_id = row[0]
            if self.connection.connection is not driver or not self._alive():
                return self._poison()
            self._driver, self._connection_id = driver, connection_id
            self._acquired = True
            return True
        except Exception:
            return self._poison()

    def held(self):
        if self._poisoned or not self._acquired or self._released:
            return False
        if not self._alive():
            return self._poison()
        try:
            if self.connection.connection is not self._driver:
                return self._poison()
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT CONNECTION_ID(), IS_USED_LOCK(%s)", [LOCK_NAME])
                row = cursor.fetchone()
            if (not row or not self._strict_int(row[0]) or not self._strict_int(row[1]) or
                    row[0] != self._connection_id or row[1] != self._connection_id):
                return self._poison()
            return True
        except Exception:
            return self._poison()

    def release(self):
        if self._poisoned or not self._acquired or self._released:
            return False
        # Mark attempted before I/O: an unknown outcome is never retried.
        self._released = True
        try:
            if self.connection.connection is not self._driver:
                return self._poison()
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", [LOCK_NAME])
                row = cursor.fetchone()
            if not row or not self._strict_int(row[0]) or row[0] != 1:
                return self._poison()
            self._acquired = False
            return True
        except Exception:
            return self._poison()
