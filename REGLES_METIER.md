# Règles Métier (Business Rules)

Ce document récapitule les règles de gestion critiques du système Django School Management.

## 1. Accès et Sécurité
- **Vérification Obligatoire**: Aucun utilisateur (étudiant, enseignant, etc.) ne peut accéder au tableau de bord sans que son `approval_status` soit à 'Verified' (a).
- **Isolation Locataire**: Un utilisateur ne peut voir ou modifier que les données liées à son `institute` (institut).
- **Unicité de l'Institut Actif**: Un seul `InstituteProfile` peut être marqué comme `active=True` à la fois dans le système pour les vues publiques.
- **Hiérarchie des Rôles**: Les permissions sont cumulatives selon le rôle (Admin > Academic Officer > Teacher > Student).

## 2. Inscriptions et Admissions
- **ID Temporaire**: Lors de l'admission, un étudiant reçoit un identifiant temporaire généré selon le format: `YY-Batch-DeptCode-Serial` (ex: 21-15-666-01).
- **Validation Financière**: L'admission n'est définitive que si le champ `paid` est à True (payé) pour les inscriptions en ligne.
- **Conversion Candidat -> Étudiant**: La création d'un objet `Student` met automatiquement à jour le champ `assigned_as_student` de l'objet `AdmissionStudent` correspondant.

## 3. Gestion Académique
- **Dépendance des Sessions**: Les Batches et les Étudiants doivent obligatoirement être rattachés à une `AcademicSession` valide.
- **Unicité des Batches**: Un Batch est unique pour une combinaison (Année, Département, Numéro).
- **Niveaux Scolaires**: Les niveaux (Semesters/Classes) sont ordonnés numériquement de 1 à 12.

## 4. Examens et Résultats
- **Calcul des Notes**: `total_marks` = `theory_marks` + `practical_marks`.
- **Unicité des Résultats**: Un étudiant ne peut avoir qu'un seul enregistrement de résultat pour une combinaison donnée de (Étudiant, Semestre, Matière).
- **Publication**: Les résultats ne sont visibles par les étudiants que si le module de gestion des résultats les a validés (implicite par la présence du résultat).

## 5. Intégrité des Données
- **Suppression Restreinte**: La suppression d'un institut ou d'un étudiant ne doit pas entraîner de suppression en cascade des données financières critiques (RESTRICT).
- **Archivage**: Au lieu de supprimer, privilégier le marquage `is_dropped` pour les étudiants ou `active=False` pour les instituts.
- **Champs Obligatoires**: Tous les modèles héritant de `TimeStampedModel` doivent enregistrer `created` et `modified` automatiquement.

## 6. Communication
- **Approbation des Articles**: Seuls les rôles Admin, Editor et Academic Officer peuvent publier/approuver des articles pour la partie blog.
- **Notices**: Les avis peuvent être ciblés par groupe (`NotifyGroup`). Seules les personnes du groupe concerné reçoivent la notification.

## 7. Finance
- **Vérification Transactions**: Toute transaction `SSLPayment` doit être vérifiée (`SSLAdmissionPaymentVerification`) par un administrateur avant de marquer l'étudiant comme ayant payé.
- **Raisons de Paiement**: Les raisons autorisées sont limitées à: admission, midfee, finalfee.