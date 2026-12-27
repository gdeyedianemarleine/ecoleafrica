"""Écritures de paie SYSCOHADA en partie double, uniques par clé et jamais modifiées."""
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ..models import AccountMapping, JournalEntry, JournalItem, PayrollSettings
from .audit import log

ZERO = Decimal(0)
HELD = {'advance': 'advance', 'acompte': 'acompte', 'loan': 'loan', 'garnishment': 'garnishment'}


def accounts(institute):
    return {m.key: (m.account, m.label) for m in AccountMapping.objects.filter(institute=institute)}


def post(institute, *, key, journal, label, items, user, on=None, run=None, cost_center='', reversal_of=None):
    """`items` : liste (compte, libellé, débit, crédit). Une clé déjà passée renvoie l’écriture existante."""
    existing = JournalEntry.objects.filter(institute=institute, key=key).first()
    if existing:
        return existing
    grouped = defaultdict(lambda: [ZERO, ZERO])
    for account, text, debit, credit in items:
        grouped[account, text][0] += debit
        grouped[account, text][1] += credit
    rows = []
    for (account, text), (debit, credit) in grouped.items():
        balance = debit - credit
        if balance:
            rows.append(JournalItem(account=account, label=text[:150], cost_center=cost_center,
                                    debit=max(balance, ZERO), credit=max(-balance, ZERO)))
    if sum((r.debit for r in rows), ZERO) != sum((r.credit for r in rows), ZERO):
        raise ValidationError('Écriture comptable déséquilibrée.')
    if not rows:
        raise ValidationError('Écriture comptable vide.')
    with transaction.atomic():
        entry = JournalEntry.objects.create(institute=institute, key=key, journal=journal, label=label[:200], run=run,
                                            date=on or timezone.localdate(), created_by=user, reversal_of=reversal_of)
        for row in rows:
            row.entry = entry
        JournalItem.objects.bulk_create(rows)
    return entry


def account_of(mapping, key):
    if key not in mapping:
        raise ValidationError(f'Compte comptable manquant : {key}.')
    return mapping[key]


def post_payroll(line, user):
    """Constate la dette salariale et sociale. Le paiement fait l’objet d’une autre écriture."""
    mapping = accounts(line.institute)
    totals = line.result['totals']
    items = []

    def debit(key, amount):
        items.append((*account_of(mapping, key), Decimal(amount), ZERO))

    def credit(key, amount):
        items.append((*account_of(mapping, key), ZERO, Decimal(amount)))

    for row in line.result['lines']:
        if row['gain']:
            if row['account']:
                items.append((row['account'], row['label'], Decimal(row['gain']), ZERO))
            else:
                debit(row['section'], row['gain'])
            if row['section'] == 'benefit':
                credit('benefit_offset', row['gain'])
        if row['section'] == 'contribution':
            social = row['code'].startswith('CNPS') or row['code'] == 'CMU'
            debt = 'cmu' if row['code'] == 'CMU' else 'cnps' if social else 'employer_tax'
            debit('social_charges' if social else 'tax_charges', row['employer'])
            credit(debt, row['deduction'] + row['employer'])
        elif row['section'] == 'tax':
            credit('its', row['deduction'])
        elif row['section'] == 'deduction':
            credit(HELD.get(row['account'], 'withheld'), row['deduction'])
    credit('net', totals['net'])
    return post(line.institute, key=f'paie:{line.pk}', journal='PAIE', items=items, user=user, run=line.run,
                on=line.run.payment_date, cost_center=line.staff.cost_center,
                label=f'Paie {line.run.period:%m/%Y} {line.staff.matricule}')


def reverse(key, run, user):
    entry = JournalEntry.objects.filter(institute=run.institute, key=key).first()
    if not entry:
        return None
    items = list(entry.items.all())
    return post(run.institute, key='extourne:' + key, journal=entry.journal, label='Extourne ' + entry.label, run=run,
                user=user, reversal_of=entry, on=run.payment_date, cost_center=items[0].cost_center,
                items=[(i.account, i.label, i.credit, i.debit) for i in items])


def post_payment(payment, user):
    mapping = accounts(payment.institute)
    method = payment.batch.method
    return post(payment.institute, key=f'paiement:{payment.pk}', journal='TRES', user=user, run=payment.batch.run,
                on=payment.paid_on, label=f'Salaire {payment.batch.run.period:%m/%Y} {payment.line.staff.matricule}',
                items=[(*account_of(mapping, 'net'), payment.amount, ZERO),
                       (*account_of(mapping, method), ZERO, payment.amount)])


def post_advance(deduction, method, on, user):
    mapping = accounts(deduction.institute)
    return post(deduction.institute, key=f'avance:{deduction.pk}', journal='TRES', user=user, on=on,
                label=f'{deduction.get_kind_display()} {deduction.staff.matricule}',
                items=[(*account_of(mapping, HELD[deduction.kind]), deduction.total, ZERO),
                       (*account_of(mapping, method), ZERO, deduction.total)])


def post_settlement(declaration, method, on, user):
    mapping = accounts(declaration.institute)
    code = declaration.code
    key = 'its' if code == 'ITS' else 'cmu' if code == 'CMU' else 'cnps' if code.startswith('CNPS') else 'employer_tax'
    return post(declaration.institute, key=f'declaration:{declaration.pk}', journal='TRES', user=user, on=on,
                label=f'Règlement {declaration.label} {declaration.period:%m/%Y}',
                items=[(*account_of(mapping, key), declaration.total, ZERO),
                       (*account_of(mapping, method), ZERO, declaration.total)])


def balance(institute, start, end):
    """Balance des comptes mouvementés par la paie, soldes d’ouverture compris."""
    items = JournalItem.objects.filter(entry__institute=institute)
    names = {}
    for account, label in items.order_by('pk').values_list('account', 'label'):
        names.setdefault(account, label)
    opening = {r['account']: r['d'] - r['c'] for r in items.filter(entry__date__lt=start).order_by().values(
        'account').annotate(d=Sum('debit'), c=Sum('credit'))}
    moves = {r['account']: r for r in items.filter(entry__date__range=(start, end)).order_by().values(
        'account').annotate(d=Sum('debit'), c=Sum('credit'))}
    rows = []
    for account in sorted(set(opening) | set(moves)):
        d, c = (moves.get(account, {}).get(k, ZERO) for k in 'dc')
        initial = opening.get(account, ZERO)
        rows.append({'account': account, 'label': names[account], 'opening': initial, 'debit': d, 'credit': c,
                     'closing': initial + d - c})
    return rows


def validate_accounts(institute, user, request=None):
    settings = PayrollSettings.of(institute)
    settings.accounts_validated_by, settings.accounts_validated_at = user, timezone.now()
    settings.save()
    log(institute, user, 'validation du plan de comptes', settings, request=request)
