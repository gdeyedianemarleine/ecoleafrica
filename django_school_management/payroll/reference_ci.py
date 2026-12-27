"""Propositions de barèmes pour la Côte d’Ivoire, à faire valider avant toute paie définitive.

Seules des valeurs trouvées dans une source citée sont proposées. Ce qui n’a pas pu être
confirmé (risque professionnel, taxes patronales, prime d’ancienneté) n’est pas prérempli et bloque l’approbation lorsqu’il est nécessaire.
"""
from datetime import date

CLEISS = 'https://www.cleiss.fr/docs/cotisations/cotedivoire.html'
CNPS = 'https://www.cnps.ci/employeur/'
ITS = ('https://loidici.biz/2023/11/04/la-reforme-des-impots-sur-les-traitements-salaire-pensions-et-rentes-viageres-'
       'a-la-charge-des-salaries/lois-article-par-article/plus-de-textes-de-lois/47232/naty/')
REQUIRED = {
    'ITS': 'Impôt sur les traitements et salaires', 'CNPS_RET': 'Retraite CNPS',
    'CNPS_PF': 'Prestations familiales', 'CNPS_MAT': 'Assurance maternité',
    'CNPS_AT': 'Accidents du travail et maladies professionnelles', 'CMU': 'Couverture maladie universelle',
    'SMIG': 'Salaire minimum',
}
PROPOSALS = [
    dict(code='ITS', kind='its', label='ITS', beneficiary='DGI', valid_from=date(2024, 1, 1),
         parameters={'brackets': [[0, 75000, '0'], [75000, 240000, '0.16'], [240000, 800000, '0.21'],
                                  [800000, 2400000, '0.24'], [2400000, 8000000, '0.28'], [8000000, None, '0.32']],
                     'family_reduction': {'1.5': 5500, '2': 11000, '2.5': 16500, '3': 22000, '3.5': 27500,
                                          '4': 33000, '4.5': 38500, '5': 44000}},
         source=ITS, legal_reference='Ordonnance n° 2023-719 du 13 septembre 2023, articles 119 bis et 120 du CGI',
         note='Texte lu sur une reproduction publique. Vérifier le Journal officiel et les annexes fiscales postérieures. '
              'L’abattement des retraités de plus de 70 ans n’est pas calculé.'),
    dict(code='CNPS_RET', kind='contribution', label='CNPS retraite', beneficiary='CNPS', valid_from=date(2023, 1, 1),
         parameters={'employee_rate': '0.063', 'employer_rate': '0.077', 'floor': 75000, 'ceiling': 3375000},
         source=CNPS, legal_reference='Code de prévoyance sociale, article 23',
         note='Plafond issu du communiqué de la CNPS de janvier 2023.'),
    dict(code='CNPS_PF', kind='contribution', label='CNPS prestations familiales', beneficiary='CNPS',
         valid_from=date(2023, 1, 1), parameters={'employer_rate': '0.05', 'ceiling': 70000},
         source=CNPS, legal_reference='À compléter',
         note='La page employeur de la CNPS et le CLEISS (janvier 2025) indiquent un plafond de 70 000 FCFA, une autre '
              'source 75 000. La CNPS prévoit aussi une régularisation annuelle du plafond, à traiter séparément.'),
    dict(code='CNPS_MAT', kind='contribution', label='CNPS maternité', beneficiary='CNPS',
         valid_from=date(2023, 1, 1), parameters={'employer_rate': '0.0075', 'ceiling': 70000},
         source=CNPS, legal_reference='À compléter',
         note='La page employeur de la CNPS et le CLEISS (janvier 2025) indiquent un plafond de 70 000 FCFA, une autre '
              'source 75 000. La CNPS prévoit aussi une régularisation annuelle du plafond, à traiter séparément.'),
    dict(code='CMU', kind='contribution', label='CMU', beneficiary='CNAM', valid_from=date(2023, 1, 1),
         parameters={'employee_fixed': 500, 'employer_fixed': 500, 'per_person': False}, source=CLEISS,
         legal_reference='À compléter',
         note='Montant pour le salarié seul. Selon le CLEISS, l’employeur prend aussi en charge la moitié pour le conjoint '
              'sans emploi et jusqu’à 6 enfants. Préciser la règle pour les ayants droit.'),
    dict(code='SMIG', kind='smig', label='SMIG', valid_from=date(2023, 1, 1), parameters={'monthly': 75000},
         source=CLEISS, legal_reference='À compléter',
         note='Montant pour 40 heures par semaine selon le CLEISS. Ajouter monthly_hours pour contrôler les temps partiels et les tarifs horaires.'),
]

# Propositions SYSCOHADA, modifiables puis validées par le comptable.
ACCOUNTS = [
    ('base', 'Appointements, salaires et commissions', '6611'), ('bonus', 'Primes et gratifications', '6612'),
    ('overtime', 'Heures supplémentaires', '6611'), ('allowance', 'Indemnités versées au personnel', '6618'),
    ('benefit', 'Avantages en nature', '6617'), ('benefit_offset', 'Contrepartie des avantages en nature', '7813'),
    ('reimbursement', 'Remboursements de frais', '6384'), ('social_charges', 'Charges sociales patronales', '6641'),
    ('tax_charges', 'Taxes patronales sur salaires', '6413'), ('net', 'Personnel, rémunérations dues', '4220'),
    ('advance', 'Personnel, avances', '4211'), ('acompte', 'Personnel, acomptes', '4212'),
    ('loan', 'Prêts au personnel', '2720'), ('garnishment', 'Personnel, oppositions et saisies', '4230'),
    ('withheld', 'Autres retenues à reverser', '4718'), ('cnps', 'CNPS', '4313'),
    ('cmu', 'Autres organismes sociaux (CMU)', '4330'), ('its', 'État, impôts retenus à la source', '4472'),
    ('employer_tax', 'État, autres impôts et taxes', '4428'), ('virement', 'Banque', '5211'),
    ('cheque', 'Banque, chèques émis', '5211'), ('especes', 'Caisse', '5711'),
    ('mobile_money', 'Monnaie électronique', '5521'),
]

RUBRICS = [
    ('ANC', 'Prime d’ancienneté', 'bonus', 'seniority', True), ('RESP', 'Prime de responsabilité', 'bonus', 'fixed', True),
    ('FONC', 'Prime de fonction', 'bonus', 'fixed', True), ('REND', 'Prime de rendement', 'bonus', 'fixed', False),
    ('PERF', 'Prime de performance', 'bonus', 'fixed', False),
    ('COORD', 'Prime de coordination pédagogique', 'bonus', 'fixed', True),
    ('PP', 'Prime de professeur principal', 'bonus', 'fixed', True),
    ('SURV', 'Prime de surveillance', 'bonus', 'quantity', False), ('CORR', 'Prime de correction', 'bonus', 'quantity', False),
    ('REMP', 'Prime de remplacement', 'bonus', 'fixed', False), ('EXC', 'Prime exceptionnelle', 'bonus', 'fixed', False),
    ('PFA', 'Prime de fin d’année', 'bonus', 'fixed', False), ('GRAT', 'Gratification', 'bonus', 'fixed', False),
    ('TRANS', 'Indemnité de transport', 'allowance', 'fixed', True), ('LOG', 'Indemnité de logement', 'allowance', 'fixed', True),
    ('DEPL', 'Indemnité de déplacement', 'allowance', 'fixed', False), ('REPAS', 'Indemnité de repas', 'allowance', 'fixed', True),
    ('COM', 'Indemnité de communication', 'allowance', 'fixed', True), ('MISS', 'Indemnité de mission', 'allowance', 'fixed', False),
    ('CONGES', 'Indemnité de congés', 'allowance', 'fixed', False),
    ('AN_LOG', 'Logement fourni', 'benefit', 'fixed', True), ('AN_VEH', 'Véhicule de fonction', 'benefit', 'fixed', True),
    ('AN_TEL', 'Téléphone professionnel', 'benefit', 'fixed', True), ('AN_REPAS', 'Repas fournis', 'benefit', 'fixed', True),
    ('AN_EAU', 'Eau et électricité', 'benefit', 'fixed', True), ('AN_ASS', 'Assurance complémentaire', 'benefit', 'fixed', True),
    ('AN_SCOL', 'Frais de scolarité pris en charge', 'benefit', 'fixed', True),
    ('RF_TRANS', 'Frais de transport justifiés', 'reimbursement', 'fixed', False),
    ('RF_FOURN', 'Fournitures professionnelles', 'reimbursement', 'fixed', False),
]
REPLACES = {'AN_LOG': 'LOG', 'AN_VEH': 'TRANS', 'AN_TEL': 'COM', 'AN_REPAS': 'REPAS'}
