"""
Service d'envoi d'emails transactionnels via SendGrid.

Utilise python-sendgrid avec des templates HTML rendus côté Django
(templates/email/*.html) puis envoyés comme HTML inline.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.template.loader import render_to_string
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import (
    Mail, To, From, Subject, HtmlContent, PlainTextContent,
)

from apps.orders.models import Order

logger = logging.getLogger(__name__)


class EmailService:

    def __init__(self):
        self._client = SendGridAPIClient(api_key=settings.SENDGRID_API_KEY)
        self._from   = From(
            email=settings.DEFAULT_FROM_EMAIL,
            name=settings.DEFAULT_FROM_NAME,
        )

    def send_order_confirmation(self, order: Order) -> bool:
        """
        Envoie l'email de confirmation de commande au client.

        Contexte injecté dans le template :
          - order          : instance Order avec ses items
          - SITE_NAME      : nom de la boutique
          - SITE_URL       : URL racine
          - CURRENCY_SYMBOL: €

        Returns:
            True si envoi réussi, False sinon.
        """
        if not order.customer_email:
            logger.warning(
                '[Email] Commande %s sans customer_email — envoi ignoré',
                order.order_number,
            )
            return False

        context = {
            'order':           order,
            'order_items':     list(order.items.select_related('product').all()),
            'SITE_NAME':       settings.SITE_NAME,
            'SITE_URL':        settings.SITE_URL,
            'CURRENCY_SYMBOL': settings.CURRENCY_SYMBOL,
        }

        try:
            html_content  = render_to_string('email/order_confirmed.html', context)
            plain_content = render_to_string('email/order_confirmed.txt', context)
        except Exception as exc:
            logger.error('[Email] Erreur rendu template order_confirmed : %s', exc)
            # Fallback texte brut si le template échoue
            html_content  = self._fallback_html(order)
            plain_content = self._fallback_text(order)

        message = Mail(
            from_email=self._from,
            to_emails=To(order.customer_email),
            subject=Subject(f"Confirmation de commande {order.order_number} — {settings.SITE_NAME}"),
            html_content=HtmlContent(html_content),
            plain_text_content=PlainTextContent(plain_content),
        )

        return self._send(message, order.order_number)

    def send_order_shipped(self, order: Order, tracking_number: str, tracking_url: str) -> bool:
        """Email d'expédition avec numéro de suivi."""
        if not order.customer_email:
            return False

        context = {
            'order':           order,
            'tracking_number': tracking_number,
            'tracking_url':    tracking_url,
            'SITE_NAME':       settings.SITE_NAME,
            'SITE_URL':        settings.SITE_URL,
        }

        try:
            html_content  = render_to_string('email/order_shipped.html', context)
            plain_content = f"Votre commande {order.order_number} a été expédiée.\nSuivi : {tracking_url}"
        except Exception as exc:
            logger.error('[Email] Erreur rendu template order_shipped : %s', exc)
            plain_content = f"Votre commande {order.order_number} a été expédiée. Suivi : {tracking_url}"
            html_content  = f"<p>{plain_content}</p>"

        message = Mail(
            from_email=self._from,
            to_emails=To(order.customer_email),
            subject=Subject(f"Votre commande {order.order_number} est en chemin ! — {settings.SITE_NAME}"),
            html_content=HtmlContent(html_content),
            plain_text_content=PlainTextContent(plain_content),
        )

        return self._send(message, order.order_number)

    # ── Couche d'envoi bas niveau ─────────────────────────────────────────────

    def _send(self, message: Mail, order_number: str) -> bool:
        """Envoie le message via l'API SendGrid. Retourne True si succès."""
        try:
            response = self._client.send(message)
            if response.status_code in (200, 201, 202):
                logger.info(
                    '[Email] Envoi réussi pour commande %s (status=%d)',
                    order_number, response.status_code,
                )
                return True
            else:
                logger.error(
                    '[Email] Échec envoi commande %s — HTTP %d : %s',
                    order_number, response.status_code, response.body,
                )
                return False
        except Exception as exc:
            logger.error(
                '[Email] Exception SendGrid pour commande %s : %s',
                order_number, exc, exc_info=True,
            )
            return False

    # ── Fallback si les templates sont indisponibles ──────────────────────────

    @staticmethod
    def _fallback_html(order: Order) -> str:
        items_rows = ''.join(
            f"<tr><td>{i.product_name}</td><td>{i.quantity}</td>"
            f"<td>{i.unit_price:.2f} €</td></tr>"
            for i in order.items.all()
        )
        return f"""
        <html><body>
        <h2>Confirmation de commande {order.order_number}</h2>
        <p>Merci pour votre commande !</p>
        <table border="1">{items_rows}</table>
        <p><strong>Total : {order.total_amount:.2f} €</strong></p>
        </body></html>
        """

    @staticmethod
    def _fallback_text(order: Order) -> str:
        lines = [f"Confirmation de commande {order.order_number}", ""]
        for item in order.items.all():
            lines.append(f"  {item.quantity}x {item.product_name} — {item.unit_price:.2f} €")
        lines.append(f"\nTotal : {order.total_amount:.2f} €")
        return '\n'.join(lines)
