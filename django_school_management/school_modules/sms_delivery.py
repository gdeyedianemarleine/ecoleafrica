"""Envoi, relances programmées et réception des SMS par le prestataire configuré.

Un message ne part que si un utilisateur a demandé son envoi (`queued_at`). Les messages
simplement préparés, y compris ceux qui existaient avant ce module, restent en attente.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import requests
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from django_school_management.students.models import Student

from .family_alerts import config, mobile, ready
from .models import AutoReminderSchedule, FeeInvoice, SMSMessage, SMSTransactionNotification
from .services import calculate_sms_segments

LIFETIME = timedelta(days=5)
WORKERS = 8
MAX_ATTEMPTS = 4
DEFAULT_REMINDER = 'Cher parent, le solde de scolarite de {eleve} est de {montant} FCFA. Merci. {ecole}'


def plain(text):
    """Sans accents, un SMS contient 160 caractères au lieu de 70."""
    text = (text or '').replace('’', "'").replace('œ', 'oe').replace('Œ', 'Oe')
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if ord(c) < 128)


def phone_of(student):
    """Premier numéro exploitable du correspondant, au format international."""
    profile = getattr(student, 'extended_profile', None)
    for value in (getattr(profile, 'whatsapp_correspondant', ''), student.guardian_mobile,
                  student.admission_student.guardian_mobile_number):
        number = mobile(value or '')
        if number:
            return number
    return ''


def _post(phone, body):
    """Ne jamais renvoyer un message dont le sort est incertain : il pourrait être facturé deux fois."""
    sid, token, service, number = config()
    data = {'To': phone, 'Body': body}
    data.update({'MessagingServiceSid': service} if service else {'From': number})
    try:
        response = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
                                 auth=(sid, token), data=data, timeout=(3, 6), allow_redirects=False)
        payload = response.json()
        if not isinstance(payload, dict):
            payload = {}
    except (requests.RequestException, ValueError):
        return 'unknown', '', 'Réponse du prestataire non reçue. Vérifiez avant tout renvoi.'
    if response.status_code == 201 and payload.get('sid'):
        return 'sent', str(payload['sid'])[:64], ''
    if response.status_code == 429:
        return 'pending', '', 'Prestataire saturé, nouvel essai prévu.'
    if 400 <= response.status_code < 500:
        return 'failed', '', f"Refusé par le prestataire (code {payload.get('code') or response.status_code})."[:160]
    return 'unknown', '', 'Réponse du prestataire incertaine. Vérifiez avant tout renvoi.'


def _due(queryset):
    now = timezone.now()
    queryset.filter(status='pending', queued_at__lt=now - LIFETIME).update(
        status='failed', error='Délai d’envoi dépassé.', modified=now)
    # Une exécution interrompue laisse un sort inconnu, jamais un second envoi.
    queryset.filter(status='sending', modified__lt=now - timedelta(minutes=10)).update(
        status='unknown', error='Envoi interrompu. Vérifiez avant tout renvoi.', modified=now)
    return queryset.filter(status='pending', queued_at__lte=now).annotate(
        tries=Coalesce('attempts', 0)).filter(tries__lt=MAX_ATTEMPTS)


def _claim(queryset, limit):
    claimed = []
    for item in _due(queryset).order_by('queued_at', 'pk')[:limit]:
        number = mobile(item.recipient_phone)
        update = dict(modified=timezone.now())
        if number:
            update.update(status='sending', attempts=item.tries + 1, recipient_phone=number)
        else:
            update.update(status='failed', error='Numéro de téléphone invalide.')
        # La condition sur l'état empêche deux exécutions simultanées d'envoyer le même message.
        won = type(item).objects.filter(pk=item.pk, status='pending').update(**update)
        if won and number:
            item.recipient_phone, item.tries = number, item.tries + 1
            claimed.append(item)
    return claimed


def send_queued(queryset, seconds=8):
    """Envoyer la file pendant un temps borné. Renvoie (envoyés, restants)."""
    if not ready():
        return 0, _due(queryset).count()
    limit = time.monotonic() + seconds
    sent = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while time.monotonic() < limit:
            batch = _claim(queryset, WORKERS)
            if not batch:
                if not _due(queryset).exists():
                    break
                continue
            outcomes = list(pool.map(lambda item: _post(item.recipient_phone, item.body), batch))
            throttled = False
            for item, (status, reference, error) in zip(batch, outcomes):
                if status == 'pending':
                    throttled = True
                    if item.tries >= MAX_ATTEMPTS:
                        status = 'failed'
                now = timezone.now()
                type(item).objects.filter(pk=item.pk, status='sending').update(
                    status=status, provider_id=reference or None, error=error or None, modified=now,
                    sent_at=now if status == 'sent' else None)
                sent += status == 'sent'
            if throttled:
                break
    return sent, _due(queryset).count()


def queue(queryset):
    """Demander l'envoi de messages préparés ou réessayer ceux que le prestataire a refusés."""
    now = timezone.now()
    return queryset.filter(Q(status='failed') | Q(status='pending', queued_at=None)).update(
        status='pending', queued_at=now, attempts=0, error=None, modified=now)


def school_scope(school):
    """Périmètre financier d'une école hors requête web."""
    students = Student.objects.filter(
        admission_student__choosen_department__institute=school,
    ).select_related('admission_student__choosen_department', 'extended_profile')
    return SimpleNamespace(school=school, students=students, invoices=FeeInvoice.objects.filter(
        institute=school, student__admission_student__choosen_department__institute=school,
    ).select_related('student__admission_student', 'fee_schedule'))


def arrears(space, session=None):
    """Solde échu par élève : factures en retard et reliquat hors factures."""
    from .billing import PAYABLE, balances
    from .views_finance import legacy_balances

    students = space.students
    if session:
        students = students.filter(ac_session=session)
    # Un élève facturé est suivi par ses factures : le tarif général ne s'y ajoute pas.
    billed = space.invoices.exclude(status__in=('draft', 'cancelled')).order_by().values('student_id')
    amounts = {}
    for row in legacy_balances(space, students.exclude(pk__in=billed)):
        if row['reste'] > 0:
            amounts[row['student'].pk] = row['reste']
    for invoice in balances(space.invoices.filter(status__in=PAYABLE, student__in=students)):
        # Un règlement à rapprocher n'autorise aucune réclamation automatique.
        if invoice.reconciliation:
            amounts[invoice.student_id] = None
        elif invoice.overdue_amount and amounts.get(invoice.student_id, 0) is not None:
            amounts[invoice.student_id] = amounts.get(invoice.student_id, 0) + invoice.overdue_amount
    owed = {pk: amount for pk, amount in amounts.items() if amount}
    return [(student, owed[student.pk]) for student in students.filter(pk__in=owed)]


def reminder_text(template, student, amount, school):
    text = template.strip() or DEFAULT_REMINDER
    for key, value in {'{eleve}': student.admission_student.name, '{montant}': f'{amount:.0f}',
                       '{ecole}': school.name}.items():
        text = text.replace(key, value)
    return plain(text)


def prepare(school, category, entries, user=None, queued=False):
    """Créer les messages à partir de triplets (élève, texte, téléphone)."""
    now = timezone.now()
    return SMSMessage.objects.bulk_create([SMSMessage(
        institute=school, direction='outbound', category=category, status='pending', student=student,
        recipient_phone=phone, recipient_name=student.admission_student.name[:150], body=body,
        sms_count=max(1, calculate_sms_segments(body)['segments']), sent_by=user,
        queued_at=now if queued else None) for student, body, phone in entries])


def run_reminders(today=None):
    """Exécuter une seule fois par mois chaque relance activée par une école."""
    from .school_setup import school_session

    today = today or timezone.localdate()
    month = today.replace(day=1)
    due = AutoReminderSchedule.objects.filter(
        is_active=True, institute__active=True, day_of_month__lte=today.day,
    ).filter(Q(last_run_on=None) | Q(last_run_on__lt=month))
    created = 0
    for pk in list(due.values_list('pk', flat=True)):
        with transaction.atomic():
            item = due.select_for_update(of=('self',)).select_related('institute').filter(pk=pk).first()
            if not item:
                continue
            school = item.institute
            entries, seen = [], set()
            for student, amount in arrears(school_scope(school), school_session(school)):
                phone = phone_of(student)
                body = reminder_text(item.message_template, student, amount, school)
                if phone and (phone, body) not in seen:
                    seen.add((phone, body))
                    entries.append((student, body, phone))
            created += len(prepare(school, 'relance', entries, item.created_by, queued=True))
            item.last_run_on = today
            item.save(update_fields=['last_run_on'])
    return created


def daily(seconds=8):
    """Traitement quotidien : préparer les relances du jour puis vider les files."""
    from .visits import purge

    purge()
    if not ready():
        return dict(relances=0, envoyes=0, restants=0)
    created = run_reminders()
    sent, left = send_queued(SMSMessage.objects.filter(institute__active=True), seconds)
    more, waiting = send_queued(SMSTransactionNotification.objects.all(), seconds / 2)
    return dict(relances=created, envoyes=sent + more, restants=left + waiting)


def signature_valid(request):
    """Signature du prestataire : adresse complète et champs triés, HMAC-SHA1."""
    token = config()[1]
    given = request.headers.get('X-Twilio-Signature', '')
    if not token or not given:
        return False
    address = os.getenv('TWILIO_WEBHOOK_URL', '').strip() or request.build_absolute_uri()
    text = address + ''.join(
        key + value for key in sorted(request.POST) for value in sorted(set(request.POST.getlist(key))))
    expected = base64.b64encode(hmac.new(token.encode(), text.encode(), hashlib.sha1).digest())
    return secrets.compare_digest(expected, given.encode())


@csrf_exempt
@require_POST
def receive_sms(request):
    """Réponse d'un parent, classée dans la boîte de l'école qui lui a écrit en dernier."""
    if not signature_valid(request):
        raise Http404
    phone = mobile(request.POST.get('From', ''))
    body = request.POST.get('Body', '').strip()[:1600]
    reference = request.POST.get('MessageSid', '')[:64]
    account = request.POST.get('AccountSid', '')
    if phone and reference and account == config()[0]:
        last = SMSMessage.objects.filter(
            direction='outbound', recipient_phone=phone, status='sent', institute__isnull=False,
        ).order_by(F('sent_at').desc(nulls_last=True), '-pk').first()
        known = SMSMessage.objects.filter(direction='inbound', provider_id=reference).exists()
        # Sans école identifiable, rien n'est affiché à une autre école.
        if last and not known:
            SMSMessage.objects.create(
                institute=last.institute, direction='inbound', category='reception', status='received',
                recipient_phone=phone, recipient_name=last.recipient_name, student=last.student,
                body=body or '(message vide)', provider_id=reference)
    return HttpResponse('<Response></Response>', content_type='text/xml')
