import logging
import re
from datetime import date
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.utils.http import content_disposition_header

from django_school_management.school_modules.models import PaymentAllocation, SchoolExpense, TuitionPayment
from django_school_management.school_modules.personnel_forms import employees
from django_school_management.school_modules.personnel_models import Payslip
from django_school_management.school_modules.workspace import workspace
from django_school_management.teachers.models import Teacher

from .payroll_rules import client_rules, payroll_breakdown
from .payslip_formats import PAYSLIP_FORMATS, format_choices, payslip_format
from .models import (
    BORDER_STYLE_CHOICES,
    DEFAULT_PAYSLIP_OPTIONAL_FIELDS,
    DEFAULT_RECEIPT_OPTIONAL_FIELDS,
    DOC_TYPE_PAYSLIP,
    DOC_TYPE_RECEIPT,
    FONT_FAMILY_CHOICES,
    PAPER_FORMAT_CHOICES,
    FinancialDocumentAuditLog,
    FinancialDocumentTemplate,
    IssuedFinancialDocument,
    PayrollEntry,
)
from .pdf_engine import SPECIMEN, render_payslip_pdf, render_receipt_pdf
from .services import (
    approval_refusal,
    build_sample_snapshot,
    build_whatsapp_share_url,
    issue_receipt_document,
    log_document_action,
    render_collective_payslips_pdf,
    render_collective_receipts_pdf,
    render_issued_document_pdf,
    payroll_controls,
    resolve_institute,
    send_document_by_email,
    template_to_style_dict,
    validate_and_issue_payslip,
)

logger = logging.getLogger(__name__)


def _payroll_amounts(data):
    amount = forms.DecimalField(min_value=0, max_digits=10, decimal_places=0, required=False)
    values = {
        name: amount.clean(data.get(name)) or Decimal(0)
        for name in ('base_salary', 'primes', 'indemnites', 'overtime_amount', 'benefits_in_kind',
                     'salary_advance', 'other_deductions')
    }
    if not 0 < payroll_breakdown(**values)['net_to_pay'] <= 9999999999:
        raise forms.ValidationError('Le net à verser doit être compris entre 1 et 9 999 999 999 FCFA.')
    for name in ('cnps_employer', 'other_employer_charges'):
        values[name] = amount.clean(data.get(name)) or Decimal(0)
    return values


def _pdf_actions(request):
    return ('print', 'export') if request.GET.get('download') == '1' else ('print',)


def _receipt_format(value):
    """Un format inconnu revient à celui du modèle."""
    return value if value in dict(PAPER_FORMAT_CHOICES) else None


def _documents(request, institute):
    documents = IssuedFinancialDocument.objects.filter(institute=institute)
    return documents if workspace(request).payroll else documents.filter(doc_type=DOC_TYPE_RECEIPT)


def _payments(institute):
    return TuitionPayment.objects.filter(
        is_deleted=False, student__admission_student__choosen_department__institute=institute,
    )


# =====================================================================
# 1. HUB PRINCIPAL DES DOCUMENTS FINANCIERS
# =====================================================================

@login_required
@never_cache
def hub_view(request):
    institute = resolve_institute(request)

    receipt_tpl = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_RECEIPT, persist=False)
    payslip_tpl = None
    if workspace(request).payroll:
        payslip_tpl = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_PAYSLIP, persist=False)

    docs_qs = _documents(request, institute)
    receipts_count = docs_qs.filter(doc_type=DOC_TYPE_RECEIPT).count()
    payslips_count = docs_qs.filter(doc_type=DOC_TYPE_PAYSLIP).count()
    prints_total = docs_qs.aggregate(s=Sum('print_count'))['s'] or 0
    sent_count = docs_qs.filter(sent_at__isnull=False).count()

    recent_docs = docs_qs.select_related('issued_by')[:12]
    recent_audits = FinancialDocumentAuditLog.objects.filter(
        institute=institute
    ).select_related('document', 'performed_by')[:10]

    if not workspace(request).payroll:
        recent_audits = FinancialDocumentAuditLog.objects.filter(
            institute=institute, document__doc_type=DOC_TYPE_RECEIPT
        ).select_related('document', 'performed_by')[:10]

    return render(request, 'financial_documents/hub.html', {
        'institute': institute,
        'receipt_tpl': receipt_tpl,
        'payslip_tpl': payslip_tpl,
        'controls': payroll_controls(request),
        **(format_choices(institute, payslip_tpl) if payslip_tpl else {}),
        'receipts_count': receipts_count,
        'payslips_count': payslips_count,
        'prints_total': prints_total,
        'sent_count': sent_count,
        'recent_docs': recent_docs,
        'recent_audits': recent_audits,
    })


# =====================================================================
# 2. REÇUS DE PAIEMENT (INDIVIDUEL, COLLECTIF, 2xA5/A4, THERMIQUE)
# =====================================================================

@login_required
@never_cache
def receipts_list_view(request):
    institute = resolve_institute(request)
    template = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_RECEIPT, persist=False)
    query = (request.GET.get('q') or '').strip()

    payments_qs = (
        _payments(institute)
        .select_related('student__admission_student', 'recorded_by')
        .order_by('-payment_date', '-created')
    )
    if query:
        payments_qs = payments_qs.filter(
            Q(receipt_number__icontains=query)
            | Q(student__admission_student__name__icontains=query)
            | Q(note__icontains=query)
        )

    allocations = PaymentAllocation.objects.filter(
        student__admission_student__choosen_department__institute=institute,
        transaction_status='completed',
    ).select_related('student__admission_student').order_by('-payment_date', '-pk')
    if query:
        allocations = allocations.filter(
            Q(receipt_number__icontains=query) | Q(student__admission_student__name__icontains=query)
            | Q(transaction_reference__icontains=query) | Q(student__registration_number__icontains=query)
        )
    payments = list(payments_qs[:80])
    issued_map = {
        doc.tuition_payment_id: doc
        for doc in IssuedFinancialDocument.objects.filter(
            institute=institute,
            doc_type=DOC_TYPE_RECEIPT,
            tuition_payment_id__in=[p.pk for p in payments],
            status=IssuedFinancialDocument.STATUS_ISSUED,
        )
    }
    rows = [{'payment': p, 'issued': issued_map.get(p.pk)} for p in payments]

    return render(request, 'financial_documents/receipts_list.html', {
        'institute': institute,
        'template': template,
        'rows': rows,
        'allocations': allocations[:80],
        'receipt_rights': payroll_controls(request),
        'paper_formats': PAPER_FORMAT_CHOICES,
        'query': query,
    })


@login_required
@never_cache
@require_GET
@transaction.atomic
def receipt_pdf_from_payment_view(request, payment_pk):
    institute = resolve_institute(request, actions=_pdf_actions(request))
    payment = get_object_or_404(_payments(institute), pk=payment_pk)
    return receipt_response(request, payment)


def receipt_response(request, payment):
    institute = resolve_institute(request, actions=_pdf_actions(request))
    issued = issue_receipt_document(payment, institute, request.user, request=request)

    paper_format = _receipt_format(request.GET.get('format'))
    two_up = request.GET.get('two_up') == '1'
    download = request.GET.get('download') == '1'

    pdf_bytes = render_issued_document_pdf(
        issued, request=request, paper_format=paper_format, two_up=two_up, mark_print=True,
    )
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = content_disposition_header(download, f'{issued.document_number}.pdf')
    return resp


@login_required
@never_cache
@transaction.atomic
def bulk_receipts_pdf_view(request):
    institute = resolve_institute(request, actions=_pdf_actions(request))
    payment_ids = [pk for pk in request.POST.getlist('payment_ids') or request.GET.getlist('payment_ids')
                   if pk.isdecimal() and len(pk) < 19]
    if not payment_ids:
        messages.warning(request, 'Veuillez sélectionner au moins un paiement pour la génération collective.')
        return redirect('financial_documents:receipts_list')

    payments = _payments(institute).filter(pk__in=payment_ids).order_by('payment_date', 'pk')
    issued_docs = [
        issue_receipt_document(p, institute, request.user, request=request)
        for p in payments
    ]
    if not issued_docs:
        messages.warning(request, 'Aucun paiement valide sélectionné.')
        return redirect('financial_documents:receipts_list')

    paper_format = _receipt_format(request.POST.get('paper_format') or request.GET.get('format'))
    two_up = (request.POST.get('two_up') == '1') or (request.GET.get('two_up') == '1')
    pdf_bytes = render_collective_receipts_pdf(
        issued_docs, institute, request=request, paper_format=paper_format, two_up=two_up,
    )
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    suffix = '2xA5_A4' if two_up else (paper_format or 'batch')
    resp['Content-Disposition'] = f'inline; filename="RECUS_COLLECTIFS_{suffix}.pdf"'
    return resp


# =====================================================================
# 3. BULLETINS DE PAIE DU PERSONNEL SCOLAIRE
# =====================================================================

@login_required
@never_cache
@transaction.atomic
def payroll_list_view(request):
    actions = ('create', 'edit') if request.POST.get('validate_immediately') == '1' else ('create',)
    institute = resolve_institute(request, payroll=True, actions=actions if request.method == 'POST' else ())
    template = FinancialDocumentTemplate.get_or_create_default(
        institute, DOC_TYPE_PAYSLIP, persist=request.method == 'POST',
    )
    now = timezone.localdate()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_payroll':
            teacher_id = request.POST.get('teacher_id') or None
            user_id = request.POST.get('employee_user_id') or None
            emp_name = (request.POST.get('employee_name') or '').strip()
            emp_mat = (request.POST.get('employee_matricule') or '').strip()
            emp_email = (request.POST.get('employee_email') or '').strip()
            emp_phone = (request.POST.get('employee_phone') or '').strip()
            job_title = (request.POST.get('job_title') or 'Enseignant(e)').strip()

            if any(value and not value.isdecimal() for value in (teacher_id, user_id)):
                raise PermissionDenied
            teacher = get_object_or_404(Teacher, institute=institute, pk=teacher_id) if teacher_id else None
            emp_user = get_object_or_404(employees(institute).select_for_update(), pk=user_id) if user_id else None

            if teacher and not emp_name:
                emp_name = teacher.name
                emp_mat = emp_mat or teacher.employee_id
                emp_email = emp_email or (teacher.email or '')
                emp_phone = emp_phone or (teacher.mobile or '')
                if teacher.designation:
                    job_title = teacher.designation.title
            elif emp_user and not emp_name:
                emp_name = emp_user.get_full_name() or emp_user.username
                emp_mat = emp_mat or (emp_user.employee_or_student_id or '')
                emp_email = emp_email or (emp_user.email or '')
                emp_phone = emp_phone or (emp_user.telephone_whatsapp or '')

            if not emp_name:
                messages.error(request, "Veuillez indiquer le nom de l'employé ou sélectionner un enseignant/personnel.")
                return redirect('financial_documents:payroll_list')

            payment_date_raw = (request.POST.get('payment_date') or '').strip()
            try:
                payment_date_value = (
                    date.fromisoformat(payment_date_raw)
                    if payment_date_raw else now
                )
            except ValueError:
                payment_date_value = now

            try:
                period = date(int(request.POST.get('period_year') or now.year),
                              int(request.POST.get('period_month') or now.month), 1)
            except (OverflowError, ValueError):
                messages.error(request, 'Période de paie incorrecte.')
                return redirect('financial_documents:payroll_list')
            if emp_user and (
                Payslip.objects.filter(institute=institute, user=emp_user, month=period).exists()
                or PayrollEntry.objects.filter(institute=institute, employee_user=emp_user,
                                               period_year=period.year, period_month=period.month).exists()
            ):
                messages.error(request, 'Un bulletin existe déjà pour ce salarié et ce mois.')
                return redirect('financial_documents:payroll_list')
            try:
                amounts = _payroll_amounts(request.POST)
            except forms.ValidationError as exc:
                messages.error(request, 'Montants de paie incorrects. ' + ' '.join(exc.messages))
                return redirect('financial_documents:payroll_list')
            entry = PayrollEntry.objects.create(
                institute=institute,
                teacher=teacher,
                employee_user=emp_user,
                employee_name=emp_name,
                employee_matricule=emp_mat,
                employee_cnps=(request.POST.get('employee_cnps') or '').strip(),
                employee_address=(request.POST.get('employee_address') or '').strip(),
                employee_email=emp_email,
                employee_phone=emp_phone,
                job_title=job_title,
                professional_category=(request.POST.get('professional_category') or 'À renseigner').strip(),
                period_year=int(request.POST.get('period_year') or now.year),
                period_month=int(request.POST.get('period_month') or now.month),
                payment_date=payment_date_value,
                payment_method=request.POST.get('payment_method') or 'virement',
                payment_reference=(request.POST.get('payment_reference') or '').strip(),
                base_qty_label=(request.POST.get('base_qty_label') or '1 mois').strip(),
                overtime_hours=(request.POST.get('overtime_hours') or '0 h').strip(),
                **amounts,
                observations='\n'.join(filter(None, (
                    'Versement social : ' + request.POST['cnps_payment'].strip()[:64]
                    if request.POST.get('cnps_payment', '').strip() else '',
                    request.POST.get('observations', '').strip(),
                ))),
                created_by=request.user,
            )

            if request.POST.get('validate_immediately') == '1':
                refusal = approval_refusal(request, institute, request.user.pk)
                if refusal:
                    messages.warning(request, f'Brouillon enregistré pour {entry.employee_name}. {refusal}')
                    return redirect('financial_documents:payroll_list')
                issued = validate_and_issue_payslip(
                    entry, institute, request.user, template=template, request=request, record_expense=False,
                )
                messages.success(
                    request,
                    f"Fiche de paie validée, verrouillée et bulletin {issued.document_number} généré.",
                )
            else:
                messages.success(request, f"Fiche de paie brouillon créée pour {entry.employee_name}.")
            return redirect('financial_documents:payroll_list')

    try:
        sel_year = int(request.GET.get('year') or now.year)
        sel_month = int(request.GET.get('month') or 0)
        date(sel_year, sel_month or 1, 1)
    except (ValueError, OverflowError):
        return HttpResponse('Période de paie incorrecte.', status=400)

    entries_qs = PayrollEntry.objects.filter(institute=institute)
    if sel_year:
        entries_qs = entries_qs.filter(period_year=sel_year)
    if sel_month:
        entries_qs = entries_qs.filter(period_month=sel_month)

    entries = list(entries_qs.select_related('teacher', 'employee_user', 'linked_expense')[:100])
    for entry in entries:
        if not entry.is_locked:
            entry.recompute_totals()
    issued_map = {
        doc.payroll_entry_id: doc
        for doc in IssuedFinancialDocument.objects.filter(
            institute=institute,
            doc_type=DOC_TYPE_PAYSLIP,
            payroll_entry_id__in=[e.pk for e in entries],
            status=IssuedFinancialDocument.STATUS_ISSUED,
        )
    }
    can_approve = payroll_controls(request)['approve']
    rows = [{'entry': e, 'issued': issued_map.get(e.pk),
             'approvable': can_approve and not approval_refusal(request, institute, e.created_by_id)} for e in entries]

    teachers = Teacher.objects.filter(institute=institute).select_related('designation')[:100]
    staff_users = employees(institute)[:100]
    total_net = sum(e.net_to_pay for e in entries)
    total_cost = sum(e.employer_total_cost for e in entries)

    return render(request, 'financial_documents/payroll_list.html', {
        'payroll_rules': client_rules(),
        'immediate': not approval_refusal(request, institute, request.user.pk),
        'controls': payroll_controls(request),
        'institute': institute,
        'template': template,
        'rows': rows,
        **format_choices(institute, template),
        'teachers': teachers,
        'staff_users': staff_users,
        'months': list(PayrollEntry.FRENCH_MONTHS.items()),
        'current_year': now.year,
        'current_month': now.month,
        'sel_year': sel_year,
        'sel_month': sel_month,
        'today_iso': now.isoformat(),
        'total_net': total_net,
        'total_cost': total_cost,
        'payment_methods': PayrollEntry.PAYMENT_METHOD_CHOICES,
    })


def _pay_entry(request, institute, entry):
    """Constater le règlement d'un bulletin déjà validé. Aucun transfert n'est déclenché."""
    resolve_institute(request, payroll=True, actions=('create', 'edit'))
    if not payroll_controls(request)['pay']:
        raise PermissionDenied
    reference = ' '.join(request.POST.get('reference', '').split())[:80]
    issued = IssuedFinancialDocument.objects.filter(
        institute=institute, payroll_entry=entry, status=IssuedFinancialDocument.STATUS_ISSUED).exists()
    if entry.status != PayrollEntry.STATUS_VALIDATED or entry.linked_expense_id or not issued:
        messages.error(request, 'Seul un bulletin validé et non réglé peut être payé.')
    elif not reference:
        messages.error(request, 'Indiquez la référence du paiement effectué.')
    else:
        entry.linked_expense = SchoolExpense.objects.create(
            institute=institute, category='salaire', recorded_by=request.user, amount=entry.net_to_pay,
            label=f'Salaire {entry.period_label} · bulletin {entry.pk}'[:200],
            beneficiary=entry.employee_name[:150], expense_date=timezone.localdate(), note=reference,
        )
        entry.status = PayrollEntry.STATUS_PAID
        entry.save(update_fields=['linked_expense', 'status', 'modified'])
        messages.success(request, 'Paiement inscrit dans les dépenses.')
    return redirect('financial_documents:payroll_list')


@login_required
@never_cache
@transaction.atomic
def payroll_validate_view(request, pk):
    actions = ('edit',)
    institute = resolve_institute(request, payroll=True, actions=actions if request.method == 'POST' else ())
    entry = get_object_or_404(PayrollEntry.objects.select_for_update(), pk=pk, institute=institute)
    if entry.employee_user_id:
        slip = Payslip.objects.filter(institute=institute, user_id=entry.employee_user_id,
                                      month__year=entry.period_year, month__month=entry.period_month).first()
        if slip:
            return redirect('school_modules:payslip', pk=slip.pk)
    if request.method == 'POST' and request.POST.get('action') == 'pay':
        return _pay_entry(request, institute, entry)
    if request.method == 'POST':
        if not entry.is_locked:
            refusal = approval_refusal(request, institute, entry.created_by_id)
            if refusal:
                messages.error(request, refusal)
                return redirect('financial_documents:payroll_list')
            entry.recompute_totals()
            if not 0 < entry.net_to_pay <= 9999999999:
                messages.error(request, 'Vérifiez le net à verser avant de valider cette paie.')
                return redirect('financial_documents:payroll_list')
        # Valider n'est pas payer : la dépense naît au règlement, avec sa référence.
        issued = validate_and_issue_payslip(
            entry, institute, request.user, request=request, record_expense=False,
        )
        messages.success(
            request,
            f"Bulletin de paie {issued.document_number} validé et verrouillé pour {entry.employee_name}.",
        )
    return redirect('financial_documents:payroll_list')


@login_required
@never_cache
def payslip_pdf_view(request, pk):
    institute = resolve_institute(request, payroll=True, actions=_pdf_actions(request))
    entry = get_object_or_404(PayrollEntry, pk=pk, institute=institute)
    if not entry.is_locked:
        # Aperçu brouillon non officiel si pas encore validé
        entry.recompute_totals()
        template = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_PAYSLIP, persist=False)
        style = template_to_style_dict(template)
        from .services import build_payslip_snapshot
        snap = build_payslip_snapshot(entry, institute, template, f"BROUILLON-{entry.pk}")
        fmt = payslip_format(request, institute, template)
        pdf_bytes = render_payslip_pdf(snap, style, paper_format=fmt, badge_text='APERÇU BROUILLON')
        log_document_action(
            institute=institute, action='preview', performed_by=request.user,
            paper_format=fmt, details=f"Aperçu brouillon paie #{entry.pk} ({entry.employee_name}).",
            request=request,
        )
        resp = HttpResponse(pdf_bytes, content_type='application/pdf')
        disposition = 'attachment' if request.GET.get('download') == '1' else 'inline'
        resp['Content-Disposition'] = f'{disposition}; filename="BROUILLON_PAIE_{entry.pk}.pdf"'
        return resp

    paper_format = payslip_format(request, institute)
    issued = validate_and_issue_payslip(entry, institute, request.user, request=request, record_expense=False)
    download = request.GET.get('download') == '1'
    pdf_bytes = render_issued_document_pdf(issued, request=request, paper_format=paper_format, mark_print=True)
    disposition = 'attachment' if download else 'inline'
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'{disposition}; filename="{issued.document_number}.pdf"'
    return resp


@login_required
@never_cache
def bulk_payslips_pdf_view(request):
    institute = resolve_institute(request, payroll=True, actions=_pdf_actions(request))
    try:
        year = int(request.POST.get('year') or request.GET.get('year') or timezone.localdate().year)
        month = int(request.POST.get('month') or request.GET.get('month') or timezone.localdate().month)
        date(year, month, 1)
    except (ValueError, OverflowError):
        return HttpResponse('Période de paie incorrecte.', status=400)
    paper_format = payslip_format(request, institute)

    entries = PayrollEntry.objects.filter(
        institute=institute, period_year=year, period_month=month, is_locked=True,
        status__in=(PayrollEntry.STATUS_VALIDATED, PayrollEntry.STATUS_PAID),
    ).filter(Q(issued_documents__isnull=True) |
             Q(issued_documents__status=IssuedFinancialDocument.STATUS_ISSUED)).distinct().order_by('employee_name')

    issued_docs = [
        validate_and_issue_payslip(e, institute, request.user, request=request, record_expense=False)
        for e in entries
    ]
    if not issued_docs:
        messages.warning(
            request,
            f"Aucun bulletin validé/verrouillé trouvé pour {PayrollEntry.FRENCH_MONTHS.get(month, month)} {year}.",
        )
        return redirect('financial_documents:payroll_list')

    pdf_bytes = render_collective_payslips_pdf(issued_docs, institute, request=request, paper_format=paper_format)
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'inline; filename="BULLETINS_PAIE_{year}_{month:02d}.pdf"'
    return resp


# =====================================================================
# 4. PERSONNALISATION VISUELLE, MODÈLES & PRÉVISUALISATION EN DIRECT
# =====================================================================

@login_required
@never_cache
def template_customizer_view(request):
    actions = ('edit',)
    institute = resolve_institute(request, actions=actions if request.method == 'POST' else ())
    doc_type = request.GET.get('type') or request.POST.get('doc_type') or DOC_TYPE_RECEIPT
    if doc_type not in (DOC_TYPE_RECEIPT, DOC_TYPE_PAYSLIP):
        doc_type = DOC_TYPE_RECEIPT

    if doc_type == DOC_TYPE_PAYSLIP and not workspace(request).payroll:
        raise PermissionDenied
    template = FinancialDocumentTemplate.get_or_create_default(institute, doc_type, persist=False)
    default_opts = (
        DEFAULT_RECEIPT_OPTIONAL_FIELDS if doc_type == DOC_TYPE_RECEIPT else DEFAULT_PAYSLIP_OPTIONAL_FIELDS
    )

    if request.method == 'POST':
        template.name = (request.POST.get('name') or template.name).strip()
        if doc_type == DOC_TYPE_PAYSLIP:
            template.paper_format = payslip_format(request, institute, template)
        else:
            template.paper_format = request.POST.get('paper_format') or template.paper_format
        template.two_up_a5_on_a4 = request.POST.get('two_up_a5_on_a4') == '1'
        template.primary_color = (request.POST.get('primary_color') or '#163A50').strip()
        template.secondary_color = (request.POST.get('secondary_color') or '#008073').strip()
        template.accent_bg_color = (request.POST.get('accent_bg_color') or '#EAF6F4').strip()
        template.font_family = request.POST.get('font_family') or 'Helvetica'
        template.border_style = request.POST.get('border_style') or 'rounded'
        template.school_display_name = (request.POST.get('school_display_name') or '').strip()
        template.school_address = (request.POST.get('school_address') or '').strip()
        template.school_phone = (request.POST.get('school_phone') or '').strip()
        template.school_email = (request.POST.get('school_email') or '').strip()
        template.cnps_employer_number = (request.POST.get('cnps_employer_number') or '').strip()
        template.tax_number = (request.POST.get('tax_number') or '').strip()
        template.header_subtitle = (request.POST.get('header_subtitle') or '').strip()
        template.footer_legal_note = (request.POST.get('footer_legal_note') or '').strip()
        template.number_prefix = (request.POST.get('number_prefix') or template.number_prefix).strip().upper()[:16]

        try:
            for name in ('logo', 'stamp_image', 'signature_image'):
                if name in request.FILES:
                    setattr(template, name, forms.ImageField().clean(request.FILES[name]))
            template.clean_fields(exclude=('institute', 'updated_by', 'optional_fields'))
            if any(not re.fullmatch('#[0-9a-fA-F]{6}', getattr(template, name))
                   for name in ('primary_color', 'secondary_color', 'accent_bg_color')):
                raise forms.ValidationError('Choisissez des couleurs valides.')
        except forms.ValidationError as exc:
            messages.error(request, 'Modèle non enregistré. ' + ' '.join(exc.messages))
            return redirect(f"{request.path}?type={doc_type}")

        new_opts = {}
        for key in default_opts.keys():
            new_opts[key] = request.POST.get(f'opt_{key}') == '1'
        template.optional_fields = new_opts
        template.updated_by = request.user
        template.save()

        log_document_action(
            institute=institute,
            action='template_update',
            performed_by=request.user,
            paper_format=template.paper_format,
            details=f"Mise à jour du modèle {template.get_doc_type_display()} ({template.paper_format}, {template.primary_color}/{template.secondary_color}).",
            request=request,
        )
        messages.success(request, f"Modèle « {template.get_doc_type_display()} » enregistré avec succès.")
        return redirect(f"{request.path}?type={doc_type}")

    effective_opts = template.get_effective_optional_fields()
    opt_labels = {
        'show_national_matricule': 'Matricule national de l\'élève',
        'show_payer_info': 'Identité du parent / payeur',
        'show_next_due_date': 'Date d\'échéance suivante',
        'show_observations': 'Bloc observations',
        'show_qr_code': 'QR code de vérification sécurisé',
        'show_stamp': 'Cachet et signature de l\'établissement',
        'show_amount_in_words': 'Montant automatique en toutes lettres',
        'show_cashier_name': 'Nom de l\'agent encaisseur',
        'show_fee_breakdown': 'Détail par nature de frais (Dû / Versé / Solde)',
        'show_payer_signature': 'Zone signature du payeur',
        'show_student_status': 'Statut élève (Affecté / Non Affecté)',
        'show_cnps_numbers': 'Numéros CNPS (employeur et salarié)',
        'show_tax_number': 'Numéro contribuable / activité',
        'show_employer_charges': 'Bloc charges patronales (à titre informatif)',
        'show_employee_signature': 'Zone émargement salarié',
        'show_overtime': 'Ligne heures supplémentaires',
        'show_benefits_in_kind': 'Ligne avantages en nature',
        'show_professional_category': 'Catégorie professionnelle',
    }
    optional_field_items = [
        {'key': k, 'label': opt_labels.get(k, k), 'checked': bool(effective_opts.get(k, True))}
        for k in default_opts.keys()
    ]

    return render(request, 'financial_documents/customizer.html', {
        'institute': institute,
        'template': template,
        'doc_type': doc_type,
        'paper_formats': PAYSLIP_FORMATS if doc_type == DOC_TYPE_PAYSLIP else PAPER_FORMAT_CHOICES,
        'font_families': FONT_FAMILY_CHOICES,
        'border_styles': BORDER_STYLE_CHOICES,
        'optional_field_items': optional_field_items,
    })


@login_required
@never_cache
def template_preview_pdf_view(request):
    """Prévisualisation PDF en direct avant impression (exemples ou modèles vierges)."""
    institute = resolve_institute(request, actions=_pdf_actions(request))
    doc_type = DOC_TYPE_PAYSLIP if request.GET.get('type') == DOC_TYPE_PAYSLIP else DOC_TYPE_RECEIPT
    is_blank = request.GET.get('blank') == '1'
    if doc_type == DOC_TYPE_PAYSLIP and not workspace(request).payroll:
        raise PermissionDenied
    template = FinancialDocumentTemplate.get_or_create_default(institute, doc_type, persist=False)
    style = template_to_style_dict(template)

    # Surcharges temporaires de prévisualisation (sans modifier la BDD)
    if request.GET.get('primary_color'):
        style['primary_color'] = request.GET['primary_color']
    if request.GET.get('secondary_color'):
        style['secondary_color'] = request.GET['secondary_color']
    if request.GET.get('font_family'):
        style['font_family'] = request.GET['font_family']
    if request.GET.get('border_style'):
        style['border_style'] = request.GET['border_style']

    sample = build_sample_snapshot(doc_type, institute, template)

    if doc_type == DOC_TYPE_PAYSLIP:
        fmt = payslip_format(request, institute, template)
        pdf_bytes = render_payslip_pdf(
            sample, style, paper_format=fmt,
            badge_text='MODÈLE VIERGE' if is_blank else SPECIMEN,
            is_blank=is_blank,
        )
    else:
        fmt = request.GET.get('format') or template.paper_format
        two_up = request.GET.get('two_up') == '1' or (
            doc_type == DOC_TYPE_RECEIPT and template.two_up_a5_on_a4 and not request.GET.get('format')
        )
        pdf_bytes = render_receipt_pdf(
            sample, style, paper_format=fmt,
            badge_text='MODÈLE VIERGE' if is_blank else SPECIMEN,
            is_blank=is_blank,
            two_up_a5_on_a4=two_up,
        )

    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'inline; filename="SPECIMEN_{doc_type.upper()}.pdf"'
    return resp


# =====================================================================
# 5. REGISTRE ARCHIVES (ORIGINAUX / DUPLICATAS), ENVOIS & AUDIT
# =====================================================================

@login_required
@never_cache
def issued_registry_view(request):
    institute = resolve_institute(request)
    doc_type = request.GET.get('type') or ''
    query = (request.GET.get('q') or '').strip()

    qs = _documents(request, institute).select_related('issued_by')
    if doc_type in (DOC_TYPE_RECEIPT, DOC_TYPE_PAYSLIP):
        qs = qs.filter(doc_type=doc_type)
    if query:
        qs = qs.filter(
            Q(document_number__icontains=query) | Q(recipient_name__icontains=query)
        )

    controls = payroll_controls(request)
    documents = list(qs.select_related('tuition_payment', 'payment_allocation', 'payroll_entry')[:100])
    for doc in documents:
        doc.can_cancel = controls['delete'] and not _cancel_refusal(doc)
    return render(request, 'financial_documents/registry.html', {
        'institute': institute,
        'documents': documents,
        'controls': payroll_controls(request),
        **(format_choices(institute) if workspace(request).payroll else {}),
        'doc_type': doc_type,
        'query': query,
        'paper_formats': PAPER_FORMAT_CHOICES,
    })


@login_required
@never_cache
def issued_document_pdf_view(request, pk):
    institute = resolve_institute(request, actions=_pdf_actions(request))
    doc = get_object_or_404(_documents(request, institute), pk=pk)
    if doc.doc_type == DOC_TYPE_PAYSLIP:
        paper_format = payslip_format(request, institute)
        two_up = False
    else:
        paper_format = _receipt_format(request.GET.get('format'))
        two_up = request.GET.get('two_up') == '1'
    download = request.GET.get('download') == '1'

    pdf_bytes = render_issued_document_pdf(
        doc, request=request, paper_format=paper_format, two_up=two_up, mark_print=True,
    )
    disposition = 'attachment' if download else 'inline'
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'{disposition}; filename="{doc.document_number}.pdf"'
    return resp


@login_required
@never_cache
def send_document_email_view(request, pk):
    actions = ('export',)
    institute = resolve_institute(request, actions=actions if request.method == 'POST' else ())
    doc = get_object_or_404(_documents(request, institute), pk=pk)
    if request.method == 'POST':
        recipient_email = (request.POST.get('recipient_email') or doc.recipient_email or '').strip()
        if not recipient_email:
            messages.error(request, 'Veuillez renseigner une adresse email valide.')
        else:
            try:
                send_document_by_email(doc, recipient_email, request=request)
                messages.success(request, f"Document {doc.document_number} envoyé par email à {recipient_email}.")
            except Exception:
                logger.exception('Envoi du document %s impossible', doc.pk)
                messages.error(request, 'Le document n’a pas pu être envoyé. Vérifiez l’adresse, puis réessayez.')
    return redirect('financial_documents:registry')


@login_required
@never_cache
def share_document_whatsapp_view(request, pk):
    institute = resolve_institute(request, actions=('export',))
    doc = get_object_or_404(_documents(request, institute), pk=pk)
    if doc.doc_type == DOC_TYPE_PAYSLIP:
        messages.warning(request, 'Pour des raisons de confidentialité, les bulletins de paie sont envoyés par email sécurisé.')
        return redirect('financial_documents:payroll_list')
    url = build_whatsapp_share_url(doc, request=request)
    return redirect(url)


def _cancel_refusal(doc):
    """Une pièce suit son écriture : annuler le reçu d'un versement valide le perdrait sans rendre l'argent."""
    if doc.status != IssuedFinancialDocument.STATUS_ISSUED:
        return 'Ce document est déjà annulé.'
    direct, bill, entry = doc.tuition_payment, doc.payment_allocation, doc.payroll_entry
    if (direct and not direct.is_deleted) or (bill and bill.transaction_status == 'completed'):
        return 'Ce reçu justifie un versement valide. Supprimez ou remboursez le versement : son reçu sera annulé.'
    if entry and entry.linked_expense_id:
        return 'Ce bulletin est réglé. Il ne peut plus être annulé.'
    return ''


@login_required
@never_cache
def cancel_issued_document_view(request, pk):
    actions = ('delete',)
    institute = resolve_institute(request, actions=actions if request.method == 'POST' else ())
    doc = get_object_or_404(_documents(request, institute), pk=pk)
    if request.method == 'POST':
        refusal = _cancel_refusal(doc)
        if refusal:
            messages.error(request, refusal)
            return redirect('financial_documents:registry')
        reason = (request.POST.get('reason') or 'Annulation administrative').strip()
        doc.status = IssuedFinancialDocument.STATUS_CANCELLED
        doc.save(update_fields=['status'])
        log_document_action(
            institute=institute,
            action='cancel',
            performed_by=request.user,
            document=doc,
            details=f"Annulation du document {doc.document_number} : {reason}",
            request=request,
        )
        messages.warning(request, f"Le document {doc.document_number} a été marqué comme ANNULÉ.")
    return redirect('financial_documents:registry')


@login_required
@never_cache
def audit_log_view(request):
    institute = resolve_institute(request)
    action_filter = request.GET.get('action') or ''
    logs = FinancialDocumentAuditLog.objects.filter(
        institute=institute
    ).select_related('document', 'performed_by')
    if not workspace(request).payroll:
        logs = logs.filter(document__doc_type=DOC_TYPE_RECEIPT)
    if action_filter:
        logs = logs.filter(action=action_filter)

    return render(request, 'financial_documents/audit_log.html', {
        'institute': institute,
        'logs': logs[:150],
        'action_choices': FinancialDocumentAuditLog.ACTION_CHOICES,
        'action_filter': action_filter,
    })


# =====================================================================
# 6. VÉRIFICATION CRYPTOGRAPHIQUE QR CODE (AVEC PROTECTION CONFIDENTIALITÉ)
# =====================================================================

@never_cache
def verify_document_view(request, token):
    """
    Page publique de vérification d'authenticité via QR Code.
    Vérifie la signature HMAC-SHA256 et masque les détails sensibles des bulletins de paie
    pour tout visiteur non authentifié.
    """
    doc = IssuedFinancialDocument.objects.select_related('institute').filter(verification_token=token).first()
    if not doc:
        return render(request, 'financial_documents/verify.html', {
            'found': False,
            'is_authentic': False,
        }, status=404)

    is_authentic = doc.verify_integrity() and doc.status == IssuedFinancialDocument.STATUS_ISSUED
    if doc.doc_type == DOC_TYPE_RECEIPT:
        if doc.tuition_payment_id and doc.tuition_payment.is_deleted:
            is_authentic = False
        if doc.payment_allocation_id and doc.payment_allocation.transaction_status != 'completed':
            is_authentic = False
    show_confidential = False
    if request.user.is_authenticated:
        space = workspace(request)
        show_confidential = space.school == doc.institute and (
            space.finance if doc.doc_type == DOC_TYPE_RECEIPT else space.payroll
        )

    log_document_action(
        institute=doc.institute,
        action='verify',
        performed_by=request.user if request.user.is_authenticated else None,
        document=doc,
        details=f"Vérification QR Code ({'AUTHENTIQUE' if is_authentic else 'INVALIDE/ANNULÉ'}).",
        request=request,
    )

    # NB : on ne passe volontairement PAS snapshot_data au contexte. verify.html
    # ne l'utilise jamais (il lit uniquement les champs simples de doc) et tout
    # contexte financier immuable inutile est une surface de fuite, notamment
    # via les panneaux de débogage (Django Debug Toolbar pprint le contexte).
    return render(request, 'financial_documents/verify.html', {
        'found': True,
        'doc': doc,
        'is_authentic': is_authentic,
        'show_confidential': show_confidential,
    })
