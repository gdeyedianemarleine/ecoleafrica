# Audit du Système Django School Management Existant

## Résumé Exécutif

Le système Django School Management existant est une application de gestion scolaire complète basée sur Django 4.x avec Django REST Framework (DRF) API. Le système implémente déjà une architecture multi-location avec isolation des locataires via le modèle `InstituteProfile`, un système de rôles granulaire basé sur `rolepermissions`, et un workflow d'approbation des utilisateurs.

## Architecture Technique

### Stack Technologique
| Composant | Technologie | Version |
|-----------|-------------|---------|
| Framework Backend | Django 4.x | - |
| API Framework | Django REST Framework | - |
| Base de Données | PostgreSQL | - |
| ORM | Django ORM | - |
| Authentification | Django Allauth | - |
| Gestion des Rôles | rolepermissions | - |
| Pagination | PageNumberPagination | - |
| Filtres API | django-filter | - |
| Cache | Redis (optionnel) / LocMem | - |
| Monitoring | django-prometheus | - |
| Formulaires | crispy-forms + bootstrap4 | - |
| Rich Text | CKEditor / TinyMCE | - |
| Upload Fichiers | django-file-form | - |
| Tags | django-taggit | - |
| MPTT | mptt (pour les catégories d'articles) | - |

### Applications Django (Apps) Identifiées
1. **accounts** - Gestion des utilisateurs, authentification, approbations
2. **students** - Étudiants, admissions, gestion des dossiers
3. **teachers** - Profils enseignants, désignations
4. **result** - Gestion des résultats, examens, groupes de matières
5. **academics** - Sessions, semestres, matières, départements, groupes
6. **pages** - Pages publiques, formulaire d'admission en ligne
7. **articles** - Blog, articles, commentaires, catégories
8. **institute** - Profil de l'établissement, configuation initiale
9. **curriculum** - Bibliothèque de curriculum
10. **payments** - Paiements via SSLCommerz/Braintree
11. **notices** - Annonces, documents

### Architecture des Modèles Principaux

#### Utilisateurs (accounts/models.py)
```
User (AbstractUser)
├── approval_status (n/p/d/a)
├── requested_role (subscriber/student/teacher/editor/academic_officer/admin)
├── employee_or_student_id
├── institute (FK)
├── profile (OneToOne -> CommonUserProfile)
└── groups (ManyToMany -> CustomGroup)

CommonUserProfile
├── profile_picture
├── headline
├── summary
├── country
```

#### Locataires (institute/models.py)
```
InstituteProfile
├── name
├── active (unique=True) - pour isolation locataire
├── onboarding_completed
├── institute_type (school/madrasah/polytechnic)
├── current_session (FK -> AcademicSession)
├── curriculum (FK optionnel)
└── created_by (FK -> User)

City
├── name
├── country
└── code

EducationBoard
├── country
├── name
└── code
```

#### Académique (academics/models.py)
```
Department
├── name, short_name, code
├── head (FK -> Teacher)
├── current_batch
├── batches (ManyToMany)
├── institute (FK)
└── created_by (FK -> User)

AcademicSession
├── year
└── created_by (FK -> User)

Semester
├── number
├── guide (FK -> Teacher)
└── created_by (FK -> User)

Subject
├── name, subject_code
├── theory_marks, practical_marks
├── instructor (FK -> Teacher)
├── subject_template (FK -> curriculum.SubjectTemplate)
└── created_by (FK -> User)

Batch
├── year (FK -> AcademicSession)
├── number
├── department (FK -> Department)
└── (unique_together: year, department, number)
```

#### Étudiants (students/models.py)
```
AdmissionStudent (StudentBase abstrait)
├── name, photo, fathers_name, mothers_name
├── date_of_birth, email
├── city, address, mobile
├── tribal_status, children_of_freedom_fighter
├── department_choice (FK -> Department)
├── exam_name, passing_year, group, board
├── gpa, marksheet_image
├── admitted, admission_date, paid
├── migration_status, rejected, assigned_as_student
├── applying_for_class (BD school/madrasah)
└── admit_to_semester (BD polytechnic)

Student
├── admission_student (FK)
├── roll, registration_number, temp_serial, temporary_id
├── semester (FK), ac_session (FK)
├── batch (FK)
├── guardian_mobile, admitted_by
├── is_alumni, is_dropped

RegularStudent
├── student (FK)
├── created_by (FK)
└── semester (FK)
```

#### Résultats (result/models.py)
```
Exam
├── exam_name (m/f: Mid/Final Term)
└── exam_date

Result
├── student, semester, subject
├── exam (FK optionnel)
├── practical_marks, theory_marks, total_marks
└── (unique_together: student, semester, subject)

SubjectGroup
├── department (FK)
├── semester (FK)
└── subjects (ManyToMany)
```

#### Enseignants (teachers/models.py)
```
Designation
├── title
└── created

Teacher
├── employee_id, name, photo, date_of_birth
├── designation (FK)
├── expertise (Tags - taggit)
├── mobile, email, joining_date
├── institute (FK)
└── created_by (FK -> User)
```

#### Paiements (payments/models.py)
```
SSLPayment
├── transaction_id
├── payer, received_amount, pay_reason
├── payer_mobile, email, city, country

SSLAdmissionPaymentVerification
├── payment (FK)
├── status, verified_by (FK -> User)
```

### Système de Permissions et Rôles

#### Rôles Définis (django_school_management/academics/roles.py)
- **Subscriber** - Accès website, articles
- **Student** - Voir résultats, créer articles, voyons tableau de bord
- **Teacher** - Accès étudiants, résultats, articles, publications
- **Editor** - Gestion articles, publications
- **AcademicOfficer** - Gestion académique complète
- **Admin** - Accès administratif total
- **Accounts** - Gestion comptes utilisateurs

#### Gestionnaires de Permissions (permission_handlers/)
```
permission_handlers/basic.py:
├── user_is_verified(user) - Vérifie le statut d'approbation
├── user_is_student(user)
├── user_is_teacher(user)
└── can_access_dashboard(user)

permission_handlers/administrative.py:
├── user_is_admin(user)
├── user_is_admin_or_su(user)
├── user_is_admin_su_editor_or_ac_officer(user)
└── user_is_teacher_or_administrative(user)
```

### Workflow d'Approbation des Utilisateurs

1. **Not Requested (n)** - L'utilisateur n'a pas demandé l'approbation
2. **Pending (p)** - La demande est en attente
3. **Request Declined (d)** - La demande a été refusée
4. **Verified (a)** - L'utilisateur est vérifié

### URLs Principales

#### Pages Publiques
- `/` - Page d'accueil (pages)
- `/health/` - Health check
- `/admin/` - Admin Django
- `/academics/`, `/students/`, `/teachers/`, `/result/` - Sections académiques

#### Authentification
- `/account/login/`, `/account/signup/` - Connexion/Inscription
- `/account/password-reset/` - Récupération mot de passe
- `/api-auth/` - Auth DRF

#### API (versionnée)
- `/api/` - Point d'entrée API principal
- `/api/v1/` - Version 1 (par défaut)
- `/api-auth/` - Auth DRF (login/logout)

#### Tableaux de Bord
- `/dashboard/` - Dashboard principal
- `/dashboard/payments/` - Paiements

### Isolation Locataire

#### Pattern d'Activation
```python
# InstituteProfile.active = True
# Un seul institute actif en permanence (unique=True)
```

#### Accès aux Données
- `InstituteRequiredMixin` - Vérifie l'appartenance à un institut
- `InstituteScopedQuerysetMixin` - Filtre les queryset par institut
- `InstituteAutoSetMixin` - Auto-affecte institute et created_by

### Internationalisation

```python
LANGUAGE_CODE = 'fr'
LANGUAGES = [('fr', 'Français')]
USE_I18N = True
USE_TZ = True
TIME_ZONE = 'UTC'
```

## Fonctionnalités Existantes Mappées sur ECOLE_PRO_AFRICA

### Module 1: Socle (Partie Lot 1)
- ✅ Système multi-location (tenant) avec `InstituteProfile.active`
- ✅ Authentification par code école (via institut)
- ✅ Système de rôles granulaire (7 rôles)
- ✅ Permissions basées sur rôles
- ✅ Workflow d'approbation (4 états)
- ✅ Journalisation (django-prometheus)

### Module 2: Comptes et Utilisateurs (Lot 1)
- ✅ Inscription et connexion via allauth
- ✅ Profil utilisateur avec photo
- ✅ Demande de rôle et approbation
- ✅ Gestion des groupes utilisateurs
- ✅ Récupération de mot de passe

### Module 3: Académique (Lot 1 continué)
- ✅ Sessions académiques
- ✅ Semestres/Classes
- ✅ Matières avec codes
- ✅ Départements/Groupes
- ✅ Batches
- ✅ Création/modification/suppression

### Module 4: Étudiants (Lot 1 continué)
- ✅ Gestion admissions
- ✅ Inscription en ligne
- ✅ Attribution de numéros
- ✅ États et statuts (actif, alumni, abandonné)
- ✅ Gestion groupes sanguins et statut tribal (BD)

### Module 5: Résultats (Lot 1 continué)
- ✅ Entrée résultats
- ✅ Calcul totaux
- ✅ Recherche par étudiant
- ✅ Groupes de matières

### Module 6: Enseignants (Lot 1 continué)
- ✅ Profils enseignants
- ✅ Désignations
- ✅ Affectation aux matières

### Module 7: Paiements (Lot 1 continué)
- ✅ Intégration Braintree
- ✅ Intégration SSLCommerz
- ✅ Vérification paiements

### Module 8: Publications (Lot 1 continué)
- ✅ Articles et blog
- ✅ Catégories
- ✅ Commentaires
- ✅ Newsletter

## Points Forts Identifiés

1. **Architecture modulaire** - Bonne séparation des responsabilités
2. **Multi-tenancy** - Isolation locataire déjà implémentée
3. **API REST complète** - Documentation via drf-yasg
4. **Internationalisation** - Prêt pour francais
5. **Monitoring** - Prometheus intégré
6. **Tests structurels** - Templates, formulaires, migrations

## Limites Identifiées pour ECOLE_PRO_AFRICA

1. **Authentification par code école** - Non implémentée (actuellement allauth email)
2. **Table des rôles granulaire** - Besoin de plus de permissions spécifiques
3. **Gestion des parents** - Module manquant
4. **Gestion des emplois du temps** - Module manquant
5. **Gestion des absences** - Module manquant
6. **Communication parent-élève** - Module manquant
7. **API de transport** - Module manquant
8. **Gestion des salles** - Module manquant
9. **Gestion de la cantine** - Module manquant
10. **Gestion administrative complète** - Nécessite extension

## Recommandations pour Lot 1

1. Implémenter l'authentification par code école (`school_code`)
2. Ajouter le modèle `RolePermission` pour granularité fine
3. Créer les migrations pour nouveaux modèles
4. Mettre à jour les vues d'approbation pour nouveau workflow
5. Ajouter les endpoints API pour rôles/permissions