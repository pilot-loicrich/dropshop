"""
Sitemaps XML dynamiques.

Inclus dans config/urls.py via :
    from apps.seo.sitemaps import SITEMAPS
    path('sitemap.xml', sitemap, {'sitemaps': SITEMAPS}, name='sitemap')

Google recommande < 50 000 URLs et < 50 MB par fichier.
Au-delà, Django génère un sitemap index automatiquement.
"""
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from apps.catalog.models import Category, Product


class ProductSitemap(Sitemap):
    """
    Une URL par produit actif.
    changefreq = daily : les stocks/prix peuvent changer chaque jour.
    priority = 0.8 : les fiches produits sont le contenu principal du site.
    """
    changefreq = 'daily'
    priority   = 0.8
    protocol   = 'https'
    limit      = 10_000   # Taille max par fichier de sitemap

    def items(self):
        return (
            Product.objects.active()
            .only('slug', 'updated_at')
            .order_by('-updated_at')
        )

    def lastmod(self, obj: Product):
        return obj.updated_at

    def location(self, obj: Product):
        return obj.get_absolute_url()


class CategorySitemap(Sitemap):
    """
    Une URL par catégorie active.
    changefreq = weekly : les catégories changent peu.
    priority = 0.6 : moins prioritaire que les produits.
    """
    changefreq = 'weekly'
    priority   = 0.6
    protocol   = 'https'

    def items(self):
        return (
            Category.objects.filter(is_active=True)
            .only('slug', 'updated_at')
            .order_by('name')
        )

    def lastmod(self, obj: Category):
        return obj.updated_at

    def location(self, obj: Category):
        return obj.get_absolute_url()


class StaticSitemap(Sitemap):
    """Pages statiques : listing général."""
    changefreq = 'daily'
    priority   = 0.9
    protocol   = 'https'

    def items(self):
        return ['catalog:product_list']

    def location(self, item):
        return reverse(item)


# Dictionnaire importé dans config/urls.py
SITEMAPS = {
    'static':     StaticSitemap,
    'products':   ProductSitemap,
    'categories': CategorySitemap,
}
