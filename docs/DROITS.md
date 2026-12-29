# Droits dans l'école

Écran : **Paramétrage › Rôles et droits** (`/modules/parametrage/roles/`), réservé à la direction.

## Comment un droit est décidé

1. **Plafond du rôle** : le profil habituel (`role_policy.BASE`).
2. **Réglage de l'école pour ce rôle** : retire ou ajoute un module ou une action.
3. **Exception pour une personne** : retire ou ajoute, avec une date de fin facultative.

Un refus l'emporte toujours, d'où qu'il vienne (rôle, personne, ancien droit par menu, plateforme).
Sans réglage, rien ne change : les anciens profils (`UserModulePermission`) et refus par menu
(`UserMenuPermission`) s'appliquent comme avant. « Revenir aux droits du rôle » les lève pour cette école sans rien effacer.

Actions : voir, créer, modifier, supprimer, imprimer, exporter, et valider (dossier d'inscription, procès-verbal de conseil).

## Ce qu'aucun réglage ne permet

- Paie et salaires : seulement par une habilitation de paie. Jamais de montant pour l'informaticien.
- Notes, moyennes et bulletins pour l'éducateur.
- Comptabilité et caisse pour l'informaticien.
- Gestion des droits et des mots de passe hors de la direction ; archives hors de la page Archives.
- Modifier son propre compte ou un compte de direction : personne n'augmente ses droits, et l'école garde un administrateur.

## Classes suivies et accès temporaire

- Censeur, directeur des études, secrétaire et éducateur peuvent être limités à des niveaux ou à des classes
  (listes, fiches, exports et API).
- « Dernier jour d'accès » ferme l'école à cette personne dès le lendemain, sans tâche planifiée.

- Au primaire et au préscolaire, le maître désigné suit sa classe pour l'année en cours, même sans affectation par matière.
  Au secondaire, le professeur principal garde ses seules classes affectées.

## Papiers du secrétariat

Certificats, attestations, listes, fiches d'inscription et badges d'élèves : jamais de bulletin, de note ni de rang.

## Pour les développeurs

```python
space = workspace(request)
space.can('photos', 'edit')          # question unique, page comprise
space.require('photos', 'edit')      # refus expliqué en français (403)
space.leads('photos')                # page de direction, ouvrable par l'école
space.added('notes', 'create')       # module confié hors du métier du rôle
space.limit(queryset, 'department')  # classes suivies, si la liste ne vient pas de space.students
```

- `access.check_access` contrôle chaque page du module école d'après `GROUPS` ; une nouvelle page doit y figurer.
- Les vues qui lisent `space.permissions.can_edit` répondent pour le module de la page affichée.
- Tables : `AccessRight` (écarts seulement), `StaffAccess` (fin d'accès, classes), `AccessRightLog` (historique).
- Tests : `test_droits_fins.py`.
