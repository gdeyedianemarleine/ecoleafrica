"""Dossier d’encaissement limité à l’établissement et à l’année du dossier élève."""
from hashlib import sha256

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.utils.text import slugify
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .billing import balances, PAYABLE
from .fee_rules import billing_students, previously_billed, student_terms, student_quote, issue_student_fees
from .models import FeeInvoice, FeeSchedule, PaymentAllocation

LABELS = dict(FeeInvoice.INVOICE_TYPE_CHOICES, tuition='Scolarité annuelle')


def matching_students(students, query):
    terms = slugify(query, allow_unicode=False).split('-')
    # Même recherche sans accents et sans ordre imposé que dans les effectifs.
    # Ne charger les fiches complètes que pour la page affichée.
    rows = students.order_by('admission_student__name', '-ac_session_id', 'pk').values_list(
        'pk', 'admission_student__name', 'registration_number', 'temporary_id'
    )
    ids = []
    if any(terms):
        for pk, name, number, temp in rows.iterator(chunk_size=500):
            text = slugify(f'{name} {number or ""} {temp or ""}')
            if all(part in text for part in terms):
                ids.append(pk)
    return ids


def find_student(request, invoices):
    space = request.space
    students = billing_students(space.students).select_related('ac_session')
    invoice = request.GET.get('invoice')
    key = request.GET.get('student')
    if invoice:
        if not invoice.isdecimal() or len(invoice) > 18:
            raise Http404
        owner = get_object_or_404(invoices, pk=invoice).student_id
        if key and str(owner) != key:
            raise Http404
        key = str(owner)
    if key:
        if not key.isdecimal() or len(key) > 18:
            raise Http404
        return get_object_or_404(students, pk=key), {}
    query = ' '.join(request.GET.get('q', '').split())[:100]
    results = None
    if query:
        ids = matching_students(students, query)
        results = Paginator(ids, 12).get_page(request.GET.get('page'))
        results.object_list = list(students.filter(pk__in=results.object_list).order_by(
            'admission_student__name', '-ac_session_id', 'pk'))
    return None, {'search_name': query, 'matches': results}


def _version(student, schedule, charges, options):
    payload = (student.pk, student.ac_session_id, schedule.pk, schedule.modified.isoformat(),
               sorted(charges.items()), sorted(options.items()))
    return sha256(repr(payload).encode()).hexdigest()


@transaction.atomic
def issue(request, student):
    schedule, charges, options = student_quote(request.space, student, lock=True)
    if not schedule or request.POST.get('quote') != _version(student, schedule, charges, options):
        raise ValidationError('Le tarif ou les factures ont changé. Vérifiez le nouveau détail.')
    selected = set(request.POST.getlist('option'))
    if not selected <= options.keys():
        raise ValidationError('Option non disponible pour ce dossier.')
    lines = {**charges, **{k: v for k, v in options.items() if k in selected}}
    if not lines:
        raise ValidationError('Sélectionnez au moins un frais.')
    due = forms.DateField(input_formats=['%Y-%m-%d']).clean(request.POST.get('due_date'))
    if due < timezone.localdate():
        raise ValidationError('Choisissez une échéance à partir d’aujourd’hui.')
    return issue_student_fees(request.space, student, schedule, lines, due)


def account(space, student, invoice_id):
    level, status = student_terms(student)
    base = space.invoices.filter(student=student, status__in=(*PAYABLE, 'paid'))
    scoped = previously_billed(base, student.ac_session_id)
    older = bool(invoice_id and not scoped.filter(pk=invoice_id).exists())
    if older:
        scoped = base.filter(pk=invoice_id)
    bills = balances(scoped.order_by('due_date', 'pk'))
    for bill in bills:
        bill.label = LABELS.get(bill.invoice_type, bill.invoice_type)
    charges, options, schedule, warning = {}, {}, None, ''
    if not older:
        try:
            schedule, charges, options = student_quote(space, student)
        except ValidationError as exc:
            warning = ' '.join(exc.messages)
    # Les factures d’examen ne portent que sur la part non réglée à l’inscription.
    # Afficher le coût complet et l’avance, sans la déduire deux fois.
    advance = 0
    if schedule:
        exam = 'bepc' if level == '3eme' else 'bac' if level in ('TleA', 'TleC', 'TleD') else None
        if exam and not any(b.invoice_type == 'total' or (
            b.invoice_type == exam and b.fee_schedule_id != schedule.pk
        ) for b in bills):
            profile = getattr(student, 'extended_profile', None)
            advance = min(getattr(schedule, exam + '_fee'), getattr(profile, 'droit_examen_paye', 0))
    paid = sum(b.paid_amount for b in bills)
    billed = sum(b.total_amount for b in bills)
    outstanding = sum(b.remaining_balance for b in bills)
    pending = sum(charges.values())
    direct = student.tuition_payments.filter(is_deleted=False).aggregate(total=Sum('amount'))['total']
    return {
        'pupil': student, 'level_name': dict(FeeSchedule.LEVEL_CHOICES).get(level, level),
        'assignment_name': dict(FeeSchedule.ASSIGNMENT_STATUS_CHOICES)[status],
        'bills': bills, 'older': older, 'paid': paid + advance, 'advance': advance, 'billed': billed,
        'to_pay': outstanding + pending, 'fees': billed + pending + advance, 'direct': direct,
        'outstanding': outstanding, 'pending': pending, 'schedule': schedule, 'warning': warning,
        'reconcile': any(b.reconciliation for b in bills),
        'quote': _version(student, schedule, charges, options) if schedule else '',
        'charges': [(LABELS[k], amount) for k, amount in charges.items()],
        'options': [(k, LABELS[k], amount) for k, amount in options.items()],
        'today_iso': timezone.localdate().isoformat(),
        'receipts': PaymentAllocation.objects.filter(student=student, transaction_status='completed'
                                                    ).order_by('-payment_date', '-pk')[:5],
    }
