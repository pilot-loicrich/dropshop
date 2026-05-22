"""
Injecte les variables globales SEO dans tous les templates.
Déclaré dans TEMPLATES[0]['OPTIONS']['context_processors'] (settings/base.py).
"""
from django.conf import settings


def seo_defaults(request):
    return {
        'SITE_NAME':       settings.SITE_NAME,
        'SITE_URL':        settings.SITE_URL,
        'CURRENCY':        settings.CURRENCY,
        'CURRENCY_SYMBOL': settings.CURRENCY_SYMBOL,
    }
