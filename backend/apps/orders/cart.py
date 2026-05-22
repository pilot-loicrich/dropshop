"""
Panier persisté en session Django (backend Redis).

Sécurité fondamentale :
  Les PRIX ne sont jamais stockés en session.
  La session ne contient que product_id, variant_id et quantity.
  À chaque lecture, les prix sont relus depuis PostgreSQL.
  Cela garantit que le client voit et paye toujours le prix courant en DB.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from apps.catalog.models import Product, ProductVariant
from apps.suppliers.pricing import round_price

logger = logging.getLogger(__name__)

_SESSION_KEY = 'shopping_cart'


class CartItem:
    """Vue enrichie d'une ligne de panier (prix DB + données produit)."""
    __slots__ = ('key', 'product', 'variant', 'quantity', 'unit_price', 'line_total')

    def __init__(self, key, product, variant, quantity, unit_price):
        self.key        = key
        self.product    = product
        self.variant    = variant
        self.quantity   = quantity
        self.unit_price = unit_price
        self.line_total = round_price(unit_price * quantity)


class Cart:
    """
    Interface haut niveau sur le panier en session.

    Usage dans une vue :
        cart = Cart(request)
        cart.add(product_id='...', variant_id='...', quantity=2)
        items = cart.get_items()   ← prix lus depuis DB à chaque appel
        total = cart.total()
    """

    def __init__(self, request):
        self._session = request.session
        # _data = {key: {product_id, variant_id, quantity}}
        self._data: dict = dict(self._session.get(_SESSION_KEY, {}))

    # ── Mutations ─────────────────────────────────────────────────────────────

    def add(self, product_id: str, variant_id: str | None, quantity: int = 1) -> None:
        key = self._make_key(product_id, variant_id)
        if key in self._data:
            self._data[key]['quantity'] = min(
                self._data[key]['quantity'] + quantity, 99
            )
        else:
            self._data[key] = {
                'product_id': str(product_id),
                'variant_id': str(variant_id) if variant_id else None,
                'quantity':   int(quantity),
            }
        self._save()

    def update_quantity(self, key: str, quantity: int) -> None:
        if key not in self._data:
            return
        if quantity <= 0:
            self.remove(key)
        else:
            self._data[key]['quantity'] = min(int(quantity), 99)
            self._save()

    def remove(self, key: str) -> None:
        if key in self._data:
            del self._data[key]
            self._save()

    def clear(self) -> None:
        self._data = {}
        self._save()

    # ── Lecture ───────────────────────────────────────────────────────────────

    def get_items(self) -> list[CartItem]:
        """
        Retourne les lignes de panier avec les prix lus depuis la DB.
        Les entrées dont le produit n'existe plus sont purgées automatiquement.
        """
        items: list[CartItem] = []
        stale_keys: list[str] = []

        for key, data in list(self._data.items()):
            try:
                product = (
                    Product.objects.active()
                    .prefetch_related('images')
                    .get(pk=data['product_id'])
                )
            except Product.DoesNotExist:
                logger.debug('Panier : produit %s supprimé — purge', data['product_id'])
                stale_keys.append(key)
                continue

            variant = None
            if data.get('variant_id'):
                try:
                    variant = ProductVariant.objects.get(
                        pk=data['variant_id'], product=product
                    )
                except ProductVariant.DoesNotExist:
                    stale_keys.append(key)
                    continue

            # Prix toujours lu depuis DB (jamais depuis la session)
            unit_price = product.selling_price
            if variant and variant.additional_cost:
                unit_price = round_price(unit_price + variant.additional_cost)

            items.append(CartItem(
                key=key,
                product=product,
                variant=variant,
                quantity=data['quantity'],
                unit_price=unit_price,
            ))

        # Nettoyage des entrées périmées
        for k in stale_keys:
            del self._data[k]
        if stale_keys:
            self._save()

        return items

    def total(self) -> Decimal:
        return round_price(sum(item.line_total for item in self.get_items()))

    def as_order_items(self) -> list[dict]:
        """Format attendu par OrderService.create_from_cart()."""
        return [
            {
                'product_id': self._data[key]['product_id'],
                'variant_id': self._data[key]['variant_id'],
                'quantity':   self._data[key]['quantity'],
            }
            for key in self._data
        ]

    def __len__(self) -> int:
        return sum(d['quantity'] for d in self._data.values())

    def is_empty(self) -> bool:
        return len(self._data) == 0

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _make_key(product_id: str, variant_id: str | None) -> str:
        return f"{product_id}:{variant_id or 'base'}"

    def _save(self) -> None:
        self._session[_SESSION_KEY] = self._data
        self._session.modified = True
