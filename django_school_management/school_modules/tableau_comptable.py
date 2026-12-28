"""Tableau de bord comptable : recettes, restes, prévisions et rapprochement avec la caisse."""
from collections import defaultdict
from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import DecimalField, Exists, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .billing import PAYABLE, balances, payment_parts
from .encaissement import CLOSED, NATURE_ORDER, cash_in, cash_out, nature
from .fee_rules import previously_billed
from .models import CashMovement, FeeInvoice, OnlinePayment, PaymentAllocation, StudentExtendedProfile, TuitionPayment
from .planning import selected
from .services import fill_sheet, workbook_response
from .views_finance import finance_required, legacy_balances, billed_this_year, school_students

UNKNOWN = 'À rapprocher'
IN_SCHOOL = 'student__admission_student__choosen_department__institute'


def receipts(school, start, end):
    """Recettes nettes de la période : (jour, nature, montant). Un remboursement ou une suppression n'y figure pas."""
    payments = list(PaymentAllocation.objects.filter(
        transaction_status='completed', payment_date__date__range=(start, end), **{IN_SCHOOL: school}))
    kinds, owners = {}, {}
    for pk, student, kind in FeeInvoice.objects.filter(
            institute=school, student__in={p.student_id for p in payments}).values_list('pk', 'student_id', 'invoice_type'):
        kinds[str(pk)] = kind
        owners.setdefault(student, set()).add(str(pk))
    for payment in payments:
        day = timezone.localtime(payment.payment_date).date()
        parts = payment_parts(payment, owners.get(payment.student_id, set()))
        if not parts:
            yield day, UNKNOWN, payment.amount
        for key, amount in parts.items():
            yield day, nature(kinds[key]), amount
    for day, kind, amount in TuitionPayment.objects.filter(
            is_deleted=False, payment_date__range=(start, end), **{IN_SCHOOL: school}
            ).values_list('payment_date', 'payment_type', 'amount'):
        yield day, nature(kind), amount


def income(school, start, end, monthly):
    natures = [*NATURE_ORDER, UNKNOWN]
    rows = defaultdict(lambda: dict.fromkeys(natures, 0))
    for day, name, amount in receipts(school, start, end):
        rows[day.replace(day=1) if monthly else day][name] += amount
    totals = {name: sum(row[name] for row in rows.values()) for name in natures}
    if not totals[UNKNOWN]:
        natures = natures[:-1]
    lines = [dict(day=day, cells=[row[name] for name in natures], total=sum(row.values()))
             for day, row in sorted(rows.items(), reverse=True)]
    return natures, lines, [totals[name] for name in natures], sum(totals.values())


def recovery(space):
    """Par classe, pour l'année : attendu, encaissé et reste, factures et droits hors facture réunis."""
    rows = defaultdict(lambda: [0, 0])
    forecast = defaultdict(int)
    if not space.session:
        return [], [0, 0, 0, None], []
    students = school_students(space).filter(ac_session=space.session)

    def label(student):
        return str(student.admission_student.choosen_department or 'Sans classe')

    invoices = previously_billed(FeeInvoice.objects.filter(institute=space.school, student__in=students), space.session.pk)
    for invoice in balances(invoices.filter(status__in=(*PAYABLE, 'paid')).select_related(
            'student__admission_student__choosen_department')):
        row = rows[label(invoice.student)]
        row[0] += invoice.total_amount
        row[1] += min(invoice._allocated, invoice.total_amount)
        for day, amount in invoice.unpaid:
            forecast[day] += amount
    # Versements directs de l'année : attendus et encaissés à la fois. Le tarif facturé en est déjà diminué.
    for payment in TuitionPayment.objects.filter(
            Q(ac_session=None) | Q(ac_session=space.session), is_deleted=False, student__in=students,
            ).select_related('student__admission_student__choosen_department'):
        row = rows[label(payment.student)]
        row[0] += payment.amount
        row[1] += payment.amount
    unbilled = space.current_students.exclude(pk__in=billed_ids(space))
    for item in legacy_balances(space, unbilled):
        if item['reste']:
            rows[label(item['student'])][0] += item['reste']
    classes = [dict(name=name, due=due, paid=paid, rest=due - paid, rate=rate(paid, due))
               for name, (due, paid) in sorted(rows.items())]
    due, paid = sum(r['due'] for r in classes), sum(r['paid'] for r in classes)
    months, today = defaultdict(int), timezone.localdate()
    for day, amount in forecast.items():
        months[None if day < today else day.replace(day=1)] += amount
    return classes, [due, paid, due - paid, rate(paid, due)], sorted(months.items(), key=lambda m: m[0] or date.min)


def billed_ids(space):
    return space.current_students.filter(Exists(billed_this_year(space))).values('pk')


def rate(paid, due):
    return round(paid * 100 / due, 1) if due else None


def reconciliation(school, start, end):
    """Versements en espèces de la période comparés aux mouvements de caisse qui les portent."""
    rows, cash, counted = [], 0, 0
    sources = (
        ('facture', PaymentAllocation.objects.filter(payment_date__date__range=(start, end),
                                                     transaction_status__in=('completed', 'refunded')),
         lambda p: p.transaction_status == 'completed', lambda p: timezone.localtime(p.payment_date).date()),
        ('direct', TuitionPayment.objects.filter(payment_date__range=(start, end)),
         lambda p: not p.is_deleted, lambda p: p.payment_date),
    )
    for kind, queryset, valid, day in sources:
        field = 'cash_movements__amount'
        for payment in queryset.filter(payment_method='especes', **{IN_SCHOOL: school}).select_related(
                'student__admission_student').annotate(
                    entered=Coalesce(Sum(field, filter=Q(cash_movements__movement_type='inflow')), 0, output_field=_money()),
                    left=Coalesce(Sum(field, filter=Q(cash_movements__movement_type='outflow')), 0, output_field=_money()),
                ).order_by('pk'):
            expected, found = payment.amount if valid(payment) else 0, payment.entered - payment.left
            cash += expected
            counted += found
            if expected != found:
                rows.append(dict(kind=kind, payment=payment, day=day(payment), expected=expected, found=found,
                                 gap=expected - found, valid=valid(payment)))
    loose = CashMovement.objects.filter(
        session__institute=school, movement_type='inflow', related_payment=None, related_tuition=None,
        session__session_date__range=(start, end)).aggregate(total=Sum('amount'))['total'] or 0
    return dict(rows=sorted(rows, key=lambda r: r['day'], reverse=True), expected=cash, found=counted,
                gap=cash - counted, loose=loose)


def _money():
    return DecimalField(max_digits=14, decimal_places=2)


def _period(request, space):
    today = timezone.localdate()
    start, end = today.replace(day=1), today
    try:
        start = date.fromisoformat(request.GET['du']) if request.GET.get('du') else start
        end = date.fromisoformat(request.GET['au']) if request.GET.get('au') else end
        if start > end or end - start > timedelta(days=1100):
            raise ValueError
    except ValueError:
        messages.error(request, 'Période non valide : trois ans au plus, du plus ancien au plus récent.')
        start, end = today.replace(day=1), today
    return start, end


@finance_required
@never_cache
def tableau_comptable(request):
    space = request.space
    start, end = _period(request, space)
    monthly = request.GET.get('pas') == 'mois'
    natures, lines, totals, total = income(space.school, start, end, monthly)
    classes, overall, forecast = recovery(space)
    till = reconciliation(space.school, start, end) if 'caisse' not in space.denied else None
    refunds = PaymentAllocation.objects.filter(transaction_status='refunded', refunds__processed_at__date__range=(start, end),
                                               **{IN_SCHOOL: space.school}).aggregate(s=Sum('refunds__amount'))['s'] or 0
    old = StudentExtendedProfile.objects.filter(student__in=space.current_students).aggregate(
        s=Sum('droit_examen_paye'))['s'] or 0
    if 'export' in request.GET:
        return _workbook(start, end, monthly, natures, lines, classes, forecast, till)
    return render(request, 'school_modules/tableau_comptable.html', dict(
        space=space, start=start, end=end, monthly=monthly, natures=natures, lines=lines, totals=totals, total=total,
        classes=classes, overall=overall, forecast=forecast, till=till, refunds=refunds, old=old,
        online=OnlinePayment.objects.filter(institute=space.school, status=OnlinePayment.REVIEW).count(),
        can_attach=space.can_collect and till is not None))


def _workbook(start, end, monthly, natures, lines, classes, forecast, till):
    import openpyxl

    book = openpyxl.Workbook()
    sheets = [
        ('Recettes', ['Mois' if monthly else 'Jour', *natures, 'Total (FCFA)'],
         [[line['day'], *line['cells'], line['total']] for line in lines]),
        ('Restes par classe', ['Classe', 'Attendu (FCFA)', 'Encaissé (FCFA)', 'Reste (FCFA)', 'Recouvrement (%)'],
         [[r['name'], r['due'], r['paid'], r['rest'], r['rate']] for r in classes]),
        ('Échéances', ['Mois', 'À encaisser (FCFA)'],
         [['En retard' if month is None else f'{month:%m/%Y}', amount] for month, amount in forecast]),
    ]
    if till is not None:
        sheets.append(('Caisse à rapprocher', ['Reçu', 'Jour', 'Élève', 'Versement (FCFA)', 'En caisse (FCFA)', 'Écart (FCFA)'],
                       [[r['payment'].receipt_number, r['day'], r['payment'].student.admission_student.name, r['expected'],
                         r['found'], r['gap']] for r in till['rows']]))
    for index, (title, headers, rows) in enumerate(sheets):
        sheet = book.active if not index else book.create_sheet()
        sheet.title = title
        fill_sheet(sheet, headers, rows)
    return workbook_response(book, f'tableau-comptable-{start}-{end}.xlsx')


@finance_required
@transaction.atomic
def cash_attach(request):
    """Rattacher un versement en espèces, ou sa sortie, à la caisse ouverte de l'utilisateur."""
    space = request.space
    if request.method != 'POST' or not space.can_collect:
        raise PermissionDenied
    model = PaymentAllocation if request.POST.get('source') == 'facture' else TuitionPayment
    try:
        payment = selected(model.objects.select_for_update(of=('self',)).filter(
            payment_method='especes', **{IN_SCHOOL: space.school}), request.POST.get('versement'))
        if space.policy.finance_mode != 'open':
            raise ValidationError(CLOSED)
        valid = payment.transaction_status == 'completed' if model is PaymentAllocation else not payment.is_deleted
        if not (cash_in if valid else cash_out)(payment, space.school, request.user):
            raise ValidationError('Ouvrez votre caisse. Pour une sortie, son solde doit couvrir le montant.')
        messages.success(request, f'{payment.receipt_number} est à jour dans la caisse.')
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect(reverse('school_modules:tableau_comptable') + '#caisse')
