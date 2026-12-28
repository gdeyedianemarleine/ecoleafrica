from django.urls import path

from . import preinscription_famille_public as views

app_name = 'preinscription'

urlpatterns = [
    path('suivi/', views.track, name='suivi'),
    path('recue/', views.received, name='recue'),
    path('<str:token>/', views.apply, name='formulaire'),
]
