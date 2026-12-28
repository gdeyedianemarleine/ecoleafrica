from django.urls import path
from django.views.generic import RedirectView

app_name = 'payments'

urlpatterns = [
    # Le prestataire SSLCommerz n'est pas utilisé ; les paiements en ligne figurent au journal.
    path('sslpays/', RedirectView.as_view(pattern_name='school_modules:payment_history'),
         name='dashboard_ssl_payments_list'),
]
