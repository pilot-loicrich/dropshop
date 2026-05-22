"""
Contrat abstrait que tout adaptateur fournisseur doit respecter.
Ajouter un nouveau fournisseur = sous-classer SupplierAdapter et implémenter
les 5 méthodes abstraites. Le reste du système (workers, tests) reste inchangé.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterator, Optional

logger = logging.getLogger(__name__)


# ── Data Transfer Objects ─────────────────────────────────────────────────────

@dataclass
class RawImage:
    url: str
    # Directive 3 : alt_text DOIT être renseigné (généré si absent côté API)
    alt_text: str
    is_primary: bool = False
    sort_order: int = 0
    width: Optional[int] = None
    height: Optional[int] = None


@dataclass
class RawVariant:
    supplier_variant_id: str
    name: str          # ex. "Rouge / L"
    sku: str
    # Coût additionnel par rapport au prix de base du produit (peut être 0)
    additional_cost: Decimal = Decimal('0.00')
    stock_quantity: int = 0
    attributes: dict = field(default_factory=dict)  # {"Color": "Rouge", "Size": "L"}
    image: Optional[RawImage] = None


@dataclass
class RawProduct:
    """Représentation normalisée d'un produit brut reçu de l'API fournisseur."""
    supplier_product_id: str
    name: str
    description: str
    category_name: str

    # Coûts bruts AVANT application de la marge
    supplier_cost: Decimal      # Prix d'achat hors livraison
    shipping_cost: Decimal      # Coût de livraison vers le pays de destination
    # total_cost est calculé par l'adaptateur : supplier_cost + shipping_cost

    # Métriques de qualité
    rating: Decimal             # Note moyenne (ex. 4.85)
    orders_count: int           # Volume de commandes historiques
    dispute_rate: Decimal       # Taux de litige (ex. 0.0012 = 0.12%)

    ship_from: str              # Code pays d'expédition (ex. "CN", "DE", "FR")

    images: list[RawImage] = field(default_factory=list)
    variants: list[RawVariant] = field(default_factory=list)

    @property
    def total_cost(self) -> Decimal:
        return self.supplier_cost + self.shipping_cost


@dataclass
class StockUpdate:
    supplier_product_id: str
    supplier_variant_id: Optional[str]
    quantity: int


@dataclass
class OrderSubmission:
    """Données normalisées pour passer une commande chez le fournisseur."""
    internal_order_number: str
    # Destinataire
    first_name: str
    last_name: str
    address_line1: str
    address_line2: str
    city: str
    postal_code: str
    country_code: str   # ISO 3166-1 alpha-2 (ex. "FR")
    phone: str
    # Lignes de commande
    items: list[dict]   # [{"supplier_variant_id": "xxx", "quantity": 1}, ...]
    logistic_name: str = 'PostNL'
    remark: str = ''


@dataclass
class OrderResult:
    success: bool
    supplier_order_id: Optional[str] = None
    error_message: Optional[str] = None
    raw_response: Optional[dict] = None


# ── Classe abstraite ──────────────────────────────────────────────────────────

class SupplierAdapter(ABC):
    """
    Interface commune pour tous les fournisseurs dropshipping.

    Convention de nommage des méthodes :
    - fetch_*  : lecture (lecture du catalogue, des stocks)
    - submit_* : écriture (passer une commande)
    - refresh_* : maintenance interne (token, cache)
    """

    @abstractmethod
    def fetch_products(self, page: int, page_size: int) -> Iterator[RawProduct]:
        """
        Itère sur les produits du catalogue, page par page.
        Doit appliquer les filtres métier (rating, total_cost, ship_from) AVANT
        de yielder — le worker ne refiltre pas.
        """

    @abstractmethod
    def fetch_stock_updates(self, supplier_product_ids: list[str]) -> list[StockUpdate]:
        """
        Retourne les quantités en stock pour une liste d'IDs produits fournisseur.
        """

    @abstractmethod
    def get_shipping_cost(
        self,
        product_sku: str,
        destination_country: str,
    ) -> Decimal:
        """
        Calcule le coût de livraison exact vers `destination_country`.
        Directive 2 : destination_country doit toujours être passé explicitement.
        """

    @abstractmethod
    def submit_order(self, order: OrderSubmission) -> OrderResult:
        """
        Transmet une commande au fournisseur.
        Retourne un OrderResult avec supplier_order_id en cas de succès.
        """

    @abstractmethod
    def refresh_auth_token(self) -> None:
        """
        Force le renouvellement du token d'authentification.
        Appelé par la tâche périodique refresh_cj_token.
        """
