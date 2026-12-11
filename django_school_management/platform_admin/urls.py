from django.urls import path

from . import views

app_name = 'platform_admin'

urlpatterns = [
    path('', views.platform_console_view, name='console'),
    path('<str:section>/', views.platform_console_view, name='console_section'),
]
