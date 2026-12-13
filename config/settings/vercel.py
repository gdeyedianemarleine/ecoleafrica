"""Vercel uses a PostgreSQL service or an isolated, disposable demo database."""
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.db.backends.signals import connection_created
from django.dispatch import receiver

from .production import *

STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"
CORS_ALLOW_ALL_ORIGINS = False
EXPOSE_METRICS = False
SECURE_REFERRER_POLICY = "same-origin"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation." + name}
    for name in ("UserAttributeSimilarityValidator", "MinimumLengthValidator",
                 "CommonPasswordValidator", "NumericPasswordValidator")
]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
CELERY_TASK_ALWAYS_EAGER = True
MEDIA_ROOT = "/tmp/ecoleafrica-media"
if not EMAIL_HOST_USER:
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"

# Each deployment and branch can have a different hostname.
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
for variable in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
    hostname = os.environ.get(variable)
    if hostname and hostname not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(hostname)

if os.environ.get("DATABASE_URL") or os.environ.get("DB_HOST"):
    if len(SECRET_KEY) < 50 or SECRET_KEY.startswith("django-insecure-"):
        raise ImproperlyConfigured("Configurez une SECRET_KEY privée de 50 caractères minimum.")
    if os.environ.get("DATABASE_URL"):
        DATABASES["default"] = env.db("DATABASE_URL")
        if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
            raise ImproperlyConfigured("DATABASE_URL doit désigner une base PostgreSQL.")
    database = DATABASES["default"]
    database["CONN_MAX_AGE"] = 0
    database.setdefault("OPTIONS", {}).setdefault("sslmode", "require")
    database["OPTIONS"].setdefault("connect_timeout", 8)
    if database["HOST"].endswith(".pooler.supabase.com"):
        if database["OPTIONS"]["sslmode"] not in ("require", "verify-ca", "verify-full"):
            raise ImproperlyConfigured("La connexion Supabase exige TLS.")
        if str(database["PORT"]) == "6543":
            database["DISABLE_SERVER_SIDE_CURSORS"] = True
            if os.environ.get("DB_SCHEMA") or os.environ.get("ECOLE_DATABASE_ENABLED") == "1":
                raise ImproperlyConfigured("Utilisez le pooler Session sur le port 5432 pour le schéma privé.")
    if os.environ.get("DB_SCHEMA") == "ecoleafrica" or os.environ.get("ECOLE_DATABASE_ENABLED") == "1":
        # Use a session pooler for the dedicated Supabase schema.
        @receiver(connection_created)
        def select_private_schema(sender, connection, **kwargs):
            with connection.cursor() as cursor:
                cursor.execute("SET search_path TO ecoleafrica")
                cursor.execute("SELECT current_schema()")
                if cursor.fetchone()[0] != "ecoleafrica":
                    from django_school_management.utils.readiness import PrivateSchemaUnavailable
                    raise PrivateSchemaUnavailable("Schéma PostgreSQL ecoleafrica inaccessible.")

    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 3600
else:
    TEMPORARY_SCHOOL_DATABASE = True
    # A fresh writable copy per serverless instance. Never load user data here.
    SECRET_KEY = secrets.token_urlsafe(64)
    demo = BASE_DIR / "config" / "demo.sqlite3"
    if not os.environ.get("BUILD_DEMO") and demo.is_file():
        copy = Path(tempfile.mkdtemp()) / "school.sqlite3"
        shutil.copyfile(demo, copy)
        demo = copy
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": demo}}

# Le dossier temporaire de Vercel ne peut pas conserver les portraits des élèves.
DEFAULT_FILE_STORAGE = 'django_school_management.students.portrait_storage.SchoolStorage'
