"""
Service PayPal REST API v2.

Flux :
  1. create_order(order)   → approval_url (redirection PayPal)
  2. Utilisateur approuve sur PayPal
  3. PayPal redirige vers return_url avec token=PAYPAL_ORDER_ID
  4. capture_order(paypal_order_id) → statut COMPLETED
  5. PayPal envoie PAYMENT.CAPTURE.COMPLETED → webhooks.py

Sécurité :
  - Token OAuth2 mis en cache Redis (expire à 15 min, on renouvelle à 13 min)
  - Vérification du webhook via l'API PayPal verify-webhook-signature
  - PAYPAL_WEBHOOK_ID obligatoire dans settings
"""
from __future__ import annotations

import json
import logging

import requests
from django.conf import settings
from django.core.cache import cache

from apps.orders.models import Order

logger = logging.getLogger(__name__)

_TOKEN_CACHE_KEY = 'paypal_access_token'
_TOKEN_TTL       = 780        # 13 min (PayPal expire à 15 min)
_HTTP_TIMEOUT    = 15


def _base_url() -> str:
    if settings.PAYPAL_MODE == 'live':
        return 'https://api.paypal.com'
    return 'https://api.sandbox.paypal.com'


class PayPalService:

    # ── Authentification OAuth2 ───────────────────────────────────────────────

    @classmethod
    def _get_access_token(cls) -> str:
        token = cache.get(_TOKEN_CACHE_KEY)
        if token:
            return token

        logger.info('[PayPal] Récupération access token OAuth2')
        response = requests.post(
            f"{_base_url()}/v1/oauth2/token",
            data={'grant_type': 'client_credentials'},
            auth=(settings.PAYPAL_CLIENT_ID, settings.PAYPAL_CLIENT_SECRET),
            timeout=_HTTP_TIMEOUT,
        )
        response.raise_for_status()
        token = response.json()['access_token']
        cache.set(_TOKEN_CACHE_KEY, token, _TOKEN_TTL)
        logger.debug('[PayPal] Token mis en cache (TTL=%ds)', _TOKEN_TTL)
        return token

    @classmethod
    def _auth_headers(cls) -> dict:
        return {
            'Authorization': f"Bearer {cls._get_access_token()}",
            'Content-Type': 'application/json',
        }

    # ── Création de commande PayPal ────────────────────────────────────────────

    @classmethod
    def create_order(
        cls,
        order: Order,
        return_url: str,
        cancel_url: str,
    ) -> tuple[str, str]:
        """
        Crée un Order PayPal et retourne l'URL d'approbation.

        Les montants viennent des OrderItems (snapshots DB) — jamais du frontend.

        Returns:
            (approval_url, paypal_order_id)
        """
        items_payload = []
        for item in order.items.all():
            items_payload.append({
                'name':        item.product_name[:127],
                'description': item.variant_name[:127] if item.variant_name else None,
                'quantity':    str(item.quantity),
                'unit_amount': {
                    'currency_code': 'EUR',
                    'value': f"{item.unit_price:.2f}",
                },
            })

        payload = {
            'intent': 'CAPTURE',
            'purchase_units': [{
                'reference_id': order.order_number,
                'custom_id':    str(order.id),   # Utilisé dans le webhook pour retrouver la commande
                'description':  f"Commande {order.order_number}",
                'amount': {
                    'currency_code': 'EUR',
                    'value': f"{order.total_amount:.2f}",
                    'breakdown': {
                        'item_total': {
                            'currency_code': 'EUR',
                            'value': f"{order.subtotal:.2f}",
                        },
                    },
                },
                'items': [i for i in items_payload if i],
                'shipping': {
                    'address': {
                        'address_line_1': order.shipping_line1,
                        'address_line_2': order.shipping_line2 or None,
                        'admin_area_2':   order.shipping_city,
                        'postal_code':    order.shipping_postal_code,
                        'country_code':   order.shipping_country,
                    },
                },
            }],
            'application_context': {
                'return_url':          return_url,
                'cancel_url':          cancel_url,
                'brand_name':          settings.SITE_NAME,
                'locale':              'fr-FR',
                'landing_page':        'BILLING',
                'user_action':         'PAY_NOW',
                'shipping_preference': 'SET_PROVIDED_ADDRESS',
            },
        }

        logger.info(
            '[PayPal] Création order pour commande %s — total=%.2f€',
            order.order_number, order.total_amount,
        )

        resp = requests.post(
            f"{_base_url()}/v2/checkout/orders",
            json=payload,
            headers=cls._auth_headers(),
            timeout=_HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()

        paypal_order_id  = data['id']
        approval_url = next(
            link['href'] for link in data['links'] if link['rel'] == 'approve'
        )

        logger.info(
            '[PayPal] Order créé : paypal_order_id=%s, commande=%s',
            paypal_order_id, order.order_number,
        )
        return approval_url, paypal_order_id

    # ── Capture du paiement ────────────────────────────────────────────────────

    @classmethod
    def capture_order(cls, paypal_order_id: str) -> dict:
        """
        Capture le paiement après approbation de l'utilisateur.
        Appelé depuis la return_url avant le webhook.
        """
        logger.info('[PayPal] Capture de l'order %s', paypal_order_id)
        resp = requests.post(
            f"{_base_url()}/v2/checkout/orders/{paypal_order_id}/capture",
            headers=cls._auth_headers(),
            json={},
            timeout=_HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        logger.info(
            '[PayPal] Capture terminée — status=%s, order_id=%s',
            data.get('status'), paypal_order_id,
        )
        return data

    # ── Vérification de signature webhook ─────────────────────────────────────

    @classmethod
    def verify_webhook_signature(
        cls,
        headers: dict,
        body: bytes,
    ) -> bool:
        """
        Appelle l'API PayPal verify-webhook-signature pour valider l'authenticité.

        Headers nécessaires (envoyés par PayPal) :
          - PAYPAL-TRANSMISSION-ID
          - PAYPAL-TRANSMISSION-TIME
          - PAYPAL-CERT-URL
          - PAYPAL-AUTH-ALGO
          - PAYPAL-TRANSMISSION-SIG

        PAYPAL_WEBHOOK_ID doit être configuré dans settings (obtenu
        sur le dashboard PayPal Developer lors de l'enregistrement du webhook).
        """
        webhook_id = getattr(settings, 'PAYPAL_WEBHOOK_ID', '')
        if not webhook_id:
            logger.error('[PayPal] PAYPAL_WEBHOOK_ID manquant — vérification impossible')
            return False

        try:
            payload = {
                'transmission_id':   headers.get('PAYPAL-TRANSMISSION-ID', ''),
                'transmission_time': headers.get('PAYPAL-TRANSMISSION-TIME', ''),
                'cert_url':          headers.get('PAYPAL-CERT-URL', ''),
                'auth_algo':         headers.get('PAYPAL-AUTH-ALGO', ''),
                'transmission_sig':  headers.get('PAYPAL-TRANSMISSION-SIG', ''),
                'webhook_id':        webhook_id,
                'webhook_event':     json.loads(body),
            }
            resp = requests.post(
                f"{_base_url()}/v1/notifications/verify-webhook-signature",
                json=payload,
                headers=cls._auth_headers(),
                timeout=_HTTP_TIMEOUT,
            )
            resp.raise_for_status()
            status = resp.json().get('verification_status', '')
            valid  = (status == 'SUCCESS')
            logger.debug('[PayPal] Vérification webhook : %s', status)
            return valid

        except Exception as exc:
            logger.error('[PayPal] Erreur vérification webhook : %s', exc, exc_info=True)
            return False
