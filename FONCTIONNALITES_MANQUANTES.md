# Fonctionnalités Manquantes (Gap Analysis ECOLE_PRO_AFRICA)

Ce document identifie les écarts entre le système actuel et les spécifications de la Solution Maîtresse ECOLE_PRO_AFRICA.

## 1. Module Socle & Sécurité
- **Authentification par Code École**: Actuellement email seulement. Nécessite l'ajout d'un champ `school_code` et modification du backend d'auth.
- **Rôles Granulaires**: Besoin d'une table `RolePermission` pour modifier dynamiquement les permissions sans toucher au code.
- **Audit Logs Utilisateurs**: Système de traçabilité des actions administratives complet.
- **Gestion des Accès par IP**: Limitation optionnelle des accès administratifs.

## 2. Module Scolarité Avancé
- **Gestion des Parents**: Absence totale d'un module "Parents" lié aux élèves.
- **Emplois du Temps (Timetable)**: Génération et consultation des emplois du temps.
- **Absences et Présences**: Suivi quotidien des présences (élèves et enseignants).
- **Bulletins de Notes Complexes**: Génération de PDF personnalisés avec moyennes pondérées, rangs, et appréciations.
- **Gestion des Salles**: Attribution des salles aux cours.

## 3. Module Ressources Humaines (RH)
- **Contrats Enseignants**: Gestion des dates, salaires, conditions.
- **Fiches de Paie**: Génération automatique basée sur le contrat et les présences.
- **Recrutement**: Workflow de candidature enseignants (actuellement seulement élèves).

## 4. Module Finance & Comptabilité
- **Comptabilité Double Entrée**: Actuellement seulement suivi des paiements. Besoin de Grand Livre, Journal, Balance.
- **Gestion des Dépenses (Expenses)**: Suivi des coûts opérationnels.
- **Relances Automatiques**: Envoi de mails/SMS pour les impayés.
- **Barèmes de Frais Dynamiques**: Frais configurables par niveau/options.

## 5. Module Communication & Portail
- **Messagerie Interne**: Chat ou système de messages entre administration/parents/élèves.
- **Notifications Push/SMS**: Intégration de passerelles SMS pour alertes urgentes.
- **Application Mobile**: Nécessite une API optimisée pour une future application mobile.

## 6. Modules Annexes (Extras)
- **Cantine**: Gestion des tickets, menus, et régimes.
- **Transport**: Gestion des bus, chauffeurs, arrêts, et frais de transport.
- **Bibliothèque Physique**: Suivi des emprunts de livres physiques (actuellement seulement articles numériques).
- **Infirmerie**: Dossier médical simplifié et suivi des visites.

## 7. Conformité et Réglementation
- **Export Données Ministérielles**: Formats d'export spécifiques aux ministères de l'éducation (Afrique).
- **Respect RGPD / Protection des Données**: Audit complet nécessaire sur la gestion des données mineurs.

## 8. Rapports et Statistiques (BI)
- **Tableaux de Bord Avancés**: Dashboards décisionnels pour les directeurs.
- **Prévisions Financières**: Estimations basées sur les inscriptions.
- **Suivi de la Performance**: Évolution des notes sur plusieurs années.