"""Bulletins de paie confidentiels, consultables depuis les espaces paie et salarié."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from django_school_management.financial_documents.models import (
    DOC_TYPE_PAYSLIP, FinancialDocumentTemplate, IssuedFinancialDocument, PayrollEntry,
)
from django_school_management.financial_documents.payroll_rules import compute_all_retentions
from django_school_management.financial_documents.payslip_formats import format_choices, payslip_format
from django_school_management.financial_documents.pdf_engine import render_payslip_pdf
from django_school_management.financial_documents.services import (
    build_payslip_snapshot, log_document_action, render_issued_document_pdf, resolve_institute,
    template_to_style_dict, validate_and_issue_payslip,
)
from .models import UserSchoolMembership
from .personnel_forms import NON_STAFF
from .personnel_models import Payslip
from .workspace import workspace


def entry_for_slip(slip, additional):
    """Use identical employee and payroll details for the preview and recorded payment."""
    membership = UserSchoolMembership.objects.filter(user=slip.user, institute=slip.institute).first()
    role = membership.role if membership else slip.user.requested_role
    job = dict(UserSchoolMembership.ROLE_CHOICES).get(role, slip.user.get_requested_role_display())
    return PayrollEntry(
        institute=slip.institute, employee_user=slip.user, employee_name=slip.employee_name[:180],
        employee_matricule=slip.user.employee_or_student_id or 'Non renseigné',
        employee_email=slip.user.email, employee_address='Non renseignée', job_title=job,
        period_year=slip.month.year, period_month=slip.month.month,
        base_salary=slip.base, primes=slip.bonus, other_deductions=additional,
        created_by=slip.prepared_by, validated_by=slip.approved_by, validated_at=slip.approved_at,
        observations=slip.note,
    )


def archive_payment(request, slip, additional, method):
    entry = entry_for_slip(slip, additional)
    entry.linked_expense = slip.expense
    entry.payment_reference = slip.reference
    entry.payment_date = slip.expense.expense_date
    entry.payment_method = method
    entry.is_locked = True
    entry.status = PayrollEntry.STATUS_PAID
    entry.save()
    validate_and_issue_payslip(entry, slip.institute, request.user, request=request, record_expense=False)


def _preview(request, slip, additional):
    entry = entry_for_slip(slip, additional)
    entry.recompute_totals()
    template = FinancialDocumentTemplate.get_or_create_default(slip.institute, DOC_TYPE_PAYSLIP, persist=False)
    fmt = payslip_format(request, slip.institute, template)
    style = template_to_style_dict(template)
    style['optional_fields']['show_stamp'] = False
    style['footer_legal_note'] = 'Aperçu confidentiel. Ce document ne justifie aucun règlement.'
    snapshot = build_payslip_snapshot(entry, slip.institute, template, f'APERÇU-{slip.pk}')
    snapshot.update(payment_date='Non réglé', payment_method='', payment_reference='')
    label = 'VALIDÉ - NON RÉGLÉ' if slip.approved_at else 'BROUILLON'
    content = render_payslip_pdf(snapshot, style, paper_format=fmt, badge_text=label)
    log_document_action(
        institute=slip.institute, action='preview', performed_by=request.user, request=request,
        paper_format=fmt, details=f'Aperçu du bulletin de paie n° {slip.pk}.',
    )
    return content


def _pdf_response(content, period, download):
    response = HttpResponse(content, content_type='application/pdf')
    disposition = 'attachment' if download else 'inline'
    response['Content-Disposition'] = f'{disposition}; filename="bulletin-paie-{period}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Robots-Tag'] = 'noindex, noarchive'
    return response


def _issued_pdf(request, document, download, fmt):
    if not document.verify_integrity() or document.status != IssuedFinancialDocument.STATUS_ISSUED:
        raise Http404
    entry = document.payroll_entry
    content = render_issued_document_pdf(document, request=request, paper_format=fmt)
    return _pdf_response(content, f'{entry.period_year}-{entry.period_month:02}', download)


@login_required
@require_GET
@never_cache
@transaction.atomic
def payslip_pdf(request, pk):
    download = request.GET.get('download') == '1'
    school = resolve_institute(request, payroll=True, actions=('print', 'export') if download else ('print',))
    slip = get_object_or_404(Payslip, institute=school, pk=pk)
    if not slip.expense_id:
        additional = slip.deductions - sum(compute_all_retentions(slip.base, slip.bonus).values())
        if additional < 0:
            return HttpResponse(
                'Retenues insuffisantes au regard du barème actuel. Régularisez la paie avant impression.',
                status=409, content_type='text/plain; charset=utf-8',
            )
        return _pdf_response(_preview(request, slip, additional), slip.month.strftime('%Y-%m'), download)

    fmt = payslip_format(request, school)
    entry = get_object_or_404(
        PayrollEntry.objects.select_for_update(), institute=school, employee_user_id=slip.user_id,
        linked_expense_id=slip.expense_id, linked_expense__institute=school, is_locked=True,
        status=PayrollEntry.STATUS_PAID, period_year=slip.month.year, period_month=slip.month.month,
    )
    document = IssuedFinancialDocument.objects.select_for_update().filter(
        institute=school, payroll_entry=entry, doc_type=DOC_TYPE_PAYSLIP,
    ).first()
    if not document:
        # Older payments predate automatic issuance. Only a payroll creator in an open period may issue.
        document = validate_and_issue_payslip(entry, school, request.user, request=request, record_expense=False)
    return _issued_pdf(request, document, download, fmt)


def _own_documents(request):
    space = workspace(request)
    if not space.school or space.role in NON_STAFF or 'personnel' in space.denied:
        raise PermissionDenied
    return IssuedFinancialDocument.objects.filter(
        institute=space.school, doc_type=DOC_TYPE_PAYSLIP, status=IssuedFinancialDocument.STATUS_ISSUED,
        payroll_entry__institute=space.school, payroll_entry__employee_user=request.user,
        payroll_entry__is_locked=True, payroll_entry__status__in=[
            PayrollEntry.STATUS_VALIDATED, PayrollEntry.STATUS_PAID,
        ],
    )


@login_required
@require_GET
@never_cache
def my_payslips(request):
    docs = _own_documents(request).select_related('payroll_entry').order_by(
        '-payroll_entry__period_year', '-payroll_entry__period_month', '-issued_at',
    )
    space = workspace(request)
    return render(request, 'school_modules/personnel/my_payslips.html', {
        'documents': docs, 'space': space, **format_choices(space.school),
        'can_download': not space.permissions or space.permissions.can_export,
    })


@login_required
@require_GET
@never_cache
@transaction.atomic
def my_payslip_pdf(request, pk):
    docs = _own_documents(request)
    permissions = workspace(request).permissions
    download = request.GET.get('download') == '1'
    if permissions and (not permissions.can_print or (download and not permissions.can_export)):
        raise PermissionDenied
    document = get_object_or_404(docs.select_for_update(), pk=pk)
    from django_school_management.payroll.models import PayslipNotice
    PayslipNotice.objects.filter(
        line__entry_id=document.payroll_entry_id, channel='internal', read_at=None).update(read_at=timezone.now())
    return _issued_pdf(request, document, download, payslip_format(request, document.institute))
