from pathlib import Path
from decimal import Decimal

from decouple import config, Csv
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config('SECRET_KEY')
DEBUG = config('DEBUG', default=False, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost', cast=Csv())

# ── Applications ──────────────────────────────────────────────────────────────
DJANGO_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sitemaps',
]

THIRD_PARTY_APPS = [
    'rest_framework',
    'corsheaders',
    'django_celery_beat',
    'django_celery_results',
]

LOCAL_APPS = [
    'apps.catalog',
    'apps.orders',
    'apps.customers',
    'apps.suppliers',
    'apps.payments',
    'apps.shipping',
    'apps.notifications',
    'apps.seo',
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# ── Middleware ────────────────────────────────────────────────────────────────
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'apps.seo.context_processors.seo_defaults',
            ],
        },
    },
]

# ── Base de données ───────────────────────────────────────────────────────────
DATABASES = {
    'default': dj_database_url.config(
        default=config('DATABASE_URL'),
        conn_max_age=600,
        conn_health_checks=True,
    )
}

# ── Cache Redis ───────────────────────────────────────────────────────────────
CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': config('REDIS_URL', default='redis://redis:6379/0'),
        'OPTIONS': {
            'CLIENT_CLASS': 'django_redis.client.DefaultClient',
            'IGNORE_EXCEPTIONS': True,
        },
        'TIMEOUT': config('CACHE_TTL', default=300, cast=int),
        'KEY_PREFIX': 'drop',
    }
}
SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
SESSION_CACHE_ALIAS = 'default'

# ── Celery ────────────────────────────────────────────────────────────────────
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://redis:6379/0')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='redis://redis:6379/1')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'Europe/Paris'
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60       # Hard kill à 30 min
CELERY_TASK_SOFT_TIME_LIMIT = 25 * 60  # Signal doux à 25 min → logging avant mort
CELERY_BEAT_SCHEDULER = 'django_celery_beat.schedulers:DatabaseScheduler'

# Routage vers les queues dédiées
CELERY_TASK_ROUTES = {
    'workers.sync_catalog.*': {'queue': 'catalog_sync'},
    'workers.sync_stock.*':   {'queue': 'stock_sync'},
    'workers.sync_orders.*':  {'queue': 'order_sync'},
}

# ── Fichiers statiques & media ────────────────────────────────────────────────
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Django 4.2+ : STORAGES dict (remplace les anciens STATICFILES_STORAGE / DEFAULT_FILE_STORAGE)
# Surchargé dans development.py (local) et production.py (S3)
STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ── Internationalisation ──────────────────────────────────────────────────────
LANGUAGE_CODE = 'fr-fr'
TIME_ZONE = 'Europe/Paris'
USE_I18N = True
USE_TZ = True

# ── Paramètres métier ─────────────────────────────────────────────────────────
SITE_NAME = config('SITE_NAME', default='Ma Boutique')
SITE_URL = config('SITE_URL', default='http://localhost')
CURRENCY = config('CURRENCY', default='EUR')
CURRENCY_SYMBOL = config('CURRENCY_SYMBOL', default='€')
# Directive 1 : marge lue depuis l'env en tant que Decimal (jamais float)
PRICING_MARGIN = Decimal(config('PRICING_MARGIN', default='1.10'))

# ── CJ Dropshipping ───────────────────────────────────────────────────────────
CJ_API_KEY = config('CJ_API_KEY', default='')
CJ_API_SECRET = config('CJ_API_SECRET', default='')
CJ_BASE_URL = config('CJ_BASE_URL', default='https://developers.cjdropshipping.com/api2.0/v1')
# Directive 2 : destination toujours explicite
CJ_SHIP_TO_COUNTRY = config('CJ_SHIP_TO_COUNTRY', default='FR')
# Filtres métier
CJ_MIN_RATING = Decimal(config('CJ_MIN_RATING', default='4.7'))
CJ_MAX_TOTAL_COST = Decimal(config('CJ_MAX_TOTAL_COST', default='200.00'))
CJ_SHIP_FROM = config('CJ_SHIP_FROM', default='EU')

# ── Paiement ──────────────────────────────────────────────────────────────────
STRIPE_PUBLIC_KEY = config('STRIPE_PUBLIC_KEY', default='')
STRIPE_SECRET_KEY = config('STRIPE_SECRET_KEY', default='')
STRIPE_WEBHOOK_SECRET = config('STRIPE_WEBHOOK_SECRET', default='')
STRIPE_CURRENCY = config('STRIPE_CURRENCY', default='eur')

PAYPAL_CLIENT_ID = config('PAYPAL_CLIENT_ID', default='')
PAYPAL_CLIENT_SECRET = config('PAYPAL_CLIENT_SECRET', default='')
PAYPAL_MODE = config('PAYPAL_MODE', default='sandbox')

# ── Email ─────────────────────────────────────────────────────────────────────
SENDGRID_API_KEY = config('SENDGRID_API_KEY', default='')
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='noreply@example.com')
DEFAULT_FROM_NAME = config('DEFAULT_FROM_NAME', default='Ma Boutique')

# ── Tracking ──────────────────────────────────────────────────────────────────
AFTERSHIP_API_KEY = config('AFTERSHIP_API_KEY', default='')

# ── Logging ───────────────────────────────────────────────────────────────────
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '[{asctime}] {levelname:<8} {name} — {message}',
            'style': '{',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        # Niveau DEBUG pour les workers et les adapters fournisseurs
        'workers': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'apps.suppliers': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
    },
}
