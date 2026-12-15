from django.urls import path
from .views import dashboard,export_history

app_name='slot_recovery'
urlpatterns=[path('',dashboard,name='dashboard'),path('historique.csv',export_history,name='export')]
