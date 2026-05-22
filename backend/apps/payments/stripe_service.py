"""
Service Stripe Checkout.

Flux :
  1. create_checkout_session(order) → URL Stripe hébergée
  2. L'utilisateur paye sur la page Stripe
  3. Stripe redirige vers success_url (UX seulement — ne pas marquer PAID ici)
  4. Stripe envoie checkout.session.completed → webhooks.py (source de vérité)

Sécurité :
  - Les montants envoyés à Stripe sont calculés depuis OrderItem.unit_price
    (snapshot DB), jamais depuis le frontend.
  - La validation du paiement se fait UNIQUEMENT via le webhook signé.
"""
from __future__ import annotations

import logging

import stripe
from django.conf import settings

from apps.orders.models import Order

logger = logging.getLogger(__name__)

# Initialisation de la clé API au chargement du module
stripe.api_key = settings.STRIPE_SECRET_KEY


class StripeService:

    @staticmethod
    def create_checkout_session(
        order: Order,
        success_url: str,
        cancel_url: str,
    ) -> tuple[str, str]:
        """
        Crée une Stripe Checkout Session à partir de l'Order.

        Les line_items sont construits depuis les OrderItems (snapshots DB),
        garantissant que le montant facturé correspond exactement au total DB.

        Returns:
            (session_url, session_id)
        """
        line_items = []
        for item in order.items.select_related('product').all():
            # unit_amount en centimes (Stripe attend des entiers)
            unit_amount_cents = int(item.unit_price * 100)

            line_items.append({
                'price_data': {
                    'currency': settings.STRIPE_CURRENCY,
                    'product_data': {
                        'name': item.product_name,
                        **(
                            {'description': item.variant_name}
                            if item.variant_name else {}
                        ),
                    },
                    'unit_amount': unit_amount_cents,
                },
                'quantity': item.quantity,
            })

        logger.info(
            '[Stripe] Création session pour commande %s — total=%.2f€',
            order.order_number, order.total_amount,
        )

        session = stripe.checkout.Session.create(
            payment_method_types=['card'],
            line_items=line_items,
            mode='payment',
            success_url=success_url,
            cancel_url=cancel_url,
            customer_email=order.customer_email or None,
            metadata={
                # Ces metadata permettent de retrouver la commande dans le webhook
                'order_id':     str(order.id),
                'order_number': order.order_number,
            },
            # Expiration : 30 min (la session Stripe par défaut est 24h,
            # on raccourcit pour forcer le client à reconfirmer le panier)
            expires_at=int(__import__('time').time()) + 1800,
        )

        logger.info(
            '[Stripe] Session créée : session_id=%s pour commande %s',
            session.id, order.order_number,
        )
        return session.url, session.id

    @staticmethod
    def retrieve_session(session_id: str) -> stripe.checkout.Session:
        """Récupère une session (pour la page de succès)."""
        return stripe.checkout.Session.retrieve(session_id)

    @staticmethod
    def verify_webhook_signature(payload: bytes, sig_header: str) -> stripe.Event:
        """
        Vérifie la signature cryptographique HMAC-SHA256 du webhook Stripe.

        Raises:
            stripe.error.SignatureVerificationError — signature invalide
            ValueError — payload malformé

        IMPORTANT : on utilise request.body (bytes bruts), PAS request.POST.
        Tout parsing avant cette vérification invalide la signature.
        """
        return stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=settings.STRIPE_WEBHOOK_SECRET,
        )
