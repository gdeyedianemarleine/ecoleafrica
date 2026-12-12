"""
Règles de calcul des retenues et charges sociales pour la Côte d'Ivoire.
Module de calcul automatique des taux CNPS, ITS et CMU conforme au Code du travail ivoirien.

Source: Code général des impôts (CGI), CNPS Côte d'Ivoire, CNSA - Counseil national de sécurité sociale

Date de référence: Décembre 2026
"""

from decimal import Decimal, ROUND_HALF_UP

# =============================================================================
# Taux CNPS - Part Salarié (Pension vieillesse)
# =============================================================================
# Référence: CNPS Côte d'Ivoire - Barème régime général 2024-2026
# Taux de la part salarié: 6.3% du traitement de base SEUL (primes exclues, article 27)
# Base plafonnée: 300 000 F CFA/mois (max 18 900 F CFA par mois)
CNPS_EMPLOYEE_RATE = Decimal('0.063')  # 6.3%
CNPS_BASE_PLAFONNED = Decimal('300000')  # 300 000 XOF/mois
CNPS_MAX_SALAIRE = Decimal('18900')  # 6.3% de 300 000

# =============================================================================
# Taux CNPS - Part Employeur
# =============================================================================
# Référence: CNPS Côte d'Ivoire - Barème régime général 2024-2026
# Taux de la part employeur: 18% sur la base de traitement
# Cette part est distincte de la part salarié et doit être saisie manuellement
# ou calculée selon la convention collective applicable
CNPS_EMPLOYER_RATE = Decimal('0.18')  # 18%
CNPS_EMPLOYER_RATE_DEFAULT = Decimal('0.18')  # Taux par défaut


# =============================================================================
# ITS - Impôt sur Traitements et Salaires
# =============================================================================
# Référence: Code général des impôts (CGI) - Article 148
# Barème des taux marginaux mensuels 2026 (révisé en décembre 2025)
# Les tranches sont cumulatives sur le revenu mensuel net imposable
#
# Barème progressif mensuel (F CFA):
# - 0 à 150 000 XOF: 0%
# - 150 001 à 300 000 XOF: 10%
# - 300 001 à 500 000 XOF: 15%
# - 500 001 à 1 000 000 XOF: 20%
# - au-delà de 1 000 000 XOF: 25%
#
# Note: Le taux maximum applicable est de 25% sur la tranche supérieure
# Pour un salaire de 250 000 F CFA: 150 000*0% + 100 000*10% = 10 000 F CFA
ITS_TAX_BRACKETS = [
    (Decimal('0'), Decimal('150000'), Decimal('0')),        # 0% jusqu'à 150 000
    (Decimal('150000'), Decimal('300000'), Decimal('0.10')), # 10% de 150 001 à 300 000
    (Decimal('300000'), Decimal('500000'), Decimal('0.15')), # 15% de 300 001 à 500 000
    (Decimal('500000'), Decimal('1000000'), Decimal('0.20')),# 20% de 500 001 à 1 000 000
    (Decimal('1000000'), None, Decimal('0.25')),             # 25% au-delà de 1 000 000
]

ITS_MAX_RATE = Decimal('0.25')  # 25% maximum


# =============================================================================
# CMU - Couverture Maladie Universelle
# =============================================================================
# Référence: ORDT CNMSS No. 007/CNMSS/RNPS/2024
# La CMU part salarié est un forfait mensuel fixe de 1 000 F CFA
# Ce montant est indépendant du salaire et du salaire imposable
CMU_EMPLOYEE_AMOUNT = Decimal('1000')  # 1 000 F CFA/mois forfaitaire (2026)


# =============================================================================
# Fonctions de calcul
# =============================================================================

def compute_cnps_employee(base_salary: Decimal, primes: Decimal = Decimal('0')) -> Decimal:
    """
    Calcule la retenue CNPS partie salarié.

    Formule: min(salaire de base, 300 000 F CFA) * 6.3%
    La base de calcul est le salaire de base SEULEMENT (primes exclues).

    Args:
        base_salary: Salaire de base mensuel (seul ce qui compte)
        primes: Primes et indemnités (IGNORÉES dans le calcul selon l'article 27)

    Returns:
        Montant CNPS salarié arrondi à l'unité la plus proche

    Note:
        Les primes (y compris les primes de fonction) sont exclues de la base de calcul
        CNPS selon l'article 27 du régime général. Seul le traitement de base est soumis.
    """
    base_only = base_salary or Decimal('0')

    # Garde anti-négatif (miroir de compute_its_tax) : une base négative ne doit
    # jamais produire une retenue négative (qui augmenterait le net à payer).
    if base_only <= Decimal('0'):
        return Decimal('0')

    base_rentrait = min(base_only, CNPS_BASE_PLAFONNED)
    cnps_amount = base_rentrait * CNPS_EMPLOYEE_RATE
    return cnps_amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def compute_cnps_employer(base_salary: Decimal, primes: Decimal = Decimal('0'),
                          custom_rate: Decimal = None) -> dict:
    """
    Calcule la charge CNPS employeur avec options personnalisées.

    Formule: (salaire de base + primes) * taux employeur (18% par défaut).
    Contrairement à la part salarié, la part employeur est assise sur le
    traitement de base majoré des primes.

    Args:
        base_salary: Salaire de base mensuel
        primes: Primes (incluses dans la base de calcul CNPS employeur)
        custom_rate: Taux personnalisé (par défaut: 18%)

    Returns:
        Dict avec 'amount' et 'rate' utilisés
    """
    rate = custom_rate if custom_rate is not None else CNPS_EMPLOYER_RATE_DEFAULT
    total = (base_salary or Decimal('0')) + (primes or Decimal('0'))

    # Garde anti-négatif : jamais de charge patronale négative.
    if total <= Decimal('0'):
        total = Decimal('0')

    cnps_amount = total * rate
    return {
        'amount': cnps_amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
        'rate': rate
    }


def compute_its_tax(gross_salary: Decimal) -> Decimal:
    """
    Calcule l'ITS (Impôt sur Traitements et Salaires) selon le barème progressif.

    Le barème s'applique sur le salaire brut mensuel:
    - 0% pour 0 à 150 000 XOF
    - 10% pour 150 001 à 300 000 XOF
    - 15% pour 300 001 à 500 000 XOF
    - 20% pour 500 001 à 1 000 000 XOF
    - 25% pour plus de 1 000 000 XOF

    Args:
        gross_salary: Salaire brut mensuel (après gains, avant retenues)

    Returns:
        Montant ITS calculé selon le barème progressif

    Exemple:
        Salaire brut 250 000 XOF:
        = (150 000 * 0%) + (100 000 * 10%) = 10 000 XOF
    """
    salary = gross_salary or Decimal('0')

    if salary <= Decimal('0'):
        return Decimal('0')

    tax = Decimal('0')

    for lower, upper, rate in ITS_TAX_BRACKETS:
        if upper is None:
            # Dernière tranche infinie
            if salary > lower:
                amount_in_bracket = salary - lower
                tax += amount_in_bracket * rate
            break
        elif salary > lower:
            amount_in_bracket = min(salary, upper) - lower
            tax += amount_in_bracket * rate
        else:
            break

    return tax.quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def compute_cmu_employee() -> Decimal:
    """
    Calcule la CMU (Couverture Maladie Universelle) part salarié.

    La CMU est un forfait mensuel fixe de 1 000 F CFA (2026).
    Ce montant est identique quel que soit le salaire.

    Returns:
        1 000 F CFA
    """
    return CMU_EMPLOYEE_AMOUNT


def compute_all_retentions(base_salary: Decimal, primes: Decimal = Decimal('0'),
                          indemnites: Decimal = Decimal('0'), overtime_amount: Decimal = Decimal('0'),
                          benefits_in_kind: Decimal = Decimal('0'),
                          auto_compute_cnps: bool = True,
                          auto_compute_its: bool = True,
                          auto_compute_cmu: bool = True) -> dict:
    """
    Calcule toutes les retenues salariales automatiquement.

    Args:
        base_salary: Salaire de base
        primes: Primes
        indemnites: Indemnités
        overtime_amount: Heures supplémentaires
        benefits_in_kind: Avantages en nature
        auto_compute_cnps: Si True, calcule CNPS sinon retourne 0
        auto_compute_its: Si True, calcule ITS sinon retourne 0
        auto_compute_cmu: Si True, calcule CMU sinon retourne 0

    Returns:
        Dict avec cnps_employee, its_tax, cmu_employee calculés
    """
    gross = (base_salary or Decimal('0')) + (primes or Decimal('0')) + \
            (indemnites or Decimal('0')) + (overtime_amount or Decimal('0')) + \
            (benefits_in_kind or Decimal('0'))

    return {
        'cnps_employee': compute_cnps_employee(base_salary, primes) if auto_compute_cnps else Decimal('0'),
        'its_tax': compute_its_tax(gross) if auto_compute_its else Decimal('0'),
        'cmu_employee': compute_cmu_employee() if auto_compute_cmu else Decimal('0'),
    }


# =============================================================================
# Constantes pour la documentation/référence
# =============================================================================
ITS_TAX_BRACKET_LABELS = [
    "0% : 0 à 150 000 XOF",
    "10% : 150 001 à 300 000 XOF",
    "15% : 300 001 à 500 000 XOF",
    "20% : 500 001 à 1 000 000 XOF",
    "25% : au-delà de 1 000 000 XOF",
]

LEGAL_REFERENCES = {
    'cnps_salarial': 'CNPS-CI, Barème régime général 2024-2026, Article 27',
    'its_tax': 'Code général des impôts (CGI), Article 148, ORDT Ministère des Finances 2025',
    'cmu_salarié': 'ORDT CNMSS n° 007/CNMSS/RNPS/2024',
}

def get_its_calculation_details(gross_salary: Decimal) -> dict:
    """
    Retourne les détails du calcul de l'ITS pour affichage/explication.
    """
    salary = gross_salary or Decimal('0')
    details = []
    total_tax = Decimal('0')

    for lower, upper, rate in ITS_TAX_BRACKETS:
        if upper is None:
            # Dernière tranche infinie
            if salary > lower:
                amount_in_bracket = salary - lower
                tax_bracket = amount_in_bracket * rate
                total_tax += tax_bracket
                details.append({
                    'tranche': f"Plus de {lower:,}",
                    'taux': f"{rate * 100:.0f}%",
                    'montant': amount_in_bracket.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
                    'impot': tax_bracket.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
                })
            break
        elif salary > lower:
            amount_in_bracket = min(salary, upper) - lower
            tax_bracket = amount_in_bracket * rate
            total_tax += tax_bracket
            details.append({
                'tranche': f"{lower+1:,} à {upper:,}",
                'taux': f"{rate * 100:.0f}%",
                'montant': amount_in_bracket.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
                'impot': tax_bracket.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
            })

    return {
        'salary': salary,
        'total_tax': total_tax.quantize(Decimal('1'), rounding=ROUND_HALF_UP),
        'brackets': details
    }