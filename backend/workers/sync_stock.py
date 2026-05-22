"""
Worker : Mise à jour des stocks.

Interroge CJ par chunks de 100 PIDs et met à jour :
  - Product.stock_quantity (stock global)
  - ProductVariant.stock_quantity (stock par variante)

Si le stock passe à 0, le produit est automatiquement désactivé.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery import shared_task
from django.db import transaction
from django.db.models import Q

from apps.catalog.models import Product, ProductVariant, Supplier
from apps.suppliers.base import StockUpdate
from apps.suppliers.cj_dropshipping import CJDropshippingAdapter, CJApiError

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 100   # Limite API CJ par requête


@shared_task(
    name='workers.sync_stock.sync_all_stocks',
    bind=True,
    max_retries=2,
    default_retry_delay=120,
    acks_late=True,
)
def sync_all_stocks(self):
    """
    Récupère et applique les mises à jour de stock pour tous les produits actifs CJ.
    """
    logger.info('=== sync_all_stocks démarré ===')
    start = datetime.now(tz=timezone.utc)

    try:
        supplier = Supplier.objects.get(code='cj')
    except Supplier.DoesNotExist:
        logger.warning('sync_all_stocks : supplier CJ introuvable — sync ignorée')
        return

    # On ne sync que les produits actifs (inutile de mettre à jour les désactivés)
    product_qs = Product.objects.filter(
        supplier=supplier,
        is_active=True,
    ).values_list('supplier_product_id', flat=True)

    all_pids = list(product_qs)
    logger.info('sync_all_stocks — %d produits actifs à vérifier', len(all_pids))

    if not all_pids:
        logger.info('sync_all_stocks — rien à faire')
        return

    adapter = CJDropshippingAdapter()
    updates: list[StockUpdate] = []

    try:
        updates = adapter.fetch_stock_updates(all_pids)
    except CJApiError as exc:
        logger.error('sync_all_stocks — erreur API CJ : %s', exc, exc_info=True)
        raise self.retry(exc=exc)

    logger.info('sync_all_stocks — %d mises à jour reçues de CJ', len(updates))

    stats = {'products_updated': 0, 'variants_updated': 0, 'deactivated': 0}

    for update in updates:
        try:
            _apply_stock_update(update, supplier, stats)
        except Exception as exc:
            logger.error(
                'Erreur application stock pour supplier_id=%s : %s',
                update.supplier_product_id, exc, exc_info=True,
            )

    elapsed = (datetime.now(tz=timezone.utc) - start).total_seconds()
    logger.info(
        '=== sync_all_stocks terminé en %.1fs — produits=%d, variantes=%d, désactivés=%d ===',
        elapsed, stats['products_updated'], stats['variants_updated'], stats['deactivated'],
    )
    return stats


@transaction.atomic
def _apply_stock_update(update: StockUpdate, supplier: Supplier, stats: dict) -> None:
    """Applique une mise à jour de stock sur Product et/ou ProductVariant."""

    # ── Mise à jour de variante ───────────────────────────────────────────────
    if update.supplier_variant_id:
        updated = ProductVariant.objects.filter(
            supplier_variant_id=update.supplier_variant_id,
            product__supplier=supplier,
        ).update(stock_quantity=update.quantity)

        if updated:
            stats['variants_updated'] += 1
            logger.debug(
                'Variante %s — stock mis à jour : %d',
                update.supplier_variant_id, update.quantity,
            )
            # Recalcul du stock global du produit parent
            _recalculate_product_stock(update.supplier_product_id, supplier, stats)
        return

    # ── Mise à jour du produit directement ───────────────────────────────────
    try:
        product = Product.objects.select_for_update().get(
            supplier=supplier,
            supplier_product_id=update.supplier_product_id,
        )
    except Product.DoesNotExist:
        logger.debug('Produit %s introuvable localement — ignoré', update.supplier_product_id)
        return

    old_qty = product.stock_quantity
    product.stock_quantity = update.quantity

    # Désactivation automatique si rupture de stock
    if update.quantity == 0 and product.is_active:
        product.is_active = False
        stats['deactivated'] += 1
        logger.warning(
            'Produit %s [%s] désactivé — rupture de stock',
            product.name, update.supplier_product_id,
        )
    elif update.quantity > 0 and not product.is_active:
        # Réactivation si le stock est réapprovisionné
        product.is_active = True
        logger.info(
            'Produit %s [%s] réactivé — stock réapprovisionné (%d)',
            product.name, update.supplier_product_id, update.quantity,
        )

    product.save(update_fields=['stock_quantity', 'is_active'])
    stats['products_updated'] += 1

    if old_qty != update.quantity:
        logger.debug(
            'Produit %s — stock %d → %d',
            update.supplier_product_id, old_qty, update.quantity,
        )


def _recalculate_product_stock(supplier_product_id: str, supplier: Supplier, stats: dict) -> None:
    """Recalcule stock_quantity du produit comme somme de ses variantes."""
    from django.db.models import Sum
    try:
        product = Product.objects.select_for_update().get(
            supplier=supplier,
            supplier_product_id=supplier_product_id,
        )
    except Product.DoesNotExist:
        return

    total = product.variants.aggregate(total=Sum('stock_quantity'))['total'] or 0
    was_active = product.is_active
    product.stock_quantity = total
    product.is_active = total > 0

    product.save(update_fields=['stock_quantity', 'is_active'])

    if was_active and total == 0:
        stats['deactivated'] += 1
        logger.warning('Produit %s désactivé (variantes toutes à 0)', supplier_product_id)
