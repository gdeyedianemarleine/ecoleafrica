"""Notifications après validation des opérations. Aucun détail sensible dans le SMS."""
import os
import re
import secrets
from datetime import timedelta
from types import SimpleNamespace

import requests
from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .family_talk import active_links
from .models import FamilyAlert, PaymentAllocation, StudentSanction, TuitionPayment
from .vie_models import DailyAttendance

ABSENCES = ('absent', 'excused')
SOURCES = {TuitionPayment: 'payment', PaymentAllocation: 'allocation',
           StudentSanction: 'sanction', DailyAttendance: 'attendance'}


def mobile(value):
    digits = re.sub(r'[ .()-]', '', value)
    if re.fullmatch(r'(?:\+?225)?0[157][0-9]{8}', digits):
        return '+225' + digits[-10:]
    if not digits.startswith('+225') and re.fullmatch(r'\+[1-9][0-9]{7,14}', digits):
        return digits
    return ''


def config():
    return tuple(os.getenv(k, '').strip() for k in (
        'TWILIO_ACCOUNT_SID', 'TWILIO_AUTH_TOKEN', 'TWILIO_MESSAGING_SERVICE_SID', 'TWILIO_FROM_NUMBER'))


def ready():
    sid, token, service, number = config()
    return bool(re.fullmatch(r'AC[0-9a-fA-F]{32}', sid) and token and (service or number))


def visible(link, available):
    allowed = Q(pk__isnull=True)
    if 'paiements' in available:
        allowed |= Q(payment__student=link.student, payment__is_deleted=False) | Q(
            allocation__student=link.student, allocation__transaction_status='completed')
    if 'absences' in available:
        allowed |= Q(attendance__student=link.student, attendance__institute=link.institute,
                     attendance__status__in=ABSENCES)
    if 'sanctions' in available:
        allowed |= Q(sanction__student=link.student, sanction__institute=link.institute)
    return link.alerts.filter(allowed).select_related('payment', 'allocation', 'attendance', 'sanction')


@receiver(pre_save, sender=DailyAttendance)
@receiver(pre_save, sender=PaymentAllocation)
def mark_transition(sender, instance, raw, update_fields, **kwargs):
    if raw or instance._state.adding:
        return
    field, states = ('status', ABSENCES) if sender == DailyAttendance else ('transaction_status', ('completed',))
    instance._notify_family = (
        (update_fields is None or field in update_fields)
        and getattr(instance, field) in states
        and not sender.objects.filter(pk=instance.pk, **{field + '__in': states}).exists()
    )


@receiver(post_save, sender=TuitionPayment)
@receiver(post_save, sender=PaymentAllocation)
@receiver(post_save, sender=StudentSanction)
@receiver(post_save, sender=DailyAttendance)
def record(sender, instance, raw, created, **kwargs):
    if raw or (not created and not getattr(instance, '_notify_family', False)):
        return
    if sender == PaymentAllocation and instance.transaction_status != 'completed':
        return
    if sender == TuitionPayment and instance.is_deleted:
        return
    if sender == DailyAttendance and instance.status not in ABSENCES:
        return
    department = instance.student.admission_student.choosen_department
    school = department.institute if department else None
    if not school or not school.active or getattr(instance, 'institute_id', school.pk) != school.pk:
        return
    links = active_links(SimpleNamespace(school=school)).filter(student_id=instance.student_id)
    for link in links:
        # Un changement de commentaire ou la justification du même jour ne crée pas de SMS.
        phone = link.alerts.filter(status='contact').values_list('phone', flat=True).first()
        alert, inserted = link.alerts.get_or_create(
            **{SOURCES[sender]: instance}, defaults=dict(phone=phone or '', status='pending' if phone else 'portal'))
        if inserted and phone and ready():
            transaction.on_commit(lambda pk=alert.pk: deliver(pk), robust=True)


def deliver(pk):
    if not ready():
        return
    with transaction.atomic():
        item = FamilyAlert.objects.select_for_update().filter(pk=pk, status='pending', attempts__lt=4).first()
        if not item:
            return
        link = item.link
        school = link.institute
        if (not school.active or not active_links(SimpleNamespace(school=school)).filter(pk=link.pk).exists()
                or not link.alerts.filter(status='contact', phone=item.phone).exists()
                or not visible(link, ['paiements', 'absences', 'sanctions']).filter(pk=pk).exists()
                or item.created < timezone.now() - timedelta(days=2)):
            item.status = 'cancelled'
            item.save(update_fields=['status'])
            return
        item.status = 'sending'
        item.attempts += 1
        item.save(update_fields=['status', 'attempts'])
    sid, token, service, number = config()
    event = 'Paiement enregistre'
    if item.attendance_id:
        event = 'Absence signalee'
    elif item.sanction_id:
        event = 'Sanction enregistree'
    data = {'To': item.phone, 'Body': f'Ecole Africa - {event}. Consultez votre espace Parents pour les details.'}
    data.update({'MessagingServiceSid': service} if service else {'From': number})
    # Une réponse incertaine ne doit jamais entraîner un second SMS facturé.
    status = 'unknown'
    try:
        response = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
                                 auth=(sid, token), data=data, timeout=(2, 4), allow_redirects=False)
        if response.status_code == 201 and response.json().get('sid'):
            status = 'accepted'
        elif response.status_code == 429:
            status = 'pending' if item.attempts < 4 else 'failed'
        elif 400 <= response.status_code < 500:
            status = 'failed'
    except (requests.RequestException, ValueError):
        pass
    FamilyAlert.objects.filter(pk=pk, status='sending').update(
        status=status, sent_at=timezone.now() if status == 'accepted' else None)


@never_cache
@require_GET
def retry_sms(request):
    secret = os.getenv('CRON_SECRET')
    if not secret or not secrets.compare_digest(request.headers.get('Authorization', '').encode(),
                                                ('Bearer ' + secret).encode()):
        raise Http404
    pending = FamilyAlert.objects.filter(status='pending').order_by('pk')
    if ready():
        for pk in list(pending.values_list('pk', flat=True)[:8]):
            deliver(pk)
    from .sms_delivery import daily

    return JsonResponse({'pending': pending.count(), 'messages': daily()})
