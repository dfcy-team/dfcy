"""Hold read-only metadata locks while a caller performs a write migration."""
from contextlib import contextmanager
import signal
import threading
import time
import sys

from compatibility_contract import compare_contract, make_contract
from schema_collector import collect_schema


_ALIAS = "_dfcy_history_schema_guard"
_HOST = "10.20.20.226"
_NAME = "saas_collab_production"


@contextmanager
def readonly_io_timeout(seconds):
    """Bound a synchronous read-only DB-API call without losing an outer alarm."""
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        raise RuntimeError("BOUNDED_SCHEMA_IO_UNAVAILABLE")
    seconds = float(seconds)
    if seconds <= 0:
        raise TimeoutError("SCHEMA_IO_DEADLINE_EXPIRED")
    old_handler = signal.getsignal(signal.SIGALRM)
    old_remaining, old_interval = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()

    def expired(_signum, _frame):
        raise TimeoutError("SCHEMA_IO_TIMEOUT")

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL,
                     min(seconds, old_remaining) if old_remaining > 0 else seconds)
    nested_error = None
    try:
        yield
    except BaseException as exc:
        nested_error = exc
        raise
    finally:
        elapsed = time.monotonic() - started
        remaining = max(0.0, old_remaining - elapsed) if old_remaining > 0 else 0.0
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)
        if old_remaining > 0:
            if remaining <= 0 and nested_error is None:
                raise TimeoutError("OUTER_SCHEMA_IO_DEADLINE_EXPIRED")
            signal.setitimer(signal.ITIMER_REAL, remaining, old_interval)


class SchemaLease:
    """Fail-closed pin for the exact driver connection holding schema MDL."""
    def __init__(self, connection, io_seconds=5, deadline_factory=readonly_io_timeout):
        if getattr(connection, "alias", None) != _ALIAS:
            raise ValueError("SCHEMA_CONNECTION_ALIAS_INVALID")
        if not getattr(connection, "in_atomic_block", False) or connection.get_autocommit() is not False:
            raise ValueError("SCHEMA_LEASE_REQUIRES_ATOMIC_TRANSACTION")
        self.connection = connection
        self.driver = getattr(connection, "connection", None)
        self.io_seconds = io_seconds
        self.deadline_factory = deadline_factory
        self.poisoned = False
        if self.driver is None:
            self.poisoned = True
            raise ValueError("SCHEMA_DRIVER_CONNECTION_MISSING")
        self.connection_id = self._read_connection_id()
        if type(self.connection_id) is not int or self.connection_id <= 0:
            self.poisoned = True
            raise ValueError("SCHEMA_CONNECTION_ID_INVALID")

    def _poison(self):
        self.poisoned = True
        return False

    def _read_connection_id(self):
        cursor = None
        try:
            with self.deadline_factory(self.io_seconds):
                cursor = self.driver.cursor()
                cursor.execute("SELECT CONNECTION_ID()")
                row = cursor.fetchone()
                return row[0] if row else None
        except BaseException:
            self.poisoned = True
            raise
        finally:
            if cursor is not None:
                try:
                    with self.deadline_factory(self.io_seconds):cursor.close()
                except BaseException:
                    self.poisoned = True
                    raise

    def held(self):
        if self.poisoned:
            return False
        try:
            if (getattr(self.connection, "connection", None) is not self.driver
                    or not getattr(self.connection, "in_atomic_block", False)
                    or self.connection.get_autocommit() is not False):
                return self._poison()
            current = self._read_connection_id()
            if (getattr(self.connection, "connection", None) is not self.driver
                    or not getattr(self.connection, "in_atomic_block", False)
                    or self.connection.get_autocommit() is not False
                    or current != self.connection_id):
                return self._poison()
            return True
        except BaseException:
            return self._poison()


class CombinedGuard:
    """Compose the existing SQL guard with connection continuity checks."""
    def __init__(self, base, lease, *, deadline_factory=readonly_io_timeout):
        self.base = base
        self.lease = lease
        self.deadline_factory = deadline_factory
        self._acquired = False

    def acquire(self):
        if self.lease.held()is not True:
            return False
        with self.deadline_factory(10):
            if self.base.acquire()is not True:
                return False
        self._acquired = True
        if self.lease.held()is not True:
            self.release()
            return False
        return True

    def held(self):
        return bool(self._acquired and self.base.held() is True and self.lease.held() is True)

    def release(self):
        if self._acquired:
            self._acquired = False
            try:
                with self.deadline_factory(5):
                    return self.base.release()is True
            except BaseException:
                return False
        return False


@contextmanager
def bounded_owned_close(connection, seconds=5, deadline_factory=readonly_io_timeout):
    """Bound one close attempt on an exclusively owned connection."""
    original=connection.close
    attempted=[False]
    def bounded_close():
        if attempted[0]:return None
        attempted[0]=True
        with deadline_factory(seconds):return original()
    connection.close=bounded_close
    try:
        yield attempted
    finally:
        try:
            if not attempted[0]:bounded_close()
        finally:
            connection.close=original


def _check_connection(connection, write_connection):
    if connection is write_connection:
        raise ValueError("SCHEMA_CONNECTION_MUST_BE_SEPARATE")
    if getattr(connection, "alias", None) != _ALIAS:
        raise ValueError("SCHEMA_CONNECTION_ALIAS_INVALID")
    settings = getattr(connection, "settings_dict", {})
    if settings.get("HOST") != _HOST or settings.get("NAME") != _NAME:
        raise ValueError("SCHEMA_CONNECTION_ROUTE_INVALID")
    if connection.get_autocommit() is not True:
        raise ValueError("SCHEMA_CONNECTION_MUST_START_AUTOCOMMIT")


def _verify(schema_connection, expected, guard, code_reader, alias_reader):
    if guard() is not True:
        raise ValueError("READONLY_GUARD_REQUIRED")
    schema = collect_schema(schema_connection, guard)
    actual = make_contract(schema, code_reader(), alias_reader())
    comparison = compare_contract(expected, actual)
    if comparison["status"] != "compatible":
        raise ValueError("COMPATIBILITY_DRIFT")


@contextmanager
def guarded_schema(*, schema_connection, write_connection, expected, guard,
                   code_reader, alias_reader, atomic_factory=None):
    """Keep a separate read-only connection's metadata locks across a write session.

    The caller owns ``write_connection`` and all migration work. This helper
    always closes only ``schema_connection``.
    """
    # Reject aliasing before entering the owned-connection cleanup scope: in
    # that case schema_connection is also the caller-owned write connection.
    if schema_connection is write_connection:
        raise ValueError("SCHEMA_CONNECTION_MUST_BE_SEPARATE")
    # These identity checks do not open a connection. Never close a borrowed
    # application connection merely because it was passed with the wrong alias.
    if getattr(schema_connection,'alias',None)!=_ALIAS:raise ValueError('SCHEMA_CONNECTION_ALIAS_INVALID')
    route=getattr(schema_connection,'settings_dict',{})
    if route.get('HOST')!=_HOST or route.get('NAME')!=_NAME:raise ValueError('SCHEMA_CONNECTION_ROUTE_INVALID')
    atomic=None;entered=False;exit_attempted=False
    try:
        # The timer covers connect, transaction setup and all metadata I/O.
        # It does not span the existing bounded writer runtime at yield.
        with readonly_io_timeout(50):
            _check_connection(schema_connection, write_connection)
            if not callable(guard) or guard() is not True:raise ValueError('READONLY_GUARD_REQUIRED')
            if not callable(code_reader) or not callable(alias_reader):raise ValueError('READERS_REQUIRED')
            if compare_contract(expected,expected)['status']!='compatible':raise ValueError('EXPECTED_CONTRACT_INVALID')
            if atomic_factory is None:
                from django.db import transaction
                atomic_factory=lambda:transaction.atomic(using=schema_connection.alias)
            with schema_connection.cursor()as cursor:
                cursor.execute('SET SESSION MAX_EXECUTION_TIME=5000')
                cursor.execute('SET TRANSACTION READ ONLY')
            atomic=atomic_factory();atomic.__enter__();entered=True
            _verify(schema_connection, expected, guard, code_reader, alias_reader)
        try:
            yield
        except BaseException:
            error=sys.exc_info()
            with readonly_io_timeout(50):
                exit_attempted=True;atomic.__exit__(*error);entered=False
            raise
        else:
            with readonly_io_timeout(50):
                _verify(schema_connection, expected, guard, code_reader, alias_reader)
                exit_attempted=True;atomic.__exit__(None,None,None);entered=False
    finally:
        try:
            if entered and not exit_attempted:
                # A failed metadata check needs one rollback. Never retry an
                # already attempted COMMIT/ROLLBACK whose response was unknown.
                exit_attempted=True
                with readonly_io_timeout(5):atomic.__exit__(*sys.exc_info())
        finally:
            with readonly_io_timeout(5):schema_connection.close()
