"""Avis de mise à disposition. Aucun montant n’est envoyé par SMS ou par e-mail."""
import requests
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from django_school_management.school_modules import family_alerts as sms
from ..models import PayslipNotice

TEXT = 'École Pro Africa. Votre bulletin de paie est disponible dans votre espace personnel.'
SMS = 'Ecole Pro Africa : votre bulletin de paie est disponible dans votre espace personnel.'


def queue(run, channels):
    """Un avis par bulletin et par canal, même après plusieurs clics."""
    created = 0
    for line in run.lines.filter(status='issued').select_related('staff'):
        for channel in channels:
            contact = {'internal': line.staff.user_id, 'email': line.staff.email,
                       'sms': sms.mobile(line.staff.phone or '')}[channel]
            status = 'missing' if not contact else 'sent' if channel == 'internal' else 'pending'
            created += PayslipNotice.objects.get_or_create(line=line, channel=channel, defaults={
                'institute': run.institute, 'status': status,
                'sent_at': timezone.now() if status == 'sent' else None})[1]
    return created


def retry(run):
    """Remet en file les échecs certains et les coordonnées complétées depuis."""
    notices = PayslipNotice.objects.filter(line__run=run)
    notices.filter(status='failed', attempts__lt=4).update(status='pending')
    for notice in notices.filter(status='missing').select_related('line__staff'):
        staff = notice.line.staff
        if {'internal': staff.user_id, 'email': staff.email, 'sms': sms.mobile(staff.phone or '')}[notice.channel]:
            notice.status = 'sent' if notice.channel == 'internal' else 'pending'
            notice.save(update_fields=['status', 'modified'])


def deliver(run, limit=10):
    done = 0
    for pk in list(PayslipNotice.objects.filter(line__run=run, status='pending').values_list('pk', flat=True)[:limit]):
        with transaction.atomic():
            # L’état « à vérifier » est posé avant l’envoi : une coupure ne provoque pas de double envoi.
            if not PayslipNotice.objects.filter(pk=pk, status='pending').update(status='uncertain'):
                continue
        notice = PayslipNotice.objects.select_related('line__staff').get(pk=pk)
        notice.attempts += 1
        notice.status, notice.error = (_email if notice.channel == 'email' else _sms)(notice.line.staff)
        if notice.status == 'sent':
            notice.sent_at = timezone.now()
        notice.save()
        done += 1
    return done


def _email(staff):
    if settings.EMAIL_BACKEND.endswith('dummy.EmailBackend'):
        return 'failed', 'Service d’e-mail non configuré'
    try:
        sent = send_mail('Votre bulletin de paie est disponible', TEXT,
                         getattr(settings, 'DEFAULT_FROM_EMAIL', None), [staff.email])
    except OSError as error:
        return 'failed', type(error).__name__
    return ('sent', '') if sent else ('failed', 'Service d’e-mail non configuré')


def _sms(staff):
    if not sms.ready():
        return 'failed', 'Service SMS non configuré'
    sid, token, service, number = sms.config()
    data = {'To': sms.mobile(staff.phone), 'Body': SMS}
    data.update({'MessagingServiceSid': service} if service else {'From': number})
    try:
        response = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json', auth=(sid, token),
                                 data=data, timeout=(2, 4), allow_redirects=False)
    except requests.RequestException:
        return 'uncertain', 'Réponse incertaine. Vérifiez le journal du fournisseur.'
    if response.status_code == 201:
        return 'sent', ''
    return ('failed', f'Refus du fournisseur ({response.status_code})') if response.status_code < 500 else (
        'uncertain', 'Réponse incertaine. Vérifiez le journal du fournisseur.')
