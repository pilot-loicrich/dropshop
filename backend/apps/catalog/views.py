"""
Vues catalogue — SSR avec cache Redis.

Stratégie de cache :
  - product_list  : 5 min, varie par URL complète (page + tri)
  - product_detail: 5 min, varie par slug
  - category      : 5 min, varie par slug + page
Le TTL de 5 min est un compromis : sync stock toutes les heures,
donc au pire le stock affiché a 5 min de retard.
"""
from __future__ import annotations

import json
import logging

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.views.decorators.cache import cache_page
from django.views.generic import DetailView, ListView

from apps.catalog.models import Category, Product

logger = logging.getLogger(__name__)

_CACHE_LISTING = 60 * 5    # 5 min — listings
_CACHE_DETAIL  = 60 * 5    # 5 min — fiche produit


# ── Listing général ───────────────────────────────────────────────────────────

@method_decorator(cache_page(_CACHE_LISTING), name='dispatch')
class ProductListView(ListView):
    template_name    = 'catalog/product_list.html'
    context_object_name = 'products'
    paginate_by      = 24

    def get_queryset(self):
        qs = (
            Product.objects.active()
            .select_related('category')
            .prefetch_related('images')
        )

        sort = self.request.GET.get('tri', '')
        sort_map = {
            'prix_asc':  'selling_price',
            'prix_desc': '-selling_price',
            'note':      '-supplier_rating',
            'nouveautes':'-created_at',
        }
        qs = qs.order_by(sort_map.get(sort, '-is_featured'), '-supplier_rating')

        q = self.request.GET.get('q', '').strip()
        if q:
            # Recherche par trigramme PostgreSQL (pg_trgm)
            from django.contrib.postgres.search import TrigramSimilarity
            qs = (
                qs.annotate(similarity=TrigramSimilarity('name', q))
                  .filter(similarity__gte=0.2)
                  .order_by('-similarity')
            )
            logger.debug('Recherche produits : "%s" — %d résultats', q, qs.count())

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        site = settings.SITE_NAME
        q = self.request.GET.get('q', '')
        context.update({
            'meta_title':       f"Catalogue produits — {site}" if not q else f'Résultats pour "{q}" — {site}',
            'meta_description': f"Découvrez notre sélection de produits de qualité sur {site}. Livraison rapide depuis l'Europe.",
            'canonical_url':    self.request.build_absolute_uri('/produits/'),
            'categories':       Category.objects.filter(is_active=True).order_by('name'),
            'current_sort':     self.request.GET.get('tri', ''),
            'search_query':     q,
        })
        return context


# ── Fiche produit ─────────────────────────────────────────────────────────────

@method_decorator(cache_page(_CACHE_DETAIL), name='dispatch')
class ProductDetailView(DetailView):
    model               = Product
    template_name       = 'catalog/product_detail.html'
    context_object_name = 'product'
    slug_field          = 'slug'

    def get_queryset(self):
        return (
            Product.objects.active()
            .select_related('category', 'supplier', 'review_summary')
            .prefetch_related('images', 'variants')
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        product = self.object

        primary_image_url = (
            product.og_image
            or (product.primary_image.url if product.primary_image else '')
        )

        context.update({
            # ── SEO ─────────────────────────────────────────────────────────
            'meta_title':       product.meta_title or product.name[:70],
            'meta_description': (
                product.meta_description
                or product.short_description
                or product.name
            )[:160],
            'og_image':         primary_image_url,
            'canonical_url':    self.request.build_absolute_uri(product.get_absolute_url()),

            # ── Schema.org ──────────────────────────────────────────────────
            'schema_product':   self._build_product_schema(product),
            'schema_breadcrumb':self._build_breadcrumb_schema(product),

            # ── Navigation ─────────────────────────────────────────────────
            'breadcrumb':       self._build_breadcrumb(product),

            # ── Produits similaires ─────────────────────────────────────────
            'related_products': self._get_related(product),
        })
        return context

    # ── Schema.org Product + AggregateRating + Offer ─────────────────────────

    def _build_product_schema(self, product: Product) -> str:
        images = [img.url for img in product.images.all()[:10]]

        schema: dict = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": product.name,
            "description": (product.description or product.name)[:5000],
            "image": images or [settings.SITE_URL + '/static/img/placeholder.jpg'],
            "sku": str(product.supplier_product_id),
            "brand": {
                "@type": "Brand",
                "name": settings.SITE_NAME,
            },
            "offers": {
                "@type": "Offer",
                # Directive 1 rappel : selling_price stocké en Decimal → str propre
                "price": str(product.selling_price),
                "priceCurrency": "EUR",
                "availability": (
                    "https://schema.org/InStock"
                    if product.stock_quantity > 0
                    else "https://schema.org/OutOfStock"
                ),
                "url": self.request.build_absolute_uri(product.get_absolute_url()),
                "priceValidUntil": "2026-12-31",
                "itemCondition": "https://schema.org/NewCondition",
                "seller": {
                    "@type": "Organization",
                    "name": settings.SITE_NAME,
                    "url": settings.SITE_URL,
                },
            },
        }

        # AggregateRating — injecté uniquement si données réelles disponibles
        review = getattr(product, 'review_summary', None)
        if review and review.review_count > 0:
            schema["aggregateRating"] = {
                "@type": "AggregateRating",
                "ratingValue": str(review.rating),
                "reviewCount": review.review_count,
                "bestRating": "5",
                "worstRating": "1",
            }

        return self._safe_json(schema)

    # ── Schema.org BreadcrumbList ─────────────────────────────────────────────

    def _build_breadcrumb_schema(self, product: Product) -> str:
        crumbs = self._build_breadcrumb(product)
        schema = {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": i + 1,
                    "name": c['name'],
                    **({"item": self.request.build_absolute_uri(c['url'])} if c.get('url') else {}),
                }
                for i, c in enumerate(crumbs)
            ],
        }
        return self._safe_json(schema)

    def _build_breadcrumb(self, product: Product) -> list:
        crumbs = [{'name': 'Accueil', 'url': '/'}]
        if product.category:
            crumbs.append({
                'name': product.category.name,
                'url': product.category.get_absolute_url(),
            })
        crumbs.append({'name': product.name, 'url': None})
        return crumbs

    def _get_related(self, product: Product):
        if not product.category:
            return Product.objects.none()
        return (
            Product.objects.active()
            .filter(category=product.category)
            .exclude(pk=product.pk)
            .prefetch_related('images')
            .order_by('-supplier_rating')[:4]
        )

    @staticmethod
    def _safe_json(data: dict) -> str:
        """
        Sérialise en JSON, échappe </script> pour prévenir l'injection XSS,
        puis marque la chaîne comme safe pour Django templates.
        """
        raw = json.dumps(data, ensure_ascii=False, indent=2)
        # Prévention : fermer un tag <script> dans un string JSON ne doit pas
        # briser le bloc <script type="application/ld+json">.
        raw = raw.replace('</', r'<\/')
        return mark_safe(raw)


# ── Vue catégorie ─────────────────────────────────────────────────────────────

@method_decorator(cache_page(_CACHE_LISTING), name='dispatch')
class CategoryView(ListView):
    template_name       = 'catalog/category.html'
    context_object_name = 'products'
    paginate_by         = 24

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        # Résolution anticipée pour éviter un double hit DB dans get_queryset + get_context_data
        self._category = get_object_or_404(
            Category, slug=kwargs['slug'], is_active=True
        )

    def get_queryset(self):
        return (
            Product.objects.active()
            .filter(category=self._category)
            .select_related('category')
            .prefetch_related('images')
            .order_by('-is_featured', '-supplier_rating')
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cat = self._category
        context.update({
            'category':         cat,
            'subcategories':    cat.children.filter(is_active=True),
            'meta_title':       cat.meta_title or f"{cat.name} — {settings.SITE_NAME}",
            'meta_description': (
                cat.meta_description
                or f"Découvrez notre sélection {cat.name} — livraison rapide depuis l'Europe. "
                   f"Produits de qualité sur {settings.SITE_NAME}."
            )[:160],
            'og_image':         cat.image or '',
            'canonical_url':    self.request.build_absolute_uri(cat.get_absolute_url()),
            'breadcrumb': [
                {'name': 'Accueil',   'url': '/'},
                {'name': cat.name,    'url': None},
            ],
        })
        return context
