from django.urls import path

from . import personnel_pdf, views_personnel as views

urlpatterns = [
    path('paie/', views.payroll, name='payroll'),
    path('paie/<int:pk>/', views.payslip, name='payslip'),
    path('paie/<int:pk>/pdf/', personnel_pdf.payslip_pdf, name='payslip_pdf'),
    path('mes-bulletins/', personnel_pdf.my_payslips, name='my_payslips'),
    path('mes-bulletins/<int:pk>/pdf/', personnel_pdf.my_payslip_pdf, name='my_payslip_pdf'),
    path('zktime/', views.zktime, name='zktime'),
]
