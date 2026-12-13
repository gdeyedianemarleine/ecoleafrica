from django.urls import path

from . import views_personnel as views

urlpatterns = [
    path('paie/', views.payroll, name='payroll'),
    path('paie/<int:pk>/', views.payslip, name='payslip'),
    path('zktime/', views.zktime, name='zktime'),
]
