"""
Worker Celery : Emails transactionnels.

Tâches exposées :
  - send_order_confirmation(order_id) : email de confirmation commande
  - send_order_shipped(order_id)      : email d'expédition

Déclenchement :
  Appelé via transaction.on_commit() depuis webhooks.py après paiement confirmé.
  Jamais déclenché directement par le webhook avant commit DB.
"""
from __future__ import annotations

import logging

from celery import shared_task

from apps.notifications.sendgrid_service import EmailService
from apps.orders.models import Order

logger = logging.getLogger(__name__)


@shared_task(
    name='workers.send_notifications.send_order_confirmation',
    bind=True,
    max_retries=3,
    default_retry_delay=60,   # 1 min entre les retries
    acks_late=True,
)
def send_order_confirmation(self, order_id: str) -> dict:
    """
    Envoie l'email de confirmation de commande au client.

    Déclenché via _trigger_post_payment_tasks() dans webhooks.py,
    via transaction.on_commit() — garanti que la commande est PAID en DB.
    """
    logger.info('[Notification] send_order_confirmation — order_id=%s', order_id)

    try:
        order = Order.objects.prefetch_related('items__product').get(pk=order_id)
    except Order.DoesNotExist:
        logger.error('[Notification] Commande %s introuvable', order_id)
        return {'success': False, 'reason': 'order_not_found'}

    if not order.customer_email:
        logger.warning('[Notification] Commande %s sans email — envoi ignoré', order.order_number)
        return {'success': False, 'reason': 'no_email'}

    try:
        success = EmailService().send_order_confirmation(order)
    except Exception as exc:
        logger.error('[Notification] Erreur send_order_confirmation : %s', exc, exc_info=True)
        raise self.retry(exc=exc)

    if not success:
        logger.warning('[Notification] Échec envoi — retry dans %ds', self.default_retry_delay)
        raise self.retry(exc=Exception('SendGrid retour non-2xx'))

    logger.info('[Notification] Email confirmation envoyé → %s', order.customer_email)
    return {'success': True, 'order_number': order.order_number}


@shared_task(
    name='workers.send_notifications.send_order_shipped',
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
)
def send_order_shipped(self, order_id: str, tracking_number: str, tracking_url: str) -> dict:
    """
    Envoie l'email d'expédition avec le numéro de suivi.
    Déclenché par le worker sync_orders quand le fournisseur passe la commande en SHIPPED.
    """
    logger.info('[Notification] send_order_shipped — order_id=%s', order_id)

    try:
        order = Order.objects.get(pk=order_id)
    except Order.DoesNotExist:
        logger.error('[Notification] Commande %s introuvable', order_id)
        return {'success': False}

    try:
        success = EmailService().send_order_shipped(order, tracking_number, tracking_url)
    except Exception as exc:
        raise self.retry(exc=exc)

    return {'success': success}
