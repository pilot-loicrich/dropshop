"""
Service de création de commande.

Règle de sécurité absolue :
  Le montant total facturé au client est calculé EXCLUSIVEMENT à partir
  des prix lus en base de données au moment de la création de la commande.
  Aucune valeur monétaire ne provient du frontend ou de la session.

  select_for_update() sur les produits évite les race conditions si deux
  clients commandent le même article au même moment.
"""
from __future__ import annotations

import logging
import random
import string
from datetime import datetime
from decimal import Decimal

from django.db import transaction

from apps.catalog.models import Product, ProductVariant
from apps.orders.models import Order, OrderItem
from apps.suppliers.pricing import round_price

logger = logging.getLogger(__name__)


class OrderCreationError(Exception):
    """Levée pour toute violation de règle métier lors de la création de commande."""


class OrderService:

    @staticmethod
    @transaction.atomic
    def create_from_cart(
        cart_items: list[dict],
        shipping_data: dict,
        customer_email: str,
    ) -> Order:
        """
        Crée une commande complète avec snapshot des prix.

        Args:
            cart_items: liste de {'product_id', 'variant_id', 'quantity'}
                        — product_id et variant_id proviennent de la session,
                          PAS du formulaire HTML.
            shipping_data: champs d'adresse validés par le formulaire Django.
            customer_email: email pour la confirmation et la création Stripe.

        Returns:
            Order avec status=PENDING, prêt pour la création de session de paiement.

        Raises:
            OrderCreationError: panier vide, stock insuffisant, produit inactif.
        """
        if not cart_items:
            raise OrderCreationError("Le panier est vide.")

        order = Order(
            order_number=_generate_order_number(),
            status=Order.STATUS_PENDING,
            customer_email=customer_email,
            **shipping_data,
        )
        order.save()
        logger.info('Commande créée : %s (pending paiement)', order.order_number)

        subtotal = Decimal('0.00')

        for item_data in cart_items:
            product, variant = _resolve_item(item_data)

            quantity = int(item_data['quantity'])
            if quantity < 1:
                raise OrderCreationError(
                    f"Quantité invalide ({quantity}) pour « {product.name} »."
                )

            # ── Vérification de stock avec verrou DB ──────────────────────
            available = variant.stock_quantity if variant else product.stock_quantity
            if available < quantity:
                raise OrderCreationError(
                    f"Stock insuffisant pour « {product.name } » : "
                    f"demandé={quantity}, disponible={available}."
                )

            # ── Snapshot de prix — JAMAIS depuis le frontend ───────────────
            unit_price: Decimal = product.selling_price
            if variant and variant.additional_cost:
                unit_price = round_price(unit_price + variant.additional_cost)

            supplier_cost_snapshot: Decimal = product.total_cost

            OrderItem.objects.create(
                order=order,
                product=product,
                variant=variant,
                product_name=product.name,
                variant_name=variant.name if variant else '',
                unit_price=unit_price,            # ← snapshot DB
                supplier_cost=supplier_cost_snapshot,  # ← snapshot DB
                quantity=quantity,
            )

            subtotal += unit_price * quantity
            logger.debug(
                '  └─ %dx %s @ %.2f€ (coût fournisseur %.2f€)',
                quantity, product.name, unit_price, supplier_cost_snapshot,
            )

        order.subtotal     = round_price(subtotal)
        order.total_amount = round_price(subtotal)   # shipping_fee à ajouter si nécessaire
        order.save(update_fields=['subtotal', 'total_amount'])

        logger.info(
            'Commande %s — total=%.2f€ (%d lignes)',
            order.order_number, order.total_amount, len(cart_items),
        )
        return order


# ── Helpers ────────────────────────────────────────────────────────────────────

def _resolve_item(item_data: dict) -> tuple[Product, ProductVariant | None]:
    """
    Charge le Product et la ProductVariant depuis la DB avec select_for_update().
    Garantit la cohérence des stocks sous charge concurrente.
    """
    try:
        product = (
            Product.objects.select_for_update()
            .get(pk=item_data['product_id'], is_active=True)
        )
    except Product.DoesNotExist as exc:
        raise OrderCreationError(
            f"Le produit {item_data['product_id']} n'est plus disponible."
        ) from exc

    variant = None
    if item_data.get('variant_id'):
        try:
            variant = ProductVariant.objects.select_for_update().get(
                pk=item_data['variant_id'], product=product
            )
        except ProductVariant.DoesNotExist as exc:
            raise OrderCreationError(
                f"La variante {item_data['variant_id']} est introuvable."
            ) from exc

    return product, variant


def _generate_order_number() -> str:
    """Génère ORD-YYYYMM-XXXXXX (ex. ORD-202605-K3X9P2) — pratiquement unique."""
    prefix = datetime.now().strftime('%Y%m')
    suffix = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return f"ORD-{prefix}-{suffix}"
