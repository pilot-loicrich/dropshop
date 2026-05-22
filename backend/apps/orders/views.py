"""
Vues panier — AJAX-friendly (JSON) + fallback HTML classique.
"""
from __future__ import annotations

import logging

from django.http import JsonResponse, HttpRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.decorators.http import require_POST

from apps.catalog.models import Product, ProductVariant
from apps.orders.cart import Cart

logger = logging.getLogger(__name__)


class CartView(View):
    template_name = 'orders/cart.html'

    def get(self, request: HttpRequest):
        cart  = Cart(request)
        items = cart.get_items()
        return render(request, self.template_name, {
            'cart_items': items,
            'cart_total': cart.total(),
            'meta_title': 'Mon panier',
            'breadcrumb': [{'name': 'Accueil', 'url': '/'}, {'name': 'Panier', 'url': None}],
        })


@require_POST
def cart_add(request: HttpRequest):
    """POST /panier/ajouter/  — appelé depuis les fiches produits."""
    product_id = request.POST.get('product_id', '')
    variant_id = request.POST.get('variant_id') or None
    quantity   = max(1, int(request.POST.get('quantity', 1)))

    # Validation minimale : le produit doit exister et être actif
    product = get_object_or_404(Product, pk=product_id, is_active=True)

    if variant_id:
        get_object_or_404(ProductVariant, pk=variant_id, product=product)

    Cart(request).add(product_id=str(product_id), variant_id=variant_id, quantity=quantity)
    logger.debug('Panier : ajout produit=%s, variant=%s, qty=%d', product_id, variant_id, quantity)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        cart = Cart(request)
        return JsonResponse({'cart_count': len(cart), 'cart_total': str(cart.total())})

    return redirect('orders:cart')


@require_POST
def cart_remove(request: HttpRequest, key: str):
    """POST /panier/supprimer/<key>/"""
    Cart(request).remove(key)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        cart = Cart(request)
        return JsonResponse({'cart_count': len(cart), 'cart_total': str(cart.total())})

    return redirect('orders:cart')


@require_POST
def cart_update(request: HttpRequest, key: str):
    """POST /panier/mettre-a-jour/<key>/"""
    try:
        quantity = int(request.POST.get('quantity', 1))
    except (ValueError, TypeError):
        quantity = 1

    Cart(request).update_quantity(key, quantity)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        cart = Cart(request)
        return JsonResponse({'cart_count': len(cart), 'cart_total': str(cart.total())})

    return redirect('orders:cart')
