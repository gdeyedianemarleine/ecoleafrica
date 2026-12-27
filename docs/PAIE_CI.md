# Paie mensuelle en Côte d’Ivoire

Ce document décrit la saisie individuelle. Pour la paie de tout le personnel, voir [Paie automatisée](PAIE_AUTOMATISEE.md).

Le calcul vise un salarié du secteur privé au régime général, présent un mois complet, avec une part fiscale et une seule personne couverte par la CMU. Vérifier ces conditions et le barème applicable à la période avant de valider un bulletin. Le moteur ne choisit pas de barème historique selon le mois.

## Saisie et calcul

Les montants sont des francs CFA entiers. Les deux formulaires utilisent les paramètres de `financial_documents/payroll_rules.py`. L’aperçu reste indicatif. À l’enregistrement, le serveur recalcule les retenues obligatoires et rejette un net nul ou hors des limites comptables.

- Le brut additionne salaire de base, primes, indemnités soumises, heures supplémentaires et avantages en nature évalués. Les montants saisis sont supposés intégralement imposables et cotisables. Ne pas saisir les remboursements de frais professionnels dans ces gains.
- La retenue retraite CNPS vaut 6,3 % du brut soumis, avec une assiette mensuelle comprise entre 75 000 et 3 375 000 FCFA pour une rémunération positive. Le plafond de retenue est donc de 212 625 FCFA.
- L’ITS brut est progressif sur le brut imposable, avant déduction de la CNPS. Pour une part, aucune réduction d’impôt pour charges de famille ne s’applique. Les montants de CNPS et d’ITS sont arrondis séparément au franc le plus proche, avec un demi-franc arrondi au supérieur.
- La part salariale de CMU est de 500 FCFA par mois pour le salarié seul. L’employeur supporte les 500 FCFA restants.
- Les retenues comprennent retraite, ITS, CMU, avances et autres retenues autorisées. Le net en espèces est égal au brut diminué des retenues et des avantages en nature déjà reçus. Le coût employeur inclut le brut et les charges patronales saisies manuellement.

| Fraction mensuelle imposable en FCFA | Taux marginal |
| --- | ---: |
| Jusqu’à 75 000 | 0 % |
| De 75 001 à 240 000 | 16 % |
| De 240 001 à 800 000 | 21 % |
| De 800 001 à 2 400 000 | 24 % |
| De 2 400 001 à 8 000 000 | 28 % |
| Au-delà de 8 000 000 | 32 % |

**Exemple.** Un salaire de 220 000 FCFA, une prime de 20 000 et une indemnité soumise de 10 000 donnent un brut de 250 000. La CNPS est de 15 750. L’ITS est de 28 500, soit 16 % de 165 000 plus 21 % de 10 000. Avec 500 de CMU et une avance de 10 000, le net à verser est de **195 250 FCFA**.

## Points de contrôle

La réduction pour charges de famille, les ayants droit CMU, les exonérations partielles, l’évaluation des avantages en nature, les mois incomplets et les régularisations nécessitent un calcul adapté hors du formulaire standard. Les champs de charges patronales doivent être renseignés séparément. Le helper `compute_cnps_employer` ne calcule que la retraite patronale à 7,7 % par défaut. Les autres branches et le taux de risque de l’établissement restent à vérifier.

Les archives et les bulletins verrouillés conservent leurs montants. Les brouillons financiers utilisent le calcul actuel. L’ancien formulaire simplifié conserve uniquement le total des retenues. Avant de valider une ancienne fiche non payée, rapprocher les retenues supplémentaires affichées des justificatifs initiaux. Si le total est insuffisant pour couvrir les retenues obligatoires, l’aperçu PDF, la validation et le paiement sont bloqués. Recréer un brouillon non validé ou faire régulariser une fiche déjà validée par le responsable de paie.

## Sources et limites de vérification

- [CNPS Côte d’Ivoire, employeur](https://www.cnps.ci/employeur/) pour l’assiette de l’article 23 du Code de prévoyance sociale et les taux de retraite. Le [communiqué de la CNPS sur les plafonds au 1er janvier 2023](https://www.cnps.ci/wp-content/uploads/2023/01/NOUVEAU-PLAFOND-DES-COTISATIONS-SOCIALES-DE-LA-CNPS.pdf) prévaut sur les anciens montants de la page générale.
- [CLEISS, cotisations en Côte d’Ivoire au 1er janvier 2025](https://www.cleiss.fr/docs/cotisations/cotedivoire.html) pour la répartition de la CMU entre le salarié et l’employeur.
- Réforme de l’ITS issue de l’ordonnance n° 2023-719 du 13 septembre 2023, applicable depuis le 1er janvier 2024. Le [barème mensuel publié par PwC](https://taxsummaries.pwc.com/ivory-coast/individual/taxes-on-personal-income) a servi à vérifier les tranches et les formules. Le site de la [DGI ivoirienne](https://www.dgi.gouv.ci/) renvoyait une erreur HTTP 503 lors de la vérification. Confirmer la réglementation en vigueur auprès de la DGI avant usage déclaratif.

## Remise du bulletin et contrôle des mentions

Le [Code du travail, articles 32.3 à 32.6](https://loidici.biz/2018/08/26/chapitre-2-paiement-du-salaire-2015/lois-article-par-article/codes/le-code-du-travail/1639/naty/) prévoit la remise du bulletin individuel lors du paiement. Conserver également les justificatifs de règlement et le registre de paie. Le téléchargement d’un PDF ne prouve pas l’émargement du salarié.

L’[article 46 de la convention collective interprofessionnelle](https://loidici.biz/2018/09/12/titre-iv-salaire/lois-article-par-article/plus-de-textes-de-lois/la-convention-collective-interpro/5329/naty/) sert de liste de contrôle complémentaire. Ces liens donnent des reproductions publiques. Vérifier la convention et les textes applicables à l’établissement, en particulier pour l’enseignement privé.

1. Dans les modèles financiers, compléter l’identité de l’établissement, son adresse, son immatriculation sociale, son numéro fiscal et, le cas échéant, le code d’activité.
2. Dans la saisie détaillée, contrôler l’identité, le matricule, la classification professionnelle et l’immatriculation du salarié. Compléter la période, les heures, les primes, les retenues et la référence du versement des cotisations si disponible. Les réglages permettent de masquer certains champs. Vérifier l’aperçu avant émission.
3. Choisir A4 portrait, A4 paysage, A4 économique (noir et blanc), A5 portrait ou A5 paysage. Les informations longues peuvent être reportées en annexe. Remettre toutes les pages au salarié. Ne pas utiliser le modèle fictif comme justificatif.
