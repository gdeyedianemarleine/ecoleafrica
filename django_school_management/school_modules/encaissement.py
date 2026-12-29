"""Guichet unique : ce qui est dû par nature, répartition, un reçu par versement et la caisse.

Tout règlement de facture passe par `collect` : guichet, paiement groupé et paiement en ligne.
"""
import re
from calendar import monthrange
from hashlib import sha256
from uuid import uuid4

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from django_school_management.students.models import Student

from .billing import PAYABLE, reconciled_allocations
from .fee_rules import EXAM_KINDS, issue_student_fees, previously_billed, student_quote
from .models import (
    CashMovement, CashRegisterSession, FeeInstallment, FeeInvoice, PaymentAllocation, PaymentAuditLog, SchoolPolicy,
    SMSTransactionNotification, TuitionPayment,
)
from .services import calculate_sms_segments

NATURES = {'registration': 'Inscription', 'tuition': 'Scolarité', **dict.fromkeys(EXAM_KINDS, 'Droits d’examen'),
           'inscription': 'Inscription', 'scolarite': 'Scolarité'}
OTHER = 'Autres frais'
NATURE_ORDER = ['Inscription', 'Scolarité', 'Droits d’examen', OTHER]
CLOSED = 'Exercice clôturé. Aucun encaissement n’est possible.'
TOKEN = re.compile(r'[0-9a-f]{32}')


def nature(kind):
    return NATURES.get(kind, OTHER)


def closed(school):
    return SchoolPolicy.objects.filter(institute=school, finance_mode='closed').exists()


def francs(value, label='Montant'):
    """Montant saisi, en francs CFA entiers et positifs."""
    text = re.sub(r'[\s\u202f\xa0]', '', str(value or ''))
    if not re.fullmatch(r'[0-9]{1,10}', text) or not int(text):
        raise ValidationError(f'{label} : indiquez un montant entier et positif en FCFA.')
    return int(text)


def add_months(day, count):
    year, month = divmod(day.month - 1 + count, 12)
    year += day.year
    return day.replace(year=year, month=month + 1, day=min(day.day, monthrange(year, month + 1)[1]))


def distribute(amount, dues):
    """Répartir un montant sur des lignes [(clé, reste)] dans l'ordre donné."""
    parts = {}
    for key, rest in dues:
        share = min(amount, int(rest))
        if share > 0:
            parts[key] = share
            amount -= share
    if amount:
        raise ValidationError(f'Le montant dépasse le reste à payer de {amount} FCFA.')
    return parts


# --- Caisse ----------------------------------------------------------------------------------------

def till(school, user):
    """Caisse ouverte de l'utilisateur, verrouillée."""
    if not user:
        return None
    return CashRegisterSession.objects.select_for_update().filter(
        institute=school, opened_by=user, status='open').order_by('-opened_at', '-pk').first()


def in_cash(payment):
    """Montant de ce versement encore présent en caisse : entrées moins sorties."""
    total = dict(payment.cash_movements.order_by().values_list('movement_type').annotate(total=Sum('amount')))
    return total.get('inflow', 0) - total.get('outflow', 0)


def _movement(session, payment, kind, amount, text, user):
    source = 'related_tuition' if isinstance(payment, TuitionPayment) else 'related_payment'
    CashMovement.objects.create(session=session, movement_type=kind, amount=amount, recorded_by=user,
                                description=f'{text} {payment.receipt_number}'[:255], **{source: payment})


def cash_in(payment, school, user):
    """Entrée automatique d'un versement en espèces. Renvoie False sans caisse ouverte."""
    if payment.payment_method != 'especes':
        return True
    missing = payment.amount - in_cash(payment)
    if missing <= 0:
        return True
    session = till(school, user)
    if session:
        _movement(session, payment, 'inflow', missing, 'Versement', user)
    return bool(session)


def cash_out(payment, school, user):
    """Sortie automatique après remboursement ou suppression, jamais au-delà du solde de la caisse."""
    amount = in_cash(payment)
    if amount <= 0:
        return True
    session = till(school, user)
    if not session or session.current_balance < amount:
        return False
    _movement(session, payment, 'outflow', amount, 'Annulation du versement', user)
    return True


# --- Règlement -------------------------------------------------------------------------------------

@transaction.atomic
def collect(school, student, parts, *, method, reference, key, notes='', user=None):
    """Régler une ou plusieurs factures d'un élève avec un seul versement et un seul reçu."""
    if closed(school):
        raise ValidationError(CLOSED)
    if not parts:
        raise ValidationError('Indiquez au moins un montant à encaisser.')
    invoices = list(FeeInvoice.objects.select_for_update(of=('self',)).filter(
        institute=school, student=student, student__admission_student__choosen_department__institute=school,
        pk__in=parts, status__in=PAYABLE).order_by('pk'))
    if len(invoices) != len(parts):
        raise ValidationError("Une facture est déjà réglée ou indisponible.")
    # Un versement non rapproché fausse le solde : même blocage que dans le dossier de l'élève.
    paid, _, flagged = reconciled_allocations(invoices)
    if flagged:
        raise ValidationError("Rapprochez les versements de l’élève avant tout encaissement.")
    for invoice in invoices:
        amount, balance = parts[invoice.pk], invoice.total_amount - paid[str(invoice.pk)]
        if amount <= 0 or amount % 1 or amount > balance:
            raise ValidationError(f"{invoice.invoice_number} · Le solde disponible est de {max(balance, 0):.0f} FCFA.")
    for earlier in PaymentAllocation.objects.filter(student=student, transaction_reference__iexact=reference):
        lines = earlier.allocations_json if isinstance(earlier.allocations_json, list) else []
        if {str(line.get('invoice_id')) for line in lines if isinstance(line, dict)} & {str(pk) for pk in parts}:
            raise ValidationError("Cette référence a déjà été utilisée sur cette facture.")
    total = sum(parts.values())
    payment, created = PaymentAllocation.objects.get_or_create(idempotency_key=key, defaults=dict(
        student=student, amount=total, transaction_reference=reference, payment_method=method, notes=notes,
        transaction_status='completed', payment_date=timezone.now(), processed_by=user,
        receipt_number=f"REC-{uuid4().hex[:12].upper()}",
        allocations_json=[{'invoice_id': item.pk, 'amount': int(parts[item.pk])} for item in invoices]))
    if not created:
        raise ValidationError("Cette référence a déjà été utilisée sur cette facture.")
    for invoice in invoices:
        done = parts[invoice.pk] == invoice.total_amount - paid[str(invoice.pk)]
        invoice.status = 'paid' if done else 'partially_paid'
        invoice.save(update_fields=['status', 'modified'])
    PaymentAuditLog.objects.create(payment=payment, action='create', performed_by=user, new_value={
        'invoices': {str(pk): int(amount) for pk, amount in parts.items()}, 'amount': str(total), 'reference': reference})
    payment.in_till = cash_in(payment, school, user)
    person = student.admission_student
    if person.guardian_mobile_number:
        body = f"{school.name} · Versement de {total:.0f} FCFA enregistré. Reçu {payment.receipt_number}."
        SMSTransactionNotification.objects.create(
            student=student, recipient_phone=person.guardian_mobile_number, recipient_name=person.name,
            notification_type='payment_success', body=body, sms_segments=calculate_sms_segments(body)['segments'])
    return payment


# --- Frais à facturer ------------------------------------------------------------------------------

def quote(space, student, *, lock=False):
    """Frais non encore facturés : (tarif, obligatoires, facultatifs). Tarif, droits saisis puis droit d'examen."""
    from .examens_frais import exam_due, exam_kind, tracks
    from .fee_rules import billing_students
    from .views_finance import legacy_balances

    # Un élève sorti règle ses factures émises. Aucun frais nouveau ne lui est proposé.
    if student.is_dropped or student.is_alumni:
        return None, {}, {}
    schedule, charges, options = student_quote(space, student, lock=lock)
    billed = set(previously_billed(space.invoices.filter(student=student), student.ac_session_id)
                 .values_list('invoice_type', flat=True))
    if 'total' in billed:
        return schedule, charges, options
    charges = dict(charges)
    records = space.students.filter(pk=student.pk)
    if not schedule and not billed - set(EXAM_KINDS):
        row = next(legacy_balances(space, records), None)
        for kind, target in (('inscription', 'registration'), ('autres', 'annex'), ('scolarite', 'tuition')):
            if row and row['detail'].get(kind):
                charges[target] = row['detail'][kind]
    exam = exam_kind(student, tracks(space.school))
    if exam and exam not in billed and exam not in charges:
        due = exam_due(space.school, list(billing_students(records)), exam).get(student.pk)
        if due and due['rest']:
            charges[exam] = due['rest']
    return schedule, charges, options


def version(student, schedule, charges, options):
    payload = (student.pk, student.ac_session_id, schedule and schedule.pk, schedule and schedule.modified.isoformat(),
               sorted((k, int(v)) for k, v in charges.items()), sorted((k, int(v)) for k, v in options.items()))
    return sha256(repr(payload).encode()).hexdigest()


def due_date(raw):
    due = forms.DateField(input_formats=['%Y-%m-%d'], error_messages={
        'required': 'Indiquez l’échéance des frais à facturer.'}).clean(raw)
    if due < timezone.localdate():
        raise ValidationError('Choisissez une échéance à partir d’aujourd’hui.')
    return due


@transaction.atomic
def issue_charges(space, student, schedule, charges, due):
    """Émettre les frais calculés côté serveur. Le tarif garde son propre contrôle."""
    if not space.can_collect:
        raise PermissionDenied
    from_rate = {}
    if schedule:
        _, required, optional = student_quote(space, student)
        from_rate = {kind: amount for kind, amount in charges.items() if kind in {**required, **optional}}
    created = list(issue_student_fees(space, student, schedule, from_rate, due)) if from_rate else []
    today = timezone.localdate()
    created += FeeInvoice.objects.bulk_create([FeeInvoice(
        institute=space.school, student=student, ac_session_id=student.ac_session_id, invoice_type=kind,
        total_amount=amount, issue_date=today, due_date=due, status='issued', created_by=space.user,
        invoice_number=f'FCT-{today.year}-{uuid4().hex[:14].upper()}',
    ) for kind, amount in charges.items() if kind not in from_rate])
    return created


# --- Guichet ---------------------------------------------------------------------------------------

def receive(request, student, bills):
    """Encaisser depuis le guichet. Renvoie (versement, nouveau)."""
    space, post = request.space, request.POST
    token = post.get('jeton', '')
    if not TOKEN.fullmatch(token):
        raise ValidationError('Actualisez la page avant d’encaisser.')
    key = sha256(f'guichet:{space.school.pk}:{student.pk}:{token}'.encode()).hexdigest()
    with transaction.atomic():
        try:
            with transaction.atomic():
                schedule, charges, options = quote(space, student, lock=True)
        except ValidationError:
            # Tarif ambigu : seules les factures déjà émises restent encaissables.
            schedule, charges, options = None, {}, {}
        Student._base_manager.select_for_update().filter(pk=student.pk).first()
        known = PaymentAllocation.objects.filter(idempotency_key=key).first()
        if known:
            return known, False
        if post.get('quote') != version(student, schedule, charges, options):
            raise ValidationError('Le tarif ou les factures ont changé. Vérifiez les montants puis recommencez.')
        method = post.get('method', '')
        if method not in dict(PaymentAllocation.PAYMENT_METHOD_CHOICES):
            raise ValidationError('Choisissez un mode de paiement.')
        reference = ' '.join(post.get('reference', '').split())[:50]
        if not reference:
            if method != 'especes':
                raise ValidationError('Indiquez la référence de la transaction, du chèque ou du bordereau.')
            reference = f'ESP-{token[:16].upper()}'
        dues = {f'f{bill.pk}': bill.remaining_balance for bill in bills if bill.status != 'paid'}
        dues.update({f'n{kind}': amount for kind, amount in charges.items()})
        allowed = {**dues, **{f'n{kind}': amount for kind, amount in options.items()}}
        typed = {name[6:]: francs(value) for name, value in post.items()
                 if name.startswith('ligne_') and value.strip() not in ('', '0')}
        if not typed.keys() <= allowed.keys():
            raise ValidationError('Une ligne n’est plus à payer. Actualisez la page.')
        if typed:
            if post.get('montant', '').strip() and francs(post['montant']) != sum(typed.values()):
                raise ValidationError('La répartition ne correspond pas au montant reçu.')
        else:
            typed = distribute(francs(post.get('montant'), 'Montant reçu'), dues.items())
        for name, amount in typed.items():
            if amount > allowed[name]:
                raise ValidationError(f'Le reste à payer de cette ligne est de {allowed[name]:.0f} FCFA.')
        parts = {int(name[1:]): amount for name, amount in typed.items() if name[0] == 'f'}
        fresh = {name[1:]: amount for name, amount in typed.items() if name[0] == 'n'}
        if fresh:
            lines = {**charges, **{kind: options[kind] for kind in fresh if kind in options}}
            for invoice in issue_charges(space, student, schedule, lines, due_date(post.get('due_date'))):
                if invoice.invoice_type in fresh:
                    parts[invoice.pk] = fresh[invoice.invoice_type]
        return collect(space.school, student, parts, method=method, reference=reference, key=key,
                       notes=post.get('notes', '').strip()[:1000], user=space.user), True


@transaction.atomic
def plan(request, bills):
    """Étaler une facture en échéances mensuelles égales, le reliquat d'arrondi sur la première."""
    if not request.space.can_edit:
        raise PermissionDenied
    post = request.POST
    bill = next((item for item in bills if str(item.pk) == post.get('facture')), None)
    if not bill:
        raise ValidationError('Choisissez une facture de ce dossier.')
    try:
        count = forms.IntegerField(min_value=2, max_value=12).clean(post.get('nombre'))
    except ValidationError:
        raise ValidationError('Choisissez entre 2 et 12 échéances.')
    first = due_date(post.get('premiere'))
    invoice = FeeInvoice.objects.select_for_update().filter(pk=bill.pk, status__in=PAYABLE).first()
    if not invoice or invoice.total_amount % 1 or invoice.total_amount < count:
        raise ValidationError('Cette facture ne peut pas être échelonnée.')
    old = invoice.installments.exclude(status='cancelled')
    if old.filter(Q(paid_amount__gt=0) | Q(status='paid')).exists():
        raise ValidationError('Un échéancier déjà entamé ne se remplace pas.')
    number = invoice.installments.aggregate(n=Max('installment_number'))['n'] or 0
    old.update(status='cancelled')
    share, extra = divmod(int(invoice.total_amount), count)
    dates = [add_months(first, rank) for rank in range(count)]
    FeeInstallment.objects.bulk_create([FeeInstallment(
        invoice=invoice, installment_number=number + rank + 1, due_date=day, amount=share + (extra if not rank else 0),
    ) for rank, day in enumerate(dates)])
    invoice.due_date = dates[-1]
    invoice.save(update_fields=['due_date', 'modified'])
    return invoice, count
