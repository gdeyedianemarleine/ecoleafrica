"""Règlements de factures scolaires, en francs CFA."""

from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from .models import FeeInstallment, FeeInvoice, PaymentAllocation, PaymentAuditLog, SMSTransactionNotification
from .services import calculate_sms_segments

PAYABLE = ('issued', 'partially_paid')


def payment_parts(payment, invoices):
    """Écarter intégralement les ventilations invalides ou concernant une autre école."""
    if not isinstance(payment.allocations_json, list) or not payment.allocations_json:
        return {}
    amounts = defaultdict(Decimal)
    try:
        for line in payment.allocations_json:
            if not isinstance(line, dict):
                return {}
            key = str(line['invoice_id'])
            amount = Decimal(str(line['amount']))
            if key not in invoices or not amount.is_finite() or amount <= 0 or amount > payment.amount or amount % 1:
                return {}
            amounts[key] += amount
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return {}
    return amounts if sum(amounts.values()) == payment.amount else {}


def reconciled_allocations(invoices):
    """Valider chaque reçu sur toutes les factures de son élève, même hors page."""
    schools = defaultdict(set)
    for invoice in invoices:
        schools[invoice.student_id].add(invoice.institute_id)
    eligible = defaultdict(set)
    for student, school, pk in FeeInvoice.objects.filter(
        student_id__in=schools, institute_id__in={i.institute_id for i in invoices},
        status__in=(*PAYABLE, 'paid'),
    ).order_by().values_list('student_id', 'institute_id', 'pk').iterator():
        eligible[student, school].add(str(pk))

    amounts = defaultdict(Decimal)
    assigned = defaultdict(Decimal)
    flagged = set()
    payments = PaymentAllocation.objects.filter(
        transaction_status='completed', student_id__in=schools,
    ).order_by().only('student_id', 'amount', 'allocations_json')
    for payment in payments.iterator():
        for school in schools[payment.student_id]:
            owner = payment.student_id, school
            parts = payment_parts(payment, eligible[owner])
            if not parts:
                flagged.add(owner)
                continue
            for key, amount in parts.items():
                amounts[key] += amount
            for line in payment.allocations_json:
                if line.get('installment_id'):
                    assigned[str(line['invoice_id']), str(line['installment_id'])] += Decimal(str(line['amount']))
    return amounts, assigned, flagged


def payment_schedule(invoice, paid, assigned):
    """Répartir les versements non ventilés sur les premières échéances à couvrir."""
    parts = invoice.active_installments
    if not parts or sum(part.amount for part in parts) != invoice.total_amount:
        return [(invoice.due_date, invoice.total_amount, max(0, invoice.total_amount - paid))]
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
        dates.append((part.due_date, part.amount, due - applied))
    return dates


def balances(invoices):
    """Rapprocher les règlements puis calculer les échéances restant à couvrir."""
    today = timezone.localdate()
    invoices = list(invoices.prefetch_related(Prefetch(
        'installments', queryset=FeeInstallment.objects.exclude(status='cancelled').order_by('due_date', 'pk'),
        to_attr='active_installments',
    )))
    amounts, assigned, flagged = reconciled_allocations(invoices)
    for invoice in invoices:
        invoice.reconciliation = (invoice.student_id, invoice.institute_id) in flagged
        invoice._allocated = amounts[str(invoice.pk)]
        schedule = payment_schedule(invoice, invoice._allocated, assigned)
        unpaid = [(day, due) for day, _, due in schedule if due]
        invoice.first_due, invoice.first_amount = unpaid[0] if unpaid else (invoice.due_date, 0)
        invoice.overdue_amount = sum(due for day, due in unpaid if day < today)
        invoice.past_billed = sum(gross for day, gross, _ in schedule if day < today)
    return invoices


@transaction.atomic
def settle(space, receipt, lines):
    entries = {line['invoice'].pk: line['amount'] for line in lines}
    if not entries or len(entries) != len(lines):
        raise ValidationError("Renseignez chaque facture une seule fois.")
    locked = space.invoices.select_related(None).select_for_update().filter(pk__in=entries, status__in=PAYABLE)
    invoices = list(locked.order_by('pk'))
    if len(invoices) != len(entries):
        raise ValidationError("Une facture est déjà réglée ou indisponible.")
    # Un versement non rapproché fausse le solde : même blocage que dans le dossier de l'élève.
    if reconciled_allocations(invoices)[2]:
        raise ValidationError("Rapprochez les versements de l’élève avant tout encaissement.")
    receipts = []
    for invoice in invoices:
        amount = entries[invoice.pk]
        balance = invoice.remaining_balance
        if amount <= 0 or amount > balance:
            raise ValidationError(f"{invoice.invoice_number} · Le solde disponible est de {balance:.0f} FCFA.")
        ref = receipt['reference']
        key = sha256(f"{invoice.pk}:{ref.casefold()}".encode()).hexdigest()
        payment, created = PaymentAllocation.objects.get_or_create(
            idempotency_key=key,
            defaults={
                'student': invoice.student,
                'amount': amount,
                'transaction_reference': ref,
                'payment_method': receipt['method'],
                'notes': receipt['notes'],
                'transaction_status': 'completed',
                'payment_date': timezone.now(),
                'processed_by': space.user,
                'receipt_number': f"REC-{uuid4().hex[:12].upper()}",
                'allocations_json': [{'invoice_id': invoice.pk, 'amount': int(amount)}],
            },
        )
        if not created:
            raise ValidationError("Cette référence a déjà été utilisée sur cette facture.")
        invoice.status = 'paid' if amount == balance else 'partially_paid'
        invoice.save(update_fields=['status', 'modified'])
        PaymentAuditLog.objects.create(
            payment=payment,
            action='create',
            performed_by=space.user,
            new_value={'invoice': invoice.pk, 'amount': str(amount), 'reference': ref},
        )
        student = invoice.student.admission_student
        if student.guardian_mobile_number:
            body = f"{space.school.name} · Versement de {amount:.0f} FCFA enregistré. Reçu {payment.receipt_number}."
            SMSTransactionNotification.objects.create(
                student=invoice.student,
                recipient_phone=student.guardian_mobile_number,
                recipient_name=student.name,
                notification_type='payment_success',
                body=body,
                sms_segments=calculate_sms_segments(body)['segments'],
            )
        receipts.append(payment.receipt_number)
    return receipts
