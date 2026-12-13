from django.urls import path

from . import vie_views as views

urlpatterns = [
    path('eleves/', views.student_directory, name='student_directory'),
    path('eleves/<int:pk>/', views.student_dossier, name='student_dossier'),
    path('appel/', views.daily_attendance, name='daily_attendance'),
    path('appel/bilan/', views.attendance_report, name='attendance_report'),
    path('appel/<int:pk>/justifier/', views.excuse_absence, name='excuse_absence'),
    path('annonces/', views.announcements, name='announcements'),
    path('annonces/<int:pk>/', views.announcement_detail, name='announcement_detail'),
    path('messages/', views.student_inbox, name='student_inbox'),
    path('messages/<int:pk>/lu/', views.mark_read, name='mark_read'),
]
