# API

Toutes les adresses commencent par `/api/v1/`. Les réponses sont en JSON et ne concernent que l'établissement
sélectionné à la connexion. La liste complète des adresses et des champs est sur `/api/docs/`, réservée à la
direction et aux opérateurs de la plateforme.

## Connexion

L'API utilise la session de l'application : connectez-vous sur la page habituelle, puis appelez l'API avec le même
navigateur. Toute écriture exige l'en-tête `X-CSRFToken`. Aucun jeton n'est délivré aux programmes externes.
Seule exception : le relais de pointeuse, qui envoie des passages avec sa propre clé (voir [POINTEUSES.md](POINTEUSES.md)).

## Consulter

| Adresse | Contenu |
| --- | --- |
| `students/` | Élèves de l'année. `?status=dropped` ou `alumni` pour les anciens |
| `students/<id>/academic_history/` | Résultats annuels, notes et absences d'un élève |
| `students/export/` | Liste au format Excel |
| `academics/classes/` | Classes avec effectif, filles, garçons, plafond et professeur principal |
| `academics/absences/?start=2026-10-01&end=2026-10-31` | Appels quotidiens, hors présents |
| `academics/report-cards/?class=12&term=1` | Moyennes et rangs. `term` : 1, 2, 3 ou `annuel` |
| `modules/timetable/` | Emploi du temps |
| `modules/stats/students/` | Statistiques des effectifs |
| `modules/access-cards/` | Cartes d'accès : titulaire, état, validité. Jamais le jeton du QR |
| `teachers/` | Professeurs |
| `payments/invoices/`, `payments/receipts/` | Factures et reçus |
| `modules/passages/?start=2026-10-01&end=2026-10-31` | Passages reçus des pointeuses ; `refused` donne le motif d'un refus |
| `modules/day-presence/?group=eleves&day=2026-10-05` | Arrivées, départs et retards d'un jour. `group` : `eleves`, `enseignants`, `administratifs` |
| `modules/clock-devices/` | Pointeuses et dernière communication |
| `payments/balances/` | Restes de l'année et reliquats des années passées |

`page`, `page_size` (100 au plus) et `search` s'appliquent à la plupart des listes.

## Enregistrer un versement

```http
POST /api/v1/modules/tuition-payments/
{"student": 45, "amount": 25000, "payment_method": "especes", "jeton": "saisie-001"}
```

L'école attribue le numéro de reçu. Un second envoi identique le même jour, avec le même `jeton`, renvoie le même
reçu. Un versement ne se modifie pas : annulez-le avec `DELETE`, puis saisissez-le de nouveau.

L'inscription, qui crée la classe, et le calcul des moyennes annuelles se font uniquement dans l'application.

## Erreurs

| Code | Sens |
| --- | --- |
| 400 | Valeur refusée, ou identifiant d'une autre école dans le corps |
| 403 | Droit insuffisant ou session absente |
| 404 | Élément introuvable dans votre école |
| 405 | Action volontairement indisponible |
| 409 | Élément déjà traité ou lié à d'autres données |
| 429 | Trop de requêtes, réessayez plus tard |
