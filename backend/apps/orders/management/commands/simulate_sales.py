"""
simulate_sales — validation end-to-end du backend dropshipping.

Simule un cycle d'achat complet sans navigateur ni API Stripe réelle :
  1. Sélection (ou création) d'un produit de test
  2. Création de commande avec snapshot de prix strict (OrderService)
  3. Passage en PAID via transaction.atomic + transaction.on_commit
  4. Déclenchement des tâches Celery : sync_orders + send_order_confirmation

Usage :
  python manage.py simulate_sales
  python manage.py simulate_sales --product-id <uuid>
  python manage.py simulate_sales --quantity 2
  python manage.py simulate_sales --eager          # tâches synchrones (sans worker)
  python manage.py simulate_sales --no-cleanup     # conserve la commande après sim
"""
from __future__ import annotations

import random
import uuid
from decimal import Decimal
from typing import Optional

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.catalog.models import Product, ProductVariant, Supplier
from apps.orders.models import Order, OrderItem
from apps.orders.services import OrderService, OrderCreationError
from apps.suppliers.pricing import calculate_selling_price, round_price

# ── Couleurs ANSI ──────────────────────────────────────────────────────────────
_R  = '\033[0m'    # reset
_B  = '\033[1m'    # bold
_DIM = '\033[2m'
_G  = '\033[92m'   # vert
_Y  = '\033[93m'   # jaune
_C  = '\033[96m'   # cyan
_M  = '\033[95m'   # magenta
_BL = '\033[94m'   # bleu
_RD = '\033[91m'   # rouge

# ── Données de faux clients ────────────────────────────────────────────────────
_CUSTOMERS = [
    {'first': 'Jean',    'last': 'Dupont',   'email': 'jean.dupont+sim@test.invalid',   'phone': '0612345678'},
    {'first': 'Marie',   'last': 'Martin',   'email': 'marie.martin+sim@test.invalid',  'phone': '0623456789'},
    {'first': 'Lucas',   'last': 'Bernard',  'email': 'lucas.bernard+sim@test.invalid', 'phone': '0634567890'},
    {'first': 'Sophie',  'last': 'Lefebvre', 'email': 'sophie.lef+sim@test.invalid',    'phone': '0645678901'},
    {'first': 'Thomas',  'last': 'Petit',    'email': 'thomas.petit+sim@test.invalid',  'phone': '0656789012'},
]

_ADDRESSES = [
    {'line1': '12 rue de la Paix',       'city': 'Paris',    'postal': '75001'},
    {'line1': '8 avenue Jean Jaurès',    'city': 'Lyon',     'postal': '69007'},
    {'line1': '45 boulevard V. Hugo',    'city': 'Nantes',   'postal': '44000'},
    {'line1': '3 place du Capitole',     'city': 'Toulouse', 'postal': '31000'},
    {'line1': '27 rue Nationale',        'city': 'Lille',    'postal': '59000'},
]

# Identifiants stables pour le produit de test synthétique
_SIM_SUPPLIER_CODE      = 'cj'
_SIM_SUPPLIER_PROD_ID   = 'SIM-TEST-PRODUCT-001'
_SIM_SUPPLIER_VARIANT_ID = 'SIM-TEST-VARIANT-001'


# ══════════════════════════════════════════════════════════════════════════════
# Commande principale
# ══════════════════════════════════════════════════════════════════════════════

class Command(BaseCommand):
    help = 'Simule un cycle d\'achat complet (produit → commande → paiement → Celery).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--product-id',
            type=str,
            default=None,
            help='UUID d\'un produit existant à utiliser (sinon : tirage aléatoire).',
        )
        parser.add_argument(
            '--quantity',
            type=int,
            default=1,
            help='Quantité commandée (défaut : 1).',
        )
        parser.add_argument(
            '--eager',
            action='store_true',
            help=(
                'Exécute les tâches Celery de façon synchrone dans le même processus. '
                'Utile si aucun worker n\'est démarré. '
                'Attention : sync_orders tentera un appel API CJ réel.'
            ),
        )
        parser.add_argument(
            '--no-cleanup',
            action='store_true',
            help='Conserve la commande simulée en base après la fin du script.',
        )

    # ──────────────────────────────────────────────────────────────────────────

    def handle(self, *args, **options):
        self._banner()

        product_id = options['product_id']
        quantity   = max(1, options['quantity'])
        eager      = options['eager']
        no_cleanup = options['no_cleanup']

        # ── Étape 1 : Produit & Client ─────────────────────────────────────────
        self._step(1, 4, 'Contexte — Produit & Client')

        product, variant = self._resolve_product(product_id)
        customer = random.choice(_CUSTOMERS)
        address  = random.choice(_ADDRESSES)

        unit_price = product.selling_price
        if variant and variant.additional_cost:
            unit_price = round_price(unit_price + variant.additional_cost)

        self._info('Produit',    f'{product.name[:60]}')
        self._info('Fournisseur', f'{product.supplier.name}  '
                                  f'(ID={product.supplier_product_id})')
        if product.supplier_rating:
            self._info('Rating',  f'{product.supplier_rating}/5.00  ★')
        self._info('Coût total', f'{product.total_cost:.2f}€  '
                                  f'(produit={product.supplier_cost:.2f}€  '
                                  f'+ livraison={product.shipping_cost:.2f}€)')
        self._info('Prix vente', f'{_B}{_G}{unit_price:.2f}€{_R}  (marge +10%)')
        if variant:
            self._info('Variante', f'{variant.name}  (supplier_variant_id={variant.supplier_variant_id})')
        self._info('Quantité',  str(quantity))
        self._info('Client',    f'{customer["first"]} {customer["last"]}  '
                                 f'<{customer["email"]}>')
        self._info('Adresse',   f'{address["line1"]}, {address["postal"]} {address["city"]}, FR')
        self._ok('Contexte validé')

        # ── Étape 2 : Création de la commande ──────────────────────────────────
        self._step(2, 4, 'Génération de la commande (snapshot de prix)')

        shipping_data = {
            'shipping_first_name':  customer['first'],
            'shipping_last_name':   customer['last'],
            'shipping_line1':       address['line1'],
            'shipping_city':        address['city'],
            'shipping_postal_code': address['postal'],
            'shipping_country':     'FR',
            'shipping_phone':       customer['phone'],
        }

        cart_items = [{
            'product_id': str(product.pk),
            'variant_id': str(variant.pk) if variant else None,
            'quantity':   quantity,
        }]

        try:
            order = OrderService.create_from_cart(
                cart_items=cart_items,
                shipping_data=shipping_data,
                customer_email=customer['email'],
            )
        except OrderCreationError as exc:
            raise CommandError(f'Impossible de créer la commande : {exc}') from exc

        total_line = round_price(unit_price * quantity)
        self._info('Numéro',    f'{_B}{order.order_number}{_R}')
        self._info('UUID',      str(order.pk))
        self._info('Montant',   f'{_B}{order.total_amount:.2f}€{_R}')
        self._info('Statut',    f'{_Y}PENDING{_R}')

        # Vérification snapshot
        item = order.items.first()
        assert item, 'OrderItem manquant !'
        assert item.unit_price == unit_price, (
            f'Snapshot prix incohérent : {item.unit_price} ≠ {unit_price}'
        )
        assert item.supplier_cost == product.total_cost, (
            f'Snapshot coût fournisseur incohérent : '
            f'{item.supplier_cost} ≠ {product.total_cost}'
        )
        self._ok(
            f'Snapshot validé — unit_price={item.unit_price:.2f}€  '
            f'supplier_cost={item.supplier_cost:.2f}€'
        )

        # ── Étape 3 : Simulation paiement Stripe ──────────────────────────────
        self._step(3, 4, 'Simulation webhook Stripe (checkout.session.completed)')

        simulated_payment_intent = f'sim_pi_{uuid.uuid4().hex[:24]}'

        # Réplique exacte du flux _handle_stripe_checkout_completed
        # ─────────────────────────────────────────────────────────
        # select_for_update() → verrou DB (identique au vrai webhook)
        # transaction.on_commit() → les tâches Celery sont déclenchées
        #   APRÈS le commit, jamais pendant la transaction (idem prod)
        # ─────────────────────────────────────────────────────────
        with transaction.atomic():
            locked_order = Order.objects.select_for_update().get(pk=order.pk)

            # Garde-fou idempotence
            if locked_order.status == Order.STATUS_PAID:
                self._warn('Commande déjà PAID — simulation ignorée (idempotence OK)')
                return

            locked_order.status             = Order.STATUS_PAID
            locked_order.payment_method     = 'stripe'
            locked_order.payment_intent_id  = simulated_payment_intent
            locked_order.paid_at            = timezone.now()
            locked_order.save(update_fields=[
                'status', 'payment_method', 'payment_intent_id', 'paid_at', 'updated_at',
            ])

            self._info('payment_intent', simulated_payment_intent)
            self._info('Statut',         f'{_Y}PENDING{_R}  →  {_G}{_B}PAID{_R}  ✓')
            self._info('paid_at',        locked_order.paid_at.strftime('%Y-%m-%d %H:%M:%S UTC'))

            # Déclenche les tâches EXACTEMENT comme en production
            if eager:
                self._info(
                    'Mode', f'{_C}--eager{_R} — tâches exécutées de façon synchrone'
                )
                transaction.on_commit(lambda: self._run_tasks_eager(locked_order))
            else:
                # Import tardif identique à webhooks.py (évite import circulaire)
                from apps.payments.webhooks import _trigger_post_payment_tasks
                transaction.on_commit(lambda: _trigger_post_payment_tasks(locked_order))

        # La transaction est committée ici — on_commit a été appelé.
        self._ok('Transaction committée — on_commit() exécuté')

        # ── Étape 4 : Tâches Celery ────────────────────────────────────────────
        self._step(4, 4, 'Tâches Celery déclenchées')

        if eager:
            self._info('Mode', 'synchrone (--eager)')
        else:
            self._info(
                'sync_pending_orders',
                f'queue={_C}order_sync{_R}  → soumission CJ Dropshipping',
            )
            self._info(
                'send_order_confirmation',
                f'queue={_C}default{_R}  → email à {customer["email"]}',
            )
            self._info(
                'Logs worker',
                f'{_DIM}docker compose logs -f celery{_R}',
            )
        self._ok('Pipeline asynchrone enclenché')

        # ── Résumé final ───────────────────────────────────────────────────────
        self._summary(order, customer, unit_price, quantity, eager, no_cleanup)

        # ── Nettoyage optionnel ────────────────────────────────────────────────
        if not no_cleanup:
            self._cleanup(order)

    # ══════════════════════════════════════════════════════════════════════════
    # Résolution du produit
    # ══════════════════════════════════════════════════════════════════════════

    def _resolve_product(
        self, product_id: Optional[str]
    ) -> tuple[Product, Optional[ProductVariant]]:
        """
        Retourne (product, variant_or_None).
        Priorité :
          1. --product-id explicite
          2. Produit CJ actif aléatoire en base
          3. Tout produit actif aléatoire en base
          4. Création d'un produit de test synthétique
        """
        if product_id:
            try:
                product = (
                    Product.objects
                    .select_related('supplier')
                    .prefetch_related('variants')
                    .get(pk=product_id, is_active=True)
                )
                self._info('Source', f'Produit spécifié via --product-id')
            except Product.DoesNotExist as exc:
                raise CommandError(
                    f'Produit {product_id} introuvable ou inactif.'
                ) from exc
            variant = self._pick_variant(product)
            return product, variant

        # Tentative 1 : produit CJ actif avec stock
        qs = (
            Product.objects
            .select_related('supplier')
            .prefetch_related('variants')
            .filter(is_active=True, stock_quantity__gt=0, supplier__code=_SIM_SUPPLIER_CODE)
            .order_by('?')
        )
        product = qs.first()
        if product:
            self._info('Source', 'Produit CJ actif tiré aléatoirement en base')
            return product, self._pick_variant(product)

        # Tentative 2 : n'importe quel produit actif
        qs_any = (
            Product.objects
            .select_related('supplier')
            .prefetch_related('variants')
            .filter(is_active=True, stock_quantity__gt=0)
            .order_by('?')
        )
        product = qs_any.first()
        if product:
            self._info('Source', 'Produit actif (hors CJ) tiré aléatoirement en base')
            return product, self._pick_variant(product)

        # Tentative 3 : création d'un produit synthétique de test
        self._warn(
            'Aucun produit actif en base — création d\'un produit de test synthétique.'
        )
        product, variant = self._create_test_product()
        self._info('Source', 'Produit synthétique créé pour la simulation')
        return product, variant

    def _pick_variant(self, product: Product) -> Optional[ProductVariant]:
        """Retourne la première variante avec stock, ou None."""
        return product.variants.filter(stock_quantity__gt=0).first()

    # ══════════════════════════════════════════════════════════════════════════
    # Produit de test synthétique
    # ══════════════════════════════════════════════════════════════════════════

    def _create_test_product(self) -> tuple[Product, ProductVariant]:
        """
        Crée (ou récupère) un produit de test stable en base.
        Données conformes aux règles métier : rating ≥ 4.7, total_cost ≤ 200 €.
        """
        supplier, _ = Supplier.objects.get_or_create(
            code=_SIM_SUPPLIER_CODE,
            defaults={
                'name':     'CJ Dropshipping (test)',
                'base_url': 'https://developers.cjdropshipping.com/api2.0/v1',
                'is_active': True,
            },
        )

        supplier_cost = Decimal('25.00')
        shipping_cost = Decimal('3.99')
        total_cost    = supplier_cost + shipping_cost              # 28.99 €
        selling_price = calculate_selling_price(total_cost)        # 31.89 €

        product, created = Product.objects.get_or_create(
            supplier=supplier,
            supplier_product_id=_SIM_SUPPLIER_PROD_ID,
            defaults={
                'name':             'Écouteurs Bluetooth Pro — Produit de test',
                'slug':             'ecouteurs-bluetooth-pro-test-simulate',
                'description':      'Produit créé automatiquement par simulate_sales.',
                'supplier_cost':    supplier_cost,
                'shipping_cost':    shipping_cost,
                'total_cost':       total_cost,
                'selling_price':    selling_price,
                'supplier_rating':  Decimal('4.90'),
                'orders_count':     150,
                'stock_quantity':   999,
                'ship_from':        'EU',
                'is_active':        True,
            },
        )

        if created:
            self._info('Produit synthétique', f'créé en base (id={product.pk})')
        else:
            self._info('Produit synthétique', f'existant réutilisé (id={product.pk})')

        # Variante de test
        variant, _ = ProductVariant.objects.get_or_create(
            product=product,
            supplier_variant_id=_SIM_SUPPLIER_VARIANT_ID,
            defaults={
                'name':            'Noir / Standard',
                'sku':             f'SKU-SIM-{product.pk.hex[:8].upper()}',
                'attributes':      {'Couleur': 'Noir', 'Taille': 'Standard'},
                'additional_cost': Decimal('0.00'),
                'stock_quantity':  999,
            },
        )

        return product, variant

    # ══════════════════════════════════════════════════════════════════════════
    # Mode --eager : exécution synchrone des tâches
    # ══════════════════════════════════════════════════════════════════════════

    def _run_tasks_eager(self, order: Order) -> None:
        """Exécute les tâches sans broker Celery (mode --eager)."""
        from workers.sync_orders import sync_pending_orders
        from workers.send_notifications import send_order_confirmation

        self._info('Tâche 1', 'sync_pending_orders — tentative soumission CJ...')
        try:
            result = sync_pending_orders.apply(throw=False)
            self._info('Résultat', str(result.result))
        except Exception as exc:  # API CJ indisponible en dev : attendu
            self._warn(f'sync_pending_orders échec (normal sans clé CJ) : {exc}')

        self._info('Tâche 2', f'send_order_confirmation({order.pk})...')
        try:
            result = send_order_confirmation.apply(args=[str(order.pk)], throw=False)
            self._info('Résultat', str(result.result))
        except Exception as exc:  # SendGrid indisponible en dev : attendu
            self._warn(f'send_order_confirmation échec (normal sans clé SendGrid) : {exc}')

    # ══════════════════════════════════════════════════════════════════════════
    # Nettoyage
    # ══════════════════════════════════════════════════════════════════════════

    def _cleanup(self, order: Order) -> None:
        """Supprime la commande simulée pour ne pas polluer la base."""
        self.stdout.write('')
        try:
            order_number = order.order_number
            order.delete()
            self._info(
                'Nettoyage',
                f'Commande {order_number} supprimée  '
                f'{_DIM}(--no-cleanup pour conserver){_R}',
            )
        except Exception as exc:
            self._warn(f'Impossible de supprimer la commande : {exc}')

    # ══════════════════════════════════════════════════════════════════════════
    # Affichage
    # ══════════════════════════════════════════════════════════════════════════

    def _banner(self) -> None:
        width = 60
        border = f'{_C}{_B}{"═" * width}{_R}'
        self.stdout.write('')
        self.stdout.write(border)
        title = 'SIMULATION VENTE E-COMMERCE'
        pad   = (width - len(title)) // 2
        self.stdout.write(f'{_C}{_B}{" " * pad}{title}{_R}')
        subtitle = 'Validation end-to-end du backend dropshipping'
        pad2 = (width - len(subtitle)) // 2
        self.stdout.write(f'{_DIM}{" " * pad2}{subtitle}{_R}')
        self.stdout.write(border)
        self.stdout.write('')

    def _step(self, current: int, total: int, label: str) -> None:
        self.stdout.write('')
        tag = f'[{current}/{total}]'
        self.stdout.write(
            f'{_B}{_BL}{tag}{_R}  {_B}{label}{_R}'
        )
        self.stdout.write(f'{_DIM}{"─" * 58}{_R}')

    def _info(self, key: str, value: str) -> None:
        key_padded = key.ljust(20)
        self.stdout.write(f'  {_DIM}{key_padded}{_R}  {value}')

    def _ok(self, message: str) -> None:
        self.stdout.write(f'  {_G}✓  {message}{_R}')

    def _warn(self, message: str) -> None:
        self.stdout.write(f'  {_Y}⚠  {message}{_R}')

    def _err(self, message: str) -> None:
        self.stdout.write(f'  {_RD}✗  {message}{_R}')

    def _summary(
        self,
        order: Order,
        customer: dict,
        unit_price: Decimal,
        quantity: int,
        eager: bool,
        no_cleanup: bool,
    ) -> None:
        width  = 60
        border = f'{_G}{_B}{"═" * width}{_R}'
        self.stdout.write('')
        self.stdout.write(border)
        self.stdout.write(f'{_G}{_B}  SIMULATION TERMINÉE AVEC SUCCÈS{_R}')
        self.stdout.write(border)

        rows = [
            ('Commande',     order.order_number),
            ('UUID',         str(order.pk)),
            ('Statut',       f'{_G}PAID{_R}'),
            ('Montant',      f'{order.total_amount:.2f} € × {quantity} article(s)'),
            ('Client',       f'{customer["first"]} {customer["last"]}  <{customer["email"]}>'),
            ('payment_intent', order.payment_intent_id),
            ('Mode Celery',  'synchrone (--eager)' if eager else 'asynchrone (queue Redis)'),
            ('Commande DB',  'conservée (--no-cleanup)' if no_cleanup else 'sera supprimée'),
        ]

        for key, val in rows:
            self.stdout.write(f'  {_DIM}{key.ljust(18)}{_R}  {val}')

        self.stdout.write('')
        if not eager:
            self.stdout.write(
                f'  {_DIM}Suivre le worker :  {_R}'
                f'{_C}docker compose logs -f celery{_R}'
            )
            self.stdout.write(
                f'  {_DIM}Inspecter la queue :{_R}'
                f'{_C}docker compose exec redis redis-cli LLEN order_sync{_R}'
            )
        self.stdout.write(border)
        self.stdout.write('')
