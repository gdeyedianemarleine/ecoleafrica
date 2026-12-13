"""One-time initialization of an empty, private PostgreSQL schema."""
import io

from django.core.management import call_command
from django.db import connection, transaction
from django.db.backends.signals import connection_created

from config.settings.vercel import select_private_schema


def initialize_empty_schema():
    from django_school_management.utils.readiness import verify_database

    if connection.vendor != 'postgresql':
        raise RuntimeError('PostgreSQL required')
    # Only this isolated build process may connect before the schema exists.
    connection_created.disconnect(select_private_schema)
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                cursor.execute("SELECT pg_advisory_xact_lock(724364, 811903)")
                cursor.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_class c
                        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='ecoleafrica'
                    ) OR EXISTS (
                        SELECT 1 FROM pg_catalog.pg_proc p
                        JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                        WHERE n.nspname='ecoleafrica'
                    ) OR EXISTS (
                        SELECT 1 FROM pg_catalog.pg_type t
                        JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
                        WHERE n.nspname='ecoleafrica'
                    )
                """)
                if cursor.fetchone()[0]:
                    return 'not_empty'
                cursor.execute("SELECT to_regnamespace('ecoleafrica') IS NULL")
                if cursor.fetchone()[0]:
                    cursor.execute('CREATE SCHEMA ecoleafrica')
                cursor.execute("SET LOCAL search_path TO ecoleafrica")
                cursor.execute('SELECT current_schema()')
                if cursor.fetchone()[0] != 'ecoleafrica':
                    raise RuntimeError('Private schema inaccessible')
                cursor.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
                        AND has_schema_privilege(oid, 'ecoleafrica', 'USAGE')
                    )
                """)
                if cursor.fetchone()[0]:
                    raise RuntimeError('Schema is not private')
            call_command('migrate', interactive=False, verbosity=0, stdout=io.StringIO(), stderr=io.StringIO())
            verify_database(connection)
            return 'initialized'
    finally:
        connection.close()
        connection_created.connect(select_private_schema)
