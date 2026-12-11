# Fonctionnalités Existantes (Django School Management)

Ce document liste les fonctionnalités déjà implémentées dans le dépôt, organisées par module.

## 1. Gestion des Utilisateurs (App: accounts)
- **Authentification complète**: Inscription, connexion, déconnexion via Django Allauth.
- **Récupération de mot de passe**: Workflow via email.
- **Modèle Utilisateur Étendu**: Champs personnalisés (`approval_status`, `requested_role`, `employee_or_student_id`).
- **Profil Utilisateur**: Photo de profil, biographie, localisation, spécialisation.
- **Gestion des Rôles (7 types)**:
  - Subscriber (Visiteur enregistré)
  - Student (Élève)
  - Teacher (Professeur)
  - Editor (Éditeur contenu)
  - Academic Officer (Directeur académique)
  - Admin (Administrateur système)
  - Accounts (Comptable)
- **Workflow d'Approbation**:
  - Demande de vérification par l'utilisateur.
  - Examen par l'administrateur.
  - Approbation avec ou sans modification de rôle.
  - Rejet de la demande.
- **Gestion de Groupes**: Création de groupes personnalisés avec créateur identifié.

## 2. Structure Locataire (App: institute)
- **Multi-Location (Tenancy)**: Isolation des données par établissement via `InstituteProfile`.
- **Isolation Active**: Activation d'un seul institut à la fois dans le système global.
- **Assistant d'Installation (Onboarding Wizard)**:
  - Étape 1: Profil de l'établissement.
  - Étape 2: Création départements/groupes et sessions.
  - Étape 3: Chargement des matières.
  - Étape 4: Révision et lancement.
- **Terminology Dynamique**: Adaptation du vocabulaire selon le type d'institut (École/Madrasah vs Polytechnique).
  - École/Madrasah: "Group", "Class".
  - Polytechnique: "Department", "Semester".
- **Données Géographiques**: Gestion des villes et des boards d'éducation.

## 3. Gestion Académique (App: academics)
- **Sessions Académiques**: Création et suivi des années scolaires.
- **Départements/Groupes**: Structuration par filières.
- **Classes/Semestres**: Niveaux d'études (1er au 12ème).
- **Matières (Subjects)**: Nom, code, points théorie/pratique.
- **Batches**: Groupement d'élèves par session et département/groupe.
- **Bibliothèque de Curriculum**: Modèles de matières et de niveaux importables.
- **Hub Académique**: Vue centralisée pour la configuration rapide.

## 4. Gestion des Étudiants (App: students)
- **Admission en Ligne**: Formulaire public complet avec upload de documents.
- **Paiement Admission**: Intégration Braintree et SSLCommerz.
- **Vérification Admission**: Workflow de validation des candidats.
- **Gestion des Dossiers Étudiants**:
  - Informations personnelles et parentales.
  - Historique scolaire (GPA, boards, examens précédents).
  - Données démographiques (sexe, date naissance, adresse).
  - Statuts spécifiques (tribal, enfant de combattant de la liberté - BD).
- **Attribution d'Identifiants**: Génération automatique de numéros de série et ID temporaires.
- **États de Scolarité**: Actif, Alumni (ancien élève), Dropped (abandon).
- **Reporting**: Graphiques annuels, rapports mensuels de conseil.
- **API Étudiants**: CRUD complet, actions en masse, statistiques analytiques.

## 5. Gestion des Enseignants (App: teachers)
- **Profils Enseignants**: Dossier personnel complet.
- **Désignations**: Titres professionnels (Assistant, Professeur, etc.).
- **Expertises (Tags)**: Gestion des compétences.
- **Association Institut**: Rattachement à un établissement.

## 6. Examens et Résultats (App: result)
- **Planification d'Examens**: Mid Term, Final Term.
- **Entrée de Notes**: Saisie par matière et semestre.
- **Calcul de Moyennes**: Calcul automatique des totaux.
- **Filtrage de Résultats**: Recherche par étudiant, matière ou semestre.
- **Groupes de Matières**: Définition des matières par département et semestre pour la saisie groupée.

## 7. Communication et Publication (Apps: articles, notices)
- **Système de Blog/Articles**:
  - Rédaction riche (CKEditor).
  - Catégorisation MPTT (arborescente).
  - Commentaires et likes.
  - Newsletter avec souscription.
- **Avis et Annonces (Notices)**:
  - Publication publique et privée (dashboard).
  - Upload de documents PDF.
  - Réponses aux avis.
  - Notifications par groupe.

## 8. Finance (App: payments)
- **Gestion des Transactions**:
  - Enregistrement des paiements (Admission, Midterm Fee, Final Exam Fee).
  - Vérification manuelle des paiements en ligne.
  - Historique des paiements.
- **Passerelles Intégrées**:
  - SSLCommerz (BD).
  - Braintree (Stripe - en cours/configuré).

## 9. Technique et Maintenance
- **API REST Framework (DRF)**: Documentation interactive (Swagger/Redoc).
- **Monitoring**: Métriques Prometheus exposées (`/metrics/`).
- **Sentry**: Tracking des erreurs en production.
- **Internationalisation (i18n)**: Prêt pour traduction (Français activé).
- **Middlewares Spécifiques**: Métriques d'application, gestion de sessions.
- **Docker Ready**: Dockerfile et docker-compose inclus.