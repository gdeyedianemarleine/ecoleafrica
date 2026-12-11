from django.urls import path

from . import views

app_name = 'financial_documents'

urlpatterns = [
    path('', views.hub_view, name='hub'),

    # Reçus de paiement
    path('recus/', views.receipts_list_view, name='receipts_list'),
    path('recus/paiement/<int:payment_pk>/pdf/', views.receipt_pdf_from_payment_view, name='receipt_pdf_from_payment'),
    path('recus/collectif/pdf/', views.bulk_receipts_pdf_view, name='bulk_receipts_pdf'),

    # Bulletins de paie
    path('paie/', views.payroll_list_view, name='payroll_list'),
    path('paie/<int:pk>/valider/', views.payroll_validate_view, name='payroll_validate'),
    path('paie/<int:pk>/pdf/', views.payslip_pdf_view, name='payslip_pdf'),
    path('paie/collectif/pdf/', views.bulk_payslips_pdf_view, name='bulk_payslips_pdf'),

    # Personnalisation & prévisualisation
    path('modeles/', views.template_customizer_view, name='customizer'),
    path('modeles/apercu-pdf/', views.template_preview_pdf_view, name='preview_pdf'),

    # Registre, envois & audit
    path('registre/', views.issued_registry_view, name='registry'),
    path('document/<int:pk>/pdf/', views.issued_document_pdf_view, name='issued_document_pdf'),
    path('document/<int:pk>/envoyer-email/', views.send_document_email_view, name='send_email'),
    path('document/<int:pk>/whatsapp/', views.share_document_whatsapp_view, name='share_whatsapp'),
    path('document/<int:pk>/annuler/', views.cancel_issued_document_view, name='cancel_document'),
    path('audit/', views.audit_log_view, name='audit_log'),

    # Vérification QR code sécurisée
    path('verifier/<uuid:token>/', views.verify_document_view, name='verify_document'),
]
