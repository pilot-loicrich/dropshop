from django.urls import path

from . import views

app_name = 'catalog'

urlpatterns = [
    path('produits/',               views.ProductListView.as_view(), name='product_list'),
    path('produits/<slug:slug>/',   views.ProductDetailView.as_view(), name='product'),
    path('categorie/<slug:slug>/',  views.CategoryView.as_view(), name='category'),
]
