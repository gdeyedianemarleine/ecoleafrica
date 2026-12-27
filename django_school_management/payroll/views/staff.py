"""Dossiers du personnel et configuration salariale individuelle."""
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .. import crypto
from ..forms import (
    ContractForm, DeductionForm, DocumentForm, SalaryForm, StaffForm, StaffRubricForm,
)
from ..models import SalaryProfile, StaffContract, StaffDeduction, StaffDocument, StaffFile, StaffRubric
from ..rights import SALARY_VIEW, allow, capabilities
from ..services import ledger, salaries, setup
from ..services.audit import log, snapshot
from .common import attempt, back, day_of, form_errors, page

ACCOUNT_DOCUMENTS = ('deduction', 'expense')
KINDS = {'salaire': SalaryProfile, 'rubrique': StaffRubric, 'retenue': StaffDeduction}


def get_staff(request, pk):
    return get_object_or_404(StaffFile.objects.select_related('user', 'teacher'), institute=request.school, pk=pk)


@allow('staff', *SALARY_VIEW)
@require_GET
def staff_list(request):
    staff = StaffFile.objects.filter(institute=request.school)
    query, function, status = (request.GET.get(k, '').strip() for k in ('q', 'fonction', 'statut'))
    if query:
        staff = staff.filter(Q(last_name__icontains=query) | Q(first_names__icontains=query) | Q(matricule__icontains=query)
                             | Q(cnps_number__icontains=query))
    if function:
        staff = staff.filter(function=function)
    staff = staff.filter(status=status) if status else staff.exclude(status='left')
    listing = Paginator(staff, 50).get_page(request.GET.get('page'))
    approved = set(SalaryProfile.objects.filter(staff__in=[s.pk for s in listing], status='approved').values_list('staff_id', flat=True))
    today = timezone.localdate()
    contracts = {}
    for c in StaffContract.objects.filter(staff__in=[s.pk for s in listing]).order_by('start'):
        contracts[c.staff_id] = c
    for s in listing:
        s.configured, s.contract = s.pk in approved, contracts.get(s.pk)
        s.expired = bool(s.contract and s.contract.end and s.contract.end < today)
    params = request.GET.copy()
    params.pop('page', None)
    return page(request, 'staff_list', listing=listing, functions=StaffFile.FUNCTIONS, statuses=StaffFile.STATUSES,
                query=query, function=function, status=status, params=params.urlencode())


@allow('staff')
@require_POST
def staff_sync(request):
    count = setup.sync_staff(request.school, request.user, request)
    messages.success(request, f'{count} dossier(s) repris depuis les comptes et fiches enseignants.' if count else
                     'Tous les comptes ont déjà leur dossier.')
    return redirect('payroll:staff_list')


@allow('staff')
def staff_edit(request, pk=None):
    staff = get_staff(request, pk) if pk else None
    before = snapshot(staff)
    form = StaffForm(request.POST or None, instance=staff, school=request.school)
    if request.method == 'POST' and form.is_valid():
        saved = form.save()
        log(request.school, request.user, 'modification du dossier' if staff else 'création du dossier', saved, before=before,
            request=request)
        messages.success(request, 'Dossier enregistré.')
        return redirect('payroll:staff_detail', saved.pk)
    return page(request, 'form', form=form, title=staff.name if staff else 'Nouveau dossier du personnel', wide=True,
                action='Enregistrer le dossier', cancel='payroll:staff_list')


@allow('staff', *SALARY_VIEW)
@require_GET
def staff_detail(request, pk):
    staff = get_staff(request, pk)
    caps = capabilities(request)
    see_salary = bool(caps & SALARY_VIEW)
    context = {
        'staff': staff, 'see_salary': see_salary, 'contracts': staff.contracts.all(),
        'documents': staff.documents.defer('content').filter(**({} if 'staff' in caps else {'kind__in': ACCOUNT_DOCUMENTS})),
        'contract_form': ContractForm(school=request.school, staff=staff), 'document_form': DocumentForm(),
        'seniority': staff.seniority_years(timezone.localdate()), 'id_mask': crypto.mask(staff.id_number),
    }
    if see_salary:
        current = salaries.latest(staff, drafts=False)
        month = timezone.localdate().replace(day=1)
        draft = salaries.new_version(staff, request.user, month, '', current)
        context.update(
            profiles=staff.salaries.select_related('grid', 'created_by', 'approved_by'), current=current,
            bank=crypto.mask(current.bank_account) if current else '', momo=crypto.mask(current.momo_number) if current else '',
            rubrics=staff.rubrics.select_related('rubric', 'created_by', 'approved_by'),
            deductions=staff.deductions.prefetch_related('repayments').select_related('created_by', 'approved_by'),
            salary_form=SalaryForm(instance=draft, school=request.school, staff=staff),
            rubric_form=StaffRubricForm(school=request.school, staff=staff, initial={'start': month}),
            deduction_form=DeductionForm(school=request.school, staff=staff, initial={'start': month}),
            suggestion=salaries.suggested_grid(staff, month),
            lines=staff.payroll_lines.filter(status__in=('issued', 'replaced')).select_related('run', 'entry').order_by('-run__period', '-pk'),
        )
    context['audits'] = staff.audits.select_related('user')[:60] if see_salary else staff.audits.filter(
        target__in=('staff file', 'staff contract', 'staff document')).select_related('user')[:60]
    return page(request, 'staff_detail', **context)


@allow('staff')
@require_POST
def contract_add(request, pk):
    staff = get_staff(request, pk)
    form = ContractForm(request.POST, school=request.school, staff=staff)
    if form.is_valid():
        form.instance.created_by = request.user
        log(request.school, request.user, 'ajout de contrat', form.save(), request=request)
        messages.success(request, 'Contrat enregistré.')
    else:
        form_errors(request, form)
    return back(request, 'payroll:staff_detail', pk, ancre='contrats')


@allow('staff')
@require_POST
def contract_end(request, pk):
    contract = get_object_or_404(StaffContract, institute=request.school, pk=pk)

    def close(request):
        before = snapshot(contract)
        contract.end = day_of(request, 'end')
        contract.renewal_note = request.POST.get('renewal_note', '').strip()[:200]
        contract.full_clean()
        contract.save()
        log(request.school, request.user, 'échéance de contrat', contract, before=before, request=request)

    attempt(request, 'Échéance du contrat enregistrée.', close)
    return back(request, 'payroll:staff_detail', contract.staff_id, ancre='contrats')


@allow('staff', 'salary')
@require_POST
def document_add(request, pk):
    staff = get_staff(request, pk)
    form = DocumentForm(request.POST, request.FILES)
    if form.is_valid():
        kind = form.cleaned_data['kind']
        if 'staff' not in capabilities(request) and kind not in ACCOUNT_DOCUMENTS:
            raise PermissionDenied
        document = StaffDocument.objects.create(
            institute=request.school, staff=staff, kind=kind, filename=form.cleaned_data['file'].name[-150:],
            content_type=form.content_type, content=crypto.encrypt_bytes(form.content), uploaded_by=request.user)
        log(request.school, request.user, 'ajout de document', document, request=request)
        messages.success(request, 'Document chiffré et enregistré.')
    else:
        form_errors(request, form)
    return back(request, 'payroll:staff_detail', pk, ancre='documents')


@allow('staff', 'salary', 'salary_approve')
@require_GET
def document_open(request, pk):
    document = get_object_or_404(StaffDocument, institute=request.school, pk=pk)
    if 'staff' not in capabilities(request) and document.kind not in ACCOUNT_DOCUMENTS:
        raise PermissionDenied
    log(request.school, request.user, 'consultation de document', staff=document.staff, after={'document': document.pk},
        request=request)
    response = HttpResponse(crypto.decrypt_bytes(document.content), content_type=document.content_type)
    extension = {'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg'}[document.content_type]
    response['Content-Disposition'] = f'inline; filename="piece-{document.pk}.{extension}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def _propose(request, form, staff, label, anchor):
    if form.is_valid():
        form.instance.created_by = request.user
        saved = form.save()
        log(request.school, request.user, label, saved, reason=saved.reason, request=request)
        messages.success(request, 'Proposition enregistrée. Elle s’appliquera après approbation.')
    else:
        form_errors(request, form)
    return back(request, 'payroll:staff_detail', staff.pk, ancre=anchor)


@allow('salary')
@require_POST
def salary_add(request, pk):
    staff = get_staff(request, pk)
    if staff.salaries.filter(status='draft').exists():
        messages.error(request, 'Une configuration attend déjà une approbation.')
        return back(request, 'payroll:staff_detail', pk, ancre='salaire')
    draft = salaries.new_version(staff, request.user, timezone.localdate(), '')
    form = SalaryForm(request.POST, instance=draft, school=request.school, staff=staff)
    return _propose(request, form, staff, 'proposition de salaire', 'salaire')


@allow('salary')
@require_POST
def rubric_add(request, pk):
    staff = get_staff(request, pk)
    return _propose(request, StaffRubricForm(request.POST, school=request.school, staff=staff), staff, 'proposition de rubrique', 'primes')


@allow('salary')
@require_POST
def deduction_add(request, pk):
    staff = get_staff(request, pk)
    return _propose(request, DeductionForm(request.POST, school=request.school, staff=staff), staff, 'proposition de retenue', 'retenues')


@allow('salary', 'salary_approve')
@require_POST
def rubric_end(request, pk):
    item = get_object_or_404(StaffRubric, institute=request.school, pk=pk, status='approved')

    def close(request):
        before = snapshot(item)
        item.end = day_of(request, 'end')
        salaries._open_month(item.staff, item.end + timedelta(days=1))
        item.full_clean(exclude=['created_by', 'approved_by'])
        item.save()
        log(request.school, request.user, 'fin de rubrique', item, before=before, request=request)

    attempt(request, 'Fin de la rubrique enregistrée.', close)
    return back(request, 'payroll:staff_detail', item.staff_id, ancre='primes')


@allow('salary_approve')
@require_POST
def deduction_stop(request, pk):
    item = get_object_or_404(StaffDeduction, institute=request.school, pk=pk, status='approved')
    reason = request.POST.get('reason', '').strip()
    if not reason:
        messages.error(request, 'Indiquez le motif de l’arrêt.')
    else:
        before = snapshot(item)
        item.status = 'stopped'
        item.save()
        log(request.school, request.user, 'arrêt de retenue', item, before=before, reason=reason, request=request)
        messages.success(request, 'Retenue arrêtée.')
    return back(request, 'payroll:staff_detail', item.staff_id, ancre='retenues')


@allow('pay_execute', 'pay_authorize')
@require_POST
def advance_paid(request, pk):
    """Constate en comptabilité le versement réel d’une avance ou d’un prêt autorisé."""
    item = get_object_or_404(StaffDeduction, institute=request.school, pk=pk, status='approved', paid_out=False,
                             kind__in=('advance', 'acompte', 'loan'))
    method = request.POST.get('method')
    if method not in dict(SalaryProfile.METHODS):
        raise Http404

    @transaction.atomic
    def record(request):
        ledger.post_advance(item, method, day_of(request), request.user)
        item.paid_out = True
        item.save()
        log(request.school, request.user, 'versement d’avance', item, request=request)

    attempt(request, 'Versement enregistré.', record)
    return redirect('payroll:payments')


@allow('salary_approve')
def approvals(request):
    if request.method == 'POST':
        approved = request.POST.get('decision') == 'approve'
        done = 0
        for value in request.POST.getlist('item'):
            kind, _, pk = value.partition(':')
            if kind not in KINDS or not pk.isdigit():
                raise Http404
            item = get_object_or_404(KINDS[kind], institute=request.school, pk=pk)
            try:
                salaries.decide(item, request.user, approved, request)
                done += 1
            except salaries.ValidationError as error:
                messages.error(request, f'{item.staff.name} : ' + ' '.join(error.messages))
        if done:
            messages.success(request, f'{done} élément(s) {"approuvé(s)" if approved else "refusé(s)"}.')
        return redirect('payroll:approvals')
    groups = []
    for kind, title in (('salaire', 'Salaires'), ('rubrique', 'Primes, indemnités et avantages'), ('retenue', 'Avances, prêts et retenues')):
        items = list(KINDS[kind].objects.filter(institute=request.school, status='draft').select_related(
            'staff', 'created_by').order_by('staff__last_name', 'pk'))
        if kind == 'salaire':
            for item in items:
                item.old = salaries.latest(item.staff, drafts=False)
        groups.append((kind, title, items))
    return page(request, 'approvals', groups=groups, empty=not any(g[2] for g in groups))
