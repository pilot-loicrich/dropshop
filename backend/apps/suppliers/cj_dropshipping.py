"""
Adaptateur CJ Dropshipping — API REST v2.0
Documentation : https://developers.cjdropshipping.com/api2.0/v1

Règles métier appliquées ici (pas dans le worker) :
  - ship_from = EU                            (filtre d'entrepôt)
  - ship_to   = FR (Directive 2 : explicite)  (calcul shipping_cost)
  - rating    >= 4.7                          (qualité produit)
  - total_cost <= 200 €                       (plafond de prix)
  - alt_text auto-généré si absent            (Directive 3)
  - Decimal + ROUND_HALF_UP partout           (Directive 1)
"""
from __future__ import annotations

import logging
import time
from decimal import Decimal
from typing import Iterator, Optional

import requests
from django.conf import settings
from django.core.cache import cache

from .base import (
    OrderResult,
    OrderSubmission,
    RawImage,
    RawProduct,
    RawVariant,
    StockUpdate,
    SupplierAdapter,
)
from .pricing import calculate_selling_price, is_cost_eligible

logger = logging.getLogger(__name__)

# ── Constantes ────────────────────────────────────────────────────────────────
_TOKEN_CACHE_KEY = 'cj_access_token'
_TOKEN_TTL = 82_800          # 23h — CJ expire à 24h, on renouvelle avant
_HTTP_TIMEOUT = 15           # secondes
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0         # secondes (doublé à chaque retry)


class CJApiError(Exception):
    """Levée quand l'API CJ renvoie result=false ou un code HTTP >= 400."""


class CJDropshippingAdapter(SupplierAdapter):

    def __init__(self):
        self.base_url: str = settings.CJ_BASE_URL.rstrip('/')
        self.api_email: str = settings.CJ_API_KEY
        self.api_password: str = settings.CJ_API_SECRET
        # Directive 2 : destination hardcodée depuis settings, jamais en dur dans le code
        self.ship_to: str = settings.CJ_SHIP_TO_COUNTRY
        self.ship_from: str = settings.CJ_SHIP_FROM
        self.min_rating: Decimal = Decimal(str(settings.CJ_MIN_RATING))

    # ── Authentification ──────────────────────────────────────────────────────

    def _get_access_token(self) -> str:
        token = cache.get(_TOKEN_CACHE_KEY)
        if token:
            return token

        logger.info('[CJ] Token absent du cache — récupération via API')
        token = self._fetch_new_token()
        cache.set(_TOKEN_CACHE_KEY, token, _TOKEN_TTL)
        logger.info('[CJ] Nouveau token mis en cache (TTL=%ds)', _TOKEN_TTL)
        return token

    def _fetch_new_token(self) -> str:
        response = self._raw_post(
            '/authentication/getAccessToken',
            payload={'email': self.api_email, 'password': self.api_password},
            authenticated=False,
        )
        try:
            token = response['data']['accessToken']
        except (KeyError, TypeError) as exc:
            raise CJApiError(f"Structure de réponse inattendue pour getAccessToken : {response}") from exc
        return token

    def refresh_auth_token(self) -> None:
        logger.info('[CJ] Rafraîchissement préventif du token')
        cache.delete(_TOKEN_CACHE_KEY)
        self._get_access_token()

    def _headers(self) -> dict:
        return {
            'CJ-Access-Token': self._get_access_token(),
            'Content-Type': 'application/json',
        }

    # ── Couche HTTP bas niveau (retry + logging) ──────────────────────────────

    def _raw_request(
        self,
        method: str,
        path: str,
        payload: Optional[dict] = None,
        params: Optional[dict] = None,
        authenticated: bool = True,
    ) -> dict:
        url = f"{self.base_url}{path}"
        headers = self._headers() if authenticated else {'Content-Type': 'application/json'}
        delay = _RETRY_BACKOFF

        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                logger.debug('[CJ] %s %s (tentative %d/%d)', method, path, attempt, _MAX_RETRIES)
                resp = requests.request(
                    method, url,
                    json=payload,
                    params=params,
                    headers=headers,
                    timeout=_HTTP_TIMEOUT,
                )
                resp.raise_for_status()
                data = resp.json()

                if not data.get('result', False):
                    msg = data.get('message', 'Erreur inconnue')
                    # Detect token expiré → invalider le cache et réessayer une fois
                    if 'token' in msg.lower() and attempt == 1:
                        logger.warning('[CJ] Token expiré détecté — invalidation du cache')
                        cache.delete(_TOKEN_CACHE_KEY)
                        headers = self._headers()
                        continue
                    raise CJApiError(f"[CJ] API error sur {path} : {msg} | payload={payload}")

                return data

            except requests.Timeout:
                logger.warning('[CJ] Timeout sur %s (tentative %d/%d)', path, attempt, _MAX_RETRIES)
            except requests.HTTPError as exc:
                logger.warning('[CJ] HTTP %s sur %s (tentative %d/%d)', exc.response.status_code, path, attempt, _MAX_RETRIES)
            except CJApiError:
                raise

            if attempt < _MAX_RETRIES:
                logger.debug('[CJ] Attente %.1fs avant retry', delay)
                time.sleep(delay)
                delay *= 2

        raise CJApiError(f"[CJ] Échec après {_MAX_RETRIES} tentatives sur {path}")

    def _raw_get(self, path: str, params: dict | None = None, authenticated: bool = True) -> dict:
        return self._raw_request('GET', path, params=params, authenticated=authenticated)

    def _raw_post(self, path: str, payload: dict, authenticated: bool = True) -> dict:
        return self._raw_request('POST', path, payload=payload, authenticated=authenticated)

    # ── Fetch catalogue ───────────────────────────────────────────────────────

    def fetch_products(self, page: int = 1, page_size: int = 20) -> Iterator[RawProduct]:
        """
        Itère sur le catalogue CJ page par page.
        Applique tous les filtres métier avant de yielder.
        """
        logger.info('[CJ] fetch_products — page=%d, page_size=%d, ship_to=%s', page, page_size, self.ship_to)

        while True:
            data = self._raw_get(
                '/product/list',
                params={
                    'pageNum': page,
                    'pageSize': page_size,
                    # Directive 2 : pays de destination explicite pour obtenir le vrai shipping_cost
                    'countryCode': self.ship_to,
                },
            )
            product_list = data.get('data', {}).get('list', [])
            total = data.get('data', {}).get('total', 0)

            logger.info('[CJ] Page %d — %d produits reçus (total=%d)', page, len(product_list), total)

            if not product_list:
                logger.info('[CJ] Catalogue entièrement parcouru après %d pages', page - 1)
                break

            for raw in product_list:
                product = self._process_product_listing(raw)
                if product is not None:
                    yield product

            # Vérification de fin de pagination
            if page * page_size >= total:
                logger.info('[CJ] Dernière page atteinte (page=%d, total=%d)', page, total)
                break

            page += 1

    def _process_product_listing(self, raw: dict) -> Optional[RawProduct]:
        """
        Enrichit une entrée du listing (appel detail), applique les filtres,
        et retourne un RawProduct normalisé ou None si filtré.
        """
        pid = raw.get('pid', '')
        product_name = raw.get('productName', '').strip()

        # ── 1. Filtre ship_from ────────────────────────────────────────────
        # CJ retourne 'sourceFrom' pour l'origine de l'entrepôt.
        # IMPORTANT : vérifier avec la doc CJ si le champ a changé de nom.
        source_from = raw.get('sourceFrom', raw.get('warehouseCountry', '')).upper()
        if self.ship_from.upper() not in source_from:
            logger.debug('[CJ] Produit %s ignoré — ship_from=%s (attendu=%s)', pid, source_from, self.ship_from)
            return None

        # ── 2. Appel au détail pour données complètes ─────────────────────
        try:
            detail_data = self._raw_get('/product/query', params={'pid': pid}).get('data', {})
        except CJApiError as exc:
            logger.warning('[CJ] Impossible de récupérer le détail du produit %s : %s', pid, exc)
            return None

        # ── 3. Filtre rating ───────────────────────────────────────────────
        rating_raw = detail_data.get('productRating') or detail_data.get('avgReviewRating') or 0
        rating = Decimal(str(rating_raw))
        if rating < self.min_rating:
            logger.debug('[CJ] Produit %s ignoré — rating=%.2f (min=%.2f)', pid, rating, self.min_rating)
            return None

        # ── 4. Calcul du shipping_cost (Directive 2 : ship_to explicite) ──
        product_sku = detail_data.get('productSku') or raw.get('productSku', '')
        try:
            shipping_cost = self.get_shipping_cost(product_sku, self.ship_to)
        except CJApiError as exc:
            logger.warning('[CJ] Shipping introuvable pour %s → %s : %s', product_sku, self.ship_to, exc)
            return None

        supplier_cost = Decimal(str(detail_data.get('sellPrice') or raw.get('sellPrice') or 0))

        # ── 5. Filtre de prix (total_cost <= 200 €) ────────────────────────
        if not is_cost_eligible(supplier_cost, shipping_cost):
            logger.debug(
                '[CJ] Produit %s ignoré — total_cost=%.2f€ > 200€',
                pid, supplier_cost + shipping_cost,
            )
            return None

        # ── 6. Construction du RawProduct ──────────────────────────────────
        images = self._parse_images(detail_data, product_name)
        variants = self._parse_variants(detail_data.get('variants', []), product_name)
        orders_count = int(detail_data.get('orderCount', 0))
        dispute_rate = Decimal(str(detail_data.get('disputeRate', 0)))

        logger.debug(
            '[CJ] Produit %s OK — rating=%.2f, cost=%.2f€, shipping=%.2f€, variants=%d',
            pid, rating, supplier_cost, shipping_cost, len(variants),
        )

        return RawProduct(
            supplier_product_id=pid,
            name=product_name,
            description=detail_data.get('description', ''),
            category_name=detail_data.get('categoryName', raw.get('categoryName', '')),
            supplier_cost=supplier_cost,
            shipping_cost=shipping_cost,
            rating=rating,
            orders_count=orders_count,
            dispute_rate=dispute_rate,
            ship_from=source_from,
            images=images,
            variants=variants,
        )

    # ── Parsing images (Directive 3) ──────────────────────────────────────────

    def _parse_images(self, product_data: dict, product_name: str) -> list[RawImage]:
        images = []
        seen_urls: set[str] = set()

        # Image principale
        primary_url = product_data.get('productImage', '')
        if primary_url and primary_url not in seen_urls:
            seen_urls.add(primary_url)
            images.append(RawImage(
                url=primary_url,
                alt_text=self._build_alt_text(product_data, product_name, ''),
                is_primary=True,
                sort_order=0,
            ))

        # Images additionnelles
        for i, url in enumerate(product_data.get('productImages', []), start=1):
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            images.append(RawImage(
                url=url,
                alt_text=f"{product_name} — vue {i}",
                is_primary=False,
                sort_order=i,
            ))

        return images

    def _build_alt_text(self, data: dict, product_name: str, variant_name: str) -> str:
        """
        Directive 3 : retourne l'alt fourni par l'API si disponible,
        sinon génère f"{product_name} - {variant_name}".strip(' -').
        """
        api_alt = (
            data.get('imageAlt')
            or data.get('alt')
            or data.get('variantImageAlt')
            or ''
        ).strip()

        if api_alt:
            return api_alt[:300]

        # Génération automatique
        parts = [product_name]
        if variant_name:
            parts.append(variant_name)
        generated = ' - '.join(p.strip() for p in parts if p.strip())
        logger.debug('[CJ] alt_text auto-généré : "%s"', generated)
        return generated[:300]

    # ── Parsing variantes ─────────────────────────────────────────────────────

    def _parse_variants(self, variants_raw: list, product_name: str) -> list[RawVariant]:
        variants = []
        for v in variants_raw:
            variant_name = v.get('variantName', '').strip()

            # Parsing "Color:Red;Size:L" → {"Color": "Red", "Size": "L"}
            attributes: dict = {}
            prop_str = v.get('variantProperty', '')
            for prop in prop_str.split(';'):
                if ':' in prop:
                    key, val = prop.split(':', 1)
                    attributes[key.strip()] = val.strip()

            # Image de variante avec alt_text auto si absent (Directive 3)
            variant_image = None
            variant_img_url = v.get('variantImage', '')
            if variant_img_url:
                variant_image = RawImage(
                    url=variant_img_url,
                    alt_text=self._build_alt_text(v, product_name, variant_name),
                    is_primary=False,
                    sort_order=0,
                )

            # Différence de prix variant/base (peut être 0 ou négatif)
            base_price = Decimal(str(v.get('variantPrice', 0)))
            variants.append(RawVariant(
                supplier_variant_id=v.get('vid', ''),
                name=variant_name,
                sku=v.get('variantSku', ''),
                additional_cost=Decimal('0'),  # CJ intègre le prix dans variant_price
                stock_quantity=int(v.get('variantStock', 0)),
                attributes=attributes,
                image=variant_image,
            ))

        return variants

    # ── Shipping cost (Directive 2) ────────────────────────────────────────────

    def get_shipping_cost(self, product_sku: str, destination_country: str) -> Decimal:
        """
        Calcule le coût de livraison le moins cher disponible pour ce SKU
        vers `destination_country`. Toujours appelé avec le pays explicite.
        """
        logger.debug('[CJ] Calcul shipping_cost pour SKU=%s → %s', product_sku, destination_country)

        data = self._raw_post(
            '/logistic/freightCalculate',
            payload={
                'startCountryCode': 'CN',         # Entrepôt CJ par défaut
                'endCountryCode': destination_country,  # Directive 2
                'productSku': product_sku,
                'quantity': 1,
            },
        )
        options = data.get('data', [])
        if not options:
            raise CJApiError(
                f"Aucune option de livraison pour SKU={product_sku} → {destination_country}"
            )

        # Sélection du transporteur le moins cher parmi ceux disponibles
        cheapest = min(options, key=lambda x: float(x.get('logisticPrice', 9999)))
        cost = Decimal(str(cheapest.get('logisticPrice', 0)))
        logger.debug(
            '[CJ] Shipping retenu : %s = %.2f€ (parmi %d options)',
            cheapest.get('logisticName', '?'), cost, len(options),
        )
        return cost

    # ── Stock updates ─────────────────────────────────────────────────────────

    def fetch_stock_updates(self, supplier_product_ids: list[str]) -> list[StockUpdate]:
        """
        Récupère les stocks pour une liste de PIDs CJ.
        CJ limite à 100 SKUs par requête — on chunk automatiquement.
        """
        if not supplier_product_ids:
            return []

        results: list[StockUpdate] = []
        chunk_size = 100

        for i in range(0, len(supplier_product_ids), chunk_size):
            chunk = supplier_product_ids[i:i + chunk_size]
            logger.debug('[CJ] fetch_stock_updates — chunk %d PIDs', len(chunk))

            try:
                # IMPORTANT : vérifier le nom exact du champ avec la doc CJ
                # La v2 utilise parfois 'skuId' ou 'pid' selon l'endpoint
                data = self._raw_post('/product/stock', payload={'skuIds': chunk})
                for item in data.get('data', []):
                    results.append(StockUpdate(
                        supplier_product_id=item.get('pid', item.get('sku', '')),
                        supplier_variant_id=item.get('vid') or None,
                        quantity=int(item.get('quantity', 0)),
                    ))
            except CJApiError as exc:
                logger.error('[CJ] Erreur fetch_stock_updates sur chunk : %s', exc)

        logger.info('[CJ] fetch_stock_updates — %d mises à jour récupérées', len(results))
        return results

    # ── Soumission de commande ─────────────────────────────────────────────────

    def submit_order(self, order: OrderSubmission) -> OrderResult:
        """
        Transmet une commande au fournisseur CJ.
        Retourne OrderResult avec supplier_order_id si succès.
        """
        logger.info('[CJ] submit_order — %s (%d lignes)', order.internal_order_number, len(order.items))

        payload = {
            'orderNumber': order.internal_order_number,
            'shippingCountryCode': order.country_code,
            'shippingZip': order.postal_code,
            'shippingCity': order.city,
            'shippingAddress': order.address_line1,
            'shippingAddress2': order.address_line2,
            'shippingCustomerName': f"{order.first_name} {order.last_name}",
            'shippingPhone': order.phone,
            'logisticName': order.logistic_name,
            'remark': order.remark,
            'products': [
                {'vid': item['supplier_variant_id'], 'quantity': item['quantity']}
                for item in order.items
            ],
        }

        try:
            data = self._raw_post('/shopping/order/createOrder', payload=payload)
            supplier_order_id = data.get('data', {}).get('orderId', '')
            logger.info(
                '[CJ] Commande %s soumise avec succès → supplier_order_id=%s',
                order.internal_order_number, supplier_order_id,
            )
            return OrderResult(success=True, supplier_order_id=supplier_order_id, raw_response=data)

        except CJApiError as exc:
            logger.error('[CJ] Échec soumission commande %s : %s', order.internal_order_number, exc)
            return OrderResult(success=False, error_message=str(exc))
