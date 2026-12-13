"""Règlements de factures scolaires, en francs CFA."""

from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import PaymentAllocation, PaymentAuditLog, SMSTransactionNotification
from .services import calculate_sms_segments

PAYABLE = ('issued', 'partially_paid')


def balances(invoices):
    """Rapproche en une requête les versements des élèves et leurs factures."""
    invoices = list(invoices)
    amounts = defaultdict(Decimal)
    payments = PaymentAllocation.objects.filter(
        transaction_status='completed', student_id__in={i.student_id for i in invoices}
    ).values_list('student_id', 'allocations_json')
    for student_id, allocations in payments.iterator():
        for line in allocations:
            amounts[student_id, str(line.get('invoice_id'))] += Decimal(str(line['amount']))
    for invoice in invoices:
        invoice._allocated = amounts[invoice.student_id, str(invoice.pk)]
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
