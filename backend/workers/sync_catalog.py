"""
Worker : Synchronisation complète du catalogue produits.

Tâches exposées :
  - sync_full_catalog  : import/mise à jour de tous les produits CJ
  - refresh_cj_token   : renouvellement préventif du token (appelé par beat)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery import shared_task
from django.db import transaction
from slugify import slugify

from apps.catalog.models import Category, Product, ProductImage, ProductReview, ProductVariant, Supplier
from apps.suppliers.base import RawProduct
from apps.suppliers.cj_dropshipping import CJDropshippingAdapter
from apps.suppliers.pricing import calculate_selling_price

logger = logging.getLogger(__name__)


# ── Entrée principale ─────────────────────────────────────────────────────────

@shared_task(
    name='workers.sync_catalog.sync_full_catalog',
    bind=True,
    max_retries=3,
    default_retry_delay=300,   # 5 min entre les retries
    acks_late=True,
    reject_on_worker_lost=True,
)
def sync_full_catalog(self, page_size: int = 50):
    """
    Parcourt le catalogue CJ et upsert chaque produit dans PostgreSQL.
    Compteurs retournés pour monitoring.
    """
    logger.info('=== sync_full_catalog démarré (page_size=%d) ===', page_size)
    start = datetime.now(tz=timezone.utc)

    supplier = _get_or_create_supplier()
    adapter = CJDropshippingAdapter()

    stats = {'created': 0, 'updated': 0, 'skipped': 0, 'errors': 0}
    page = 1

    try:
        for raw_product in adapter.fetch_products(page=page, page_size=page_size):
            try:
                created = _upsert_product(supplier, raw_product)
                if created:
                    stats['created'] += 1
                else:
                    stats['updated'] += 1
            except Exception as exc:
                stats['errors'] += 1
                logger.error(
                    'Erreur upsert produit supplier_id=%s : %s',
                    raw_product.supplier_product_id, exc, exc_info=True,
                )
                # On continue : un produit en erreur ne doit pas bloquer les suivants

    except Exception as exc:
        logger.critical('sync_full_catalog échec critique : %s', exc, exc_info=True)
        raise self.retry(exc=exc)

    elapsed = (datetime.now(tz=timezone.utc) - start).total_seconds()
    logger.info(
        '=== sync_full_catalog terminé en %.1fs — créés=%d, mis à jour=%d, skipped=%d, erreurs=%d ===',
        elapsed, stats['created'], stats['updated'], stats['skipped'], stats['errors'],
    )
    return stats


# ── Upsert produit ─────────────────────────────────────────────────────────────

@transaction.atomic
def _upsert_product(supplier: Supplier, raw: RawProduct) -> bool:
    """
    Crée ou met à jour un Product et ses relations (variants, images, review).
    Retourne True si création, False si mise à jour.
    """
    # Directive 1 : selling_price calculé via Decimal + ROUND_HALF_UP
    selling_price = calculate_selling_price(raw.total_cost)

    # Catégorie : get_or_create par nom (simple — pas de hiérarchie à ce stade)
    category = _get_or_create_category(raw.category_name) if raw.category_name else None

    product_defaults = {
        'name': raw.name,
        'description': raw.description,
        'short_description': raw.description[:500] if raw.description else '',
        'category': category,
        'supplier_cost': raw.supplier_cost,
        'shipping_cost': raw.shipping_cost,
        'total_cost': raw.total_cost,
        'selling_price': selling_price,
        'supplier_rating': raw.rating,
        'orders_count': raw.orders_count,
        'dispute_rate': raw.dispute_rate,
        'ship_from': raw.ship_from,
        # SEO auto-générés (peuvent être surchargés manuellement depuis l'admin)
        'meta_title': raw.name[:70],
        'meta_description': (raw.description or raw.name)[:160],
        'og_image': raw.images[0].url if raw.images else '',
        'last_synced_at': datetime.now(tz=timezone.utc),
        'is_active': True,
    }

    product, created = Product.objects.get_or_create(
        supplier=supplier,
        supplier_product_id=raw.supplier_product_id,
        defaults={
            **product_defaults,
            'slug': _generate_unique_slug(raw.name),
        },
    )

    if not created:
        # Mise à jour — on ne touche PAS au slug pour préserver le SEO
        for field_name, value in product_defaults.items():
            setattr(product, field_name, value)
        product.save(update_fields=list(product_defaults.keys()))
        logger.debug('Produit mis à jour : %s (%s)', product.name, product.supplier_product_id)
    else:
        logger.debug('Produit créé : %s (%s)', product.name, product.supplier_product_id)

    # Relations
    _sync_images(product, raw)
    _sync_variants(product, raw)
    _sync_review(product, raw)

    return created


# ── Sync images ───────────────────────────────────────────────────────────────

def _sync_images(product: Product, raw: RawProduct) -> None:
    """Remplace toutes les images du produit par celles reçues de l'API."""
    if not raw.images:
        logger.debug('Pas d'images reçues pour %s — inchangé', product.supplier_product_id)
        return

    product.images.all().delete()

    for img in raw.images:
        ProductImage.objects.create(
            product=product,
            url=img.url,
            alt_text=img.alt_text,   # Directive 3 : toujours renseigné par l'adapter
            is_primary=img.is_primary,
            sort_order=img.sort_order,
            width=img.width,
            height=img.height,
        )

    # Assurer qu'il y a exactement 1 image primaire
    if not product.images.filter(is_primary=True).exists():
        first = product.images.order_by('sort_order').first()
        if first:
            first.is_primary = True
            first.save(update_fields=['is_primary'])


# ── Sync variantes ────────────────────────────────────────────────────────────

def _sync_variants(product: Product, raw: RawProduct) -> None:
    """Upsert les variantes — préserve les IDs existants pour éviter les FK orphelines."""
    existing_ids = set(
        product.variants.values_list('supplier_variant_id', flat=True)
    )
    incoming_ids = {v.supplier_variant_id for v in raw.variants}

    # Suppression des variantes disparues chez le fournisseur
    removed = existing_ids - incoming_ids
    if removed:
        logger.debug('Variantes supprimées pour %s : %s', product.supplier_product_id, removed)
        product.variants.filter(supplier_variant_id__in=removed).delete()

    for v in raw.variants:
        if not v.supplier_variant_id:
            logger.warning('Variante sans supplier_variant_id ignorée (product=%s)', product.supplier_product_id)
            continue

        ProductVariant.objects.update_or_create(
            product=product,
            supplier_variant_id=v.supplier_variant_id,
            defaults={
                'name': v.name,
                'sku': v.sku or f"{product.supplier_product_id}-{v.supplier_variant_id}",
                'attributes': v.attributes,
                'additional_cost': v.additional_cost,
                'stock_quantity': v.stock_quantity,
            },
        )


# ── Sync avis ─────────────────────────────────────────────────────────────────

def _sync_review(product: Product, raw: RawProduct) -> None:
    ProductReview.objects.update_or_create(
        product=product,
        defaults={
            'rating': raw.rating,
            'review_count': raw.orders_count,  # CJ fournit le volume de commandes
            'source': 'cj_dropshipping',
        },
    )


# ── Utilitaires ───────────────────────────────────────────────────────────────

def _get_or_create_supplier() -> Supplier:
    supplier, created = Supplier.objects.get_or_create(
        code='cj',
        defaults={
            'name': 'CJ Dropshipping',
            'base_url': 'https://developers.cjdropshipping.com',
            'is_active': True,
        },
    )
    if created:
        logger.info('Supplier CJ créé en base')
    return supplier


def _get_or_create_category(name: str) -> Category:
    slug = slugify(name)[:200] or 'divers'
    category, _ = Category.objects.get_or_create(
        slug=slug,
        defaults={'name': name, 'is_active': True},
    )
    return category


def _generate_unique_slug(name: str) -> str:
    """Génère un slug unique — suffixe numérique si collision."""
    base = slugify(name)[:480]  # garde de la marge pour le suffixe
    slug = base
    counter = 1
    while Product.objects.filter(slug=slug).exists():
        slug = f"{base}-{counter}"
        counter += 1
    return slug


# ── Tâche de maintenance token ────────────────────────────────────────────────

@shared_task(name='workers.sync_catalog.refresh_cj_token')
def refresh_cj_token():
    """Renouvelle le token CJ de manière préventive (appelé par celery-beat à 23h)."""
    logger.info('[CJ] refresh_cj_token — démarré')
    CJDropshippingAdapter().refresh_auth_token()
    logger.info('[CJ] refresh_cj_token — terminé')
