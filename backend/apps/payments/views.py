"""
Vues du tunnel de paiement.

GET  /paiement/checkout/           → Récapitulatif panier + formulaire adresse
POST /paiement/checkout/           → Validation + création Order + redirect Stripe/PayPal
GET  /paiement/paypal/retour/      → Capture PayPal après approbation + redirect succès
GET  /paiement/succes/             → Page de confirmation (UX seulement)
GET  /paiement/annulation/         → Page d'annulation
"""
from __future__ import annotations

import logging

from django import forms
from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.generic import TemplateView

from apps.orders.cart import Cart
from apps.orders.models import Order
from apps.orders.services import OrderCreationError, OrderService
from apps.payments.paypal_service import PayPalService
from apps.payments.stripe_service import StripeService

logger = logging.getLogger(__name__)


# ── Formulaire d'adresse de livraison ─────────────────────────────────────────

class CheckoutForm(forms.Form):
    email = forms.EmailField(
        label='Email', max_length=254,
        widget=forms.EmailInput(attrs={'autocomplete': 'email', 'placeholder': 'votre@email.com'}),
    )
    first_name = forms.CharField(
        label='Prénom', max_length=100,
        widget=forms.TextInput(attrs={'autocomplete': 'given-name'}),
    )
    last_name = forms.CharField(
        label='Nom', max_length=100,
        widget=forms.TextInput(attrs={'autocomplete': 'family-name'}),
    )
    phone = forms.CharField(
        label='Téléphone', max_length=20, required=False,
        widget=forms.TextInput(attrs={'autocomplete': 'tel', 'placeholder': '+33 6 xx xx xx xx'}),
    )
    address_line1 = forms.CharField(
        label='Adresse', max_length=300,
        widget=forms.TextInput(attrs={'autocomplete': 'address-line1'}),
    )
    address_line2 = forms.CharField(
        label="Complément d'adresse", max_length=300, required=False,
        widget=forms.TextInput(attrs={'autocomplete': 'address-line2'}),
    )
    city = forms.CharField(
        label='Ville', max_length=100,
        widget=forms.TextInput(attrs={'autocomplete': 'address-level2'}),
    )
    postal_code = forms.CharField(
        label='Code postal', max_length=20,
        widget=forms.TextInput(attrs={'autocomplete': 'postal-code'}),
    )
    country = forms.ChoiceField(
        label='Pays',
        choices=[('FR', 'France'), ('BE', 'Belgique'), ('CH', 'Suisse'), ('LU', 'Luxembourg')],
        initial='FR',
    )
    payment_method = forms.ChoiceField(
        label='Mode de paiement',
        choices=[('stripe', 'Carte bancaire (Stripe)'), ('paypal', 'PayPal')],
    )


# ── Vue Checkout ───────────────────────────────────────────────────────────────

class CheckoutView(View):
    template_name = 'orders/checkout.html'

    def get(self, request):
        cart = Cart(request)
        if cart.is_empty():
            messages.warning(request, "Votre panier est vide.")
            return redirect('catalog:product_list')
        items = cart.get_items()
        return render(request, self.template_name, {
            'form':        CheckoutForm(),
            'cart_items':  items,
            'cart_total':  cart.total(),
            'meta_title':  'Finaliser ma commande',
        })

    def post(self, request):
        cart = Cart(request)
        if cart.is_empty():
            return redirect('catalog:product_list')

        form = CheckoutForm(request.POST)
        if not form.is_valid():
            items = cart.get_items()
            return render(request, self.template_name, {
                'form':       form,
                'cart_items': items,
                'cart_total': cart.total(),
                'meta_title': 'Finaliser ma commande',
            })

        cd = form.cleaned_data

        # Mapping du formulaire vers les champs de l'Order
        shipping_data = {
            'shipping_first_name':  cd['first_name'],
            'shipping_last_name':   cd['last_name'],
            'shipping_line1':       cd['address_line1'],
            'shipping_line2':       cd['address_line2'],
            'shipping_city':        cd['city'],
            'shipping_postal_code': cd['postal_code'],
            'shipping_country':     cd['country'],
            'shipping_phone':       cd['phone'],
        }

        # ── Création de la commande avec snapshot de prix ─────────────────────
        try:
            order = OrderService.create_from_cart(
                cart_items=cart.as_order_items(),
                shipping_data=shipping_data,
                customer_email=cd['email'],
            )
        except OrderCreationError as exc:
            messages.error(request, str(exc))
            return redirect('orders:cart')

        # Stocke l'order_number en session pour la page de succès
        request.session['last_order_number'] = order.order_number

        # ── Redirection vers le fournisseur de paiement ───────────────────────
        base = request.build_absolute_uri('/')[:-1]
        if cd['payment_method'] == 'stripe':
            return self._redirect_to_stripe(request, order, base)
        else:
            return self._redirect_to_paypal(request, order, base)

    def _redirect_to_stripe(self, request, order: Order, base: str):
        try:
            session_url, session_id = StripeService.create_checkout_session(
                order=order,
                success_url=f"{base}/paiement/succes/?session_id={{CHECKOUT_SESSION_ID}}",
                cancel_url=f"{base}/paiement/annulation/",
            )
            # Stocker le session_id pour éventuellement vérifier le statut
            order.payment_intent_id = session_id
            order.payment_method    = 'stripe'
            order.save(update_fields=['payment_intent_id', 'payment_method'])

            return redirect(session_url)

        except Exception as exc:
            logger.error('[Checkout] Stripe session failed pour %s : %s', order.order_number, exc)
            messages.error(request, "Erreur lors de l'initialisation du paiement Stripe. Réessayez.")
            return redirect('payments:checkout')

    def _redirect_to_paypal(self, request, order: Order, base: str):
        try:
            approval_url, paypal_order_id = PayPalService.create_order(
                order=order,
                return_url=f"{base}/paiement/paypal/retour/?order_id={order.id}",
                cancel_url=f"{base}/paiement/annulation/",
            )
            order.payment_intent_id = paypal_order_id
            order.payment_method    = 'paypal'
            order.save(update_fields=['payment_intent_id', 'payment_method'])

            return redirect(approval_url)

        except Exception as exc:
            logger.error('[Checkout] PayPal order failed pour %s : %s', order.order_number, exc)
            messages.error(request, "Erreur lors de l'initialisation du paiement PayPal. Réessayez.")
            return redirect('payments:checkout')


# ── Retour PayPal (capture après approbation) ─────────────────────────────────

class PayPalReturnView(View):
    """
    Capture le paiement PayPal après approbation.
    NE marque PAS l'ordre comme PAID ici — cela vient du webhook.
    La capture peut réussir avant le webhook → on le gère aussi ici
    en vérifiant le statut de la capture.
    """

    def get(self, request):
        token          = request.GET.get('token')   # PayPal order ID
        our_order_id   = request.GET.get('order_id')

        if not token or not our_order_id:
            messages.error(request, "Paramètres de retour PayPal invalides.")
            return redirect('payments:checkout')

        try:
            capture_data = PayPalService.capture_order(token)
            capture_status = capture_data.get('status', '')

            if capture_status == 'COMPLETED':
                logger.info('[PayPal Return] Capture COMPLETED pour order_id=%s', our_order_id)
                # Le webhook arrivera aussi et sera traité de façon idempotente.
                # Pour une meilleure UX, on peut marquer PAID ici si le webhook
                # n'est pas encore arrivé — la transaction atomique + idempotence
                # dans le webhook garantit qu'il n'y aura pas de double traitement.
                try:
                    from apps.payments.webhooks import _handle_paypal_capture_completed
                    # Reconstruction d'un événement minimal pour réutiliser le handler
                    fake_event = {
                        'event_type': 'PAYMENT.CAPTURE.COMPLETED',
                        'resource': {
                            'id': capture_data.get('purchase_units', [{}])[0]
                                  .get('payments', {})
                                  .get('captures', [{}])[0]
                                  .get('id', ''),
                            'custom_id': our_order_id,
                        },
                    }
                    _handle_paypal_capture_completed(fake_event)
                except Exception as exc:
                    logger.warning('[PayPal Return] Traitement capture : %s', exc)

                # Vider le panier
                Cart(request).clear()
                return redirect('payments:success')

            else:
                logger.warning('[PayPal Return] Capture status inattendu : %s', capture_status)
                messages.warning(request, f"Paiement PayPal en attente (status: {capture_status}). Vous serez contacté.")
                return redirect('payments:success')

        except Exception as exc:
            logger.error('[PayPal Return] Erreur capture : %s', exc, exc_info=True)
            messages.error(request, "Erreur lors de la capture du paiement PayPal.")
            return redirect('payments:checkout')


# ── Pages de statut ────────────────────────────────────────────────────────────

class CheckoutSuccessView(TemplateView):
    template_name = 'orders/checkout_success.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Récupération depuis la session (pas depuis l'URL — évite l'énumération)
        context['order_number'] = self.request.session.get('last_order_number', '')
        context['meta_title']   = 'Commande confirmée'
        # Vider le panier une fois la page affichée
        Cart(self.request).clear()
        return context


class CheckoutCancelView(TemplateView):
    template_name = 'orders/checkout_cancel.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['meta_title'] = 'Paiement annulé'
        return context
