from django.contrib import admin
from .models import Order, OrderItem


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('product', 'variant', 'product_name', 'variant_name',
                       'unit_price', 'supplier_cost', 'quantity')


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display  = ('order_number', 'customer_email', 'status', 'total_amount',
                     'payment_method', 'created_at')
    list_filter   = ('status', 'payment_method', 'shipping_country')
    search_fields = ('order_number', 'customer_email', 'supplier_order_id')
    readonly_fields = ('id', 'created_at', 'updated_at', 'paid_at', 'submitted_to_supplier_at')
    inlines       = [OrderItemInline]
