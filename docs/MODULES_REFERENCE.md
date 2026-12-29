# Modules de référence

Correspondance entre les 16 menus demandés et l’application. Les pages d’origine exigent un compte : l’analyse porte sur les copies enregistrées dans `outils/` et sur les descriptions fournies. Le contenu des écrans situés derrière ces menus n’a pas pu être comparé. Aucun code, texte ni visuel n’a été repris.

| Menu | Page dans l’application | Couverture |
| --- | --- | --- |
| Paramétrage | `/modules/parametrage/` | Utilisateurs, activation et révocation, privilèges, connexions et pages consultées, établissement, mots de passe, échéances des notes |
| Inscription | `/modules/inscription/` | Inscription, réinscription, nouveaux affectés, effectifs des classes, modifications |
| Gestion des profs | `/modules/profs/` | Enseignants, classes, matières, affectations |
| Statistiques élèves | `/modules/statistiques/` | Effectifs et impressions |
| Saisie des notes | `/modules/notes/` | Moyenne individuelle, par classe, import Excel ou CSV, devoirs, suppressions tracées, conduite et absences |
| Impressions | `/modules/impressions/` | Listes, bulletins, résultats, tableau d’honneur, badges, cartes, attestations, certificats |
| Autres actions | `/modules/autres-actions/` | Droits, coefficients, DESPS, matricules, LV2, logo, découpage des trimestres, mode de saisie, pointage, absences |
| Espace du personnel | `/modules/personnel/` | Dossiers du secondaire, du primaire et de l’administration, informations personnelles |
| Génération en Excel | `/modules/exports-excel/` | Élèves et personnel |
| Gestion des messages | `/modules/sms/` | Envoi, réception, absences, notes, moyennes, relances, taille et volume. Sans passerelle Android |
| Prise de vue | `/modules/photos/` | Prise, recherche, élèves sans photo, statistiques, suppression, export |
| Archives | `/modules/archives/` | Élèves, résultats et versements des années antérieures |
| Contrôle liste et moyennes | `/modules/controle-desps/` | Croisement avec les fichiers DESPS et DECO |
| Recherche | `/modules/recherche/` | Recherche dans l’école |
| Comptabilité | `/modules/comptabilite/` | Versements, réductions, dépenses, abandons, reliquats, relances, frais en nature et neuf états exportables |
| Fiches pour examens | `/modules/fiches-examens/` | Candidatures, fiches et étiquettes |

## Navigation

Le menu latéral, la barre d’onglets de chaque rubrique et les accès rapides viennent d’une seule liste : `school_modules/navigation.py`. Pour ajouter une page, l’inscrire dans sa rubrique avec sa condition d’affichage. Un test ouvre chaque lien avec chaque rôle et signale toute page absente du menu.

| Section | Rubriques |
| --- | --- |
| Au quotidien | À traiter, Recherche, Statistiques élèves |
| Scolarité | Inscriptions, Élèves et classes, Absences et conduite, Prise de vue |
| Pédagogie | Matières et profs, Cours et planning, Notes et moyennes, Primaire et préscolaire, Technique et professionnel |
| Documents officiels | Impressions, Examens, DESPS et DECO, Rapports, Excel, Archives |
| Personnel | Espace du personnel, Pointage, Paie du personnel |
| Finances | Comptabilité, Documents financiers |
| Communication | Messages, Familles |
| Administration | Paramétrage, Patrimoine, Autres actions |

« Primaire » et « Technique » n’apparaissent que si l’école propose ces enseignements dans sa configuration.

## Mettre les SMS en service

Seul Twilio est pris en charge. Variables à définir sur le serveur :

| Variable | Rôle |
| --- | --- |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | Compte du prestataire |
| `TWILIO_FROM_NUMBER` ou `TWILIO_MESSAGING_SERVICE_SID` | Expéditeur |
| `TWILIO_WEBHOOK_URL` | Facultatif. Adresse publique exacte de réception si elle diffère de celle vue par le serveur |
| `CRON_SECRET` | Autorise le passage quotidien |

Pour recevoir les réponses, déclarer chez Twilio l’adresse `https://<domaine>/modules/sms/reception/` en méthode POST. La réponse est classée dans l’école qui a écrit en dernier à ce numéro. Une réponse d’un numéro inconnu n’est pas enregistrée.

- Un message ne part qu’après « Envoyer », sauf les relances mensuelles que la direction a programmées.
- Les messages préparés avant cette version restent en attente. Aucun ne part seul.
- Un envoi au résultat incertain passe en « à vérifier » et n’est jamais renvoyé, pour éviter un doublon.
- « Envoyé » signifie accepté par le prestataire, pas reçu par la famille.
- Le passage quotidien est prévu à 7 h UTC. Une relance dont le jour est passé part au passage suivant, une seule fois par mois.
- Les relances créées avant cette version sont conservées mais suspendues. La direction les active depuis la comptabilité.

## Règles à connaître

- **Reliquats** : le reste dû est figé au moment de la réinscription. Les réinscriptions faites avant cette version n’ont pas ce relevé.
- **Versement d’une année passée** : choisir l’année dans le formulaire d’encaissement.
- **Mode de saisie** : « notes » ferme la saisie directe des moyennes, « moyennes » ferme les évaluations, « mixte » garde les deux.
- **Découpage** : une évaluation doit être datée dans son trimestre dès que les dates sont fixées.
- **Archives** : lecture seule. Un compte de consultation ne voit ni les versements ni les autres modules.
- **Mots de passe** : la direction les active ou les réinitialise. Il n’existe pas de file d’approbation des mots de passe choisis par les agents.
- **Pages consultées** : nom de la page et nombre de visites par jour, effacés après un an au passage quotidien.
- **Notes par année** : à la mise à jour, chaque note existante rejoint l’année en cours de son élève. Aucune valeur n’est modifiée. Les années quittées ensuite restent en base et servent aux résultats annuels.
- **Date limite des notes** : passée la date du calendrier de l’école, les professeurs ne saisissent plus. Une date individuelle prévaut. La direction n’est arrêtée que par le verrou.
- **Suppression d’un versement** : un agent doté de droits détaillés doit avoir « supprimer ».
- **Transfert** : seuls l’état civil et les contacts passent à l’école d’accueil. La santé, la situation sociale, les notes et les versements n’y passent pas. L’élève apparaît « Transféré » dans les élèves sortis de l’ancienne école, avec ses versements.
- **Dérogation** : il faut deux personnes habilitées, une qui demande et une qui approuve.

## Classes

- Une classe s’ouvre à l’inscription d’un élève, en choisissant le niveau et l’indice, ou à l’import d’un fichier d’élèves. Aucun autre écran n’en crée.
- Partout ailleurs, les classes ouvertes s’affichent d’elles-mêmes dans l’ordre des niveaux.
- « Répartition automatique » place les élèves inscrits sans indice en alternant filles et garçons. Rien n’est enregistré avant confirmation.

## Règles par enseignement

| Enseignement | Moyenne annuelle | Passage |
| --- | --- | --- |
| Secondaire | (T1 + 2×T2 + 2×T3) / 5. Vide si un trimestre manque | Seuils de l’école, puis décision du conseil de classe |
| Primaire | Moyenne sur 10 des compositions, barèmes saisis par l’école | 5/10 et plus : passage. En dessous : avis du conseil des maîtres |
| Technique et professionnel | Même formule | Seuil saisi pour la filière. Sans seuil, décision du conseil |

Une décision n’est imprimée que si le conseil l’a prise. À défaut, le document indique « À décider par le conseil ».

## Droits des agents

Chaque rôle a un profil habituel. La direction l’adapte dans « Rôles et droits », par rôle ou par personne : voir `DROITS.md`. Les écrans, les menus et l’API appliquent la même réponse.

## Valeurs que l’école doit saisir

L’application n’invente pas ces valeurs : seuil du tableau d’honneur, barèmes et dispenses du primaire, durée et règles des filières techniques, code officiel de l’établissement, code DRENA, poids du devoir, droits d’examen, montants de la subvention, échéances officielles, jours sans cours, horaires d’arrivée et de départ.
