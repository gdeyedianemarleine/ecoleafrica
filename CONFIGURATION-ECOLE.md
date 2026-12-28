# Configurer une école

Ouvrez [Configuration de l’école](https://ecoleafrica.vercel.app/modules/configuration/) depuis l’espace École. Utilisez un compte de direction ou d’informaticien habilité dans l’établissement. Vérifiez le nom et le code d’accès affichés en haut de la page. Le code d’accès reste réservé à la console de la plateforme.

## Depuis le navigateur

1. Dans **Identité**, indiquez le nom officiel, le type d’établissement, l’enseignement et le statut administratif. Ajoutez le logo public, les références MENA ou DESPS, la DRENA et les responsables. Le titre et l’en-tête du portail reprennent par défaut le nom de l’école.
2. Dans **Coordonnées**, renseignez le pays, la ville et les contacts. Saisissez la latitude et la longitude ensemble, en degrés décimaux.
3. Dans **Scolarité**, saisissez l’année de début. Par exemple, 2026 correspond à 2026–2027. Choisissez les lettres ou les chiffres pour l’indice des classes. Le chargement des matières est facultatif et nécessite un programme disponible et des classes ouvertes.
4. Dans **Juridique**, complétez les références administratives et fiscales disponibles.
5. Dans **Finances**, vérifiez la période et le statut de l’exercice. La clôture bloque les nouvelles opérations financières. Cliquez sur **Enregistrer la configuration**. Vous pouvez enregistrer depuis toute rubrique. Les modifications restent locales au formulaire jusqu’à l’enregistrement.

Une classe s’ouvre à l’inscription du premier élève : vous choisissez le niveau et l’indice, par exemple « 6ème » et « A ». Au lycée, l’indice suit la série. Partout ailleurs, l’application propose directement les classes ouvertes. Le nom de classe reste unique sur la plateforme : si une autre école utilise le même nom, le numéro interne de l’école est ajouté en base, sans être affiché. Changer de convention ne renomme aucune classe et ne déplace aucun élève.

## Depuis le serveur Django

La commande s’exécute dans le dépôt installé et configuré, depuis le dossier contenant manage.py. Elle configure une école existante. Utilisez son identifiant interne numérique et le nom de connexion du compte habilité. Ne confondez pas cet identifiant avec le code d’accès ni avec le code DESPS.

Copiez le modèle JSON dans un dossier privé. Remplacez les données fictives puis vérifiez le fichier avec la commande suivante, en adaptant le compte et le numéro.

```sh
python manage.py configurer_ecole --utilisateur direction --ecole 42 --fichier ecole.json --simuler
```

La simulation contrôle le formulaire sans rien enregistrer. Pour appliquer le fichier à la même école, retirez uniquement l’option `--simuler`.

Une clé omise conserve la valeur existante. L’ancienne clé `classes` est encore acceptée mais n’a plus d’effet. Les dates suivent le format AAAA-MM-JJ. Conservez les numéros de téléphone et les identifiants sous forme de texte pour garder les zéros initiaux.

| Rubrique | Clés JSON et valeurs acceptées |
|---|---|
| Identité | nom, devise, titre_portail, entete, creation, directeur, fondateur, inspection, drena, code_desps |
| Logo | logo, chemin du fichier PNG, JPEG ou WebP relatif au JSON, 2 Mo et 12 mégapixels au maximum. L’image publique est réencodée en PNG. |
| Type | type_etablissement parmi school, madrasah, polytechnic |
| Enseignement | enseignement parmi general, technique, professionnel, mixte, specialise, autre |
| Statut | secteur parmi public, prive, confessionnel, autre |
| Localisation | pays au format ISO à deux lettres, ville, commune, adresse, boite_postale, latitude, longitude |
| Contacts | telephone, secondaire, email, site |
| Scolarité | annee, rentree, fin, nommage parmi lettres ou chiffres |
| Programme facultatif | programme pour l’identifiant d’un programme actif, niveaux_programme pour la liste des numéros à charger de 1 à 12 |
| Droit et fiscalité | raison_sociale, forme, agrement, date_agrement, rccm, contribuable, cnps, regime |
| Finances | exercice parmi open ou closed, exercice_debut, exercice_fin, comptable, banque, titulaire, paiement |

Les niveaux reconnus sont PS, MS, GS, CP1, CP2, CE1, CE2, CM1, CM2, 6ème, 5ème, 4ème, 3ème, 2nde A, 2nde C, 2nde AB, 1ère A, 1ère B, 1ère C, 1ère D, Tle A, Tle B, Tle C et Tle D.

Ne publiez jamais le fichier rempli dans Git. Le code DESPS est enregistré localement. La saisie ne constitue pas une validation auprès du ministère.
