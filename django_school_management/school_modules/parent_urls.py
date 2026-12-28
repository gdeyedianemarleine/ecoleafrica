from django.urls import path
from django_school_management.accounts.views_school_auth import accept_invitation_view
from . import family, family_login, paiement_en_ligne_views

app_name = 'parents'
urlpatterns = [
    path('', family.portal, name='home'),
    path('connexion/', family_login.parent_login, name='login'),
    path('deconnexion/', family_login.parent_logout, name='logout'),
    path('etablissement/', family_login.parent_switch, name='switch'),
    path('invitation/<str:token>/', accept_invitation_view, name='invite'),
    path('<int:student_id>/payer/', paiement_en_ligne_views.pay, name='pay'),
    path('paiement/<str:reference>/', paiement_en_ligne_views.pay_return, name='pay_return'),
    path('<int:student_id>/recu/<int:document_id>/', family.receipt, name='receipt'),
]
