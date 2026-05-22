import uuid
from decimal import Decimal

from django.db import models

from apps.catalog.models import Product, ProductVariant


class Order(models.Model):
    STATUS_PENDING    = 'PENDING'
    STATUS_PAID       = 'PAID'
    STATUS_PROCESSING = 'PROCESSING'
    STATUS_SHIPPED    = 'SHIPPED'
    STATUS_DELIVERED  = 'DELIVERED'
    STATUS_CANCELLED  = 'CANCELLED'

    STATUS_CHOICES = [
        (STATUS_PENDING,    'En attente de paiement'),
        (STATUS_PAID,       'Payé'),
        (STATUS_PROCESSING, 'Transmis au fournisseur'),
        (STATUS_SHIPPED,    'Expédié'),
        (STATUS_DELIVERED,  'Livré'),
        (STATUS_CANCELLED,  'Annulé'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_number = models.CharField(max_length=30, unique=True)

    # ── Contact client ────────────────────────────────────────────────────────
    customer_email = models.EmailField(blank=True)

    # ── Adresse de livraison (dénormalisée — snapshot au moment de la commande) ─
    shipping_first_name  = models.CharField(max_length=100)
    shipping_last_name   = models.CharField(max_length=100)
    shipping_line1       = models.CharField(max_length=300)
    shipping_line2       = models.CharField(max_length=300, blank=True)
    shipping_city        = models.CharField(max_length=100)
    shipping_postal_code = models.CharField(max_length=20)
    # Directive 2 : pays toujours explicite, 'FR' par défaut
    shipping_country     = models.CharField(max_length=2, default='FR')
    shipping_phone       = models.CharField(max_length=20, blank=True)

    # ── Statut & montants ─────────────────────────────────────────────────────
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0'))
    shipping_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0'))
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0'))

    # ── Paiement ──────────────────────────────────────────────────────────────
    payment_method = models.CharField(max_length=20, blank=True)  # "stripe" | "paypal"
    payment_intent_id = models.CharField(max_length=200, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    # ── Liaison fournisseur ───────────────────────────────────────────────────
    supplier_order_id = models.CharField(max_length=200, blank=True)
    supplier_status = models.CharField(max_length=50, blank=True)
    submitted_to_supplier_at = models.DateTimeField(null=True, blank=True)
    preferred_logistic = models.CharField(max_length=100, default='PostNL')

    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['supplier_order_id']),
        ]

    def __str__(self):
        return self.order_number

    @property
    def shipping_full_name(self):
        return f"{self.shipping_first_name} {self.shipping_last_name}"


class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.PROTECT)

    # Snapshots prix au moment de la commande (immunisés aux futures mises à jour)
    product_name  = models.CharField(max_length=500)
    variant_name  = models.CharField(max_length=200, blank=True)
    unit_price    = models.DecimalField(max_digits=10, decimal_places=2)
    supplier_cost = models.DecimalField(max_digits=10, decimal_places=2)
    quantity      = models.PositiveIntegerField()

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"{self.quantity}× {self.product_name}"

    @property
    def line_total(self) -> Decimal:
        from apps.suppliers.pricing import round_price
        return round_price(self.unit_price * self.quantity)

    @property
    def supplier_variant_id(self) -> str:
        """Raccourci utilisé par sync_orders pour construire le payload CJ."""
        if self.variant:
            return self.variant.supplier_variant_id
        # Si pas de variante, on utilise le supplier_product_id comme fallback
        return self.product.supplier_product_id
