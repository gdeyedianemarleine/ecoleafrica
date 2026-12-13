from .base import *
from .base import env


DEBUG = True
SSL_ISSANDBOX = env.bool('SSL_ISSANDBOX', True)
STORE_ID = env.str('STORE_ID', default='')
STORE_PASS = env.str('STORE_PASS', default='')
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=['127.0.0.1', 'localhost'])
CSRF_TRUSTED_ORIGINS = env.list(
    'CSRF_TRUSTED_ORIGINS',
    default=['http://127.0.0.1:8000', 'http://localhost:8000'],
)

THIRD_PARTY_APPS = THIRD_PARTY_APPS + [
    'debug_toolbar',
]
INSTALLED_APPS = DEFAULT_APPS + LOCAL_APPS + THIRD_PARTY_APPS

MIDDLEWARE = MIDDLEWARE + [
    'debug_toolbar.middleware.DebugToolbarMiddleware',
]

# Django-Debug-Toolbar
INTERNAL_IPS = env.list('INTERNAL_IPS', default=['127.0.0.1', '::1'])

# Show toolbar regardless of INTERNAL_IPS (e.g. when REMOTE_ADDR is Docker gateway)
DEBUG_TOOLBAR_CONFIG = {
    'SHOW_TOOLBAR_CALLBACK': lambda request: True,
}
