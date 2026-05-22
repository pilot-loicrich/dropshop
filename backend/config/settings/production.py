"""
Settings de production — AWS ECS + RDS + ElastiCache + S3.

Variables d'environnement injectées par ECS Task Definition Secrets
(stockées dans AWS Secrets Manager ou Parameter Store).
"""
from decouple import config, Csv

from .base import *  # noqa: F401, F403

# ── Sécurité Django ───────────────────────────────────────────────────────────
DEBUG = False
SECRET_KEY     = config('SECRET_KEY')
ALLOWED_HOSTS  = config('ALLOWED_HOSTS', cast=Csv())

# Trust the ALB X-Forwarded-Proto header (Fargate + ALB setup)
SECURE_PROXY_SSL_HEADER          = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT              = True

# HSTS : 1 an, sous-domaines inclus, preload Google
SECURE_HSTS_SECONDS              = 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS   = True
SECURE_HSTS_PRELOAD              = True

# Cookies sécurisés
SESSION_COOKIE_SECURE  = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE     = True
CSRF_COOKIE_HTTPONLY   = True

# ── Stockage AWS S3 ───────────────────────────────────────────────────────────
# django-storages[boto3] == 1.14.3 — STORAGES dict (Django 4.2+)

_AWS_BUCKET  = config('AWS_STORAGE_BUCKET_NAME')
_AWS_REGION  = config('AWS_S3_REGION_NAME', default='eu-west-3')

# CloudFront CDN (optionnel — laisser vide pour utiliser l'URL S3 directe)
_CLOUDFRONT_DOMAIN = config('AWS_CLOUDFRONT_DOMAIN', default='')
_CDN_DOMAIN = _CLOUDFRONT_DOMAIN or f"{_AWS_BUCKET}.s3.{_AWS_REGION}.amazonaws.com"

AWS_ACCESS_KEY_ID       = config('AWS_ACCESS_KEY_ID')
AWS_SECRET_ACCESS_KEY   = config('AWS_SECRET_ACCESS_KEY')
AWS_STORAGE_BUCKET_NAME = _AWS_BUCKET
AWS_S3_REGION_NAME      = _AWS_REGION
AWS_S3_CUSTOM_DOMAIN    = _CDN_DOMAIN
AWS_QUERYSTRING_AUTH    = False   # URLs publiques sans signature

_S3_CACHE_STATIC = 'max-age=31536000, immutable'   # 1 an — les statics ont un hash
_S3_CACHE_MEDIA  = 'max-age=86400, public'          # 24h — les images produits

STORAGES = {
    # ── Fichiers media (images produits) ─────────────────────────────────────
    'default': {
        'BACKEND': 'storages.backends.s3boto3.S3Boto3Storage',
        'OPTIONS': {
            'bucket_name':      _AWS_BUCKET,
            'region_name':      _AWS_REGION,
            'location':         'media',
            'default_acl':      'public-read',
            'file_overwrite':   False,
            'object_parameters': {'CacheControl': _S3_CACHE_MEDIA},
        },
    },
    # ── Fichiers statiques (CSS, JS, icônes) ──────────────────────────────────
    'staticfiles': {
        'BACKEND': 'storages.backends.s3boto3.S3StaticStorage',
        'OPTIONS': {
            'bucket_name':      _AWS_BUCKET,
            'region_name':      _AWS_REGION,
            'location':         'static',
            'default_acl':      'public-read',
            'object_parameters': {'CacheControl': _S3_CACHE_STATIC},
        },
    },
}

STATIC_URL = f"https://{_CDN_DOMAIN}/static/"
MEDIA_URL  = f"https://{_CDN_DOMAIN}/media/"

# ── Base de données — Amazon RDS PostgreSQL ───────────────────────────────────
# DATABASE_URL = postgresql://user:pass@rds-endpoint.eu-west-3.rds.amazonaws.com:5432/dropdb
# (identique au format local — dj-database-url gère la résolution)

# ── Cache — Amazon ElastiCache Redis ──────────────────────────────────────────
# REDIS_URL = redis://cluster.xxx.cache.amazonaws.com:6379/0
# (même clé qu'en local — résolu depuis l'env ECS)

# ── Logging vers stdout (CloudWatch Logs capture automatiquement) ─────────────
LOGGING['handlers']['console']['formatter'] = 'verbose'  # noqa: F405
LOGGING['root']['level'] = 'WARNING'                     # noqa: F405 — moins verbeux en prod

# ── Monitoring erreurs (Sentry) ───────────────────────────────────────────────
_SENTRY_DSN = config('SENTRY_DSN', default='')
if _SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.celery import CeleryIntegration

    sentry_sdk.init(
        dsn=_SENTRY_DSN,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        traces_sample_rate=0.1,   # 10% des transactions tracées
        send_default_pii=False,   # RGPD : pas de données personnelles dans Sentry
        environment='production',
    )

# ── Sécurité des requêtes croisées ─────────────────────────────────────────────
# ALB envoie le trafic interne via l'IP du conteneur — pas de CORS externe
CORS_ALLOWED_ORIGINS = config('CORS_ALLOWED_ORIGINS', default='', cast=Csv())
