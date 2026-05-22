from django.contrib import admin
from .models import Category, Supplier, Product, ProductVariant, ProductImage, ProductReview


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display  = ('name', 'supplier', 'selling_price', 'total_cost', 'stock_quantity', 'is_active')
    list_filter   = ('is_active', 'is_featured', 'supplier', 'ship_from')
    search_fields = ('name', 'supplier_product_id', 'slug')
    readonly_fields = ('created_at', 'updated_at', 'last_synced_at')
    list_editable = ('is_active',)


@admin.register(ProductVariant)
class ProductVariantAdmin(admin.ModelAdmin):
    list_display  = ('product', 'name', 'sku', 'additional_cost', 'stock_quantity')
    search_fields = ('sku', 'name', 'product__name')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display  = ('name', 'slug', 'parent', 'is_active')
    prepopulated_fields = {'slug': ('name',)}


admin.site.register(Supplier)
admin.site.register(ProductImage)
admin.site.register(ProductReview)
