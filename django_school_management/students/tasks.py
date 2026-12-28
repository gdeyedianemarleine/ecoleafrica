from celery import shared_task

from django.conf import settings
from django.core.mail import send_mail

from .models import AdmissionStudent


@shared_task(name='send_admission_confirmation_email')
def send_admission_confirmation_email(student_id):
    student = AdmissionStudent.objects.select_related('choosen_department__institute').get(id=student_id)
    if not student.email:
        return
    school = student.choosen_department.institute
    send_mail(
        f'Admission de {student.name}',
        f'Bonjour,\n\n{student.name} est admis(e) en {student.choosen_department.name}'
        f'{" à " + school.name if school else ""}. '
        'Adressez-vous au secrétariat pour terminer l’inscription.',
        settings.DEFAULT_FROM_EMAIL, [student.email],
    )
