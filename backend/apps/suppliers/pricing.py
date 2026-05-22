"""
Moteur de calcul du prix de vente.

Directive 1 — Arrondi strict :
  Toutes les opérations monétaires passent par Decimal + ROUND_HALF_UP.
  Jamais de float. Le résultat est garanti compatible avec DecimalField(decimal_places=2).
"""
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings

# Précision cible : 2 décimales
_CENT = Decimal('0.01')

# Coût total maximum autorisé pour l'import (règle métier stricte)
MAX_TOTAL_COST: Decimal = getattr(settings, 'CJ_MAX_TOTAL_COST', Decimal('200.00'))

# Marge lue depuis settings (ex. Decimal('1.10') pour 10%)
MARGIN: Decimal = getattr(settings, 'PRICING_MARGIN', Decimal('1.10'))


def calculate_selling_price(total_cost: Decimal) -> Decimal:
    """
    Prix de vente = total_cost * MARGIN, arrondi ROUND_HALF_UP à 2 décimales.

    Exemples :
      total_cost=10.00  → 11.00
      total_cost=9.995  → 10.99  (ROUND_HALF_UP)
      total_cost=199.99 → 219.99
    """
    if not isinstance(total_cost, Decimal):
        raise TypeError(f"total_cost doit être Decimal, reçu {type(total_cost).__name__}")

    raw = total_cost * MARGIN
    return raw.quantize(_CENT, rounding=ROUND_HALF_UP)


def is_cost_eligible(supplier_cost: Decimal, shipping_cost: Decimal) -> bool:
    """Retourne True si le coût total respecte le plafond de 200 €."""
    return (supplier_cost + shipping_cost) <= MAX_TOTAL_COST


def round_price(value: Decimal) -> Decimal:
    """Arrondi générique ROUND_HALF_UP à 2 décimales — pour tout autre usage monétaire."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)
