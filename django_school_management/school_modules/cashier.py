"""Dossier d’encaissement limité à l’établissement et à l’année du dossier élève."""
from types import SimpleNamespace
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.utils.text import slugify
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .billing import balances, PAYABLE
from .encaissement import NATURE_ORDER, add_months, due_date, issue_charges, nature, quote, version
from .examens_frais import exam_due, exam_kind, tracks
from .fee_rules import billing_students, previously_billed, student_terms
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
        from .views_finance import school_students

        if not key.isdecimal() or len(key) > 18:
            raise Http404
        # Un élève sorti garde ses dettes : son dossier s'ouvre, sans nouveau frais.
        students = billing_students(school_students(space)).select_related(
            'ac_session', 'admission_student__choosen_department')
        return get_object_or_404(students, pk=key), {}
    query = ' '.join(request.GET.get('q', '').split())[:100]
    results = None
    if query:
        ids = matching_students(students, query)
        results = Paginator(ids, 12).get_page(request.GET.get('page'))
        results.object_list = list(students.filter(pk__in=results.object_list).order_by(
            'admission_student__name', '-ac_session_id', 'pk'))
    return None, {'search_name': query, 'matches': results}


@transaction.atomic
def issue(request, student):
    schedule, charges, options = quote(request.space, student, lock=True)
    if request.POST.get('quote') != version(student, schedule, charges, options):
        raise ValidationError('Le tarif ou les factures ont changé. Vérifiez le nouveau détail.')
    selected = set(request.POST.getlist('option'))
    if not selected <= options.keys():
        raise ValidationError('Option non disponible pour ce dossier.')
    lines = {**charges, **{k: v for k, v in options.items() if k in selected}}
    if not lines:
        raise ValidationError('Sélectionnez au moins un frais.')
    return issue_charges(request.space, student, schedule, lines, due_date(request.POST.get('due_date')))


def previous_debts(space, student):
    """Restes des années passées de cet élève : (année, reste, origine, facture)."""
    from .finance_lists import previous_balances
    from .views_finance import school_students
    scope = SimpleNamespace(school=space.school, session=space.session, students=school_students(space).filter(pk=student.pk),
                            invoices=space.invoices.filter(student=student))
    numbers = dict(scope.invoices.values_list('invoice_number', 'pk'))
    return [dict(year=year, rest=rest, origin=origin, invoice=numbers.get(origin.removeprefix('Facture ')))
            for _, year, _, _, rest, origin in previous_balances(scope)]


def dues(bills, charges, options):
    """Lignes encaissables regroupées par nature : factures émises puis frais à facturer."""
    rows = [dict(key=f'f{b.pk}', kind=b.invoice_type, label=b.label, detail=b.invoice_number, total=b.total_amount,
                 paid=b.paid_amount, rest=b.remaining_balance, due=b.first_due, late=b.overdue_amount, bill=b)
            for b in bills if b.remaining_balance and b.status != 'paid']
    rows += [dict(key=f'n{k}', kind=k, label=LABELS[k], detail='À facturer', total=amount, paid=0, rest=amount, new=True)
             for k, amount in charges.items()]
    rows += [dict(key=f'n{k}', kind=k, label=LABELS[k], detail='Facultatif, à facturer', total=amount, paid=0,
                  rest=amount, new=True, optional=True) for k, amount in options.items()]
    groups = {}
    for row in rows:
        groups.setdefault(nature(row['kind']), []).append(row)
    return [dict(name=name, rows=groups[name], rest=sum(r['rest'] for r in groups[name] if not r.get('optional')))
            for name in NATURE_ORDER if name in groups]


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
            schedule, charges, options = quote(space, student)
        except ValidationError as exc:
            warning = ' '.join(exc.messages)
    # L'ancien relevé « droits d'examen payés » est déjà déduit de la facture d'examen :
    # l'afficher une seule fois, sans jamais le compter dans les recettes.
    advance = 0
    profile = getattr(student, 'extended_profile', None)
    exam = exam_kind(student, tracks(space.school)) if not older else ''
    due = exam and exam_due(space.school, [student], exam).get(student.pk)
    if due and not any(b.invoice_type == 'total' or (
            b.invoice_type == exam and b.total_amount + due['before'] != due['gross']) for b in bills):
        advance = due['before']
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
        'quote': version(student, schedule, charges, options),
        'charges': [(LABELS[k], amount) for k, amount in charges.items()],
        'options': [(k, LABELS[k], amount) for k, amount in options.items()],
        'today_iso': timezone.localdate().isoformat(),
        'month_iso': add_months(timezone.localdate(), 1).isoformat(),
        'dues': dues(bills, charges, options), 'jeton': uuid4().hex,
        'methods': PaymentAllocation.PAYMENT_METHOD_CHOICES,
        'old_exam': getattr(profile, 'droit_examen_paye', 0) if not older else 0,
        'previous': [] if older else previous_debts(space, student),
        'receipts': PaymentAllocation.objects.filter(student=student, transaction_status='completed'
                                                    ).order_by('-payment_date', '-pk')[:5],
    }
