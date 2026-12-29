# Changelog - ECOLE_PRO_AFRICA

Toutes les modifications notables apportées à ce projet seront documentées dans ce fichier.

## [Rôles, droits et logique métier] - 2026-12-29

### Ajouté
- **Rôles et droits** : la direction règle chaque module et chaque action (voir, créer, modifier, supprimer, imprimer, exporter, valider) par rôle ou par personne, avec date de fin, aperçu et historique. Limitation à certaines classes et accès temporaire. Voir `docs/DROITS.md`.
- **Secrétariat** : candidatures, certificats et attestations, sans accès aux notes. Convocation des parents depuis le dossier. Rétablissement d’un élève retiré.
- **Enseignant** : cours du jour, retrait de note tracé, travail dans deux écoles.
- **Invitations** : accessibles depuis « Utilisateurs », avec un lien à envoyer.

### Modifié
- **Menus, accueil, boutons et API** suivent les droits de chacun. Un refus indique à qui demander le droit.
- **Finances** : préparer, valider et payer un salaire sont séparés. Chaque caissière répond de sa caisse. Une dépense s’annule par une écriture inverse. Accorder ou annuler une réduction ne relève plus de la caissière.
- **Informaticien** : aucun accès aux montants de paie, même avec une ancienne habilitation.
- **Direction** : toute la direction peut clôturer l’année. Une nouvelle année rouvre les trimestres. Les anciens conseils restent figés. Les dérogations demandent deux personnes.
- **Réinscription** : un ancien élève passe par « Réinscrire ». Changer de niveau ensuite demande une dérogation.

### Corrigé
- L’API laissait un caissier lire des salaires individuels et retirer des versements.
- Totaux financiers différents d’une page à l’autre.
- Saisies de notes perdues et doubles enregistrements.
- **Dossiers d’inscription** : le filtre ne propose que les niveaux présents dans l’école.

## [Présence, paiements et obligations] - 2026-12-28

### Ajouté
- **Cartes d’accès** des élèves, enseignants et administratifs : une carte par personne, impression recto verso (imprimante à cartes ou planche A4), contrôle à l’entrée par QR, puce ou numéro. Voir `docs/CARTES.md`.
- **Pointeuses ZKTeco / ZKTime** : envoi direct ou relais, heures d’arrivée et de départ, retards, horaires par classe, clôture de la journée. Aucune donnée biométrique n’est reçue. Voir `docs/POINTEUSES.md`.
- **Encaisser** : inscription, scolarité, droits d’examen et autres frais au même guichet, un seul reçu, une écriture de caisse. Tableau comptable et export Excel. Voir `docs/PAIEMENTS.md`.
- **Paiement en ligne CinetPay** (Orange Money, MTN MoMo, Moov Money, Wave), inactif tant que l’école n’a pas saisi ses clés.
- **Subvention de l’État** pour les élèves affectés, autorisations et agréments, inscriptions aux examens nationaux, échéances officielles. Voir `docs/OBLIGATIONS.md`.
- **Séances** prévues, faites et à rattraper. **Préinscription** en ligne par les familles. Voir `docs/SEANCES_PREINSCRIPTIONS.md`.
- **Préparer l’année**, élèves à suivre, aides à la décision et recherche en français, selon les enseignements de l’école.

### Modifié
- **Jours sans cours** : un seul calendrier pour les séances et le pointage.
- **Droit d’examen payé** (ancien champ) : consultable, sans être compté une seconde fois.

## [Établissement complet] - 2026-12-28

### Ajouté
- **Primaire et préscolaire** : compositions, bilans, résultats de l’année, dossiers CEPE, barèmes de l’école.
- **Technique et professionnel** : niveaux CAP, BEP, BT et séries techniques, filières, stages en entreprise.
- **Conseils de classe et rapports** : décisions, procès-verbaux, rapports de l’établissement et états pour le CIO.
- **Formulaires officiels de la DESPS** remplis à partir des dossiers.
- **Importer et exporter** : élèves, enseignants, administratifs, notes, et moyennes dans le fichier AGFNE de l’école. Voir `docs/DESPS.md`.
- **Patrimoine** : salles, bâtiments, équipements. Emploi du temps en grille avec plages horaires.

### Modifié
- **Classes** : ouvertes uniquement à l’inscription, par niveau et indice, ou à l’import des élèves. Ailleurs, elles s’affichent sans choisir l’indice.
- **Moyenne annuelle** : une seule formule partout, (T1 + 2×T2 + 2×T3) / 5. Aucune moyenne si un trimestre manque.
- **Menu** : huit sections, de l’usage quotidien à l’administration.
- **Anciennes pages en double** : leurs adresses mènent à la page actuelle.

### Corrigé
- Marges écrasées et bords coupés sur les pages Notes, Inscription, Comptabilité et autres.
- L’action « Sauvegarde » de la plateforme n’en réalisait aucune. Elle est retirée et la page indique que l’hébergeur de la base s’en charge.
- Fuites entre écoles dans d’anciennes pages de comptes, paiements et promotions.
- **Primaire** : plus de notes trimestrielles sur 20 ni de décision calculée sur elles. Les anciennes restent consultables.
- **Rang annuel** : celui de la classe, comme sur le bulletin. Conseil, rapports et CIO suivent la même pondération que le bulletin. Elle ne se choisit plus à l’impression.
- **Effectif maximum** respecté depuis les candidatures. Les promotions s’ouvrent avec la classe, à l’inscription.
- **Salaires** : une caissière voit le total des salaires sans le nom des bénéficiaires. Le super-admin n’a plus accès aux données d’une école ni aux salaires individuels.
- **Candidatures** : impossible de choisir la classe d’une autre école. Le journal des notes supprimées reste à l’école de la note.
- **Import** : un classeur piégé ou démesuré est refusé.

## [Points à traiter] - 2026-12-28

### Ajouté
- **À traiter** : le tableau de bord et une page dédiée listent, selon les droits de chacun, ce qui reste à faire en scolarité, pédagogie et finances. Chaque point donne son nombre, sa règle de calcul et un lien pour agir.
- **Élèves à suivre** : liste réservée à la direction et aux professeurs concernés. Les seuils se règlent par école.
- **Devoirs** : état à venir, effectué, rendu ou non rendu, avec un filtre.

## [API] - 2026-12-28

Voir `docs/API.md`.

### Ajouté
- Consultation des classes avec effectifs, absences, moyennes et bulletins, professeurs, factures, reçus et restes à payer.
- Historique réel d'un élève et export Excel de la liste, à la place de réponses vides ou fictives.

### Corrigé
- Un identifiant d'une autre école est refusé en lecture comme en écriture. Une valeur invalide donne une erreur 400 ou 404, plus une erreur 500.
- L'API applique les règles des pages : reçus numérotés par l'école, montants annulés et non réécrits, trimestres verrouillés, moyennes annuelles et décisions en lecture seule.
- Plateforme : chaque action exige la permission du rôle. Personne n'approuve sa propre demande et une sauvegarde ne se déclare plus vérifiée par une simple requête.
- La documentation de l'API est réservée à la direction et à la plateforme.

## [Transferts, dérogations et caisse] - 2026-12-27

### Corrigé
- **Transferts** : l’école d’accueil choisit la classe et le statut. L’élève quitte alors l’effectif de son ancienne école et son matricule le suit. Notes, versements et reçus restent dans l’école d’origine. Un retour rouvre l’ancien dossier. Les transferts acceptés auparavant sont à terminer depuis la page Transferts.
- **Dérogations** : l’auteur d’une demande ne peut plus l’approuver. Une demande décidée ne se modifie plus.
- **Caisse** : une sortie supérieure au solde est refusée.
- **Dossiers d’élèves** : les anciennes pages de modification, d’admission, de refus et de suppression acceptaient le numéro d’un élève d’une autre école. Elles le déclarent introuvable.
- « Supprimer un élève » demande confirmation et le retire de l’effectif sans effacer son dossier.

## [Navigation par rubrique] - 2026-12-27

### Modifié
- Menu latéral, onglets de rubrique et accès rapides issus d’une seule liste, dans le même ordre pour tous les rôles. Les anciennes adresses restent valables.

### Corrigé
- Le menu ne propose plus de page refusée au rôle connecté.
- **Notes** : chaque moyenne garde son année scolaire. Après une réinscription, les notes de l’année passée ne se mêlent plus à la nouvelle année et ne sont plus écrasées. La date limite fixée par l’école ferme réellement la saisie des professeurs. La conduite, si l’école l’inclut, compte partout comme sur le bulletin.
- **Examens** : plus de « 6ème 3 » inscrit au BEPC, série du BAC lue correctement, numéros et centres officiels préservés, candidats des sessions passées hors des impressions.
- **Inscriptions** : plus de double inscription ni de matricule en double. La page des effectifs ne contourne plus les règles de réinscription. Le recalcul annuel ne remplace plus un résultat corrigé ou publié.
- **Comptabilité** : un formulaire envoyé deux fois ne crée qu’une écriture. Un élève facturé n’est plus relancé deux fois pour la même dette. Un reçu porte sur une seule année. L’API archive les versements et réductions au lieu de les effacer.
- **Droits** : supprimer un versement exige le droit de suppression. Encaisser un versement direct exige le droit de création. Le mot de passe de la direction ou d’un compte partagé avec une autre école ne se réinitialise plus depuis une école.
- Les messages d’erreur ne s’affichent plus en vert.

## [Modules de référence] - 2026-12-27

Voir `docs/MODULES_REFERENCE.md`.

### Ajouté
- SMS : envoi réel par le prestataire configuré, envoi par sélection, réponses des parents, messages préparés depuis les absences, notes et moyennes.
- Relances de scolarité mensuelles exécutées automatiquement, avec suspension et suppression.
- Neuf états de comptabilité avec recherche et export Excel, dont les reliquats des années passées, conservés à la réinscription.
- Archives : élèves, résultats et versements par année, comptes de consultation limités à des années choisies.
- Découpage de l’année selon l’arrêt des notes, import des moyennes depuis Excel, réintégration d’un élève sorti, pages consultées par agent.

### Corrigé
- Les archives, la fiche de préparamétrage et les relances montraient des données d’autres écoles.
- Le calendrier des notes et les réglages de bulletin étaient communs à toutes les écoles. Chaque école a désormais les siens, et reprend les valeurs communes tant qu’elle ne les modifie pas.
- Les exports complémentaires donnaient 0 aux élèves sans note. Ils indiquent « Non classé ».
- Les versements d’une année passée étaient déduits de la nouvelle année après réinscription.
- L’activation d’un mot de passe applique les règles de sécurité de l’application.

## [Paie automatisée] - 2026-12-27

### Ajouté
- Espace **Paie RH** : dossiers, contrats, salaires versionnés, grilles, primes, retenues, saisie collective, import Excel en 12 feuilles, calcul et émission des bulletins par lots, paiements, écritures de paie, déclarations, rapports, habilitations et historique. Voir `docs/PAIE_AUTOMATISEE.md`.
- Bulletins A5 portrait et A4 économique.
- Réglage serveur `PAYROLL_ENCRYPTION_KEYS`.

### Modifié
- L’administration Django n’affiche plus les montants individuels des bulletins et ne permet plus de modifier les fiches de paie.
- Une dépense créée par un paiement de salaire ne se modifie plus depuis les dépenses générales.

## [Lot 1.0.3] - 2026-12-11
### Réinscription des anciens élèves (formulaire de référence)

### Corrigé

## [Lot 1.0.3 patch] - 2026-12-12
### Connexion PostgreSQL & UnicodeDecodeError

### Corrigé
- **`config/settings/base.py`** — Correction de l'erreur `UnicodeDecodeError` au login :
  - `CONN_MAX_AGE=60` : réutilise les connexions PostgreSQL pendant 60 secondes au lieu d'en ouvrir une nouvelle à chaque requête, réduisant l'exposition aux échecs DNS transitoires du pooler Supabase.
  - `CONN_HEALTH_CHECKS=True` : Django vérifie et rafraîchit les connexions mortes avant utilisation, évitant les erreurs « server closed the connection unexpectedly ».
  - Cause racine : messages d'erreur libpq en CP-1252 (`Hôte inconnu`) sur Windows FR contenant le caractère 0xf4 (`ô`), qui échouait le décodage UTF-8 de psycopg2.

### Testé
- `test_school_code_auth` : 15/15 tests passent ✅
- `manage.py check` OK
- **`school_modules/views_reinscription.py`** — Le POST de réinscription échouait (re-render 200 au lieu de redirection 302) :
  - Résolution du niveau cible : le formulaire de référence envoie `libelleniveau` (+ `libelleindice`) et non `target_department_id`. Le niveau demandé est désormais normalisé (`normalize_level_and_serie`) et résolu strictement parmi les classes compatibles de l'évaluation serveur — aucun contournement possible par un élève bloqué.
  - Noms de champs du formulaire alignés : `lieunaiss`→`lieu_naissance`, `libellestatut_affecte`→`statut_affecte`, `libelleindice`→`classe_indice`, `etab_passe`→`etablissement_anterieur`, `maladie`→`maladie_chronique`, `idhandicap`→`handicap`, `idorphelin`→`statut_orphelin`, `idtypeparent`→`correspondant_type`, `telephonewh`→`whatsapp_correspondant` (les anciennes clés ne lisaient jamais la saisie).
  - Genre : `'male'/'female'` convertis en `'M'/'F'` (`AdmissionStudent.gender` est un `CharField(max_length=1)`) — évite `StringDataRightTruncation` (DataError) sur PostgreSQL. Même correction dans `views_stats_inscription.py` (parcours inscription complète).
- **`accounts/tests/test_school_access_code_security.py`** — `test_17` complète le scénario : `AnnualAcademicResult` N-1 validé (MGA 8.50 < seuil 10, conseil clôturé, décision Redoublant, niveau Terminale) + `school_a.current_session` défini ; vérifie la redirection 302, la bascule d'année de l'élève et la persistance de `lieu_naissance`/`statut_affecte`/`lv2`. Suite : 18/18 OK.

## [Lot 1.0.1] - 2026-12-10
### Authentification par School Code (Complété)

### Ajouté
- **`django_school_management/institute/migrations/0018_instituteprofile_school_code.py`**: Migration pour ajouter le champ `school_code` au modèle `InstituteProfile`.
- **`django_school_management/accounts/tests/test_school_code_auth.py`**: Tests unitaires pour l'authentification par school_code (10 tests - tous passants).
- **`django_school_management/accounts/services/auth.py`**: Ajout de la classe `SchoolCodeAuthService` avec les méthodes:
  - `_is_school_code_format()`: Validation du format school_code (3 lettres + 3 chiffres)
  - `authenticate_by_school_code()`: Authentification par school_code
  - `login_school_code_user()`: Authentification et connexion
  - `get_school_info()`: Récupération des infos d'établissement
- **`django_school_management/accounts/services/__init__.py`**: Export de `SchoolCodeAuthService`.

### Modifié
- **`config/settings/base.py`**: Ajout du paramètre `ACCOUNT_FORMS` pour utiliser le formulaire `SchoolCodeAuthenticationForm` personnalisé.
- **`django_school_management/accounts/backends.py`**: Refactorisation du `SchoolCodeBackend` pour une authentification plus robuste par school_code.
- **`django_school_management/accounts/forms_school_code.py`**: Refonte complète:
  - Héritage de `LoginForm` d'allauth au lieu de `AuthenticationForm`
  - Méthode `clean_login()` pour validation du school_code
  - Méthode `user_credentials()` pour la logique d'authentification allauth
  - Messages d'erreur personnalisés en français
- **`django_school_management/accounts/templates/account/login.html`**: Mise à jour de la langue HTML à `fr` et ajout meta description.

### Corrigé
- **`Rapport de tests`**: Correction des erreurs dans les tests de formulaire:
  - Utilisation de `RequestFactory` au lieu de SessionMiddleware direct
  - Utilisation du champ `login` au lieu de `username` dans les tests

## [Lot 0] - 2026-12-10
### Ajouté
- Création de la documentation d'audit initial :
  - `AUDIT_EXISTANT.md`: Analyse détaillée de l'architecture technique et des modèles.
  - `FONCTIONNALITES_EXISTANTES.md`: Liste des fonctionnalités déjà présentes.
  - `FONCTIONNALITES_MANQUANTES.md`: Analyse d'écart avec ECOLE_PRO_AFRICA.
  - `REGLES_METIER.md`: Récapitulatif des règles de gestion critiques.
  - `ROADMAP.md`: Plan de développement par lots.
  - `TRACEABILITY.csv`: Matrice de traçabilité des exigences.
  - `CHANGELOG.md`: Ce fichier.
  - `RAPPORT_TESTS.md`: Rapport initial de l'état des tests.

### Audit
- Analyse de la structure multi-location (tenancy) basée sur `InstituteProfile`.
- Analyse du système de permissions basé sur `rolepermissions`.
- Analyse du workflow d'approbation des utilisateurs (4 états).
- Analyse de l'intégration des paiements (SSLCommerz, Braintree).
- Analyse du monitoring Prometheus et Sentry.

### Prochaines Étapes
- Début du Lot 1 : Mise en place du socle technique étendu (School Code Auth, Rôles dynamiques).

## [Compte personnel] - 2026-12-11
### Ajouté
- **Création de compte personnel** (complémentaire à l’existant `add_user_view`, sans suppression) :
  - `django_school_management/accounts/services/user_creation.py` : service `create_staff_account(actor, data)` — validations FR par champ, unicités insensibles à la casse (login, e-mail, matricule), mot de passe validé, transaction atomique ; fonctions réservées Directeur général/Fondateur aux administrateurs ; compte créé approuvé (`a`) par un admin, en attente (`p`) par un responsable académique.
  - Champs `User` additifs (migration `accounts/0021`) : `date_naissance`, `lieu_naissance`, `sexe`, `civilite`, `nationalite`, `matiere`, `fonctionnaire`, `type_personnel`, `telephone_whatsapp`, `quartier` ; rôles demandés étendus (caissière, comptable, directeur des études/général, économe, éducateur, fondateur, informaticien, secrétaire) ; `employee_or_student_id` porté à 50 caractères.
  - Formulaire `StaffAccountCreationForm`, vue protégée `create_staff_account_view`, route `/account/create-account/` (`account:create_staff_account`), template `templates/account/create_staff_account.html`, lien dans le menu Administration de la sidebar.

### Corrigé
- `templates/_dashboard_header_navbar.html` : `{% url 'account_urls.profile_complete' %}` (nom littéral invalide) → variable non quotée, comme les autres occurrences.
- `django_school_management/students/models.py` : défaut `''` sur `Enrollment.full_name` (champ non-nullable sans défaut bloquant `makemigrations`).
- `django_school_management/school_modules/forms.py` : accolade fermante manquante dans les attributs du widget `allocations` (erreur de syntaxe bloquant le démarrage).
- **Paie (`/documents-financiers/paie/`)** : `AttributeError: 'str' object has no attribute 'year'` — la vue passait la date POST brute (`'2026-12-11'`) en `payment_date`, retrouvée en `str` dans `DocumentSequence.next_document_number`. Correction double : parsing en `date` dans `financial_documents/views.py` et coercition défensive (`date`/`datetime`/`str` ISO) dans `financial_documents/models.py` ; test de régression ajouté.

### Tests
- Nouveau `accounts/tests/test_staff_account_creation.py` : 15 tests (service + vue) — voir `RAPPORT_TESTS.md`.
- Alignement `cmpte.php.html` : ajout du quartier `ATTIEKOI` oublié dans `QUARTIERS` (+ test) ; suite comptes portée à 49 tests OK.

### Sécurité — Séparation stricte école / Super-Admin
- Backends cloisonnés : `SchoolCodeBackend` refuse les superusers, nouveau `SuperAdminBackend` refuse les non-superusers.
- Formulaire de connexion école : rejet explicite des Super-Administrateurs avec message FR (« utilisez l'espace Super-Admin dédié »), audit journalisé.
- Nouveau `SpaceSeparationMiddleware` : un superuser connecté est redirigé hors de l'espace école vers la console Super-Admin ; un utilisateur école est redirigé hors de `/platform/` et de l'administration Django vers son tableau de bord (les opérateurs plateforme assignés conservent la console, jamais Django admin).
- Administration Django (`/inside/`) : `has_permission` limité aux superusers (un personnel école `is_staff` ne peut plus y entrer).
- Tests : nouveau `test_space_separation.py` (9 tests) ; adaptations des acteurs de tests existants (administrateurs école non-superusers) ; suites comptes (58), plateforme+financier (32) au vert.

### Inscription utilisateur publique (espace école)
- Nouvelle page `/account/register/` (`account:register`, template `account/school_register.html`) reprenant les champs « Création de compte personnel » de `cmpte.php.html`, accessible sans compte après sélection de l'établissement (code à 4 chiffres) sur la page de connexion.
- Le service `create_staff_account` accepte un acteur anonyme (`actor=None`) : compte systématiquement en attente d'approbation (`p`), fonctions privilégiées (Directeur général/Fondateur) refusées, rattaché à l'établissement sélectionné.
- Page de connexion école (`/accounts/login/`) : suppression des liens « Changer d'établissement » et « Espace Super-Admin » ; ajout des liens « Inscrivez-vous » / « Créez votre compte personnel ». Le portail Super-Admin reste accessible par son URL directe `/super-admin/`.
- Tests : `test_public_registration.py` (5 tests) ; suite comptes complète portée à 63 tests OK.