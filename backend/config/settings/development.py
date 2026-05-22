"""
Settings de développement local.
Surchargent base.py : Debug ON, base de données Docker, stockage local.
"""
from .base import *  # noqa: F401, F403

DEBUG = True

INTERNAL_IPS = ['127.0.0.1']

# ── Debug Toolbar ─────────────────────────────────────────────────────────────
INSTALLED_APPS += ['debug_toolbar']  # noqa: F405
MIDDLEWARE.insert(0, 'debug_toolbar.middleware.DebugToolbarMiddleware')  # noqa: F405

DEBUG_TOOLBAR_CONFIG = {
    'SHOW_TOOLBAR_CALLBACK': lambda request: DEBUG,
}

# ── Stockage local (pas de S3 en dev) ────────────────────────────────────────
STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}

# ── Email : affichage console plutôt qu'envoi réel ────────────────────────────
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

# ── Logs verbeux en dev ───────────────────────────────────────────────────────
LOGGING['root']['level'] = 'DEBUG'  # noqa: F405
