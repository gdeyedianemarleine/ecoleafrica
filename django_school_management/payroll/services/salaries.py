"""Versions de rémunération : préparation, approbation et configuration collective."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..models import (
    PayrollLine, PayrollSettings, Rubric, SalaryGrid, SalaryProfile, StaffDeduction, StaffFile, StaffRubric,
)
from .audit import log, snapshot
from .runs import MonthData, compute_staff, eligible

COPY = ('grid', 'mode', 'frequency', 'currency', 'base_salary', 'hourly_rate', 'daily_rate', 'course_rate',
        'vacation_rate', 'replacement_rate', 'supervision_rate', 'contractual_hours', 'contractual_days',
        'payment_method', 'bank_name', 'bank_account_secret', 'momo_operator', 'momo_number_secret', 'account')
QUICK = {'transport': 'TRANS', 'housing': 'LOG'}


def latest(staff, *, drafts=True):
    states = ('draft', 'approved') if drafts else ('approved',)
    return SalaryProfile.objects.filter(staff=staff, status__in=states).order_by('-effective_from', '-pk').first()


def new_version(staff, user, effective_from, reason, base=None, **changes):
    """Prépare une nouvelle version à partir de la dernière, sans toucher à l’historique."""
    base = base or latest(staff, drafts=False)
    values = {name: getattr(base, name) for name in COPY} if base else {}
    values.update(changes)
    return SalaryProfile(institute=staff.institute, staff=staff, created_by=user, effective_from=effective_from,
                         reason=reason, status='draft', **values)


def _open_month(staff, on):
    if PayrollLine.objects.filter(staff=staff, status='issued', run__period__gte=on.replace(day=1)).exists():
        raise ValidationError('Un bulletin définitif couvre déjà cette date. Choisissez le mois suivant et un rappel de salaire.')


@transaction.atomic
def decide(obj, user, approved, request=None):
    """Approuve ou refuse une configuration, une rubrique ou une retenue."""
    obj = type(obj).objects.select_for_update().select_related('staff').get(pk=obj.pk)
    if obj.status != 'draft':
        raise ValidationError('Cet élément est déjà traité.')
    if approved:
        if PayrollSettings.of(obj.institute).dual_control and obj.created_by_id == user.pk:
            raise ValidationError('Double contrôle : une autre personne habilitée doit approuver cet élément.')
        obj.full_clean()
        if not isinstance(obj, StaffDeduction):
            _open_month(obj.staff, obj.effective_from if isinstance(obj, SalaryProfile) else obj.start)
        if isinstance(obj, StaffRubric):
            for old in StaffRubric.objects.filter(staff=obj.staff, rubric=obj.rubric, status='approved').filter(
                    Q(end=None) | Q(end__gte=obj.start)):
                before = snapshot(old)
                if old.start >= obj.start:
                    raise ValidationError('Cette rubrique est déjà attribuée à partir de cette date.')
                old.end = obj.start - timedelta(days=1)
                old.save()
                log(obj.institute, user, 'fin de rubrique', old, before=before, request=request)
    before = snapshot(obj)
    obj.status = 'approved' if approved else 'rejected'
    obj.approved_by, obj.approved_at = user, timezone.now()
    obj.save()
    log(obj.institute, user, ('approbation' if approved else 'refus') + ' · ' + obj._meta.model_name, obj, before=before,
        request=request)
    return obj


def estimate(staff, data, profile=None, rubrics=()):
    """Calcul prévisionnel, sans enregistrement ni approbation."""
    saved = data.profiles[staff.pk], data.rubrics[staff.pk]
    if profile:
        values = SalaryProfile(**{f.attname: getattr(profile, f.attname) for f in profile._meta.concrete_fields})
        values.effective_from = data.period
        data.profiles[staff.pk] = [values]
    codes = {r.rubric_id for r in rubrics}
    data.rubrics[staff.pk] = [r for r in saved[1] if r.rubric_id not in codes] + list(rubrics)
    try:
        result, _ = compute_staff(staff, data)
    finally:
        data.profiles[staff.pk], data.rubrics[staff.pk] = saved
    return result['totals'] if result else None


def grid_rows(institute, period, staff=None):
    staff = list(staff if staff is not None else eligible(institute, period))
    data = MonthData(institute, period, staff)
    rows = []
    for person in staff:
        profile = data.profiles[person.pk][-1] if data.profiles[person.pk] else None
        amounts = {'transport': 0, 'housing': 0, 'seniority': '', 'other': 0, 'benefits': 0}
        for item in data.rubrics[person.pk]:
            if item.status != 'approved':
                continue
            amount = int(item.rubric.amount if item.amount is None else item.amount)
            code = item.rubric.code
            if item.rubric.calc == 'seniority':
                amounts['seniority'] = 'Oui'
            elif code in QUICK.values():
                amounts[next(k for k, v in QUICK.items() if v == code)] = amount
            else:
                amounts['benefits' if item.rubric.kind == 'benefit' else 'other'] += amount
        contract = data.contracts[person.pk][-1] if data.contracts[person.pk] else None
        result, anomalies = compute_staff(person, data)
        totals = result['totals'] if result else {}
        blocked = [a['message'] for a in anomalies if a['severity'] == 'blocking']
        rows.append({
            'id': person.pk, 'matricule': person.matricule, 'name': person.name, 'function': person.get_function_display(),
            'contract': contract.get_kind_display() if contract else '',
            'base_salary': int(profile.base_salary) if profile else 0,
            'hourly_rate': int(profile.hourly_rate) if profile else 0, **amounts,
            'tax_profile': f'{person.effective_parts} part(s)', 'social_profile': 'CNPS' if person.cnps_number else 'CNPS à compléter',
            'advances': totals.get('advances', 0), 'withheld': totals.get('other_deductions', 0),
            'gross': totals.get('gross', 0), 'net': totals.get('net', 0),
            'state': 'pending' if person.pk in data.drafts else 'blocked' if blocked else 'ready', 'issues': blocked,
        })
    return rows


def _amount(value, name):
    try:
        amount = Decimal(str(value).replace(' ', '').replace('\u202f', '').replace('\xa0', '') or 0)
    except InvalidOperation:
        raise ValidationError(f'{name} : nombre attendu.') from None
    if not amount.is_finite() or not 0 <= amount <= 999999999 or amount != amount.to_integral_value():
        raise ValidationError(f'{name} : montant entier positif attendu.')
    return amount


def apply_grid(institute, user, rows, effective_from, reason, *, commit, request=None):
    """Contrôle les cellules modifiées. À l’enregistrement, tout passe ou rien ne passe."""
    if effective_from.day != 1:
        raise ValidationError('La date d’effet collective doit être le premier jour d’un mois.')
    if not (reason or '').strip():
        raise ValidationError('Indiquez le motif de la modification.')
    people = {s.matricule: s for s in StaffFile.objects.filter(
        institute=institute, matricule__in=[str(r.get('matricule', '')) for r in rows])}
    rubrics = {r.code: r for r in Rubric.objects.filter(institute=institute, code__in=QUICK.values(), active=True)}
    data = MonthData(institute, effective_from, list(people.values()))
    report, objects, seen = [], [], set()
    for row in rows:
        matricule = str(row.get('matricule', ''))
        item = {'matricule': matricule, 'name': '', 'errors': [], 'changes': [], 'gross': None, 'net': None}
        report.append(item)
        staff = people.get(matricule)
        if not staff or matricule in seen:
            item['errors'].append('Matricule en double.' if staff else 'Salarié inconnu dans cet établissement.')
            continue
        seen.add(matricule)
        item['name'] = staff.name
        try:
            _open_month(staff, effective_from)
            profile, changed = None, []
            current = data.profiles[staff.pk][-1] if data.profiles[staff.pk] else None
            values = {}
            for key, label in (('base_salary', 'Salaire de base'), ('hourly_rate', 'Taux horaire')):
                if key in row:
                    amount = _amount(row[key], label)
                    old = getattr(current, key) if current else Decimal(0)
                    if amount != old:
                        values[key] = amount
                        item['changes'].append(f'{label} : {int(old)} → {int(amount)}')
            if values:
                if staff.pk in data.drafts:
                    raise ValidationError('Une configuration attend déjà une approbation.')
                profile = new_version(staff, user, effective_from, reason, current, **values)
                if not current:
                    profile.mode = 'mixed' if profile.base_salary and profile.hourly_rate else (
                        'fixed' if profile.base_salary else 'hourly')
                profile.full_clean(exclude=['created_by'])
            for key, code in QUICK.items():
                if key not in row:
                    continue
                amount = _amount(row[key], code)
                old = next((r for r in data.rubrics[staff.pk] if r.rubric.code == code and r.status == 'approved'), None)
                before = (old.rubric.amount if old.amount is None else old.amount) if old else Decimal(0)
                if amount == before:
                    continue
                if code not in rubrics:
                    raise ValidationError(f'Rubrique {code} absente du catalogue.')
                if StaffRubric.objects.filter(staff=staff, rubric=rubrics[code], status='draft').exists():
                    raise ValidationError(f'{rubrics[code].label} : une modification attend déjà une approbation.')
                changed.append(StaffRubric(institute=institute, staff=staff, rubric=rubrics[code], amount=amount,
                                           start=effective_from, reason=reason, created_by=user, status='approved'))
                item['changes'].append(f'{rubrics[code].label} : {int(before)} → {int(amount)}')
            totals = estimate(staff, data, profile, changed) if profile or changed else None
            if totals:
                item['gross'], item['net'] = totals['gross'], totals['net']
            for rubric in changed:
                rubric.status = 'draft'
            objects += [o for o in (profile, *changed) if o]
        except ValidationError as error:
            item['errors'] += error.messages
    errors = sum(bool(i['errors']) for i in report)
    if commit:
        if errors:
            raise ValidationError('Corrigez les lignes en erreur avant d’enregistrer.')
        with transaction.atomic():
            for obj in objects:
                obj.save()
                log(institute, user, 'configuration collective', obj, reason=reason, request=request)
    return {'rows': report, 'errors': errors, 'changes': len(objects)}


@transaction.atomic
def bulk_raise(institute, user, staff, percent, amount, effective_from, reason, request=None):
    """Augmentation collective : une version à approuver par salarié."""
    rows = []
    data = MonthData(institute, effective_from, list(staff))
    for person in staff:
        if not data.profiles[person.pk]:
            raise ValidationError(f'{person.name} : aucun salaire approuvé.')
        base = data.profiles[person.pk][-1].base_salary
        new = (base * (100 + percent) / 100 + amount).quantize(Decimal(1))
        rows.append({'matricule': person.matricule, 'base_salary': str(new)})
    return apply_grid(institute, user, rows, effective_from, reason, commit=True, request=request)


@transaction.atomic
def assign_grid(grid, staff, user, effective_from, reason, request=None):
    created = []
    for person in staff:
        if SalaryProfile.objects.filter(staff=person, status='draft').exists():
            raise ValidationError(f'{person.name} : une configuration attend déjà une approbation.')
        if grid.min_seniority > person.seniority_years(effective_from):
            raise ValidationError(f'{person.name} : ancienneté insuffisante pour cette grille.')
        if grid.function and grid.function != person.function:
            raise ValidationError(f'{person.name} : la grille vise une autre fonction.')
        _open_month(person, effective_from)
        mode = 'mixed' if grid.base_salary and grid.hourly_rate else 'fixed' if grid.base_salary else 'hourly'
        profile = new_version(person, user, effective_from, reason, grid=grid, mode=mode, base_salary=grid.base_salary,
                              hourly_rate=grid.hourly_rate, contractual_hours=grid.contractual_hours)
        profile.full_clean(exclude=['created_by'])
        profile.save()
        log(grid.institute, user, 'attribution de grille', profile, reason=reason, request=request)
        created.append(profile)
    return created


@transaction.atomic
def assign_rubric(rubric, staff, user, amount, start, end, reason, request=None):
    for person in staff:
        item = StaffRubric(institute=rubric.institute, staff=person, rubric=rubric, amount=amount, start=start, end=end,
                           reason=reason, created_by=user)
        item.full_clean(exclude=['created_by'])
        item.save()
        log(rubric.institute, user, 'attribution collective de rubrique', item, reason=reason, request=request)


def suggested_grid(staff, on):
    """Grille active la plus précise pour la fonction, la catégorie et l’ancienneté."""
    grids = SalaryGrid.objects.filter(institute=staff.institute, active=True, effective_from__lte=on,
                                      min_seniority__lte=staff.seniority_years(on), function__in=('', staff.function),
                                      category__in=('', staff.category))
    return max(grids, key=lambda g: (bool(g.category), bool(g.function), g.min_seniority, g.effective_from), default=None)
