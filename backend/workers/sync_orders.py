"""
Worker : Soumission des commandes payées au fournisseur CJ.

Flux :
  1. Requête des Order(status=PAID, supplier_order_id='')
  2. Construction du payload normalisé (OrderSubmission)
  3. Appel adapter.submit_order()
  4. Mise à jour Order(status=PROCESSING, supplier_order_id=...) si succès
  5. Log de chaque transition pour audit

Idempotence : une commande avec supplier_order_id != '' n'est jamais resoumise.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery import shared_task
from django.db import transaction

from apps.orders.models import Order, OrderItem
from apps.suppliers.base import OrderSubmission
from apps.suppliers.cj_dropshipping import CJDropshippingAdapter, CJApiError

logger = logging.getLogger(__name__)


@shared_task(
    name='workers.sync_orders.sync_pending_orders',
    bind=True,
    max_retries=5,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
)
def sync_pending_orders(self):
    """
    Soumet au fournisseur CJ toutes les commandes PAID en attente de traitement.
    """
    logger.info('=== sync_pending_orders démarré ===')
    start = datetime.now(tz=timezone.utc)

    # Sélection des commandes éligibles
    # - Payées (supplier a besoin du paiement confirmé avant expédition)
    # - Pas encore soumises au fournisseur (supplier_order_id vide = idempotence)
    pending = Order.objects.filter(
        status=Order.STATUS_PAID,
        supplier_order_id='',
    ).prefetch_related('items', 'items__product', 'items__variant')

    total = pending.count()
    logger.info('sync_pending_orders — %d commande(s) à soumettre', total)

    if total == 0:
        return {'submitted': 0, 'failed': 0}

    adapter = CJDropshippingAdapter()
    stats = {'submitted': 0, 'failed': 0}

    for order in pending:
        try:
            _submit_single_order(order, adapter, stats)
        except Exception as exc:
            stats['failed'] += 1
            logger.error(
                'Erreur inattendue sur commande %s : %s',
                order.order_number, exc, exc_info=True,
            )

    elapsed = (datetime.now(tz=timezone.utc) - start).total_seconds()
    logger.info(
        '=== sync_pending_orders terminé en %.1fs — soumises=%d, échecs=%d ===',
        elapsed, stats['submitted'], stats['failed'],
    )
    return stats


@transaction.atomic
def _submit_single_order(order: Order, adapter: CJDropshippingAdapter, stats: dict) -> None:
    """
    Soumet une commande unique à CJ et met à jour son statut.
    Exécuté dans une transaction : si la mise à jour DB échoue, rien n'est persisté.
    """
    logger.info(
        'Soumission commande %s (%d articles, pays=%s)',
        order.order_number, order.items.count(), order.shipping_country,
    )

    # ── Validation des items avant envoi ─────────────────────────────────────
    items = list(order.items.all())
    if not items:
        logger.warning('Commande %s ignorée — aucun article', order.order_number)
        stats['failed'] += 1
        return

    # Vérification qu'on a bien un supplier_variant_id pour chaque ligne
    cj_items = []
    for item in items:
        vid = item.supplier_variant_id
        if not vid:
            logger.error(
                'OrderItem %s sans supplier_variant_id — commande %s bloquée',
                item.id, order.order_number,
            )
            stats['failed'] += 1
            return
        cj_items.append({'supplier_variant_id': vid, 'quantity': item.quantity})

    # ── Construction du payload normalisé ─────────────────────────────────────
    submission = OrderSubmission(
        internal_order_number=order.order_number,
        first_name=order.shipping_first_name,
        last_name=order.shipping_last_name,
        address_line1=order.shipping_line1,
        address_line2=order.shipping_line2,
        city=order.shipping_city,
        postal_code=order.shipping_postal_code,
        country_code=order.shipping_country,   # Directive 2 : pays toujours explicite
        phone=order.shipping_phone,
        items=cj_items,
        logistic_name=order.preferred_logistic,
        remark=order.notes[:200] if order.notes else '',
    )

    # ── Appel API ─────────────────────────────────────────────────────────────
    result = adapter.submit_order(submission)

    if result.success:
        order.status = Order.STATUS_PROCESSING
        order.supplier_order_id = result.supplier_order_id
        order.submitted_to_supplier_at = datetime.now(tz=timezone.utc)
        order.save(update_fields=[
            'status', 'supplier_order_id', 'submitted_to_supplier_at', 'updated_at'
        ])
        stats['submitted'] += 1
        logger.info(
            'Commande %s → PROCESSING (supplier_order_id=%s)',
            order.order_number, result.supplier_order_id,
        )
    else:
        stats['failed'] += 1
        logger.error(
            'Commande %s — échec soumission CJ : %s',
            order.order_number, result.error_message,
        )
        # On ne change pas le statut : la commande sera réessayée au prochain cycle
