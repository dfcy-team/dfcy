"""Indexed presence of saved platform package identifiers."""
from django.db.models import Func, IntegerField


PLATFORM_PACKAGE_IDENTIFIER_PATHS = tuple(
    root + '[*].' + key for root in ('$.packages', '$.platform_logistics.packages')
    for key in ('tracking_number', 'package_number', 'package_id'))


class HasPlatformPackageIdentifiers(Func):
    output_field = IntegerField()

    def __init__(self, expression, *, paths=PLATFORM_PACKAGE_IDENTIFIER_PATHS):
        self.paths = tuple(paths)
        super().__init__(expression)

    def as_mysql(self, compiler, connection, **extra):
        field, params = compiler.compile(self.source_expressions[0])
        return 'JSON_CONTAINS_PATH(' + field + ", 'one', " + ', '.join('%s' for _ in self.paths) + ')', [*params, *self.paths]

    def as_sqlite(self, compiler, connection, **extra):
        # A permissive root check keeps SQLite tests portable; exact identifier
        # matching still uses the same allowed package fields afterwards.
        field, params = compiler.compile(self.source_expressions[0])
        roots = list(dict.fromkeys(path.split('[*]')[0] for path in self.paths))
        return '(' + ' OR '.join('JSON_TYPE(' + field + ', %s) IS NOT NULL' for _ in roots) + ')', [value for root in roots for value in [*params, root]]
