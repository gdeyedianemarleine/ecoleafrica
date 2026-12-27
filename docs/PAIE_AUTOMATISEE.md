# Paie automatisée du personnel

Menu **Paie RH** (`/paie-rh/`). Le module complète le générateur de bulletins existant : il utilise les mêmes fiches de paie, numéros, archives et PDF. Les anciens formulaires restent disponibles.

## Avant le premier bulletin définitif

1. Définir `PAYROLL_ENCRYPTION_KEYS` sur le serveur (une valeur longue et secrète). Elle chiffre les coordonnées bancaires, les numéros d’identité et les pièces jointes. Sans elle, `SECRET_KEY` est utilisée. Pour changer de clé, mettre la nouvelle en premier et conserver l’ancienne après une virgule. Une clé perdue rend ces données illisibles.
2. **Personnel** : reprendre les comptes et enseignants existants, puis compléter les dossiers et les contrats.
3. **Barèmes** : faire vérifier chaque valeur par un professionnel compétent en Côte d’Ivoire, corriger, puis valider avec son nom et la référence de son avis.
4. **Comptabilité** : faire valider le plan de comptes.
5. **Réglages** : double contrôle, prorata, limite des retenues, date de paiement.

Tant qu’un barème requis est absent, expiré ou non validé, le calcul est une estimation. L’approbation et l’émission sont refusées.

## Barèmes proposés, non validés

| Barème | État |
| --- | --- |
| ITS | Tranches et réduction pour charges de famille de l’ordonnance n° 2023-719 |
| CNPS retraite | 6,3 % salarié, 7,7 % employeur, plafond 3 375 000 |
| CNPS prestations familiales et maternité | 5 % et 0,75 %, plafond 70 000 selon la CNPS et le CLEISS ; une autre source indique 75 000. La régularisation annuelle du plafond n’est pas automatisée |
| CNPS accidents du travail | **Non proposé** : taux propre à l’établissement |
| CMU | 500 et 500 pour le salarié seul |
| SMIG | 75 000 pour 40 heures par semaine |
| FDFP, taxe d’apprentissage, prime d’ancienneté | **Non proposés** : aucune source vérifiée |

Un barème validé ne se modifie plus. Une nouvelle version, avec sa date d’effet, s’applique aux périodes suivantes et laisse les anciens bulletins intacts.

## Le mois de paie

1. **Heures et absences** : collecter les présences et l’emploi du temps. Le directeur des études valide les heures, les RH les absences. Un retard n’entraîne jamais de retenue.
2. **Configuration collective** ou **Import Excel** : préparer les changements. Ils deviennent des versions à approuver ; les anciennes restent consultables.
3. **Paie mensuelle** : « Calculer la paie et générer tous les bulletins ». Un dossier bloqué n’arrête pas les autres.
4. Contrôler, approuver (une autre personne si le double contrôle est actif), puis « Émettre tous les bulletins définitifs ».
5. **Paiements** : préparer le lot, l’autoriser, payer hors de l’application, puis confirmer avec la référence. Aucun virement n’est déclenché.
6. **Déclarations** : préparer les états, déposer sur le portail de l’organisme, puis saisir la référence du dépôt.

Le calcul et l’émission avancent par lots de 25. Si la page est fermée, la reprise continue sans doublon. Les PDF groupés sont téléchargés par parties de 100 bulletins.

**Corrections.** Un bulletin émis et non payé se corrige : l’ancien reste archivé comme remplacé et ses écritures sont contre-passées. Après un paiement, régulariser le mois suivant avec un rappel ou une retenue justifiée.

## Droits par défaut

| Rôle | Accès |
| --- | --- |
| Administrateur de l’école | Tout, sous double contrôle |
| Directeur, directeur général | Dossiers, salaires, approbations, autorisation des paiements, rapports, habilitations |
| Comptable | Salaires, calcul, barèmes, comptabilité, rapports |
| Économe | Droits du comptable et exécution des paiements |
| Caissière | Exécution des paiements autorisés |
| Directeur des études | Heures seulement |
| Fondateur | Totaux, sans montant individuel |
| Autres salariés, informaticien | Leurs propres bulletins |

**Habilitations** ajoute ou retire un droit par personne ; nul ne modifie les siens. Le Super-Admin de la plateforme n’ouvre pas cet espace. Une personne qui administre directement le serveur ou la base garde un accès technique aux données non chiffrées.

## Limites

- Les écritures couvrent la paie. L’application n’a pas de comptabilité générale complète.
- Les états sont des récapitulatifs, pas les fichiers officiels de la CNPS ou de la DGI.
- SMS et e-mails dépendent des services configurés. Les messages ne contiennent aucun montant.
- Une seule convention de prorata (jours calendaires ou trentièmes) s’applique par école.

## Pour les développeurs

- `payroll/engine.py` : calcul pur, en `Decimal`, sans base de données. `payroll/services/` : règles métier.
- Tests : `DJANGO_SETTINGS_MODULE=config.settings.test python manage.py test django_school_management.payroll`
- Migrations : `payroll.0001_initial` (nouvelles tables) et `financial_documents.0002_payrollentry_engine_detail` (un champ ajouté). `vercel_build.py` les applique en production lors du déploiement de `main`.
