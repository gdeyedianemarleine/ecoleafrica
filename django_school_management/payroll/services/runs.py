"""Traitement mensuel : calcul par lots, contrôle, émission et correction.

Chaque lot est une transaction courte protégée par un verrou sur la paie. Après une
interruption, il suffit de relancer : seules les lignes restantes sont traitées.
"""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from django_school_management.financial_documents.models import (
    FinancialDocumentTemplate, IssuedFinancialDocument, PayrollEntry,
)
from django_school_management.financial_documents.services import validate_and_issue_payslip
from django_school_management.school_modules.personnel_models import Payslip
from .. import engine
from ..models import (
    DeductionRepayment, MonthlyVariable, PayrollAnomaly, PayrollLine, PayrollRun, PayrollSettings, SalaryProfile,
    StaffContract, StaffDeduction, StaffFile, StaffRubric,
)
from ..reference_ci import REQUIRED
from . import ledger
from .audit import log
from .setup import applicable_scales

BATCH = 25
OPEN = ('draft', 'computing', 'computed', 'controlled')
PROFILE_FIELDS = ('mode', 'base_salary', 'hourly_rate', 'daily_rate', 'course_rate', 'vacation_rate',
                  'replacement_rate', 'supervision_rate', 'contractual_hours', 'contractual_days', 'account')


def month_end(period):
    return period.replace(day=monthrange(period.year, period.month)[1])


def in_period(start, end):
    return Q(start__lte=end) & (Q(end=None) | Q(end__gte=start))


def eligible(institute, period):
    """Actifs, ou sortis pendant le mois avec un solde à verser."""
    end = month_end(period)
    return StaffFile.objects.filter(institute=institute).filter(
        Q(status='active') | Q(status='left', exit_date__gte=period)
    ).filter(Q(hire_date=None) | Q(hire_date__lte=end)).filter(Q(exit_date=None) | Q(exit_date__gte=period))


def scale_inputs(chosen):
    return [engine.Scale(s.code, s.label, s.kind, s.parameters, s.version, s.pk, s.status == 'validated')
            for s in chosen.values()]


class MonthData:
    """Charge en une fois les données d’un lot, pour limiter le nombre de requêtes."""

    def __init__(self, institute, period, staff, ignored=()):
        self.institute, self.period, self.end = institute, period, month_end(period)
        self.settings = PayrollSettings.of(institute)
        self.chosen = applicable_scales(institute, self.end)
        self.scales = scale_inputs(self.chosen)
        ids = [s.pk for s in staff]
        users = [s.user_id for s in staff if s.user_id]
        teachers = [s.teacher_id for s in staff if s.teacher_id]
        self.profiles, self.contracts, self.rubrics = defaultdict(list), defaultdict(list), defaultdict(list)
        self.variables, self.deductions = defaultdict(list), defaultdict(list)
        self.drafts = set(SalaryProfile.objects.filter(staff__in=ids, status='draft').values_list('staff_id', flat=True))
        for p in SalaryProfile.objects.filter(staff__in=ids, status='approved', effective_from__lte=self.end
                                              ).select_related('grid').order_by('effective_from', 'pk'):
            self.profiles[p.staff_id].append(p)
        for c in StaffContract.objects.filter(staff__in=ids).order_by('start'):
            self.contracts[c.staff_id].append(c)
        for r in StaffRubric.objects.filter(in_period(period, self.end), staff__in=ids).exclude(
                status='rejected').select_related('rubric'):
            self.rubrics[r.staff_id].append(r)
        for v in MonthlyVariable.objects.filter(staff__in=ids, period=period).exclude(status='rejected'):
            self.variables[v.staff_id].append(v)
        # Une retenue soldée par le bulletin en cours de correction redevient due.
        for d in StaffDeduction.objects.filter(
                Q(status__in=('draft', 'approved')) | Q(status='settled', repayments__line__in=ignored),
                staff__in=ids, start__lte=self.end).distinct().prefetch_related('repayments'):
            self.deductions[d.staff_id].append(d)
        self.legacy_users = set(Payslip.objects.filter(
            institute=institute, month=period, user__in=users).values_list('user_id', flat=True))
        entries = PayrollEntry.objects.filter(
            institute=institute, period_year=period.year, period_month=period.month, payroll_line=None,
        ).exclude(status='cancelled')
        self.legacy_users |= set(entries.filter(employee_user__in=users).values_list('employee_user_id', flat=True))
        self.legacy_teachers = set(entries.filter(teacher__in=teachers).values_list('teacher_id', flat=True))


def profile_values(profile):
    values = {name: getattr(profile, name) for name in PROFILE_FIELDS}
    values['conventional_minimum'] = profile.grid.conventional_minimum if profile.grid_id else None
    return values


def build_segments(profiles, start, end):
    """Découpe le mois à chaque changement de salaire approuvé."""
    before = [p for p in profiles if p.effective_from <= start]
    active = ([before[-1]] if before else []) + [p for p in profiles if start < p.effective_from <= end]
    # Deux versions à la même date : la dernière approuvée s’applique.
    active = [p for i, p in enumerate(active)
              if i == len(active) - 1 or active[i + 1].effective_from != p.effective_from]
    segments = []
    for index, profile in enumerate(active):
        first = max(start, profile.effective_from)
        last = active[index + 1].effective_from - timedelta(days=1) if index + 1 < len(active) else end
        segments.append(engine.Segment(first, last, profile_values(profile)))
    return segments


def compute_staff(staff, data, *, ignore_deduction=()):
    """Résultat du moteur pour un salarié, anomalies de dossier comprises."""
    found = []

    def add(severity, code, message):
        found.append({'severity': severity, 'code': code, 'message': message})

    start = max(filter(None, (data.period, staff.hire_date)))
    end = min(filter(None, (data.end, staff.exit_date)))
    contracts = [c for c in data.contracts[staff.pk] if c.start <= end and (not c.end or c.end >= start)]
    if not data.contracts[staff.pk]:
        add('blocking', 'contract_missing', 'Aucun contrat enregistré.')
    elif not contracts:
        add('blocking', 'contract_expired', 'Contrat expiré ou non commencé sans situation régularisée.')
    else:
        start = max(start, min(c.start for c in contracts))
        if all(c.end for c in contracts):
            last = max(c.end for c in contracts)
            if last < end:
                end = last
                add('warning', 'contract_ends', f'Le contrat se termine le {last:%d/%m/%Y}. Salaire proratisé.')
    segments = build_segments(data.profiles[staff.pk], start, end) if start <= end else []
    if not segments:
        add('blocking', 'salary_missing', 'Configuration salariale en attente d’approbation.' if staff.pk in data.drafts
            else 'Salaire non configuré.')
    else:
        if segments[0].start > start:
            add('warning', 'salary_partial', 'Le salaire approuvé ne couvre pas le début du mois. Montant proratisé.')
        if staff.pk in data.drafts:
            add('warning', 'salary_draft', 'Une nouvelle configuration salariale attend une approbation.')
    if not (staff.category or staff.classification):
        add('warning', 'category_missing', 'Classification professionnelle manquante.')
    if not staff.cnps_number:
        add('blocking' if data.settings.require_cnps_number else 'warning', 'cnps_missing', 'Numéro CNPS manquant.')
    if not staff.marital_status:
        add('warning', 'tax_profile', 'Situation matrimoniale non renseignée : profil fiscal incomplet.')
    if staff.tax_parts > 1 and not staff.tax_parts_justified:
        add('warning', 'parts_unjustified', 'Parts fiscales non justifiées : impôt calculé avec une seule part.')
    usual = engine.family_parts(staff.marital_status, staff.children)
    if staff.marital_status and staff.tax_parts != usual:
        add('warning', 'parts_unusual', f'{staff.tax_parts.normalize():f} part(s) saisie(s), {usual.normalize():f} attendue(s) selon la situation de famille.')
    if staff.status == 'left':
        add('warning', 'staff_left', 'Salarié sorti : vérifiez congés, préavis et éléments restant dus.')
    if staff.user_id in data.legacy_users and staff.user_id or staff.teacher_id in data.legacy_teachers and staff.teacher_id:
        add('blocking', 'duplicate', 'Un bulletin existe déjà pour ce mois dans la saisie individuelle.')
    if not segments:
        return None, found

    variables = {}
    for item in data.variables[staff.pk]:
        if item.status != 'validated':
            add('blocking', 'variable_pending', f'{item.get_kind_display()} : validation en attente.')
        else:
            variables[item.kind] = (item.value, item.rate)
            if item.kind == 'late' and item.value:
                add('info', 'late', f'{int(item.value)} minutes de retard relevées. Aucune retenue automatique.')
    mode = segments[-1].profile['mode']
    if mode == 'hourly' and not any(k in variables for k in MonthlyVariable.HOURS):
        add('blocking', 'hours_missing', 'Aucune heure validée pour ce salarié horaire.')
    if mode == 'daily' and 'days' not in variables:
        add('blocking', 'days_missing', 'Aucun jour travaillé validé pour ce salarié journalier.')

    rubrics, given = [], {}
    for item in data.rubrics[staff.pk]:
        r = item.rubric
        if not r.active or (r.month and r.month != data.period.month) or (r.start and r.start > data.end) or (
                r.end and r.end < data.period):
            continue
        if item.status != 'approved':
            add('warning', 'rubric_pending', f'{r.label} : non approuvée, non prise en compte.')
            continue
        given[r.pk] = r
        rubrics.append(engine.Rubric(
            code=r.code, label=r.label, kind=r.kind, calc=r.calc, amount=r.amount if item.amount is None else item.amount,
            percent=r.percent if item.percent is None else item.percent, quantity=item.quantity, ceiling=r.ceiling,
            prorate=r.prorate, tax_treatment=r.tax_treatment, tax_cap=r.tax_cap, social_treatment=r.social_treatment,
            social_cap=r.social_cap, account=r.account_key))
    for r in given.values():
        if r.kind == 'benefit' and r.replaces_id in given:
            add('blocking', 'benefit_paid_twice', f'{r.label} est fourni en nature et aussi versé en espèces.')

    deductions = []
    for item in data.deductions[staff.pk]:
        if item.status == 'draft':
            add('warning', 'deduction_pending', f'{item.get_kind_display()} : non autorisée, non prélevée.')
            continue
        repaid = sum((r.amount for r in item.repayments.all() if r.line_id not in ignore_deduction), Decimal(0))
        amount = min(item.monthly, item.total - repaid)
        if amount <= 0:
            continue
        if item.end and item.end < data.period:
            add('warning', 'deduction_ended', f'{item.get_kind_display()} : échéance dépassée, solde de {int(item.total - repaid)} FCFA.')
            continue
        if item.kind == 'garnishment' and not item.document_id:
            add('blocking', 'deduction_unjustified', 'Saisie sur rémunération sans pièce justificative.')
        deductions.append(engine.Deduction(item.pk, item.kind, item.get_kind_display(), amount))

    missing = [label for code, label in REQUIRED.items() if code not in data.chosen]
    if missing:
        add('warning', 'scale_missing', 'Barèmes absents pour ce mois : ' + ', '.join(missing) + '.')
    result = engine.compute(engine.PayInput(
        period=data.period, segments=segments, scales=data.scales, parts=staff.effective_parts,
        cmu_covered=staff.cmu_covered, seniority_years=staff.seniority_years(end), rubrics=rubrics, variables=variables,
        deductions=deductions, proration=data.settings.proration,
        max_deduction_percent=data.settings.max_deduction_percent))
    found += result.pop('anomalies')
    return result, found


def scale_problems(institute, period):
    """Barèmes manquants ou non validés : bloquent l’approbation."""
    chosen = applicable_scales(institute, month_end(period))
    problems = [f'{label} : aucun barème applicable en {period:%m/%Y}.' for code, label in REQUIRED.items()
                if code not in chosen]
    return problems + [f'{s.label} : barème non validé.' for s in chosen.values() if s.status != 'validated']


def scale_changes(institute, period):
    codes = applicable_scales(institute, period)
    return [f'{s.label} : le barème change en cours de mois. La version en vigueur au dernier jour est appliquée.'
            for code, s in applicable_scales(institute, month_end(period)).items()
            if code in codes and codes[code].pk != s.pk]


def lock(run):
    return PayrollRun.objects.select_for_update().get(pk=run.pk)


@transaction.atomic
def start(institute, period, user, payment_date=None, request=None):
    """Ouvre la paie du mois ou la reprend. Un recalcul remet toutes les lignes à calculer."""
    type(institute).objects.select_for_update().get(pk=institute.pk)
    run = PayrollRun.objects.filter(institute=institute, period=period, kind='ordinary').exclude(status='cancelled').first()
    if run and run.status not in OPEN:
        raise ValidationError('La paie de ce mois est déjà approuvée. Utilisez une correction.')
    if not run:
        run = PayrollRun(institute=institute, period=period, created_by=user)
    resumed = run.status == 'computing'
    run.payment_date = payment_date or run.payment_date or month_end(period)
    run.status = 'computing'
    run.controlled_by = run.controlled_at = None
    run.save()
    staff = eligible(institute, period)
    if not resumed:
        run.lines.exclude(staff__in=staff).delete()
        run.lines.update(status='pending')
    known = set(run.lines.values_list('staff_id', flat=True))
    PayrollLine.objects.bulk_create([
        PayrollLine(institute=institute, run=run, staff=s) for s in staff if s.pk not in known], batch_size=500)
    run.anomalies.filter(line=None).delete()
    PayrollAnomaly.objects.bulk_create([
        PayrollAnomaly(run=run, severity='warning', code='scale', message=m[:300])
        for m in scale_problems(institute, period) + scale_changes(institute, period)])
    log(institute, user, 'reprise du calcul' if resumed else 'lancement du calcul', run, request=request)
    return run


def store(line, result, anomalies):
    line.anomalies.all().delete()
    PayrollAnomaly.objects.bulk_create([
        PayrollAnomaly(run_id=line.run_id, line=line, severity=a['severity'], code=a['code'], message=a['message'][:300])
        for a in anomalies])
    line.result = result or {}
    totals = line.result.get('totals', {})
    columns = line.result.get('columns', {})
    line.gross, line.tax, line.net = (totals.get(k, 0) for k in ('gross', 'tax', 'net'))
    line.bonuses = columns.get('bonus', 0) + columns.get('allowance', 0) + columns.get('overtime', 0)
    line.benefits = columns.get('benefit', 0)
    line.social, line.employer = totals.get('contributions', 0), totals.get('employer', 0)
    line.advances = totals.get('advances', 0) + totals.get('other_deductions', 0)
    line.deductions, line.cost = totals.get('deductions', 0), totals.get('cost', 0)
    line.status = 'blocked' if any(a['severity'] == 'blocking' for a in anomalies) else 'ok'
    line.computed_at = timezone.now()
    line.save()


def progress(run):
    counts = dict(run.lines.order_by().values_list('status').annotate(n=Count('pk')))
    total = sum(counts.values())
    waiting = counts.get('pending', 0) if run.status == 'computing' else counts.get('ok', 0) if run.status == 'issuing' else 0
    return {'status': run.status, 'label': run.get_status_display(), 'total': total, 'done': total - waiting,
            'finished': run.status not in ('computing', 'issuing'), 'counts': counts}


@transaction.atomic
def compute_batch(run, user, limit=BATCH, request=None):
    run = lock(run)
    if run.status != 'computing':
        return progress(run)
    lines = list(run.lines.filter(status='pending').select_related('staff')[:limit])
    ignored = [line.replaces_id for line in lines if line.replaces_id]
    data = MonthData(run.institute, run.period, [line.staff for line in lines], ignored)
    for line in lines:
        try:
            with transaction.atomic():
                store(line, *compute_staff(line.staff, data, ignore_deduction=ignored))
        except (ArithmeticError, KeyError, TypeError, ValueError, ValidationError) as error:
            line.status = 'error'
            line.result = {}
            line.gross = line.net = line.cost = line.employer = line.deductions = line.tax = line.social = 0
            line.save()
            line.anomalies.all().delete()
            PayrollAnomaly.objects.create(run=run, line=line, severity='blocking', code='error',
                                          message=f'Calcul impossible ({type(error).__name__}). Vérifiez le dossier.')
    if not run.lines.filter(status='pending').exists():
        run.status = 'computed'
        run.save(update_fields=['status', 'modified'])
        log(run.institute, user, 'fin du calcul', run, after=progress(run)['counts'], request=request)
    return progress(run)


@transaction.atomic
def control(run, user, request=None):
    run = lock(run)
    if run.status != 'computed':
        raise ValidationError('Le calcul doit être terminé avant le contrôle.')
    if not run.lines.filter(status='ok').exists():
        raise ValidationError('Aucun dossier valide à contrôler.')
    run.status, run.controlled_by, run.controlled_at = 'controlled', user, timezone.now()
    run.save()
    log(run.institute, user, 'contrôle de la paie', run, request=request)
    return run


@transaction.atomic
def approve(run, user, request=None):
    run = lock(run)
    if run.status != 'controlled':
        raise ValidationError('Le comptable doit d’abord contrôler la paie.')
    if PayrollSettings.of(run.institute).dual_control and user.pk == run.controlled_by_id:
        raise ValidationError('Double contrôle : la personne qui a contrôlé la paie ne peut pas l’approuver.')
    problems = scale_problems(run.institute, run.period)
    current = {s.pk for s in applicable_scales(run.institute, month_end(run.period)).values()}
    if not problems and any({s['id'] for s in result.get('scales', [])} != current
                            for result in run.lines.filter(status='ok').values_list('result', flat=True)):
        problems = ['Les barèmes ont changé depuis le calcul. Relancez le calcul.']
    if not PayrollSettings.of(run.institute).accounts_validated_at:
        problems.append('Le plan de comptes de paie n’est pas validé par le comptable.')
    if problems:
        raise ValidationError(problems)
    if stale(run):
        raise ValidationError('Des dossiers ont changé depuis le calcul. Relancez le calcul avant d’approuver.')
    run.status, run.approved_by, run.approved_at = 'approved', user, timezone.now()
    run.save()
    log(run.institute, user, 'approbation de la paie', run, request=request)
    return run


def stale(run):
    """Une donnée utilisée par le calcul a-t-elle changé après celui-ci ?"""
    lines = run.lines.filter(status='ok')
    for path in ('staff__modified', 'staff__salaries__approved_at', 'staff__rubrics__modified', 'staff__contracts__modified',
                 'staff__deductions__modified'):
        if lines.filter(**{path + '__gt': F('computed_at')}).exists():
            return True
    if lines.filter(staff__variables__period=run.period, staff__variables__modified__gt=F('computed_at')).exists():
        return True
    first = lines.order_by('computed_at').values_list('computed_at', flat=True).first()
    from ..models import Rubric
    return bool(first and (
        Rubric.objects.filter(institute=run.institute, modified__gt=first, assignments__staff__payroll_lines__run=run).exists()
        or PayrollSettings.objects.filter(institute=run.institute, modified__gt=first,
                                          accounts_validated_at__lte=first).exists()))


@transaction.atomic
def begin_issue(run, user, request=None):
    run = lock(run)
    if run.status == 'approved':
        run.status = 'issuing'
        run.save(update_fields=['status', 'modified'])
        log(run.institute, user, 'lancement de l’émission', run, request=request)
    elif run.status != 'issuing':
        raise ValidationError('La paie doit être approuvée avant l’émission.')
    return run


def make_entry(line, user):
    staff, run, totals, columns = line.staff, line.run, line.result['totals'], line.result['columns']
    profile = SalaryProfile.objects.filter(
        staff=staff, status='approved', effective_from__lte=month_end(run.period)).order_by('-effective_from', '-pk').first()
    hours = next((x['base'] for x in line.result['lines'] if x['section'] == 'overtime'), '0 h')
    return PayrollEntry(
        institute=run.institute, employee_user=staff.user, teacher=staff.teacher, employee_name=staff.name[:180],
        employee_matricule=staff.matricule, employee_cnps=staff.cnps_number, employee_address=staff.address,
        employee_email=staff.email, employee_phone=staff.phone, job_title=staff.job_title or staff.get_function_display(),
        professional_category=' / '.join(filter(None, (staff.category, staff.classification))) or 'À renseigner',
        period_year=run.period.year, period_month=run.period.month, payment_date=run.payment_date,
        payment_method=profile.payment_method, base_salary=columns['base'], primes=columns['bonus'],
        indemnites=columns['allowance'], overtime_hours=hours, overtime_amount=columns['overtime'],
        benefits_in_kind=columns['benefit'], cnps_employee=totals['cnps_employee'], its_tax=totals['tax'],
        cmu_employee=totals['cmu_employee'], salary_advance=totals['advances'],
        other_deductions=totals['other_deductions'] + totals['other_employee'], cnps_employer=totals['cnps_employer'],
        other_employer_charges=totals['other_employer'], gross_salary=totals['gross'], total_deductions=totals['deductions'],
        net_to_pay=totals['net'], total_employer_charges=totals['employer'], employer_total_cost=totals['cost'],
        engine_detail=line.result, created_by=run.created_by, validated_by=run.approved_by, validated_at=run.approved_at,
        is_locked=True, status=PayrollEntry.STATUS_VALIDATED,
    )


def _duplicate(line):
    who = Q(pk__in=[])
    if line.staff.user_id:
        who |= Q(employee_user_id=line.staff.user_id)
        if Payslip.objects.filter(institute=line.institute, user_id=line.staff.user_id, month=line.run.period).exists():
            return True
    if line.staff.teacher_id:
        who |= Q(teacher_id=line.staff.teacher_id)
    previous = [line.replaces.entry_id] if line.replaces_id else []
    return PayrollEntry.objects.filter(
        who, institute=line.institute, period_year=line.run.period.year, period_month=line.run.period.month,
    ).exclude(status='cancelled').exclude(pk__in=previous).exists() or PayrollLine.objects.filter(
        staff=line.staff, run__period=line.run.period, status='issued').exclude(pk=line.replaces_id).exists()


def issue_line(line, user, template):
    if _duplicate(line):
        raise ValidationError('Un bulletin existe déjà pour ce mois.')
    old = line.replaces
    if old:
        if old.payments.filter(status__in=('prepared', 'confirmed')).exists():
            raise ValidationError('Le bulletin d’origine a un paiement. Régularisez sur le mois suivant.')
        IssuedFinancialDocument.objects.filter(payroll_entry=old.entry, status='issued').update(status='superseded')
        old.entry.status = PayrollEntry.STATUS_CANCELLED
        old.entry.save(update_fields=['status', 'modified'])
        old.status = 'replaced'
        old.save(update_fields=['status', 'modified'])
        for repayment in old.repayments.select_related('deduction'):
            deduction = repayment.deduction
            repayment.delete()
            if deduction.status == 'settled':
                deduction.status = 'approved'
                deduction.save(update_fields=['status', 'modified'])
        ledger.reverse(f'paie:{old.pk}', line.run, user)
    for item in line.result['applied']:
        deduction = StaffDeduction.objects.select_for_update().get(pk=item['id'], institute=line.institute)
        if deduction.status != 'approved' or item['amount'] > deduction.balance:
            raise ValidationError('Une retenue a changé depuis le calcul.')
        DeductionRepayment.objects.create(deduction=deduction, line=line, amount=item['amount'])
        if not StaffDeduction.objects.get(pk=deduction.pk).balance:
            StaffDeduction.objects.filter(pk=deduction.pk).update(status='settled')
    entry = make_entry(line, user)
    entry.save()
    validate_and_issue_payslip(entry, line.institute, user, template=template, record_expense=False)
    line.entry, line.status = entry, 'issued'
    line.save(update_fields=['entry', 'status', 'modified'])
    ledger.post_payroll(line, user)


@transaction.atomic
def issue_batch(run, user, limit=BATCH, request=None):
    run = lock(run)
    if run.status != 'issuing':
        return progress(run)
    template = FinancialDocumentTemplate.get_or_create_default(run.institute, 'payslip')
    for line in run.lines.filter(status='ok').select_related('staff', 'run', 'replaces__entry')[:limit]:
        try:
            with transaction.atomic():
                issue_line(line, user, template)
        except ValidationError as error:
            line.refresh_from_db()
            line.status = 'blocked'
            line.save(update_fields=['status', 'modified'])
            PayrollAnomaly.objects.create(run=run, line=line, severity='blocking', code='issue', message=error.messages[0][:300])
    if not run.lines.filter(status='ok').exists():
        run.status, run.issued_at = 'issued', timezone.now()
        run.save()
        log(run.institute, user, 'bulletins définitifs émis', run, after=progress(run)['counts'], request=request)
    return progress(run)


@transaction.atomic
def cancel(run, user, reason, request=None):
    run = lock(run)
    if run.status in ('issuing', 'issued', 'cancelled'):
        raise ValidationError('Une paie émise ne s’annule pas. Créez une correction.')
    if not reason.strip():
        raise ValidationError('Indiquez le motif.')
    run.status, run.reason = 'cancelled', reason.strip()[:250]
    run.save()
    log(run.institute, user, 'annulation de la paie', run, reason=reason, request=request)


@transaction.atomic
def correct(line, user, reason, request=None):
    """Ouvre une paie corrective pour un bulletin émis et non payé. L’original reste archivé."""
    line = PayrollLine.objects.select_for_update().select_related('run', 'staff').get(pk=line.pk)
    if not reason.strip():
        raise ValidationError('Indiquez le motif de la correction.')
    if line.status != 'issued':
        raise ValidationError('Seul un bulletin émis peut être corrigé.')
    if line.payments.filter(status__in=('prepared', 'confirmed')).exists():
        raise ValidationError('Ce bulletin a un paiement. Passez une régularisation sur le mois suivant.')
    pending = PayrollLine.objects.filter(replaces=line).select_related('run').first()
    if pending:
        if pending.run.status != 'cancelled':
            return pending.run
        PayrollLine.objects.filter(pk=pending.pk).update(replaces=None)
    run = PayrollRun.objects.create(institute=line.institute, period=line.run.period, kind='correction', status='computing',
                                    payment_date=line.run.payment_date, reason=reason.strip()[:250], created_by=user)
    PayrollLine.objects.create(institute=line.institute, run=run, staff=line.staff, replaces=line)
    log(line.institute, user, 'correction de bulletin', run, reason=reason, staff=line.staff, request=request)
    return run


@transaction.atomic
def complement(run, user, request=None):
    """Paie complémentaire pour les dossiers restés bloqués après l’émission du mois."""
    run = lock(run)
    if run.status != 'issued':
        raise ValidationError('Émettez d’abord les bulletins valides.')
    waiting = StaffFile.objects.filter(payroll_lines__in=run.lines.filter(status__in=('blocked', 'error'))).exclude(
        payroll_lines__in=PayrollLine.objects.filter(run__period=run.period, status='issued')).exclude(
        payroll_lines__in=PayrollLine.objects.filter(run__period=run.period, run__status__in=OPEN + ('approved', 'issuing'))
    ).distinct()
    if not waiting:
        raise ValidationError('Aucun dossier bloqué à reprendre.')
    extra = PayrollRun.objects.create(institute=run.institute, period=run.period, kind='correction', status='computing',
                                      payment_date=run.payment_date, reason='Dossiers régularisés après émission', created_by=user)
    PayrollLine.objects.bulk_create([PayrollLine(institute=run.institute, run=extra, staff=s) for s in waiting])
    log(run.institute, user, 'paie complémentaire', extra, request=request)
    return extra


def recompute(run, user, request=None):
    """Relance le calcul d’une correction ouverte."""
    with transaction.atomic():
        run = lock(run)
        if run.status not in OPEN:
            raise ValidationError('Cette paie est déjà approuvée.')
        run.status = 'computing'
        run.save(update_fields=['status', 'modified'])
        run.lines.update(status='pending')
    return run


def totals(run):
    names = ('gross', 'bonuses', 'benefits', 'social', 'tax', 'advances', 'deductions', 'employer', 'cost', 'net', 'paid')
    sums = run.lines.filter(status__in=('ok', 'issued')).aggregate(**{n + '_sum': Sum(n) for n in names})
    return {n: sums[n + '_sum'] or 0 for n in names}
