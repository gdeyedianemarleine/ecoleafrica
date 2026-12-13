"""Côte d'Ivoire, salarié du privé, mois complet, une part. Voir docs/PAIE_CI.md."""

from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal(0)
CNPS_EMPLOYEE_RATE = Decimal('0.063')
CNPS_EMPLOYER_RATE = CNPS_EMPLOYER_RATE_DEFAULT = Decimal('0.077')  # Retraite uniquement
CNPS_BASE_MIN = Decimal(75000)
CNPS_BASE_PLAFONNED = Decimal(3375000)
CNPS_MAX_SALAIRE = CNPS_BASE_PLAFONNED * CNPS_EMPLOYEE_RATE
CMU_EMPLOYEE_AMOUNT = Decimal(500)

# Ordonnance n° 2023-719 du 13 septembre 2023. Pas de réduction familiale à une part.
ITS_TAX_BRACKETS = (
    (0, 75000, ZERO),
    (75000, 240000, Decimal('0.16')),
    (240000, 800000, Decimal('0.21')),
    (800000, 2400000, Decimal('0.24')),
    (2400000, 8000000, Decimal('0.28')),
    (8000000, None, Decimal('0.32')),
)
ITS_MAX_RATE = ITS_TAX_BRACKETS[-1][2]


def _franc(value):
    return Decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP)


def _pension_base(gross):
    if gross <= 0:
        return ZERO
    return min(CNPS_BASE_PLAFONNED, max(CNPS_BASE_MIN, gross))


def compute_cnps_employee(base_salary, primes=0):
    gross = Decimal(base_salary or 0) + Decimal(primes or 0)
    return _franc(_pension_base(gross) * CNPS_EMPLOYEE_RATE)


def compute_cnps_employer(base_salary, primes=0, custom_rate=None):
    """Part patronale retraite seule, hors autres branches et risque professionnel."""
    rate = CNPS_EMPLOYER_RATE_DEFAULT if custom_rate is None else Decimal(str(custom_rate))
    gross = Decimal(base_salary or 0) + Decimal(primes or 0)
    return {'amount': _franc(_pension_base(gross) * rate), 'rate': rate}


def get_its_calculation_details(gross_salary):
    salary = max(ZERO, Decimal(gross_salary or 0))
    details = []
    tax = ZERO
    for lower, upper, rate in ITS_TAX_BRACKETS:
        if salary <= lower:
            break
        amount = min(salary, upper) - lower if upper else salary - lower
        tax += amount * rate
        details.append({
            'tranche': f'{lower + 1} à {upper}' if upper else f'Plus de {lower}',
            'taux': f'{rate:.0%}',
            'montant': _franc(amount),
            'impot': _franc(amount * rate),
        })
    return {'salary': salary, 'total_tax': _franc(tax), 'brackets': details}


def compute_its_tax(gross_salary):
    return get_its_calculation_details(gross_salary)['total_tax']


def compute_cmu_employee():
    return CMU_EMPLOYEE_AMOUNT


def payroll_breakdown(base_salary, primes=0, indemnites=0, overtime_amount=0, benefits_in_kind=0,
                      salary_advance=0, other_deductions=0, *, manual_retentions=None):
    """Gains intégralement soumis. L'avantage en nature est déjà perçu hors espèces."""
    gross = sum(Decimal(value or 0) for value in (
        base_salary, primes, indemnites, overtime_amount, benefits_in_kind,
    ))
    if manual_retentions is None:
        cnps, its, cmu = compute_cnps_employee(gross), compute_its_tax(gross), compute_cmu_employee()
    else:
        cnps, its, cmu = (Decimal(value or 0) for value in manual_retentions)
    total = cnps + its + cmu + Decimal(salary_advance or 0) + Decimal(other_deductions or 0)
    return {
        'gross_salary': gross,
        'cnps_base': _pension_base(gross),
        'cnps_rate': CNPS_EMPLOYEE_RATE,
        'taxable_salary': gross,
        'cnps_employee': cnps,
        'its_tax': its,
        'cmu_employee': cmu,
        'total_deductions': total,
        'net_to_pay': max(ZERO, gross - Decimal(benefits_in_kind or 0) - total),
    }


def compute_all_retentions(base_salary, primes=0, indemnites=0, overtime_amount=0, benefits_in_kind=0,
                           auto_compute_cnps=True, auto_compute_its=True, auto_compute_cmu=True):
    result = payroll_breakdown(base_salary, primes, indemnites, overtime_amount, benefits_in_kind)
    return {
        'cnps_employee': result['cnps_employee'] if auto_compute_cnps else ZERO,
        'its_tax': result['its_tax'] if auto_compute_its else ZERO,
        'cmu_employee': result['cmu_employee'] if auto_compute_cmu else ZERO,
    }


def client_rules():
    """Paramètres entiers pour que l'aperçu navigateur utilise les barèmes serveur."""
    return {
        'minimum': int(CNPS_BASE_MIN),
        'maximum': int(CNPS_BASE_PLAFONNED),
        'ratePerMille': int(CNPS_EMPLOYEE_RATE * 1000),
        'brackets': [(lower, upper, int(rate * 100)) for lower, upper, rate in ITS_TAX_BRACKETS],
        'cmu': int(CMU_EMPLOYEE_AMOUNT),
    }
