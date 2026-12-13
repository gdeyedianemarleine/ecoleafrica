"""Safe readiness codes. Never send driver messages, hostnames or identifiers to clients."""
from django.core.exceptions import ImproperlyConfigured


class PrivateSchemaUnavailable(ImproperlyConfigured):
    pass


class MissingTables(Exception):
    pass


def verify_database(connection):
    with connection.cursor() as cursor:
        if connection.vendor != 'postgresql':
            cursor.execute('SELECT 1')
            return
        from django_school_management.institute.models import InstituteProfile
        from django_school_management.school_modules.models import SchoolAccessCode, SchoolPolicy
        tables = [m._meta.db_table for m in (InstituteProfile, SchoolAccessCode, SchoolPolicy)]
        cursor.execute('SELECT bool_and(to_regclass(t) IS NOT NULL) FROM unnest(%s::text[]) AS t', [tables])
        if not cursor.fetchone()[0]:
            raise MissingTables


def database_state(exc):
    if isinstance(exc, PrivateSchemaUnavailable):
        return 'schema_unavailable'
    if isinstance(exc, MissingTables):
        return 'migration_required'
    reason = str(exc).lower()
    if 'tenant or user not found' in reason or 'password authentication failed' in reason:
        return 'configuration_error'
    if 'timeout' in reason or 'timed out' in reason:
        return 'timeout'
    if 'could not translate host' in reason or 'connection refused' in reason:
        return 'unreachable'
    if 'too many connections' in reason or 'max clients' in reason:
        return 'busy'
    return 'unavailable'
