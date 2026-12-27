"""Paie mensuelle, bulletins, paiements, comptabilité, déclarations et synthèses."""
from datetime import date
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from django_school_management.financial_documents.models import FinancialDocumentTemplate, IssuedFinancialDocument
from django_school_management.financial_documents.payslip_formats import format_choices, payslip_format
from django_school_management.financial_documents.pdf_engine import render_payslip_pdf
from django_school_management.financial_documents.services import (
    build_payslip_snapshot, render_collective_payslips_pdf, render_issued_document_pdf, template_to_style_dict,
)

from ..forms import BudgetForm
from ..models import (
    Declaration, JournalEntry, JournalItem, MonthlyVariable, PaymentBatch, PayrollAudit, PayrollBudget, PayrollLine,
    PayrollRight, PayrollRun, PayrollSettings, PayslipNotice, RegulatoryScale, SalaryPayment, SalaryProfile, StaffDeduction,
    StaffRubric,
)
from ..rights import SALARY_VIEW, allow, capabilities, report_schools, require
from ..services import declarations as filings
from ..services import exports, ledger, notices, payments, reports, runs
from ..services.audit import log
from .common import attempt, back, day_of, month_of, page

RUN_VIEW = ('compute', 'approve')
PDF_PART = 100


# Tableau de bord

ALL_CAPS = [c for c, _ in PayrollRight.CAPABILITIES]


@allow(*ALL_CAPS)
def home(request):
    caps, school = capabilities(request), request.school
    today = timezone.localdate()
    if request.method == 'POST':
        require(request, 'approve')
        form = BudgetForm(request.POST, school=school)
        if form.is_valid():
            budget, _ = PayrollBudget.objects.update_or_create(
                institute=school, month=form.cleaned_data['month'].replace(day=1), defaults={'amount': form.cleaned_data['amount']})
            log(school, request.user, 'budget salarial', budget, request=request)
            messages.success(request, 'Budget enregistré.')
        else:
            messages.error(request, 'Indiquez un mois et un montant corrects.')
        return redirect('payroll:home')
    context = {'initialized': RegulatoryScale.objects.filter(institute=school).exists(), 'period': today.replace(day=1)}
    todo = []
    if 'salary_approve' in caps:
        count = sum(m.objects.filter(institute=school, status='draft').count() for m in (SalaryProfile, StaffRubric, StaffDeduction))
        todo.append((count, 'configuration(s) à approuver', 'payroll:approvals'))
    waiting = MonthlyVariable.objects.filter(institute=school, status='draft')
    kinds = [k for k, _ in MonthlyVariable.KINDS if MonthlyVariable(kind=k).capability in caps]
    if kinds:
        todo.append((waiting.filter(kind__in=kinds).count(), 'élément(s) du mois à valider', 'payroll:monthly'))
    if 'scales' in caps:
        todo.append((RegulatoryScale.objects.filter(institute=school, status='proposed').count(), 'barème(s) à valider', 'payroll:scales'))
    if 'pay_authorize' in caps:
        todo.append((PaymentBatch.objects.filter(institute=school, status='prepared').count(), 'lot(s) de paiement à autoriser', 'payroll:payments'))
    if 'pay_execute' in caps:
        todo.append((SalaryPayment.objects.filter(institute=school, status='prepared', batch__status='authorized').count(),
                     'paiement(s) à effectuer', 'payroll:payments'))
    context['todo'] = [t for t in todo if t[0]]
    if 'reports' in caps:
        try:
            year = int(request.GET.get('annee') or today.year)
            month = int(request.GET.get('mois') or 0)
        except ValueError:
            raise Http404 from None
        if not 2000 <= year <= 2100 or not 0 <= month <= 12:
            raise Http404
        rows, hidden = reports.breakdown(school, year, month, request.GET.get('par', 'function'), bool(caps & SALARY_VIEW))
        schools = []
        others = report_schools(request.user)
        if len(others) > 1:
            schools = [{'name': s.name, 'total': sum(m['cost'] for m in reports.year_totals(s, year).values())} for s in others]
            top = max([1] + [s['total'] for s in schools])
            for s in schools:
                s['width'] = round(s['total'] * 100 / top, 1)
        context.update(data=reports.overview(school, year), rows=rows, hidden=hidden, year=year, month=month, schools=schools,
                       months=enumerate(reports.MONTHS, 1), dimension=request.GET.get('par', 'function'),
                       dimensions=reports.DIMENSIONS.items(), budget_form=BudgetForm(school=school) if 'approve' in caps else None)
    return page(request, 'home', **context)


@allow('reports', export=True)
@require_GET
def home_export(request):
    try:
        year = date(int(request.GET.get('annee') or timezone.localdate().year), 1, 1).year
    except (ValueError, OverflowError):
        raise Http404 from None
    data = reports.overview(request.school, year)
    rows = [[m['label'], (m['actual'] or {}).get('count', 0), (m['actual'] or {}).get('gross', 0), (m['actual'] or {}).get('net', 0),
             (m['actual'] or {}).get('employer', 0), (m['actual'] or {}).get('cost', 0), m['budget'], m['previous'], m['forecast']]
            for m in data['months']]
    sheets = [('Évolution', ['Mois', 'Bulletins', 'Brut', 'Net', 'Charges patronales', 'Coût employeur', 'Budget',
                             'Année précédente', 'Projection'], rows)]
    for key, label in reports.DIMENSIONS.items():
        groups, _ = reports.breakdown(request.school, year, 0, key, bool(capabilities(request) & SALARY_VIEW))
        sheets.append((label, [label, 'Effectif', 'Brut', 'Net', 'Coût employeur'],
                       [[g['label'], g['count'], *(('Confidentiel',) * 3 if g['cost'] is None else (g['gross'], g['net'], g['cost']))] for g in groups]))
    return exports.workbook_response(sheets, f'masse-salariale-{year}')


# Paie mensuelle

def get_run(request, pk):
    return get_object_or_404(PayrollRun.objects.select_related('controlled_by', 'approved_by', 'created_by'), institute=request.school, pk=pk)


@allow(*RUN_VIEW)
@require_GET
def monthly_run(request):
    period = month_of(request)
    current = PayrollRun.objects.filter(institute=request.school, period=period, kind='ordinary').exclude(status='cancelled').first()
    if current and 'choisir' not in request.GET:
        return redirect('payroll:run_detail', current.pk)
    staff = runs.eligible(request.school, period)
    configured = staff.filter(salaries__status='approved', salaries__effective_from__lte=runs.month_end(period)).distinct().count()
    total = staff.count()
    return page(request, 'run_start', period=period, total=total, configured=configured, missing=total - configured,
                pending=MonthlyVariable.objects.filter(institute=request.school, period=period, status='draft').count(),
                problems=runs.scale_problems(request.school, period), payment_date=runs.month_end(period),
                history=PayrollRun.objects.filter(institute=request.school).annotate(count=Count('lines'))[:18])


@allow('compute')
@require_POST
def run_start(request):
    period = month_of(request)
    run = attempt(request, 'Calcul lancé.', runs.start, request.school, period, request.user, day_of(request, 'payment_date')
                  if request.POST.get('payment_date') else None)
    return redirect('payroll:run_detail', run.pk) if run else back(request, 'payroll:monthly_run', mois=f'{period:%Y-%m}')


@allow(*RUN_VIEW)
@require_GET
def run_detail(request, pk):
    run = get_run(request, pk)
    lines = run.lines.select_related('staff', 'entry', 'run').prefetch_related('anomalies')
    state, query = request.GET.get('etat', ''), request.GET.get('q', '').strip()
    if state in ('ok', 'blocked', 'issued', 'error'):
        lines = lines.filter(status=state)
    elif state == 'warning':
        lines = lines.filter(anomalies__severity='warning').distinct()
    if query:
        lines = lines.filter(Q(staff__last_name__icontains=query) | Q(staff__first_names__icontains=query) | Q(staff__matricule__icontains=query))
    listing = Paginator(lines, 50).get_page(request.GET.get('page'))
    counts = runs.progress(run)
    severities = dict(run.anomalies.exclude(line=None).order_by().values_list('severity').annotate(Count('line', distinct=True)))
    channels = PayslipNotice.objects.filter(line__run=run).order_by().values('channel', 'status').annotate(n=Count('pk'))
    names = {f: dict(PayslipNotice._meta.get_field(f).choices) for f in ('channel', 'status')}
    parts = (counts['counts'].get('issued', 0) + PDF_PART - 1) // PDF_PART
    return page(
        request, 'run_detail', run=run, listing=listing, progress=counts, severities=severities, totals=runs.totals(run),
        general=run.anomalies.filter(line=None), state=state, query=query, parts=range(1, parts + 1), part_size=PDF_PART,
        problems=runs.scale_problems(request.school, run.period) if run.status in ('computed', 'controlled') else [],
        accounts_ok=bool(PayrollSettings.of(request.school).accounts_validated_at),
        notices=[(names['channel'][n['channel']], names['status'][n['status']], n['n']) for n in channels],
        related=PayrollRun.objects.filter(institute=request.school, period=run.period).exclude(pk=run.pk),
        **format_choices(request.school))


@allow('compute', 'approve')
@require_POST
def run_step(request, pk):
    """Traite un lot. L’écran rappelle cette adresse jusqu’à la fin, et peut reprendre après une coupure."""
    run = get_run(request, pk)
    if run.status == 'issuing':
        require(request, 'approve')
        return JsonResponse(runs.issue_batch(run, request.user, request=request))
    require(request, 'compute')
    return JsonResponse(runs.compute_batch(run, request.user, request=request))


ACTIONS = {
    'recalculer': ('compute', 'Calcul relancé.', lambda run, user, request: runs.recompute(run, user, request) if run.kind == 'correction'
                   else runs.start(run.institute, run.period, user, request=request)),
    'controler': ('compute', 'Paie contrôlée. Elle peut être approuvée par la direction.', runs.control),
    'approuver': ('approve', 'Paie approuvée. Les bulletins définitifs peuvent être émis.', runs.approve),
    'emettre': ('approve', 'Émission des bulletins lancée.', runs.begin_issue),
    'annuler': ('approve', 'Paie annulée.', lambda run, user, request: runs.cancel(run, user, request.POST.get('reason', ''), request)),
    'completer': ('compute', 'Paie complémentaire ouverte.', runs.complement),
}


@allow('compute', 'approve')
@require_POST
def run_action(request, pk, action):
    if action not in ACTIONS:
        raise Http404
    needed, message, method = ACTIONS[action]
    require(request, needed)
    result = attempt(request, message, method, get_run(request, pk), request.user)
    return redirect('payroll:run_detail', result.pk if isinstance(result, PayrollRun) else pk)


def get_line(request, pk):
    return get_object_or_404(PayrollLine.objects.select_related('run', 'staff', 'entry'), institute=request.school, pk=pk)


@allow(*RUN_VIEW)
@require_GET
def line_detail(request, pk):
    line = get_line(request, pk)
    return page(request, 'line_detail', line=line, anomalies=line.anomalies.all(), payments=line.payments.select_related('batch'),
                replacement=PayrollLine.objects.filter(replaces=line).select_related('run').first(), **format_choices(request.school))


@allow('compute')
@require_POST
def line_correct(request, pk):
    run = attempt(request, 'Correction ouverte. Le bulletin d’origine reste valable jusqu’à l’émission du nouveau.',
                  runs.correct, get_line(request, pk), request.user, request.POST.get('reason', ''))
    return redirect('payroll:run_detail', run.pk) if run else redirect('payroll:line_detail', pk)


def pdf(content, name, download=False):
    response = HttpResponse(content, content_type='application/pdf')
    response['Content-Disposition'] = f'{"attachment" if download else "inline"}; filename="{name}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Robots-Tag'] = 'noindex, noarchive'
    return response


@allow(*RUN_VIEW)
@require_GET
@xframe_options_sameorigin
def line_pdf(request, pk):
    line, fmt = get_line(request, pk), payslip_format(request, request.school)
    download = 'download' in request.GET
    if download:
        check_export(request)
    name = f'bulletin-{line.run.period:%Y-%m}-{line.pk}'
    if line.entry_id:
        document = get_object_or_404(IssuedFinancialDocument, institute=request.school, payroll_entry=line.entry_id)
        return pdf(render_issued_document_pdf(document, request=request, paper_format=fmt), name, download)
    if not line.result:
        raise Http404
    template = FinancialDocumentTemplate.get_or_create_default(request.school, 'payslip', persist=False)
    snapshot = build_payslip_snapshot(runs.make_entry(line, request.user), request.school, template, f'APERÇU-{line.pk}')
    snapshot.update(payment_date='Non réglé', payment_reference='')
    style = template_to_style_dict(template)
    style['optional_fields']['show_stamp'] = False
    style['footer_legal_note'] = 'Aperçu confidentiel. Ce document ne justifie aucun règlement.'
    return pdf(render_payslip_pdf(snapshot, style, paper_format=fmt, badge_text='APERÇU'), name, download)


def check_export(request):
    from django_school_management.school_modules.workspace import workspace
    permissions = workspace(request).permissions
    if permissions and not permissions.can_export:
        raise PermissionDenied


@allow(*RUN_VIEW, export=True)
@require_GET
def run_documents(request, pk):
    """PDF collectif ou archive ZIP, par parties de cent bulletins."""
    run, fmt = get_run(request, pk), payslip_format(request, request.school)
    try:
        part = max(1, int(request.GET.get('partie', 1)))
    except ValueError:
        raise Http404 from None
    entries = list(run.lines.filter(status='issued').values_list('entry_id', flat=True)[(part - 1) * PDF_PART:part * PDF_PART])
    found = {d.payroll_entry_id: d for d in IssuedFinancialDocument.objects.filter(
        institute=request.school, status='issued', payroll_entry__in=entries).select_related('payroll_entry', 'template', 'institute')}
    documents = [found[e] for e in entries if e in found]
    if not documents:
        raise Http404
    log(request.school, request.user, 'export des bulletins', run, after={'bulletins': len(documents), 'format': fmt}, request=request)
    name = f'bulletins-{run.period:%Y-%m}-partie-{part}'
    if request.GET.get('type') != 'zip':
        return pdf(render_collective_payslips_pdf(documents, request.school, request=request, paper_format=fmt), name)
    out = BytesIO()
    with ZipFile(out, 'w', ZIP_STORED) as archive:
        for d in documents:
            safe = ''.join(c if c.isalnum() else '-' for c in f'{d.payroll_entry.employee_matricule}-{d.payroll_entry.employee_name}')
            archive.writestr(f'{run.period:%Y-%m}-{safe}-{d.pk}.pdf', render_issued_document_pdf(d, request=request, paper_format=fmt))
    return exports.attach(out.getvalue(), name + '.zip', 'application/zip')


@allow('approve', 'staff')
@require_POST
def run_notify(request, pk):
    run = get_run(request, pk)
    if run.status != 'issued':
        messages.error(request, 'Émettez d’abord les bulletins.')
        return redirect('payroll:run_detail', pk)
    channels = [c for c in request.POST.getlist('channel') if c in ('internal', 'email', 'sms')]
    if channels:
        notices.queue(run, channels)
    else:
        notices.retry(run)
    notices.deliver(run)
    left = PayslipNotice.objects.filter(line__run=run, status='pending').count()
    log(request.school, request.user, 'avis de bulletins', run, after={'canaux': channels, 'restants': left}, request=request)
    messages.success(request, f'Avis traités. {left} restent en attente : relancez pour continuer.' if left else 'Avis traités.')
    return back(request, 'payroll:run_detail', pk, ancre='avis') if capabilities(request) & set(RUN_VIEW) else redirect('payroll:home')


# Paiements

@allow('pay_authorize', 'pay_execute')
@require_GET
def payment_list(request):
    batches = PaymentBatch.objects.filter(institute=request.school).select_related('run', 'prepared_by', 'authorized_by').annotate(
        total=Sum('payments__amount'), count=Count('payments'), done=Count('payments', filter=Q(payments__status='confirmed')))
    issued = PayrollRun.objects.filter(institute=request.school, status='issued').annotate(
        due=Sum('lines__net', filter=Q(lines__status='issued')), settled=Sum('lines__paid', filter=Q(lines__status='issued')))
    unpaid = [r for r in issued if (r.due or 0) > (r.settled or 0)]
    for r in unpaid:
        r.left = r.due - r.settled
    advances = StaffDeduction.objects.filter(institute=request.school, status='approved', paid_out=False,
                                             kind__in=('advance', 'acompte', 'loan')).select_related('staff')
    return page(request, 'payments', batches=Paginator(batches, 30).get_page(request.GET.get('page')), unpaid=unpaid,
                methods=SalaryProfile.METHODS, advances=advances, today=timezone.localdate())


@allow('pay_authorize', 'pay_execute')
@require_POST
def payment_prepare(request, pk):
    method = request.POST.get('method')
    if method not in dict(SalaryProfile.METHODS):
        raise Http404
    lines, amounts = None, {}
    if request.POST.get('line', '').isdigit():
        lines = [int(request.POST['line'])]
        raw = request.POST.get('amount', '').replace(' ', '')
        if raw:
            if not raw.isdigit():
                messages.error(request, 'Montant incorrect.')
                return redirect('payroll:run_payments', pk)
            amounts = {lines[0]: int(raw)}
    batch = attempt(request, 'Lot préparé. Il doit être autorisé avant tout règlement.', payments.prepare, get_run(request, pk),
                    method, request.user, lines, amounts)
    return redirect('payroll:payment_detail', batch.pk) if batch else redirect('payroll:run_payments', pk)


@allow('pay_authorize', 'pay_execute')
@require_GET
def run_payments(request, pk):
    run = get_run(request, pk)
    lines = run.lines.filter(status='issued').select_related('staff', 'entry').prefetch_related('payments')
    for line in lines:
        line.waiting = any(p.status == 'prepared' for p in line.payments.all())
    return page(request, 'run_payments', run=run, lines=lines, methods=SalaryProfile.METHODS)


def get_batch(request, pk):
    return get_object_or_404(PaymentBatch.objects.select_related('run', 'prepared_by', 'authorized_by'), institute=request.school, pk=pk)


@allow('pay_authorize', 'pay_execute')
@require_GET
def payment_detail(request, pk):
    batch = get_batch(request, pk)
    items = batch.payments.select_related('line__staff', 'confirmed_by')
    return page(request, 'payment_detail', batch=batch, items=items, total=sum(p.amount for p in items), today=timezone.localdate())


@allow('pay_authorize')
@require_POST
def payment_authorize(request, pk):
    attempt(request, 'Paiement autorisé. Aucun virement n’a été envoyé par l’application.', payments.authorize, get_batch(request, pk), request.user)
    return redirect('payroll:payment_detail', pk)


@allow('pay_authorize')
@require_POST
def payment_cancel(request, pk):
    attempt(request, 'Paiements restants annulés.', payments.cancel, get_batch(request, pk), request.user)
    return redirect('payroll:payment_detail', pk)


@allow('pay_execute')
@require_POST
def payment_confirm(request, pk):
    """Confirme un ou plusieurs règlements réellement effectués."""
    batch, action = get_batch(request, pk), request.POST.get('action')
    ids = [i for i in request.POST.getlist('payment') if i.isdigit()]
    chosen = list(batch.payments.filter(pk__in=ids, status='prepared' if action != 'reconcile' else 'confirmed'))
    if not chosen:
        messages.error(request, 'Sélectionnez au moins un paiement.')
    done = 0
    for item in chosen:
        try:
            if action == 'fail':
                payments.fail(item, request.user, request.POST.get('reason', ''), request)
            elif action == 'reconcile':
                payments.reconcile(item, request.user, day_of(request), request)
            else:
                reference = request.POST.get(f'reference_{item.pk}', '').strip() or request.POST.get('reference', '')
                payments.confirm(item, request.user, reference, day_of(request), request)
            done += 1
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            break
    if done:
        messages.success(request, f'{done} opération(s) enregistrée(s).')
    return redirect('payroll:payment_detail', pk)


@allow('pay_execute')
@require_POST
def payment_statement(request, pk):
    batch, upload = get_batch(request, pk), request.FILES.get('file')
    if not upload:
        messages.error(request, 'Choisissez un relevé CSV ou Excel.')
    else:
        result = attempt(request, 'Relevé comparé aux paiements confirmés.', payments.match_statement, batch, upload, request.user, day_of(request))
        if result is not None:
            messages.info(request, f'{result["matched"]} paiement(s) rapproché(s), {result["left"]} sans correspondance exacte.')
    return redirect('payroll:payment_detail', pk)


@allow('pay_authorize', 'pay_execute', export=True)
@require_GET
def payment_export(request, pk):
    batch = get_batch(request, pk)
    if batch.status not in ('authorized', 'closed'):
        messages.error(request, 'Le lot doit être autorisé avant d’exporter l’ordre de paiement.')
        return redirect('payroll:payment_detail', pk)
    items = batch.payments.exclude(status='cancelled').select_related('line__staff')
    log(request.school, request.user, 'export d’ordre de paiement', batch, after={'paiements': len(items)}, request=request)
    title = f'Paie {batch.run.period:%m/%Y}'
    if request.GET.get('type') == 'emargement':
        return exports.pdf_response(
            f'État d’émargement · {request.school.name}', f'{title} · {batch.get_method_display()} · lot {batch.pk}',
            ['Matricule', 'Nom', 'Net à payer', 'Date', 'Émargement'],
            [[p.line.staff.matricule, p.line.staff.name, int(p.amount), '', ''] for p in items], f'emargement-{batch.pk}',
            f'Total : {int(sum(p.amount for p in items)):,} FCFA'.replace(',', ' '))
    rows = []
    for p in items:
        profile = SalaryProfile.objects.filter(staff=p.line.staff, status='approved', effective_from__lte=runs.month_end(
            batch.run.period)).order_by('-effective_from', '-pk').first()
        target = (profile.bank_name, profile.bank_account) if batch.method in ('virement', 'cheque') else (
            profile.get_momo_operator_display(), profile.momo_number) if batch.method == 'mobile_money' else ('Caisse', '')
        rows.append([f'PAIE-{batch.pk}-{p.pk}', p.line.staff.matricule, p.line.staff.name, *target, int(p.amount), 'XOF', title])
    return exports.workbook_response([('Ordre de paiement', ['Référence', 'Matricule', 'Nom', 'Banque ou opérateur',
                                      'Compte ou numéro', 'Montant', 'Devise', 'Motif'], rows)], f'ordre-paiement-{batch.pk}')


# Comptabilité, déclarations et états

def date_range(request):
    today = timezone.localdate()
    try:
        start = date.fromisoformat(request.GET.get('du') or f'{today.year}-01-01')
        end = date.fromisoformat(request.GET.get('au') or f'{today.year}-12-31')
    except ValueError:
        raise Http404 from None
    if end < start:
        raise Http404
    return start, end


@allow('accounting')
@require_GET
def accounting(request):
    start, end = date_range(request)
    view = request.GET.get('vue', 'journal')
    account = request.GET.get('compte', '')
    fmt = request.GET.get('export')
    items = JournalItem.objects.filter(entry__institute=request.school, entry__date__range=(start, end)).select_related('entry')
    balance = ledger.balance(request.school, start, end)
    if view == 'balance' or view == 'etats':
        headers = ['Compte', 'Libellé', 'Solde initial', 'Débit', 'Crédit', 'Solde final']
        chosen = [r for r in balance if view == 'balance' or r['account'][0] in '67']
        rows = [[r['account'], r['label'], int(r['opening']), int(r['debit']), int(r['credit']), int(r['closing'])] for r in chosen]
        rows.append(['Total', '', *(sum(r[i] for r in rows) for i in range(2, 6))])
        title = 'Balance' if view == 'balance' else 'Charges de personnel au compte de résultat'
    elif view == 'grand-livre':
        headers = ['Date', 'Compte', 'Libellé', 'Écriture', 'Débit', 'Crédit', 'Solde']
        chosen = items.order_by('account', 'entry__date', 'pk')
        if account:
            chosen = chosen.filter(account=account)
        rows, current, running = [], None, 0
        opening = {r['account']: int(r['opening']) for r in balance}
        for i in chosen:
            if i.account != current:
                current, running = i.account, opening.get(i.account, 0)
            running += int(i.debit) - int(i.credit)
            rows.append([f'{i.entry.date:%d/%m/%Y}', i.account, i.label, i.entry.label, int(i.debit), int(i.credit), running])
        title = 'Grand livre'
    else:
        view, title = 'journal', 'Journal'
        headers = ['Date', 'Journal', 'Pièce', 'Libellé', 'Compte', 'Débit', 'Crédit']
        rows = [[f'{i.entry.date:%d/%m/%Y}', i.entry.journal, i.entry_id, i.entry.label, i.account, int(i.debit), int(i.credit)]
                for i in items.order_by('entry__date', 'entry_id', 'pk')]
    if fmt in ('xlsx', 'pdf'):
        check_export(request)
        log(request.school, request.user, 'export comptable', after={'état': title}, request=request)
        name = f'{view}-{start:%Y%m%d}-{end:%Y%m%d}'
        if fmt == 'xlsx':
            return exports.workbook_response([(title, headers, rows)], name)
        return exports.pdf_response(f'{title} · {request.school.name}', f'Du {start:%d/%m/%Y} au {end:%d/%m/%Y}', headers, rows, name,
                                    'Écritures issues de la paie uniquement.')
    return page(request, 'accounting', view=view, title=title, headers=headers,
                rows=Paginator(rows, 200).get_page(request.GET.get('page')), start=start, end=end, account=account,
                views=[('journal', 'Journal'), ('grand-livre', 'Grand livre'), ('balance', 'Balance'), ('etats', 'Charges de personnel')],
                params=f'vue={view}&du={start}&au={end}&compte={account}',
                accounts=[r['account'] for r in balance], entries=JournalEntry.objects.filter(institute=request.school).count(),
                balanced=sum(r['closing'] for r in balance) == 0)


@allow('accounting')
@require_GET
def declaration_list(request):
    period = month_of(request)
    return page(request, 'declarations', period=period, methods=SalaryProfile.METHODS, today=timezone.localdate(),
                items=Declaration.objects.filter(institute=request.school, period=period),
                states=[(k, v[0]) for k, v in reports.STATES.items()], year=period.year,
                late=Declaration.objects.filter(institute=request.school, status='prepared', period__lt=period).count())


@allow('accounting')
@require_POST
def declaration_prepare(request):
    period = month_of(request)
    attempt(request, 'États préparés depuis les bulletins émis. Rien n’a été transmis aux organismes.',
            filings.prepare, request.school, period, request.user)
    return back(request, 'payroll:declarations', mois=f'{period:%Y-%m}')


@allow('accounting')
@require_POST
def declaration_action(request, pk):
    item = get_object_or_404(Declaration, institute=request.school, pk=pk)
    reference = request.POST.get('reference', '')
    if request.POST.get('action') == 'settle':
        method = request.POST.get('method')
        if method not in dict(SalaryProfile.METHODS):
            raise Http404
        attempt(request, 'Règlement enregistré.', lambda request: filings.settle(item, request.user, reference, method, day_of(request), request))
    else:
        attempt(request, 'Dépôt enregistré.', lambda request: filings.file(item, request.user, reference, day_of(request), request))
    return back(request, 'payroll:declarations', mois=f'{item.period:%Y-%m}')


@allow('accounting', export=True)
@require_GET
def state_export(request, name, fmt):
    if name not in reports.STATES or fmt not in ('xlsx', 'pdf'):
        raise Http404
    period = month_of(request)
    whole = name == 'annuel' or request.GET.get('annee') == '1'
    start, end = (date(period.year, 1, 1), date(period.year, 12, 1)) if whole else (period, period)
    title, method = reports.STATES[name]
    headers, rows = method(request.school, start, end)
    if not rows:
        messages.error(request, 'Aucun bulletin émis pour cette période.')
        return back(request, 'payroll:declarations', mois=f'{period:%Y-%m}')
    log(request.school, request.user, 'export d’état', after={'état': title}, request=request)
    label = str(period.year) if whole else f'{period:%m/%Y}'
    filename = f'{name}-{label.replace("/", "-")}'
    if fmt == 'xlsx':
        return exports.workbook_response([(title, headers, rows)], filename)
    return exports.pdf_response(f'{title} · {request.school.name}', f'Période : {label}', headers, rows, filename,
                                'État préparatoire établi depuis les bulletins émis. Il ne vaut pas dépôt auprès de l’organisme.')


@allow('rights', 'approve')
@require_GET
def audit(request):
    items = PayrollAudit.objects.filter(institute=request.school).select_related('user', 'staff')
    query = request.GET.get('q', '').strip()
    if query:
        items = items.filter(Q(action__icontains=query) | Q(user__username__icontains=query) | Q(user__last_name__icontains=query)
                             | Q(staff__last_name__icontains=query) | Q(staff__matricule__icontains=query))
    return page(request, 'audit', listing=Paginator(items, 60).get_page(request.GET.get('page')), query=query)
