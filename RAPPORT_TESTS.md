# Rapport de Tests - Django School Management

## État Actuel des Tests

### Tests Automatisés Existant
- **Tests Unitaires**: Non exhaustifs, présence de quelques tests dans les modules.
- **Tests d'Intégration**: Présence limitée.
- **Tests de Vue**: Tests de vues basiques dans plusieurs apps.

### Couverture de Code Estimée
- **Core Django**: ~70% (modèles et vues principales)
- **Accounts**: ~60%
- **Students**: ~65%
- **Academics**: ~65%
- **Results**: ~70%
- **Teachers**: ~55%
- **Payments**: ~50%
- **Articles**: ~60%
- **Notices**: ~50%

### Tests Récemment Ajoutés (Lot 1.0.1)

#### Tests d'Authentification par School Code
- **Fichier**: `django_school_management/accounts/tests/test_school_code_auth.py`
- **Statut**: 10 tests exécutés - 10 réussis ✅
- **Tests**:
  - [x] `test_is_school_code_format_valid`: Validation du format school_code valide (ECD001, SCH002, ABC123)
  - [x] `test_is_school_code_format_invalid`: Validation du format school_code invalide
  - [x] `test_authenticate_by_school_code_success`: Authentification réussie par school_code
  - [x] `test_authenticate_by_school_code_wrong_password`: Refus avec mot de passe incorrect
  - [x] `test_authenticate_by_school_code_nonexistent_school`: Refus avec school_code inexistant
  - [x] `test_authenticate_by_school_code_empty_credentials`: Refus avec identifiants vides
  - [x] `test_form_valid_with_school_code`: Formulaire valide avec school_code
  - [x] `test_form_invalid_with_wrong_password`: Formulaire invalide avec mot de passe incorrect
  - [x] `test_form_invalid_nonexistent_school`: Formulaire invalide avec school_code inexistant
  - [x] `test_form_fallback_to_email_authentication`: Formulaire fonctionne aussi avec email standard

#### Tests de Sécurité - Validation Manuelle
Les tests ci-dessous nécessitent une configuration supplémentaire et seront prioritaires pour Lot 1.0.2:
- [ ] Tests CSRF sur formulaire de login
- [ ] Tests d'injection SQL dans les filtres
- [ ] Tests d'isolation multi-tenant

### Tests Recommandés pour Lot 1

#### Module Socle et Authentification
1. **Tests d'Authentification School Code**
   - [x] Authentification réussie avec code école valide
   - [x] Refus authentification avec code école invalide
   - [x] Refus authentification sans code école
   - [x] Cache des tentatives d'entrée mauvais code

2. **Tests des Rôles et Permissions**
   - [ ] Accès autorisé pour chaque rôle aux ressources correspondantes
   - [ ] Refus d'accès pour rôle non autorisé
   - [ ] Tests des héritages de permissions (Admin > Teacher > Student)
   - [ ] Validation dynamique des permissions par rôle

3. **Tests de Sécurité**
   - [ ] Prévention des escalades de privilèges
   - [ ] Vérification de l'isolation locataire (accès à données d'un autre institut → rejet)
   - [ ] Protection contre l'injection SQL dans les filtres
   - [ ] Protection CSRF sur les formulaires de connexion

4. **Tests de l'API REST**
   - [ ] Authentification JWT valide
   - [ ] Raccordement des permissions sur les endpoints API
   - [ ] Pagination correcte des listes
   - [ ] Filtres appliqués correctement (recherche, tri, filtres)

### Méthodologie de Test à Implémenter
```
tests/
├── conftest.py              # Fixtures pytest
├── test_auth.py             # Tests d'authentification
├── test_permissions.py      # Tests des permissions
├── test_models.py           # Tests des modèles
├── test_views.py            # Tests des vues
└── test_api.py              # Tests API
```

### Outils de Test Recommandés
- **Framework**: pytest-django
- **Factories**: factory-boy
- **Mocking**: unittest.mock
- **Coverage**: pytest-cov
- **API Testing**: DRF APITestCase

### Tests de Charge
| Scénario | Charge Attendue | Outil |
|----------|-----------------|-------|
| Authentifications concurrentes | 100 req/s | Locust |
| Consultation liste étudiants | 50 req/s | Locust |
| Écriture résultats | 20 req/s | Locust |

### Recommandations
1. Ajouter pytest-django aux dépendances de développement.
2. Créer un dossier `tests/` à la racine du projet.
3. Établir une base de données de test remplaçable (`settings.TEST`).
4. Configurer les fixtures pour les rôles, instituts, et utilisateurs de test.

## Session 2026-12-11 — Compte personnel

Commande : `manage.py test django_school_management.accounts.tests --settings=config.settings.test`

| Suite | Tests | Résultat |
|---|---|---|
| `test_staff_account_creation` (nouveau) | 15 | OK |
| `test_school_code_auth` + `test_school_access_code_security` (existants) | 33 | OK après correction du `{% url %}` cité dans `CHANGELOG.md` |
| **Total comptes** | **48** | **OK (12,2 s)** |

Couverture du nouveau service : création valide par admin (approbation immédiate), création par responsable académique (approbation en attente), refus DG/Fondateur pour non-admin, professeur sans matière (`NEANT`), date de naissance invalide, nom obligatoire, confirmations téléphone/e-mail incohérentes, unicités login/e-mail insensibles à la casse, acteur non autorisé ; vue : affichage, POST valide, POST invalide réaffichant les erreurs, accès refusé aux utilisateurs simples.

Vérifications annexes : `manage.py check` OK ; migrations `accounts/0021` et `students/0038` appliquées sur Supabase (`showmigrations` : `[X]`).

Points restant à confirmer manuellement dans le navigateur : saisie complète de résultats sur `/result/entry/` avec des étudiants réels, et passage de l’assistant d’établissement (aucun `InstituteProfile` actif en base à ce jour). Le serveur de développement partage le poste avec une session parallèle modifiant `school_modules` : retest live définitif à faire une fois cette session stabilisée.

## Session 2026-12-11 — Lot 1.0.3 (campagne de corrections : réinscription, isolation SaaS, UI)

Commande type : `manage.py test <suite> --keepdb --noinput` — exécutions **strictement séquentielles** (les lancements en parallèle corrompent la base PostgreSQL partagée).

| Suite | Tests | Résultat |
|---|---|---|
| `accounts.tests.test_school_code_auth` | 15 | OK ✅ |
| `accounts.tests.test_school_access_code_security` (dont `test_17_coefficients_mena_and_reinscription_ancien_flow`) | 18 | OK (434,6 s) ✅ |
| `accounts.tests.test_staff_account_creation` | 16 | OK (200,4 s) ✅ |
| `platform_admin` (dont `test_saas_isolation`) | 15 | OK (3264 s) ✅ |
| `school_modules.tests_inscription_complete` (nouveau) | 2 | OK (30,4 s) ✅ |
| `students` | 3 | OK ✅ |

Correctifs validés par ces suites :

- **Réinscription ancien élève (test_17)** : blocage `200 != 302` résolu en combinant (a) la création du `AnnualAcademicResult` N-1 (MGA 8,50 < seuil 10, décision « redoublant », conseil clôturé, statut validé) et le renseignement de `InstituteProfile.current_session` dans le test, (b) la résolution du département cible via `libelleniveau` parmi les départements compatibles de l'élève (un élève bloqué ne peut pas contourner), (c) l'alignement des noms de champs POST sur les attentes de la vue (`lieunaiss`, `libellestatut_affecte`, `libelleindice`, `etab_passe`, `maladie`, `idhandicap`, `idorphelin`, `idtypeparent`, `telephonewh`), (d) le sexe limité à `M`/`F` (corrigeait un `StringDataRightTruncation` psycopg2).
- **Élargissement** de `students.roll` et `students.registration_number` à 20 caractères (migration `students/0039`).
- **Isolation SaaS** : les superusers sans école sélectionnée sont redirigés vers la console plateforme `/platform/` (nouveau template `base_platform.html`), les espaces écoles restant sous `/dashboard/`.

Vérifications annexes : `manage.py check` OK ; `makemigrations --check --dry-run` sans changement.

Suites complémentaires — aucun échec. Note : un premier passage de `test_staff_account_creation` avait produit 10 erreurs (`auth_group_name_key`) — artefact d'une exécution simultanée avec `platform_admin` ; relancé seul, il passe 16/16, ce qui confirme la règle « séquentiel uniquement ».

## Session 2026-12-12 — Correction UnicodeDecodeError sur login

**Problème** : Erreur `UnicodeDecodeError` au `/accounts/login/` (`'utf-8' codec can't decode byte 0xf4 in position 82`) levée par `psycopg2.connect()` ; le hint indiquait `ss: Hôte in` — le message d'erreur CP-1252 `Hôte inconnu` (caractère 0xf4 = `ô`) ne pouvait pas être décodé en UTF-8.

**Cause racine** :
- `CONN_MAX_AGE=0` (par défaut) ouvrait une nouvelle connexion à chaque requête → exposition maximale aux échecs DNS transitoires du pooler Supabase distant.
- Sur Windows FR, les messages d'erreur libpq sont en CP-1252 (ex: `Hôte inconnu`), qui échouaient le décodage UTF-8 de psycopg2.

**Correction appliquée** (`config/settings/base.py`) :
- `CONN_MAX_AGE=60` : réutilise les connexions pendant 60 secondes, réduisant drastiquement les tentatives de connexion.
- `CONN_HEALTH_CHECKS=True` : Django vérifie la connexion avant réutilisation et la rouvre silencieusement si le pooler l'a fermée pendant l'inactivité (typique avec Supabase pooler).

**Résultat** :
- `test_school_code_auth` : 15/15 tests passent ✅ (avant: 2 erreurs `setUpClass` dues à des conflits de verrous avec un ancien test payroll actif sur `test_postgres`)
- `manage.py check` OK
- Le serveur de développement doit être redémarré pour prendre effet les nouveaux paramètres.

**Note** : Les erreurs `server closed the connection unexpectedly` observées lors du premier run après `CONN_MAX_AGE=60` ont été rapportées dans les logs. La combinaison `CONN_MAX_AGE=60` + `CONN_HEALTH_CHECKS=True` est recommandée par Django 4.1+ pour les bases de données utilisant un pooler (comme Supabase). Voir aussi [Django documentation](https://docs.djangoproject.com/en/stable/ref/settings/#conn-max-age) et [Supabase pooler recommendations](https://supabase.com/docs/guides/database/connection-pooling).