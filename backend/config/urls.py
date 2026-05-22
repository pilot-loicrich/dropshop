from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.http import JsonResponse
from django.urls import path, include
from django.views.decorators.cache import cache_page

from apps.seo.sitemaps import SITEMAPS
from apps.seo.views import RobotsTxtView

_SITEMAP_CACHE = 60 * 30   # 30 min


def health_check(request):
    """Endpoint utilisé par Docker et l'ALB pour vérifier la santé du conteneur."""
    return JsonResponse({'status': 'ok'})


urlpatterns = [
    # ── Admin ────────────────────────────────────────────────────────────────
    path('admin/', admin.site.urls),

    # ── Catalogue produits ────────────────────────────────────────────────────
    path('', include('apps.catalog.urls')),

    # ── Panier & Tunnel de paiement ───────────────────────────────────────────
    path('', include('apps.orders.urls')),
    path('', include('apps.payments.urls')),

    # ── SEO ───────────────────────────────────────────────────────────────────
    path(
        'sitemap.xml',
        cache_page(_SITEMAP_CACHE)(sitemap),
        {'sitemaps': SITEMAPS},
        name='django.contrib.sitemaps.views.sitemap',
    ),
    path('robots.txt', RobotsTxtView.as_view(), name='robots-txt'),

    # ── Health check (Docker / ALB) ───────────────────────────────────────────
    path('health/', health_check, name='health-check'),
]
