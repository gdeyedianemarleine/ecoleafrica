"""Consultation des frais par les familles, sans droit d'émission de reçu."""

from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.utils.http import content_disposition_header

from django_school_management.financial_documents.models import DOC_TYPE_RECEIPT, IssuedFinancialDocument
from django_school_management.financial_documents.services import allocation_lines, render_issued_document_pdf
from .billing import PAYABLE
from .models import FamilyLink, FeeInstallment, FeeInvoice, PaymentAllocation, TuitionPayment


def _check_link(space, student):
    if not space.school or space.role != 'parent' or not FamilyLink.objects.filter(
        parent=space.user, parent__is_active=True, student=student, institute=space.school, active=True,
        student__is_dropped=False, student__is_alumni=False,
        student__admission_student__choosen_department__institute=space.school,
    ).exists():
        raise Http404
    if {'comptabilite', 'paiements'} & space.denied:
        raise PermissionDenied


def _can_download(space):
    return not space.permissions or (space.permissions.can_print and space.permissions.can_export)


def _receipts(space, student):
    """Ne retenir que les reçus émis pour une seule source de paiement valide."""
    return IssuedFinancialDocument.objects.filter(
        Q(template=None) | Q(template__institute=space.school, template__doc_type=DOC_TYPE_RECEIPT),
        Q(tuition_payment__student=student, tuition_payment__is_deleted=False, payment_allocation=None)
        | Q(payment_allocation__student=student, payment_allocation__transaction_status='completed', tuition_payment=None),
        institute=space.school, doc_type=DOC_TYPE_RECEIPT, payroll_entry=None,
        status=IssuedFinancialDocument.STATUS_ISSUED, is_locked=True,
    )


def _payment_parts(payment, invoices):
    """Écarter intégralement les ventilations invalides ou concernant une autre école."""
    amounts = defaultdict(Decimal)
    try:
        for line in payment.allocations_json:
            key = str(line['invoice_id'])
            amount = Decimal(str(line['amount']))
            if key not in invoices or not amount.is_finite() or amount <= 0 or amount % 1:
                return {}
            amounts[key] += amount
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return {}
    return amounts if sum(amounts.values()) == payment.amount else {}


def _remaining_dates(invoice, paid, assigned):
    """Répartir les versements non ventilés sur les premières échéances à couvrir."""
    parts = invoice.active_installments
    if not parts or sum(part.amount for part in parts) != invoice.total_amount:
        return [(invoice.due_date, max(0, invoice.total_amount - paid))]
    targets = [min(part.amount, assigned.get((str(invoice.pk), str(part.pk)), 0)) for part in parts]
    credits = [min(part.amount, max(part.paid_amount, target)) for part, target in zip(parts, targets)]
    if sum(credits) > paid:
        # Après remboursement, seules les affectations encore confirmées font foi.
        credits = targets
    available = paid - sum(credits)
    dates = []
    for part, credit in zip(parts, credits):
        due = part.amount - credit
        applied = min(due, available)
        available -= applied
        if due > applied:
            dates.append((part.due_date, due - applied))
    return dates


def finance_context(space, student):
    _check_link(space, student)
    today = timezone.localdate()
    fees = FeeInvoice.objects.filter(
        student=student, institute=space.school, status__in=(*PAYABLE, 'paid'),
    ).prefetch_related(Prefetch(
        'installments', queryset=FeeInstallment.objects.exclude(status='cancelled').order_by('due_date', 'pk'),
        to_attr='active_installments',
    )).order_by('due_date', 'pk')
    invoices = {str(invoice.pk): invoice for invoice in fees}
    documents = {}
    eligible = _receipts(space, student).defer('snapshot_data') if _can_download(space) else []
    for doc in eligible:
        if doc.verify_integrity():
            documents.setdefault((doc.payment_allocation_id, doc.tuition_payment_id, doc.amount_total), doc.pk)

    paid = defaultdict(Decimal)
    assigned = defaultdict(Decimal)
    payments = []
    for payment in PaymentAllocation.objects.filter(
        student=student, transaction_status__in=('completed', 'refunded'),
    ).order_by('-payment_date', '-pk'):
        parts = _payment_parts(payment, invoices)
        if not parts:
            continue
        refunded = payment.transaction_status == 'refunded'
        if not refunded:
            for key, amount in parts.items():
                paid[key] += amount
            for line in payment.allocations_json:
                if line.get('installment_id'):
                    assigned[str(line['invoice_id']), str(line['installment_id'])] += Decimal(str(line['amount']))
        payments.append({
            'number': payment.receipt_number,
            'date': payment.payment_date,
            'method': payment.get_payment_method_display(),
            'amount': payment.amount,
            'items': [(invoices[key].invoice_number, amount) for key, amount in parts.items()],
            'refunded': refunded,
            'document_id': documents.get((payment.pk, None, payment.amount)),
        })

    rows = []
    deadlines = defaultdict(Decimal)
    for key, invoice in invoices.items():
        dates = [(day, amount) for day, amount in _remaining_dates(invoice, paid[key], assigned) if amount]
        for day, amount in dates:
            deadlines[day] += amount
        rows.append({
            'number': invoice.invoice_number,
            'label': invoice.get_invoice_type_display(),
            'issued': invoice.issue_date,
            'amount': invoice.total_amount,
            'paid': paid[key],
            'balance': invoice.total_amount - min(paid[key], invoice.total_amount),
            'dates': dates,
        })
    direct = [{
        'number': item.receipt_number,
        'date': item.payment_date,
        'method': item.get_payment_method_display(),
        'label': item.get_payment_type_display(),
        'amount': item.amount,
        'document_id': documents.get((None, item.pk, item.amount)),
    } for item in TuitionPayment.objects.filter(student=student, is_deleted=False).order_by('-payment_date', '-pk')]
    upcoming = min((day for day in deadlines if day >= today), default=None)
    return {'finance': {
        'today': today,
        'billed': sum((row['amount'] for row in rows), Decimal(0)),
        'paid': sum(paid.values(), Decimal(0)),
        'balance': sum(deadlines.values(), Decimal(0)),
        'overdue': sum((amount for day, amount in deadlines.items() if day < today), Decimal(0)),
        'next_due': upcoming,
        'next_amount': deadlines.get(upcoming, Decimal(0)),
        'direct_total': sum((item['amount'] for item in direct), Decimal(0)),
        'invoices': rows,
        'payments': payments,
        'direct': direct,
    }}


@transaction.atomic
def receipt_response(request, space, student, document_id):
    """Télécharger une copie du registre sans créer de document ni consommer l'original."""
    if not request.user.is_authenticated or space.user.pk != request.user.pk:
        raise Http404
    _check_link(space, student)
    if not _can_download(space):
        raise PermissionDenied
    eligible = _receipts(space, student).order_by().values('pk')
    doc = get_object_or_404(
        IssuedFinancialDocument.objects.select_for_update().filter(pk__in=eligible), pk=document_id,
    )
    source = doc.payment_allocation or doc.tuition_payment
    if (
        not doc.verify_integrity()
        or doc.amount_total != source.amount
        or doc.snapshot_data.get('payment_reference') != source.receipt_number
    ):
        raise Http404
    if doc.payment_allocation_id:
        allocation_lines(source, space.school)
    content = render_issued_document_pdf(doc, request=request, mark_print=False)
    response = HttpResponse(content, content_type='application/pdf')
    response['Content-Disposition'] = content_disposition_header(True, f'{doc.document_number}.pdf')
    add_never_cache_headers(response)
    return response
