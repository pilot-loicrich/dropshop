"""
Endpoints de webhooks Stripe et PayPal.

Règles de sécurité :
  1. @csrf_exempt obligatoire (Stripe/PayPal ne peuvent pas fournir de token CSRF).
     La sécurité repose UNIQUEMENT sur la vérification de signature.
  2. La signature DOIT être vérifiée avant tout traitement.
     Un échec de vérification retourne HTTP 400 immédiatement.
  3. Idempotence : si la commande est déjà PAID, on retourne 200 sans rien faire.
     Stripe/PayPal peuvent renvoyer des événements en double.
  4. On NE LIT JAMAIS request.POST : on utilise request.body (bytes bruts).
     Tout parsing avant la vérification Stripe invalide la signature HMAC.
  5. Toujours retourner HTTP 200 après un traitement réussi, même partiel.
     Un 4xx ou 5xx déclenche des retries côté Stripe/PayPal.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import stripe
from django.db import transaction
from django.http import HttpResponse, HttpRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.orders.models import Order
from apps.payments.stripe_service import StripeService
from apps.payments.paypal_service import PayPalService

logger = logging.getLogger(__name__)

# Événements Stripe traités
_STRIPE_HANDLED_EVENTS = {'checkout.session.completed', 'checkout.session.expired'}

# Événements PayPal traités
_PAYPAL_HANDLED_EVENTS = {'PAYMENT.CAPTURE.COMPLETED', 'PAYMENT.CAPTURE.DENIED'}


# ══════════════════════════════════════════════════════════════════════════════
# Webhook Stripe
# ══════════════════════════════════════════════════════════════════════════════

@csrf_exempt
@require_POST
def stripe_webhook(request: HttpRequest) -> HttpResponse:
    """
    POST /paiement/webhooks/stripe/

    Stripe signe ses webhooks avec HMAC-SHA256.
    La vérification se fait via stripe.Webhook.construct_event()
    qui compare le header Stripe-Signature avec STRIPE_WEBHOOK_SECRET.
    """
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE', '')

    if not sig_header:
        logger.warning('[Stripe Webhook] Header Stripe-Signature absent — IP=%s',
                       request.META.get('REMOTE_ADDR'))
        return HttpResponse(status=400)

    # ── Étape 1 : Vérification cryptographique ────────────────────────────────
    # CRITIQUE : request.body DOIT être utilisé tel quel (bytes bruts).
    # Ne pas appeler request.POST avant cette ligne.
    try:
        event = StripeService.verify_webhook_signature(
            payload=request.body,
            sig_header=sig_header,
        )
    except ValueError:
        logger.error('[Stripe Webhook] Payload invalide (non-JSON) — IP=%s',
                     request.META.get('REMOTE_ADDR'))
        return HttpResponse(status=400)
    except stripe.error.SignatureVerificationError:
        logger.warning('[Stripe Webhook] Signature INVALIDE — IP=%s — possible tentative de fraude',
                       request.META.get('REMOTE_ADDR'))
        return HttpResponse(status=400)

    event_type = event['type']
    logger.info('[Stripe Webhook] Événement reçu : %s (id=%s)', event_type, event['id'])

    # ── Étape 2 : Filtrage des événements non gérés ──────────────────────────
    if event_type not in _STRIPE_HANDLED_EVENTS:
        logger.debug('[Stripe Webhook] Événement ignoré : %s', event_type)
        return HttpResponse(status=200)

    # ── Étape 3 : Dispatch ───────────────────────────────────────────────────
    if event_type == 'checkout.session.completed':
        _handle_stripe_checkout_completed(event['data']['object'])
    elif event_type == 'checkout.session.expired':
        _handle_stripe_checkout_expired(event['data']['object'])

    return HttpResponse(status=200)


@transaction.atomic
def _handle_stripe_checkout_completed(session: dict) -> None:
    """Marque la commande comme PAID et déclenche les tâches asynchrones."""
    order_id = session.get('metadata', {}).get('order_id')
    if not order_id:
        logger.error('[Stripe] checkout.session.completed sans order_id dans metadata')
        return

    try:
        order = Order.objects.select_for_update().get(pk=order_id)
    except Order.DoesNotExist:
        logger.error('[Stripe] Commande %s introuvable', order_id)
        return

    # ── Idempotence ───────────────────────────────────────────────────────────
    if order.status == Order.STATUS_PAID:
        logger.info('[Stripe] Commande %s déjà PAID — skip idempotent', order.order_number)
        return

    if order.status == Order.STATUS_CANCELLED:
        logger.warning('[Stripe] Commande %s annulée reçoit un paiement', order.order_number)
        return

    # ── Mise à jour du statut ─────────────────────────────────────────────────
    order.status            = Order.STATUS_PAID
    order.payment_method    = 'stripe'
    order.payment_intent_id = session.get('payment_intent', '')
    order.paid_at           = datetime.now(tz=timezone.utc)
    order.save(update_fields=['status', 'payment_method', 'payment_intent_id', 'paid_at', 'updated_at'])

    logger.info(
        '[Stripe] Commande %s → PAID (payment_intent=%s)',
        order.order_number, order.payment_intent_id,
    )

    # ── Déclenchement asynchrone post-paiement ────────────────────────────────
    # Import ici pour éviter les imports circulaires au niveau module
    from workers.sync_orders import sync_pending_orders
    from workers.send_notifications import send_order_confirmation

    # Transaction : les tâches sont déclenchées APRÈS le commit DB
    transaction.on_commit(lambda: _trigger_post_payment_tasks(order))


def _handle_stripe_checkout_expired(session: dict) -> None:
    """Log uniquement — la commande reste PENDING et sera nettoyée par un cron."""
    order_id = session.get('metadata', {}).get('order_id', 'inconnu')
    logger.info('[Stripe] Session expirée pour order_id=%s', order_id)


# ══════════════════════════════════════════════════════════════════════════════
# Webhook PayPal
# ══════════════════════════════════════════════════════════════════════════════

@csrf_exempt
@require_POST
def paypal_webhook(request: HttpRequest) -> HttpResponse:
    """
    POST /paiement/webhooks/paypal/

    PayPal signe ses webhooks via l'API verify-webhook-signature.
    """
    # ── Étape 1 : Extraction des headers PayPal ───────────────────────────────
    paypal_headers = {
        'PAYPAL-TRANSMISSION-ID':   request.META.get('HTTP_PAYPAL_TRANSMISSION_ID', ''),
        'PAYPAL-TRANSMISSION-TIME': request.META.get('HTTP_PAYPAL_TRANSMISSION_TIME', ''),
        'PAYPAL-CERT-URL':          request.META.get('HTTP_PAYPAL_CERT_URL', ''),
        'PAYPAL-AUTH-ALGO':         request.META.get('HTTP_PAYPAL_AUTH_ALGO', ''),
        'PAYPAL-TRANSMISSION-SIG':  request.META.get('HTTP_PAYPAL_TRANSMISSION_SIG', ''),
    }

    if not paypal_headers['PAYPAL-TRANSMISSION-ID']:
        logger.warning('[PayPal Webhook] Headers PayPal absents — IP=%s',
                       request.META.get('REMOTE_ADDR'))
        return HttpResponse(status=400)

    # ── Étape 2 : Vérification via l'API PayPal ───────────────────────────────
    if not PayPalService.verify_webhook_signature(paypal_headers, request.body):
        logger.warning('[PayPal Webhook] Signature INVALIDE — IP=%s — possible fraude',
                       request.META.get('REMOTE_ADDR'))
        return HttpResponse(status=400)

    try:
        event = json.loads(request.body)
    except json.JSONDecodeError:
        return HttpResponse(status=400)

    event_type = event.get('event_type', '')
    logger.info('[PayPal Webhook] Événement reçu : %s', event_type)

    if event_type not in _PAYPAL_HANDLED_EVENTS:
        logger.debug('[PayPal Webhook] Événement ignoré : %s', event_type)
        return HttpResponse(status=200)

    if event_type == 'PAYMENT.CAPTURE.COMPLETED':
        _handle_paypal_capture_completed(event)
    elif event_type == 'PAYMENT.CAPTURE.DENIED':
        _handle_paypal_capture_denied(event)

    return HttpResponse(status=200)


@transaction.atomic
def _handle_paypal_capture_completed(event: dict) -> None:
    """Marque la commande comme PAID depuis le webhook PayPal."""
    try:
        resource       = event['resource']
        # custom_id est l'order.id (UUID) qu'on a posé lors de la création PayPal
        purchase_units = event.get('resource', {}).get('supplementary_data', {})
        # Fallback : custom_id peut être dans plusieurs endroits selon la version de l'API
        custom_id = (
            resource.get('custom_id')
            or resource.get('purchase_units', [{}])[0].get('custom_id', '')
        )
        paypal_capture_id = resource.get('id', '')
    except (KeyError, IndexError, TypeError) as exc:
        logger.error('[PayPal Webhook] Structure événement inattendue : %s', exc)
        return

    if not custom_id:
        logger.error('[PayPal Webhook] custom_id absent de l'événement CAPTURE.COMPLETED')
        return

    try:
        order = Order.objects.select_for_update().get(pk=custom_id)
    except Order.DoesNotExist:
        logger.error('[PayPal Webhook] Commande %s introuvable', custom_id)
        return

    # ── Idempotence ───────────────────────────────────────────────────────────
    if order.status == Order.STATUS_PAID:
        logger.info('[PayPal] Commande %s déjà PAID — skip idempotent', order.order_number)
        return

    order.status            = Order.STATUS_PAID
    order.payment_method    = 'paypal'
    order.payment_intent_id = paypal_capture_id
    order.paid_at           = datetime.now(tz=timezone.utc)
    order.save(update_fields=['status', 'payment_method', 'payment_intent_id', 'paid_at', 'updated_at'])

    logger.info(
        '[PayPal] Commande %s → PAID (capture_id=%s)',
        order.order_number, paypal_capture_id,
    )

    transaction.on_commit(lambda: _trigger_post_payment_tasks(order))


def _handle_paypal_capture_denied(event: dict) -> None:
    logger.warning('[PayPal] Capture refusée : %s', event.get('resource', {}).get('id'))


# ══════════════════════════════════════════════════════════════════════════════
# Orchestration post-paiement (commune Stripe + PayPal)
# ══════════════════════════════════════════════════════════════════════════════

def _trigger_post_payment_tasks(order: Order) -> None:
    """
    Déclenche les deux tâches Celery après confirmation de paiement.

    Appelé via transaction.on_commit() pour garantir que la commande
    est bien persistée AVANT que les workers tentent de la lire.

    Tâches déclenchées :
      1. sync_pending_orders  → transmission CJ Dropshipping
      2. send_order_confirmation → email client (SendGrid)
    """
    from workers.sync_orders import sync_pending_orders
    from workers.send_notifications import send_order_confirmation

    try:
        # Transmission immédiate au fournisseur (ne pas attendre le cycle de 15 min)
        sync_pending_orders.apply_async(queue='order_sync')
        logger.info('[Post-paiement] sync_pending_orders déclenché pour %s', order.order_number)
    except Exception as exc:
        logger.error('[Post-paiement] Échec déclenchement sync_pending_orders : %s', exc)

    try:
        # Email de confirmation au client
        send_order_confirmation.apply_async(
            args=[str(order.id)],
            queue='default',
        )
        logger.info('[Post-paiement] send_order_confirmation déclenché pour %s', order.order_number)
    except Exception as exc:
        logger.error('[Post-paiement] Échec déclenchement send_order_confirmation : %s', exc)
