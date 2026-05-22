import uuid
from decimal import Decimal

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models
from django.urls import reverse
from django.utils.text import slugify


class Category(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    meta_title = models.CharField(max_length=70, blank=True)
    meta_description = models.CharField(max_length=160, blank=True)
    parent = models.ForeignKey(
        'self', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='children'
    )
    image = models.URLField(max_length=500, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'categories'
        ordering = ['name']

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('catalog:category', kwargs={'slug': self.slug})


class Supplier(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True)  # ex. "cj", "aliexpress"
    base_url = models.URLField(max_length=500)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class ProductManager(models.Manager):
    def active(self):
        return self.filter(is_active=True, stock_quantity__gt=0)

    def featured(self):
        return self.active().filter(is_featured=True)


class Product(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    supplier = models.ForeignKey(
        Supplier, on_delete=models.CASCADE, related_name='products'
    )
    # Clé naturelle fournisseur — utilisée pour l'upsert lors de la sync
    supplier_product_id = models.CharField(max_length=200)
    category = models.ForeignKey(
        Category, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='products'
    )

    # ── Contenu ───────────────────────────────────────────────────────────────
    name = models.CharField(max_length=500)
    slug = models.SlugField(max_length=500, unique=True)
    description = models.TextField(blank=True)
    short_description = models.CharField(max_length=500, blank=True)

    # ── SEO ───────────────────────────────────────────────────────────────────
    meta_title = models.CharField(max_length=70, blank=True)
    meta_description = models.CharField(max_length=160, blank=True)
    og_image = models.URLField(max_length=500, blank=True)

    # ── Prix (Directive 1 : toujours DecimalField, jamais FloatField) ─────────
    supplier_cost = models.DecimalField(max_digits=10, decimal_places=2)
    shipping_cost = models.DecimalField(max_digits=10, decimal_places=2)
    total_cost = models.DecimalField(max_digits=10, decimal_places=2)
    selling_price = models.DecimalField(max_digits=10, decimal_places=2)

    # ── Métriques qualité (filtres d'import) ──────────────────────────────────
    supplier_rating = models.DecimalField(max_digits=3, decimal_places=2, null=True)
    orders_count = models.IntegerField(default=0)
    dispute_rate = models.DecimalField(max_digits=5, decimal_places=4, default=Decimal('0'))
    ship_from = models.CharField(max_length=10, default='EU')

    # ── Stock & Statut ────────────────────────────────────────────────────────
    stock_quantity = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    is_featured = models.BooleanField(default=False)

    # ── Timestamps sync ───────────────────────────────────────────────────────
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProductManager()

    class Meta:
        unique_together = [('supplier', 'supplier_product_id')]
        constraints = [
            # Double sécurité DB : le plafond de 200 € est aussi imposé au niveau SQL
            models.CheckConstraint(
                check=models.Q(total_cost__lte=Decimal('200.00')),
                name='product_max_total_cost_200',
            ),
            models.CheckConstraint(
                check=models.Q(selling_price__gt=0),
                name='product_selling_price_positive',
            ),
        ]
        indexes = [
            GinIndex(
                name='product_name_trgm_idx',
                fields=['name'],
                opclasses=['gin_trgm_ops'],
            ),
            models.Index(fields=['is_active', 'stock_quantity']),
            models.Index(fields=['supplier_rating']),
        ]
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('catalog:product', kwargs={'slug': self.slug})

    @property
    def primary_image(self):
        return self.images.filter(is_primary=True).first()


class ProductVariant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='variants'
    )
    supplier_variant_id = models.CharField(max_length=200)
    name = models.CharField(max_length=200)          # "Rouge / L"
    sku = models.CharField(max_length=200, unique=True)
    attributes = models.JSONField(default=dict)      # {"Color": "Rouge", "Size": "L"}
    additional_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0'))
    stock_quantity = models.IntegerField(default=0)

    class Meta:
        unique_together = [('product', 'supplier_variant_id')]

    def __str__(self):
        return f"{self.product.name} — {self.name}"

    @property
    def final_selling_price(self):
        from apps.suppliers.pricing import calculate_selling_price
        return calculate_selling_price(self.product.total_cost + self.additional_cost)


class ProductImage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='images'
    )
    url = models.URLField(max_length=1000)
    # Directive 3 : alt_text obligatoire — le worker génère f"{name} - {variant}" si absent
    alt_text = models.CharField(max_length=300)
    width = models.IntegerField(null=True, blank=True)
    height = models.IntegerField(null=True, blank=True)
    is_primary = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['sort_order']

    def __str__(self):
        return f"Image #{self.sort_order} — {self.product.name}"


class ProductReview(models.Model):
    """Données agrégées de notation importées depuis le fournisseur (Schema.org AggregateRating)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.OneToOneField(
        Product, on_delete=models.CASCADE, related_name='review_summary'
    )
    rating = models.DecimalField(max_digits=3, decimal_places=2)
    review_count = models.IntegerField(default=0)
    five_star_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'))
    source = models.CharField(max_length=50, default='cj_dropshipping')
    synced_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.product.name} — {self.rating}/5 ({self.review_count} avis)"
