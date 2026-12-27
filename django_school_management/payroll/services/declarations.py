"""États sociaux et fiscaux préparés depuis les bulletins émis."""
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from ..models import Declaration, PayrollLine, RegulatoryScale
from . import ledger
from .audit import log, snapshot


def issued_lines(institute, start, end):
    return PayrollLine.objects.filter(
        institute=institute, status='issued', run__period__range=(start, end)).select_related('staff', 'run', 'entry')


@transaction.atomic
def prepare(institute, period, user, request=None):
    sums = defaultdict(lambda: [0, 0, 0, ''])
    for line in issued_lines(institute, period, period):
        for item in line.result['contributions']:
            row = sums[item['code']]
            for i, key in enumerate(('base', 'employee', 'employer')):
                row[i] += item[key]
            row[3] = item['label']
        row = sums['ITS']
        row[0] += line.result['totals']['taxable']
        row[1] += line.result['totals']['tax']
        row[3] = 'ITS retenu à la source'
    if not sums:
        raise ValidationError('Aucun bulletin émis pour ce mois.')
    bodies = dict(RegulatoryScale.objects.filter(institute=institute).values_list('code', 'beneficiary'))
    for code, (base, worker, company, label) in sums.items():
        declaration, created = Declaration.objects.select_for_update().get_or_create(
            institute=institute, period=period, code=code,
            defaults=dict(label=label, base=base, employee_amount=worker, employer_amount=company,
                          beneficiary=bodies.get(code, ''), updated_by=user))
        values = (declaration.base, declaration.employee_amount, declaration.employer_amount)
        if not created and values != (base, worker, company):
            if declaration.status != 'prepared':
                raise ValidationError(f'{label} : déjà déposée avec d’autres montants. Une déclaration rectificative est nécessaire.')
            declaration.base, declaration.employee_amount, declaration.employer_amount = base, worker, company
            declaration.save()
    log(institute, user, 'préparation des déclarations', after={'mois': period.isoformat(), 'états': len(sums)}, request=request)


@transaction.atomic
def file(declaration, user, reference, on, request=None):
    declaration = Declaration.objects.select_for_update().get(pk=declaration.pk)
    if declaration.status != 'prepared':
        raise ValidationError('Cette déclaration est déjà déposée.')
    if not reference.strip() or on > timezone.localdate():
        raise ValidationError('Indiquez la référence du dépôt et une date passée ou du jour.')
    before = snapshot(declaration)
    declaration.status, declaration.filed_on, declaration.updated_by = 'filed', on, user
    declaration.filing_reference = reference.strip()[:100]
    declaration.save()
    log(declaration.institute, user, 'dépôt de déclaration', declaration, before=before, request=request)


@transaction.atomic
def settle(declaration, user, reference, method, on, request=None):
    declaration = Declaration.objects.select_for_update().get(pk=declaration.pk)
    if declaration.status != 'filed':
        raise ValidationError('Enregistrez d’abord le dépôt.')
    if not reference.strip() or on > timezone.localdate():
        raise ValidationError('Indiquez la référence du règlement et une date passée ou du jour.')
    before = snapshot(declaration)
    declaration.status, declaration.payment_reference = 'paid', reference.strip()[:100]
    declaration.updated_by = user
    declaration.save()
    if declaration.total:
        ledger.post_settlement(declaration, method, on, user)
    log(declaration.institute, user, 'règlement de déclaration', declaration, before=before, request=request)
