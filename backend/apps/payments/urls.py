from django.urls import path
from . import views, webhooks

app_name = 'payments'

urlpatterns = [
    # ── Tunnel de paiement ─────────────────────────────────────────────────
    path('paiement/checkout/',        views.CheckoutView.as_view(),       name='checkout'),
    path('paiement/succes/',          views.CheckoutSuccessView.as_view(), name='success'),
    path('paiement/annulation/',      views.CheckoutCancelView.as_view(),  name='cancel'),

    # ── Retour PayPal (capture) ─────────────────────────────────────────────
    path('paiement/paypal/retour/',   views.PayPalReturnView.as_view(),   name='paypal_return'),

    # ── Webhooks (signature vérifiée avant tout traitement) ─────────────────
    path('paiement/webhooks/stripe/', webhooks.stripe_webhook,            name='stripe_webhook'),
    path('paiement/webhooks/paypal/', webhooks.paypal_webhook,            name='paypal_webhook'),
]
