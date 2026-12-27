"""Paiements : préparation, autorisation distincte, puis confirmation de chaque règlement réel."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from django_school_management.financial_documents.models import PayrollEntry
from django_school_management.school_modules.models import SchoolExpense
from ..models import PaymentBatch, PayrollLine, PayrollRun, PayrollSettings, SalaryPayment
from . import ledger
from .audit import log


@transaction.atomic
def prepare(run, method, user, line_ids=None, amounts=None, request=None):
    """Prépare les règlements restants. `amounts` permet un paiement partiel par ligne."""
    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if run.status != 'issued':
        raise ValidationError('Émettez les bulletins définitifs avant de préparer un paiement.')
    lines = run.lines.select_for_update(of=('self',)).filter(status='issued', entry__payment_method=method)
    if line_ids is not None:
        lines = lines.filter(pk__in=line_ids)
    lines = list(lines.exclude(payments__status='prepared').order_by('pk'))
    batch, payments = None, []
    for line in lines:
        amount = (amounts or {}).get(line.pk, line.due)
        if line.due <= 0:
            continue
        if not 0 < amount <= line.due:
            raise ValidationError(f'{line.staff.name} : le montant doit être compris entre 1 et {int(line.due)} FCFA.')
        batch = batch or PaymentBatch.objects.create(institute=run.institute, run=run, method=method, prepared_by=user)
        payments.append(SalaryPayment(institute=run.institute, batch=batch, line=line, amount=amount))
    if not payments:
        raise ValidationError('Aucun salaire à régler avec ce mode de paiement.')
    SalaryPayment.objects.bulk_create(payments)
    log(run.institute, user, 'préparation de paiements', batch, after={
        'paiements': len(payments), 'total': str(sum(p.amount for p in payments))}, request=request)
    return batch


@transaction.atomic
def authorize(batch, user, request=None):
    batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status != 'prepared':
        raise ValidationError('Ce lot est déjà traité.')
    if PayrollSettings.of(batch.institute).dual_control and batch.prepared_by_id == user.pk:
        raise ValidationError('Double contrôle : la personne qui a préparé le lot ne peut pas l’autoriser.')
    batch.status, batch.authorized_by, batch.authorized_at = 'authorized', user, timezone.now()
    batch.save()
    log(batch.institute, user, 'autorisation de paiement', batch, request=request)
    return batch


def _close(batch):
    if not batch.payments.filter(status='prepared').exists() and batch.status == 'authorized':
        batch.status = 'closed'
        batch.save(update_fields=['status', 'modified'])


@transaction.atomic
def confirm(payment, user, reference, paid_on, request=None):
    """Enregistre un règlement déjà effectué. L’application n’envoie jamais d’argent elle-même."""
    line = PayrollLine.objects.select_for_update(of=('self',)).select_related('entry', 'staff').get(pk=payment.line_id)
    payment = SalaryPayment.objects.select_for_update().select_related('batch__run').get(pk=payment.pk)
    reference = reference.strip()
    if payment.batch.status != 'authorized' or payment.status != 'prepared':
        raise ValidationError('Ce paiement n’est pas autorisé ou a déjà été traité.')
    if not reference:
        raise ValidationError('Indiquez la référence de la transaction ou de la décharge.')
    if paid_on > timezone.localdate():
        raise ValidationError('La date de paiement ne peut pas être future.')
    if payment.amount > line.due:
        raise ValidationError('Le montant dépasse le reste à payer.')
    if payment.batch.method in ('virement', 'mobile_money') and SalaryPayment.objects.filter(
            institute=payment.institute, reference=reference, status='confirmed', batch__method=payment.batch.method,
            line=line).exists():
        raise ValidationError('Cette référence est déjà enregistrée pour ce salarié.')
    payment.status, payment.reference, payment.paid_on, payment.confirmed_by = 'confirmed', reference[:80], paid_on, user
    payment.expense = SchoolExpense.objects.create(
        institute=payment.institute, category='salaire', recorded_by=user, amount=payment.amount, expense_date=paid_on,
        label=f'Salaire {payment.batch.run.period:%m/%Y} · paiement {payment.pk}', beneficiary=line.staff.name[:150],
        note=f'{payment.batch.get_method_display()} · {reference}')
    payment.save()
    line.paid = line.payments.filter(status='confirmed').aggregate(s=Sum('amount'))['s'] or Decimal(0)
    line.save(update_fields=['paid', 'modified'])
    if line.paid >= line.net:
        line.entry.status = PayrollEntry.STATUS_PAID
        line.entry.linked_expense = payment.expense
        line.entry.save(update_fields=['status', 'linked_expense', 'modified'])
    ledger.post_payment(payment, user)
    _close(payment.batch)
    log(payment.institute, user, 'paiement confirmé', payment, staff=line.staff, request=request)
    return payment


@transaction.atomic
def fail(payment, user, reason, request=None):
    payment = SalaryPayment.objects.select_for_update().select_related('batch', 'line__staff').get(pk=payment.pk)
    if payment.status != 'prepared':
        raise ValidationError('Ce paiement est déjà traité.')
    if not reason.strip():
        raise ValidationError('Indiquez le motif de l’échec.')
    payment.status, payment.failure = 'failed', reason.strip()[:200]
    payment.save()
    _close(payment.batch)
    log(payment.institute, user, 'paiement échoué', payment, staff=payment.line.staff, reason=reason, request=request)


@transaction.atomic
def cancel(batch, user, request=None):
    batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status not in ('prepared', 'authorized'):
        raise ValidationError('Ce lot est déjà clôturé.')
    batch.payments.filter(status='prepared').update(status='cancelled')
    batch.status = 'closed' if batch.payments.filter(status='confirmed').exists() else 'cancelled'
    batch.save()
    log(batch.institute, user, 'annulation de lot de paiement', batch, request=request)


@transaction.atomic
def reconcile(payment, user, on, request=None):
    payment = SalaryPayment.objects.select_for_update().get(pk=payment.pk)
    if payment.status != 'confirmed':
        raise ValidationError('Seul un paiement confirmé peut être rapproché.')
    payment.reconciled_on = on
    payment.save(update_fields=['reconciled_on', 'modified'])
    log(payment.institute, user, 'rapprochement bancaire', payment, staff=payment.line.staff, request=request)


def match_statement(batch, upload, user, on, request=None):
    """Rapproche les paiements dont la référence et le montant figurent sur la même ligne du relevé."""
    import csv
    from openpyxl import load_workbook

    if upload.size > 5 * 1024 * 1024:
        raise ValidationError('Relevé limité à 5 Mo.')
    if upload.name.lower().endswith('.xlsx'):
        try:
            rows = list(load_workbook(upload, read_only=True, data_only=True).worksheets[0].iter_rows(values_only=True, max_row=20000))
        except Exception:  # openpyxl lève des erreurs variées sur un fichier abîmé
            raise ValidationError('Relevé Excel illisible.') from None
    else:
        text = upload.read().decode('utf-8-sig', 'replace')
        rows = list(csv.reader(text.splitlines(), delimiter=max(';,\t', key=text.partition('\n')[0].count)))

    def number(cell):
        try:
            return abs(Decimal(str(cell).replace(' ', '').replace('\u202f', '').replace('\xa0', '').replace(',', '.')))
        except ArithmeticError:
            return None

    prepared = [([str(c).casefold().strip() for c in row if c is not None], {number(c) for c in row}) for row in rows]
    waiting = list(batch.payments.filter(status='confirmed', reconciled_on=None))
    matched, used = 0, set()
    for payment in waiting:
        reference = payment.reference.casefold()
        for index, (texts, numbers) in enumerate(prepared):
            if index not in used and payment.amount in numbers and any(
                    reference == t or reference in t.replace('/', ' ').split() for t in texts):
                used.add(index)
                reconcile(payment, user, on, request)
                matched += 1
                break
    return {'matched': matched, 'left': len(waiting) - matched}
