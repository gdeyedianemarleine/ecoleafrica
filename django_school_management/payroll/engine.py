"""Moteur de paie déterministe. Aucun accès à la base, aucun taux dans le code.

Les barèmes arrivent en paramètre, avec leur version. Le résultat contient le détail
de chaque ligne afin de pouvoir expliquer et refaire le calcul.
"""
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

ZERO = Decimal(0)
ROUNDING = {'half_up': ROUND_HALF_UP, 'down': ROUND_DOWN}
HOUR_KINDS = {
    'course': ('Heures de cours', 'course_rate'), 'vacation': ('Heures de vacation', 'vacation_rate'),
    'replacement': ('Heures de remplacement', 'replacement_rate'),
    'supervision': ('Heures de surveillance', 'supervision_rate'), 'overtime': ('Heures supplémentaires', None),
}


def franc(value, mode='half_up'):
    return Decimal(value).quantize(Decimal(1), rounding=ROUNDING[mode])


def _number(params, key, default=0):
    value = Decimal(str(params.get(key, default)))
    if not value.is_finite() or value < 0:
        raise ValueError(f'{key} doit être positif')
    return value


def check_parameters(kind, params):
    """Refuse un barème incomplet ou incohérent avant sa validation."""
    if not isinstance(params, dict):
        raise ValueError('objet attendu')
    if params.get('rounding', 'half_up') not in ROUNDING:
        raise ValueError('arrondi inconnu')
    if kind == 'its':
        previous = ZERO
        brackets = params['brackets']
        if not brackets:
            raise ValueError('aucune tranche')
        for index, (low, high, rate) in enumerate(brackets):
            low, rate = Decimal(str(low)), Decimal(str(rate))
            if low != previous or not 0 <= rate <= 1:
                raise ValueError('tranches non contiguës ou taux hors de 0 à 1')
            if high is None:
                if index != len(brackets) - 1:
                    raise ValueError('seule la dernière tranche est ouverte')
            else:
                previous = Decimal(str(high))
                if previous <= low:
                    raise ValueError('tranche vide')
        if brackets[-1][1] is not None:
            raise ValueError('la dernière tranche doit être ouverte')
        for parts, amount in (params.get('family_reduction') or {}).items():
            if Decimal(parts) < 1 or Decimal(str(amount)) < 0:
                raise ValueError('réduction pour charges de famille incorrecte')
    elif kind == 'contribution':
        rates = [_number(params, k) for k in ('employee_rate', 'employer_rate')]
        fixed = [_number(params, k) for k in ('employee_fixed', 'employer_fixed')]
        if max(rates) > 1:
            raise ValueError('taux attendu entre 0 et 1')
        if not any(rates + fixed):
            raise ValueError('aucun taux ni montant')
        ceiling = params.get('ceiling')
        if ceiling is not None and _number(params, 'ceiling') < _number(params, 'floor'):
            raise ValueError('plafond inférieur au plancher')
        if params.get('base', 'social') not in ('social', 'taxable', 'gross'):
            raise ValueError('assiette inconnue')
    elif kind == 'smig':
        if _number(params, 'monthly') <= 0:
            raise ValueError('montant mensuel manquant')
        _number(params, 'monthly_hours')
    elif kind == 'seniority':
        if not 0 < _number(params, 'max_rate') <= 1 or _number(params, 'start_rate') > 1:
            raise ValueError('taux attendu entre 0 et 1')
        _number(params, 'start_year'), _number(params, 'step')
    else:
        raise ValueError('nature inconnue')


@dataclass(frozen=True)
class Scale:
    code: str
    label: str
    kind: str
    parameters: dict
    version: int = 1
    pk: int = 0
    validated: bool = True


@dataclass(frozen=True)
class Segment:
    """Période du mois pendant laquelle une même configuration salariale s’applique."""
    start: date
    end: date
    profile: dict


@dataclass(frozen=True)
class Rubric:
    code: str
    label: str
    kind: str
    calc: str = 'fixed'
    amount: Decimal = ZERO
    percent: Decimal = ZERO
    quantity: Decimal = Decimal(1)
    ceiling: Decimal | None = None
    prorate: bool = False
    tax_treatment: str = 'full'
    tax_cap: Decimal = ZERO
    social_treatment: str = 'full'
    social_cap: Decimal = ZERO
    account: str = ''


@dataclass(frozen=True)
class Deduction:
    pk: int
    kind: str
    label: str
    amount: Decimal


@dataclass
class PayInput:
    period: date
    segments: list
    scales: list
    parts: Decimal = Decimal(1)
    cmu_covered: int = 1
    seniority_years: int = 0
    rubrics: list = field(default_factory=list)
    variables: dict = field(default_factory=dict)  # nature -> (quantité, tarif ou None)
    deductions: list = field(default_factory=list)
    proration: str = 'calendar'
    max_deduction_percent: Decimal | None = None


def segment_days(start, end, proration):
    last = monthrange(end.year, end.month)[1]
    if proration == 'calendar':
        return (end - start).days + 1, last
    finish = 30 if end.day == last else end.day
    return max(0, finish - min(start.day, 30) + 1), 30


def family_parts(status, children):
    """Parts usuelles selon l’article 120 du CGI. Les cas particuliers (infirmité, 1,5 part) restent à justifier."""
    children = children or 0
    if status == 'married' or (status == 'widowed' and children):
        parts = 2 + Decimal(children) / 2
    else:
        parts = Decimal('1.5') + Decimal(children) / 2 if children else Decimal(1)
    return min(parts, Decimal(5))


def income_tax(taxable, scale, parts):
    """Impôt brut, réduction pour charges de famille, impôt net. None si la réduction est inconnue."""
    mode = scale.parameters.get('rounding', 'half_up')
    tax = ZERO
    for low, high, rate in scale.parameters['brackets']:
        low = Decimal(str(low))
        if taxable <= low:
            break
        top = taxable if high is None else min(taxable, Decimal(str(high)))
        tax += (top - low) * Decimal(str(rate))
    gross = franc(tax, mode)
    parts = Decimal(parts)
    table = {Decimal(k): Decimal(str(v)) for k, v in (scale.parameters.get('family_reduction') or {}).items()}
    reduction = ZERO if parts == 1 else table.get(parts)
    if reduction is None:
        return gross, None, gross
    return gross, min(gross, reduction), max(ZERO, gross - reduction)


def contribution(scale, bases, covered=1):
    p = scale.parameters
    base = bases[p.get('base', 'social')]
    if base <= 0:
        return ZERO, ZERO, ZERO
    base = max(base, Decimal(str(p.get('floor') or 0)))
    if p.get('ceiling') is not None:
        base = min(base, Decimal(str(p['ceiling'])))
    persons = covered if p.get('per_person') else 1
    mode = p.get('rounding', 'half_up')
    amounts = [
        franc(base * Decimal(str(p.get(side + '_rate', 0))), mode) + Decimal(str(p.get(side + '_fixed', 0))) * persons
        for side in ('employee', 'employer')
    ]
    return base, *amounts


def subject_share(amount, treatment, cap):
    return {'full': amount, 'exempt': ZERO}.get(treatment, max(ZERO, amount - cap))


def rate_text(value):
    return f'{(Decimal(str(value)) * 100).normalize():f}'.replace('.', ',') + ' %'


def compute(data):
    """Calcule un bulletin. Renvoie des valeurs entières en FCFA et des anomalies classées."""
    lines, anomalies = [], []
    totals = dict.fromkeys(('gross', 'taxable', 'social'), ZERO)
    columns = dict.fromkeys(('base', 'bonus', 'allowance', 'overtime', 'benefit', 'reimbursement'), ZERO)

    def warn(severity, code, message):
        anomalies.append({'severity': severity, 'code': code, 'message': message})

    def gain(code, label, column, amount, *, base='', rate='', taxable=None, social=None, account=''):
        amount = franc(amount)
        if not amount:
            return
        columns[column] += amount
        if column != 'reimbursement':
            totals['gross'] += amount
            totals['taxable'] += amount if taxable is None else taxable
            totals['social'] += amount if social is None else social
        lines.append({'code': code, 'label': label, 'section': column, 'base': str(base), 'rate': rate,
                      'gain': int(amount), 'deduction': 0, 'employer': 0, 'account': account})

    smig = next((s for s in data.scales if s.kind == 'smig'), None)
    month_days = 30 if data.proration == 'thirtieth' else monthrange(data.period.year, data.period.month)[1]
    worked = ZERO
    base_total = full_base = ZERO
    current = data.segments[-1].profile
    for segment in data.segments:
        days, divisor = segment_days(segment.start, segment.end, data.proration)
        profile = segment.profile
        worked += Decimal(days)
        if profile['mode'] in ('fixed', 'mixed'):
            base_total += profile['base_salary'] * days / divisor
        full_base = profile['base_salary']
        if smig:
            _check_minimum(profile, smig, warn)
    presence = min(Decimal(1), worked / month_days)
    label = 'Salaire de base'
    gain('BASE', label, 'base', base_total, base='1 mois' if presence == 1 else f'{int(worked)}/{month_days} j',
         account=current.get('account') or '')

    absent = sum((data.variables[k][0] for k in ('absence', 'unpaid_leave') if k in data.variables), ZERO)
    if absent and columns['base'] > 0:
        divisor = Decimal(current.get('contractual_days') or 0) or Decimal(month_days)
        if absent > divisor:
            warn('blocking', 'absence_excess', 'Le nombre de jours d’absence dépasse le mois de travail.')
        ratio = min(Decimal(1), absent / divisor)
        gain('ABS', 'Absence ou congé non rémunéré', 'base', -franc(columns['base'] * ratio), base=f'{absent.normalize():f} j')
        presence *= 1 - ratio

    if current['mode'] == 'daily':
        days = data.variables.get('days', (ZERO, None))[0]
        gain('JOURS', 'Jours travaillés', 'base', days * current['daily_rate'], base=f'{days.normalize():f} j')

    for kind, (title, key) in HOUR_KINDS.items():
        if kind not in data.variables:
            continue
        hours, rate = data.variables[kind]
        if kind == 'course':
            if current['mode'] in ('fixed', 'daily'):
                continue  # déjà rémunérées par le salaire
            if current['mode'] == 'mixed':
                hours = max(ZERO, hours - Decimal(current.get('contractual_hours') or 0))
        if not hours:
            continue
        rate = rate or (current.get(key) if key else None) or (current.get('hourly_rate') if kind != 'overtime' else None)
        if not rate:
            warn('blocking', 'rate_missing', f'{title} : aucun tarif configuré.')
            continue
        gain(kind.upper(), title, 'overtime' if kind == 'overtime' else 'base', hours * rate,
             base=f'{hours.normalize():f} h', rate=f'{int(rate)}')
    if 'arrears' in data.variables:
        gain('RAPPEL', 'Rappel de salaire', 'base', data.variables['arrears'][0])

    seniority = next((s for s in data.scales if s.kind == 'seniority'), None)
    for rubric in data.rubrics:
        shown_base = shown_rate = ''
        if rubric.calc == 'percent':
            amount = full_base * rubric.percent / 100
            shown_base, shown_rate = int(full_base), rate_text(rubric.percent / 100)
        elif rubric.calc == 'quantity':
            amount = rubric.amount * rubric.quantity
            shown_base, shown_rate = f'{rubric.quantity.normalize():f}', f'{int(rubric.amount)}'
        elif rubric.calc == 'seniority':
            if not seniority:
                warn('blocking', 'seniority_scale', 'Prime d’ancienneté : aucun barème applicable.')
                continue
            p = {k: Decimal(str(seniority.parameters.get(k, 0))) for k in ('start_year', 'start_rate', 'step', 'max_rate')}
            years = data.seniority_years
            rate = min(p['max_rate'], p['start_rate'] + p['step'] * (years - p['start_year'])) if years >= p['start_year'] else ZERO
            amount = full_base * rate
            shown_base, shown_rate = int(full_base), rate_text(rate)
        else:
            amount = rubric.amount
        if rubric.prorate:
            amount *= presence
        amount = franc(amount)
        if rubric.ceiling is not None and amount > rubric.ceiling:
            warn('info', 'rubric_ceiling', f'{rubric.label} : ramené au montant maximal de la rubrique.')
            amount = rubric.ceiling
        gain(rubric.code, rubric.label, rubric.kind, amount, base=shown_base, rate=shown_rate, account=rubric.account,
             taxable=subject_share(amount, rubric.tax_treatment, rubric.tax_cap),
             social=subject_share(amount, rubric.social_treatment, rubric.social_cap))

    statutory = {'cnps': ZERO, 'cmu': ZERO, 'other': ZERO}
    employer = {'cnps': ZERO, 'other': ZERO}
    details = []
    for scale in (s for s in data.scales if s.kind == 'contribution'):
        base, worker, company = contribution(scale, totals, data.cmu_covered)
        group = 'cnps' if scale.code.startswith('CNPS') else 'cmu' if scale.code == 'CMU' else 'other'
        statutory[group] += worker
        employer['cnps' if group == 'cnps' else 'other'] += company
        details.append({'code': scale.code, 'label': scale.label, 'base': int(base), 'employee': int(worker), 'employer': int(company)})
        if worker or company:
            p = scale.parameters
            lines.append({
                'code': scale.code, 'label': scale.label, 'section': 'contribution', 'base': int(base),
                'rate': rate_text(p['employee_rate']) if Decimal(str(p.get('employee_rate', 0))) else '',
                'gain': 0, 'deduction': int(worker), 'employer': int(company), 'account': ''})
        if scale.code == 'CMU' and data.cmu_covered > 1 and not scale.parameters.get('per_person'):
            warn('warning', 'cmu_family', 'Ayants droit CMU déclarés : le barème ne prévoit que le salarié. À régulariser.')

    tax_scale = next((s for s in data.scales if s.kind == 'its'), None)
    gross_tax = reduction = tax = ZERO
    if tax_scale:
        gross_tax, reduction, tax = income_tax(totals['taxable'], tax_scale, data.parts)
        if reduction is None:
            reduction = ZERO
            warn('blocking', 'family_reduction', f'Réduction d’impôt inconnue pour {data.parts} parts dans le barème ITS.')
        rate = 'Progressif'
        lines.append({'code': 'ITS', 'label': 'ITS' + (f' (réduction {int(reduction)})' if reduction else ''),
                      'section': 'tax', 'base': int(totals['taxable']), 'rate': rate, 'gain': 0, 'deduction': int(tax),
                      'employer': 0, 'account': ''})

    social = sum(statutory.values())
    before = totals['gross'] - columns['benefit'] - social - tax
    held = {'advance': ZERO, 'other': ZERO}
    applied = []
    for item in data.deductions:
        held['advance' if item.kind in ('advance', 'acompte', 'loan') else 'other'] += item.amount
        applied.append({'id': item.pk, 'kind': item.kind, 'amount': int(item.amount)})
        lines.append({'code': 'RET', 'label': item.label, 'section': 'deduction', 'base': '', 'rate': '', 'gain': 0,
                      'deduction': int(item.amount), 'employer': 0, 'account': item.kind})
    withheld = sum(held.values())
    if withheld and data.max_deduction_percent is None:
        warn('warning', 'deduction_limit_unset', 'Retenues présentes sans plafond légal configuré.')
    elif withheld and withheld > max(ZERO, before) * data.max_deduction_percent / 100:
        warn('blocking', 'deduction_excess', 'Les retenues dépassent le plafond autorisé.')
    net = before - withheld + columns['reimbursement']
    if net < 0:
        warn('blocking', 'negative_net', 'Le salaire net est négatif.')
    elif not net:
        warn('blocking', 'zero_net', 'Aucune rémunération à verser pour ce mois.')

    charges = sum(employer.values())
    result = {
        'gross': totals['gross'], 'taxable': totals['taxable'], 'social_base': totals['social'],
        'gross_tax': gross_tax, 'tax_reduction': reduction, 'tax': tax, 'contributions': social,
        'advances': held['advance'], 'other_deductions': held['other'],
        'deductions': social + tax + withheld, 'net': net, 'employer': charges,
        'cost': totals['gross'] + charges + columns['reimbursement'],
        'cnps_employee': statutory['cnps'], 'cmu_employee': statutory['cmu'], 'other_employee': statutory['other'],
        'cnps_employer': employer['cnps'], 'other_employer': employer['other'],
    }
    return {
        'totals': {k: int(v) for k, v in result.items()}, 'columns': {k: int(v) for k, v in columns.items()},
        'lines': lines, 'contributions': details, 'applied': applied, 'anomalies': anomalies,
        'parts': str(data.parts), 'presence': f'{presence:.4f}',
        'scales': [{'id': s.pk, 'code': s.code, 'version': s.version, 'validated': s.validated} for s in data.scales],
    }


def _check_minimum(profile, smig, warn):
    monthly = Decimal(str(smig.parameters['monthly']))
    legal_hours = Decimal(str(smig.parameters.get('monthly_hours') or 0))
    hours = Decimal(profile.get('contractual_hours') or 0)
    minimum = Decimal(profile.get('conventional_minimum') or 0)
    if profile['mode'] in ('fixed', 'mixed'):
        floor = monthly * min(hours, legal_hours) / legal_hours if legal_hours and hours else monthly
        if profile['base_salary'] < max(floor, minimum):
            warn('blocking', 'below_minimum', f'Salaire de base inférieur au minimum applicable ({int(max(floor, minimum))} FCFA).')
    elif profile['mode'] == 'hourly' and legal_hours:
        rates = [profile[k] for k in ('hourly_rate', 'course_rate', 'vacation_rate') if profile.get(k)]
        if rates and min(rates) < monthly / legal_hours:
            warn('blocking', 'below_minimum', 'Tarif horaire inférieur au salaire minimum horaire.')
