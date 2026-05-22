from django.urls import path
from . import views

app_name = 'orders'

urlpatterns = [
    path('panier/',                          views.CartView.as_view(), name='cart'),
    path('panier/ajouter/',                  views.cart_add,           name='cart_add'),
    path('panier/supprimer/<str:key>/',      views.cart_remove,        name='cart_remove'),
    path('panier/mettre-a-jour/<str:key>/',  views.cart_update,        name='cart_update'),
]
