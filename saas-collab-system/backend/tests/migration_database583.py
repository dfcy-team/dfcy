"""Isolated in-memory SQLite connection for migration regression tests."""

from copy import deepcopy

import pytest
from django.db import connections
from django.test.utils import override_settings
from django.db.migrations.executor import MigrationExecutor as DjangoMigrationExecutor


class LoggedMigrationExecutor(DjangoMigrationExecutor):
    """Schema-only progress; no business row values are emitted."""
    def __init__(self, connection):
        def progress(action, migration=None, *args, **kwargs):
            if action in {'apply_start', 'apply_success', 'render_start', 'render_success'}:
                print('HISTORY583', action, str(migration or ''), flush=True)
        super().__init__(connection, progress_callback=progress)


@pytest.fixture
def isolated_migration_connection(django_db_blocker):
    """Run migration executors without migrating or rolling back pytest's DB."""
    from django.db.utils import DEFAULT_DB_ALIAS

    original = connections[DEFAULT_DB_ALIAS]
    assert original.vendor == "sqlite"

    config = deepcopy(original.settings_dict)
    config["NAME"] = ":memory:"
    isolated = original.__class__(config, DEFAULT_DB_ALIAS)
    assert isolated.vendor == "sqlite"
    assert isolated.settings_dict["NAME"] == ":memory:"

    with override_settings(MIGRATION_MODULES={}):
        connections[DEFAULT_DB_ALIAS] = isolated
        try:
            with django_db_blocker.unblock():
                yield isolated
        finally:
            # Django's SQLite wrapper deliberately ignores close() for memory
            # databases. This fixture owns the raw connection and disposes it.
            if isolated.connection is not None:
                isolated.connection.close()
                isolated.connection = None
            connections[DEFAULT_DB_ALIAS] = original
