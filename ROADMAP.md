# Roadmap de Développement ECOLE_PRO_AFRICA

Ce document détaille les phases d'implémentation pour transformer le système existant en ECOLE_PRO_AFRICA.

## Lot 0 : Audit et Documentation (Terminé)
- ✅ Audit complet du dépôt existant
- ✅ Inventaire des fonctionnalités
- ✅ Cartographie des modèles et des rôles
- ✅ Création des documents de référence (Audit, Règles, Roadmap)

## Lot 1 : Socle, Multi-tenancy et Sécurité (Complété ✅)
- **Phase 1: Authentification School Code** ✅
  - Ajout du champ `school_code` au modèle `InstituteProfile` (migration 0018).
  - Modification du formulaire de login Allauth (`SchoolCodeAuthenticationForm`) pour inclure le code école.
  - Mise à jour du backend d'authentification (`SchoolCodeBackend`) pour authentifier par school_code.
  - Tests unitaires complets (10 tests passants).
- **Phase 2: Rôles et Permissions Granulaires** (À venir)
- **Phase 2: Rôles et Permissions Granulaires**
  - Création du modèle `RolePermission`.
  - Migration des rôles `rolepermissions` vers un système dynamique en base de données.
  - Interface d'administration pour gérer les permissions par rôle.
- **Phase 3: Audit Trail**
  - Intégration de `django-simple-history` ou équivalent pour tracer les modifications.

## Lot 2 : Gestion de la Scolarité Avancée
- **Phase 1: Module Parents**
  - Création du modèle `Parent` et lien avec `Student`.
  - Création du portail Parent.
- **Phase 2: Emplois du Temps**
  - Modèles `TimeSlot`, `ClassSchedule`.
  - Générateur d'emploi du temps visuel.
- **Phase 3: Présences (Attendance)**
  - Système de marquage quotidien pour élèves et professeurs.
  - Rapports d'absences automatiques.

## Lot 3 : Finance et Comptabilité
- **Phase 1: Comptabilité Générale**
  - Mise en place du plan comptable.
  - Journal des écritures.
- **Phase 2: Facturation Automatique**
  - Génération des factures mensuelles basées sur le barème.
  - Système de relance.

## Lot 4 : Portail et Communication
- **Phase 1: Messagerie Interne**
  - Système de messagerie directe entre utilisateurs.
- **Phase 2: Intégration SMS**
  - Passerelle SMS pour notifications d'absence ou urgences.

## Lot 5 : Modules Annexes et Finalisation
- **Phase 1: Cantine et Transport**
- **Phase 2: Bibliothèque Physique**
- **Phase 3: Rapports BI et Tableaux de Bord Directeurs**
- **Phase 4: Nettoyage et Optimisation Finale**

## Calendrier Estimatif (Semanies)
1. Lot 1 : Semaines 1-2
2. Lot 2 : Semaines 3-4
3. Lot 3 : Semaines 5-6
4. Lot 4 : Semaine 7
5. Lot 5 : Semaine 8-9