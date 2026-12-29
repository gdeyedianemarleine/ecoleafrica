"""États complets de la comptabilité : recherche, pagination et export."""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q, Sum
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from django_school_management.result.models import Result
from django_school_management.students.models import Student

from .billing import PAYABLE, balances
from .fee_rules import EXAM_KINDS
from .models import FeeReduction, InKindFee, PaymentAllocation, PreviousYearBalance, TuitionPayment
from .services import export_tabular_response
from .views_finance import direct_balances, finance_required, legacy_balances, school_expenses, visible_expenses, without_payment

LISTS = {
    'versements': 'Recherche de versements',
    'supprimes': 'Versements supprimés',
    'reductions': 'Bénéficiaires de réductions',
    'abandons': 'Élèves sortis et leurs versements',
    'sans-versement': 'Inscrits sans aucun versement',
    'reliquats': 'Reliquats de l’année en cours',
    'reliquats-passes': 'Reliquats des années passées',
    'depenses': 'Dépenses et salaires enregistrés',
    'nature': 'Frais en nature',
    'etat': 'Versements de l’État',
}


def lists_for(space):
    """La créance sur l'État n'est pas ouverte à la caisse."""
    from .subventions import manages
    return LISTS if manages(space) else {k: v for k, v in LISTS.items() if k != 'etat'}


PUPIL = 'admission_student__choosen_department__institute'


def carry_balance(institute, student, target):
    """Conserver la dette de l'année quittée et y rattacher les règlements et notes sans année."""
    old = student.ac_session
    if not old or old == target:
        return
    space = SimpleNamespace(school=institute, students=Student._base_manager.filter(pk=student.pk).select_related(
        'admission_student__choosen_department', 'extended_profile'))
    billed = student.fee_invoices.filter(
        institute=institute).filter(Q(ac_session=old) | Q(ac_session=None, fee_schedule__academic_session=old)).exclude(
        status__in=('draft', 'cancelled')).exclude(invoice_type__in=EXAM_KINDS).exists()
    row = None if billed else next(legacy_balances(space), None)
    if row and row['du']:
        PreviousYearBalance.objects.get_or_create(
            institute=institute, student=student, ac_session=old,
            defaults=dict(due=row['du'], reduction=row['reduction'],
                          classroom=str(row['student'].admission_student.choosen_department)[:120]))
    TuitionPayment.objects.filter(student=student, ac_session=None).update(ac_session=old)
    FeeReduction.objects.filter(student=student, ac_session=None).update(ac_session=old)
    Result.every_year.filter(student=student, ac_session=None).update(ac_session=old)


def previous_balances(space):
    """Restes dus au titre des années antérieures : (élève, année, dû, réglé, reste, origine)."""
    saved = list(PreviousYearBalance.objects.filter(institute=space.school, student__in=space.students).select_related(
        'student__admission_student__choosen_department', 'ac_session'))
    paid = {}
    for row in TuitionPayment.objects.filter(
        is_deleted=False, student__in=[item.student_id for item in saved], ac_session__isnull=False,
    ).order_by().values('student_id', 'ac_session_id').annotate(total=Sum('amount')):
        paid[row['student_id'], row['ac_session_id']] = row['total']
    for item in saved:
        due = item.due - item.reduction
        settled = min(due, paid.get((item.student_id, item.ac_session_id), Decimal(0)))
        if due > settled:
            yield item.student, item.ac_session, due, settled, due - settled, 'Hors facture'
    if not space.session:
        return
    invoices = space.invoices.filter(
        Q(ac_session__year__lt=space.session.year)
        | Q(ac_session=None, fee_schedule__academic_session__year__lt=space.session.year),
        status__in=PAYABLE, student__in=space.students,
    ).select_related('fee_schedule__academic_session', 'ac_session')
    for invoice in balances(invoices):
        rest = invoice.total_amount - invoice._allocated
        if rest > 0:
            yield (invoice.student, invoice.year, invoice.total_amount, invoice._allocated, rest,
                   'À rapprocher' if invoice.reconciliation else f'Facture {invoice.invoice_number}')


def _identity(student):
    person = student.admission_student
    return [student.registration_number or student.temporary_id or student.roll or '', person.name,
            str(person.choosen_department or '')]


def _cell(value):
    """Montants en nombres entiers et dates lisibles, à l'écran comme dans le classeur."""
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime('%d/%m/%Y %H:%M')
    if isinstance(value, date):
        return value.strftime('%d/%m/%Y')
    return '' if value is None else value


ID = ['Matricule', 'Élève', 'Classe']


def _find(queryset, query, *fields):
    condition = Q()
    for field in fields:
        condition |= Q(**{field + '__icontains': query})
    return queryset.filter(condition) if query else queryset


def _rows(space, kind, query):
    """En-têtes, lignes et rang de la colonne à totaliser."""
    school = space.school
    if kind == 'etat':
        from .subventions import payment_rows
        return payment_rows(school, query)
    names = ('student__admission_student__name', 'student__registration_number')
    pupils = 'student__admission_student__choosen_department'
    if kind in ('versements', 'supprimes'):
        data = _find(TuitionPayment.objects.filter(**{'student__' + PUPIL: school}, is_deleted=kind == 'supprimes'),
                     query, 'receipt_number', *names).select_related(
                         pupils, 'recorded_by', 'deleted_by', 'ac_session').order_by('-payment_date', '-pk')
        headers = ['Reçu', 'Date', *ID, 'Type', 'Mode', 'Année réglée', 'Montant (FCFA)', 'Saisi par']
        rows = [[p.receipt_number, p.payment_date, *_identity(p.student), p.get_payment_type_display(),
                 p.get_payment_method_display(), str(p.ac_session or 'En cours'), p.amount, str(p.recorded_by or '')]
                for p in data]
        if kind == 'versements':
            # Même total que les recettes : directs et règlements de facture réunis.
            bills = _find(PaymentAllocation.objects.filter(**{'student__' + PUPIL: school}, transaction_status='completed'),
                          query, 'receipt_number', *names).select_related(pupils, 'processed_by').order_by('-payment_date', '-pk')
            rows += [[p.receipt_number, timezone.localtime(p.payment_date).date(), *_identity(p.student),
                      'Règlement de facture', p.get_payment_method_display(), 'Selon les factures', p.amount,
                      str(p.processed_by or '')] for p in bills]
            rows.sort(key=lambda row: row[1], reverse=True)
        if kind == 'supprimes':
            headers += ['Supprimé par', 'Supprimé le']
            for row, p in zip(rows, data):
                row += [str(p.deleted_by or ''), p.deleted_at]
        return headers, rows, 8
    if kind == 'reductions':
        data = _find(FeeReduction.objects.filter(**{'student__' + PUPIL: school}), query, 'reason', *names)
        data = data.select_related(pupils, 'granted_by', 'cancelled_by').order_by('-created')
        return ([*ID, 'Type', 'Montant (FCFA)', 'Motif', 'État', 'Accordée par', 'Annulée par', 'Annulée le'],
                [[*_identity(r.student), r.get_reduction_type_display(), r.amount, r.reason,
                  'Active' if r.is_active else 'Annulée', str(r.granted_by or ''), str(r.cancelled_by or ''), r.cancelled_at]
                 for r in data], None)
    if kind == 'abandons':
        from .transfers import departed
        moved = set(departed(Student._base_manager.filter(**{PUPIL: school})).values_list('pk', flat=True))
        data = _find(Student._base_manager.filter(Q(is_dropped=True) | Q(is_alumni=True), **{PUPIL: school}), query,
                     'admission_student__name', 'registration_number').select_related(
                         'admission_student__choosen_department', 'ac_session').prefetch_related(
                         Prefetch('tuition_payments', TuitionPayment.objects.filter(is_deleted=False), 'kept_payments'),
                         Prefetch('payment_allocations', PaymentAllocation.objects.filter(transaction_status='completed'), 'kept_bills')
                         ).order_by('admission_student__name')
        return ([*ID, 'Année', 'Situation', 'Versements', 'Total versé (FCFA)'],
                [[*_identity(s), str(s.ac_session or ''), 'Transféré' if s.pk in moved else 'Abandon' if s.is_dropped else 'Ancien élève',
                  ', '.join(p.receipt_number for p in (*s.kept_payments, *s.kept_bills)),
                  sum(p.amount for p in (*s.kept_payments, *s.kept_bills))]
                 for s in data], 6)
    if kind in ('sans-versement', 'reliquats'):
        students = _find(space.current_students, query, 'admission_student__name', 'registration_number')
        rows = (without_payment if kind == 'sans-versement' else direct_balances)(space, students)
        return ([*ID, 'Contact', 'Dû (FCFA)', 'Réduction', 'Versé', 'Reste (FCFA)'],
                [[*_identity(r['student']), r['student'].guardian_mobile
                  or r['student'].admission_student.guardian_mobile_number or '', r['du'], r['reduction'], r['paid'],
                  r['reste']] for r in rows], 7)
    if kind == 'reliquats-passes':
        word = query.casefold()
        rows = [[*_identity(s), str(year), due, paid, rest, source]
                for s, year, due, paid, rest, source in previous_balances(space)]
        return ([*ID, 'Année due', 'Net dû (FCFA)', 'Réglé', 'Reste (FCFA)', 'Origine'],
                [r for r in rows if word in f'{r[0]} {r[1]}'.casefold()], 6)
    if kind == 'depenses':
        data = school_expenses(school)
        if query and not space.payroll:
            data = data.exclude(category='salaire')  # la recherche d'un nom ne doit pas révéler son salaire
        data = visible_expenses(space, _find(data, query, 'label', 'beneficiary').select_related('recorded_by'))
        return (['Date', 'Catégorie', 'Libellé', 'Bénéficiaire', 'Montant (FCFA)', 'Saisi par'],
                [[e.expense_date, e.get_category_display(), e.label, e.beneficiary, e.amount, str(e.recorded_by or '')]
                 for e in data], 4)
    data = _find(InKindFee.objects.filter(**{'student__' + PUPIL: school}), query, 'item_name', *names)
    data = data.select_related(pupils)
    return ([*ID, 'Article', 'Quantité', 'Remis le', 'Observation'],
            [[*_identity(f.student), f.item_name, f.quantity, f.delivery_date, f.note] for f in data], 4)


@finance_required
@never_cache
@require_GET
def finance_list(request, kind):
    space = request.space
    lists = lists_for(space)
    if kind not in lists:
        raise Http404
    query = request.GET.get('q', '').strip()[:80]
    headers, rows, column = _rows(space, kind, query)
    if 'export' in request.GET:
        if not space.can_export:
            raise PermissionDenied
        return export_tabular_response(f'comptabilite-{kind}.xlsx', headers, rows, LISTS[kind])
    rows = [[_cell(value) for value in row] for row in rows]
    return render(request, 'school_modules/finance_list.html', dict(
        lists=lists, kind=kind, title=LISTS[kind], headers=headers, query=query, count=len(rows),
        total=sum(row[column] for row in rows) if column is not None else None,
        total_label=headers[column] if column is not None else '',
        page=Paginator(rows, 50).get_page(request.GET.get('page')),
    ))
