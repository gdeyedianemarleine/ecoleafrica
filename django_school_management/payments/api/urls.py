from rest_framework.routers import DefaultRouter

from django_school_management.school_modules.api.reading import BalanceViewSet, InvoiceViewSet, ReceiptViewSet

router = DefaultRouter()
router.register('invoices', InvoiceViewSet, basename='invoice')
router.register('receipts', ReceiptViewSet, basename='receipt')
router.register('balances', BalanceViewSet, basename='balance')

app_name = 'payments_api'

urlpatterns = router.urls
