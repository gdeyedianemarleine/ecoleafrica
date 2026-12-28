# Côte d’Ivoire • Matricules, photos et échanges avec la DESPS

Vérification effectuée le 13 décembre 2026 sur les pages publiques du ministère et de la DESPS, sans connexion à un compte, saisie de données personnelles ni recherche d’élève.

## Parcours officiel

Le ministère présente la [Direction des études, des stratégies, de la planification et des statistiques](https://www.education.gouv.ci/index.php/Direction/directions) dans son annuaire des directions centrales. Sa [rubrique « Effectifs »](https://www.education.gouv.ci/index.php/Eservice/eleves) renvoie vers le [portail de la DESPS](https://mena-desps.org/). Le menu « Fichier national élèves » y distingue l’AGCP pour le primaire et l’AGFNE pour le secondaire.

### Demander un matricule

Les [fiches de demande d’immatriculation 2026-2027 de la DESPS](https://mena-desps.org/static/docs/fne/immatriculation/Fiches_demandes_de_matricules_26_27.pdf) décrivent la procédure aux pages 1 à 3 du PDF. Le manuel de la page 3 limite cette campagne aux élèves venant d’un système scolaire extérieur à celui de la Côte d’Ivoire.

1. L’établissement constitue le dossier et saisit la demande avec son profil AGFNE dans l’espace réservé. Le manuel indique les justificatifs à numériser.
2. L’établissement reporte le numéro de demande sur le dossier et le dépose à la DRENAET ou DDENAET pour contrôle et décision.
3. La DESPS traite la demande et publie les matricules en ligne. Le numéro de demande et le matricule attribué sont deux références distinctes.

Le calendrier du PDF mentionne deux années différentes pour le début de la saisie, 2025 en page 2 et 2026 en page 3. Confirmer les dates de la campagne concernée auprès de la direction compétente avant de les utiliser.

### Retrouver un matricule attribué

Les [services digitaux du Fichier national des élèves](https://agfne.sigfne.net/services/) proposent la [consultation individuelle et l’impression de la fiche d’immatriculation au secondaire](https://agfne.sigfne.net/services/matricule/). Le formulaire demande plusieurs renseignements d’état civil. Pour un dossier autorisé, ouvrir directement le service officiel et y saisir les informations requises. Le portail DESPS propose également des liens de recherche distincts par degré.

## Limites pour le logiciel de gestion scolaire

| Opération | Ce que permettent de conclure les sources consultées |
| --- | --- |
| Matricule | La procédure documentée repose sur le profil de l’établissement et la décision de l’administration. Conserver séparément un éventuel identifiant local jusqu’à réception du matricule officiel. |
| Photos | Les consignes de numérisation du manuel portent sur les justificatifs du dossier. Aucun service public de récupération en lot des portraits ni spécification technique des photos d’identité n’a été identifié dans ces sources. |
| XLSX | Aucun modèle public de classeur d’échange, dictionnaire de colonnes ou protocole de synchronisation n’a été identifié dans ces sources. Un export local ne prouve ni la conformité à un modèle officiel ni la réception des données par la DESPS. |

Ces observations concernent uniquement les documents publics consultés. Des consignes supplémentaires peuvent exister dans les espaces réservés. Pour une intégration automatisée, demander à la DESPS le périmètre autorisé, la documentation d’accès, les modèles applicables à la campagne et les modalités de confirmation des échanges. Valider les correspondances de champs sur des données fictives avant tout transfert.

## Contrôle local par fichier autorisé

Dans **Élèves et contrôles DESPS**, vérifiez le nom de l’établissement sélectionné et choisissez éventuellement une classe. Utilisez uniquement un extrait que vous êtes habilité à consulter. Cette page traite le fichier pendant la requête, sans enregistrer ses lignes dans la base, sans modifier les élèves et sans transmettre de données à la DESPS.

1. Vérifiez le code MENA. Le code officiel configuré a priorité sur le code du référentiel importé. À défaut, la saisie est temporaire. Le code de connexion de l’école ne sert jamais de référence.
2. Sélectionnez l’extrait Excel puis cliquez sur **Vérifier dans l’extrait**. Laissez le matricule vide pour examiner tous les élèves actifs de la sélection. La recherche exacte ignore la casse et les espaces en début et fin de saisie.
3. Filtrez les résultats. Une classe différente ne modifie jamais la correspondance par matricule. Si le matricule recherché figure uniquement dans le fichier, l’écran le signale sans afficher les informations d’un élève extérieur à la sélection.
4. Avec le droit d’export Excel, ouvrez **Exporter le contrôle en Excel**, choisissez les dossiers à inclure puis téléchargez le rapport. Le fichier peut être fourni directement pour le rapport. Si le champ du fichier est vide après un rechargement, sélectionnez-le de nouveau. Conservez le rapport dans un emplacement réservé aux personnes habilitées.

### Préparer l’extrait

Le bouton **Télécharger le modèle vierge** fournit ces colonnes. Exemple fictif de deux dossiers.

| MATRICULE | CLASSE | CODE_ETAB | PHOTO_DESPS |
| --- | --- | --- | --- |
| DEMO001 | 3ème A | 000190 | Non |
| DEMO002 | 3ème B | 000190 | Oui |

- Seul MATRICULE est obligatoire. Un matricule vide ou répété sur une ligne renseignée bloque le contrôle et le message indique la ligne à corriger. Conservez les identifiants au format texte pour préserver les zéros initiaux.
- CODE_ETAB contient le code officiel de l’établissement. Un intitulé générique « Code » est ignoré. Sans code attendu ou sans code dans l’extrait, le statut reste « À vérifier ».
- PHOTO_DESPS ou PHOTO indique la présence du portrait dans la source autorisée. Oui ou 1 signifie présent, Non ou 0 signifie absent. Une valeur vide ou non reconnue reste indéterminée. Un élève introuvable ne compte jamais comme une photo absente. PHOTO_LOCALE indique seulement si le dossier de l’école référence une photo. Aucun portrait n’est téléchargé.
- Le contrôle lit la première feuille d’un classeur Excel XML de 5 Mo au plus, avec 100 colonnes et 20 000 lignes de données au maximum. Les extensions .xlsx et .xlsx.xls sont acceptées si le contenu est au format XLSX. Remplacez les formules par leurs valeurs.
- Les listes DFA et Actu-Moyenne permettent la recherche par matricule. Pour Liste_des_eles sans en-tête, la lecture utilise B pour le matricule et H pour la classe. La colonne C ne fournit aucun code établissement. Un fichier Moy sans matricule ne convient pas au rapprochement.

### Générer une liste

L’export standard inclut le code MENA et le statut de la photo locale. Un modèle personnalisé détermine les colonnes et leur ordre à partir de la première ligne. Les données, styles et formules du modèle ne sont pas repris. Les profils DFA ne retiennent que la troisième ou la terminale selon le choix. Vérifiez les noms composés, car la séparation du nom et des prénoms utilise le premier espace. Complétez PROBLÈME et, en troisième, FAC selon les consignes applicables. Le dépôt sur la plateforme officielle reste manuel.

## Accès AGFNE depuis École Africa

Dans la console Super-Admin, la rubrique **Intégrations** donne accès aux services publics. Pour rapprocher des dossiers, ouvrez **Vérification DESPS** dans un compte habilité de l’établissement.

1. Cliquez sur **Ouvrir AGFNE**. L’adresse de connexion du secondaire publiée par [la DESPS](https://mena-desps.org/) est [agfne.sigfne.net/admin/](https://agfne.sigfne.net/admin/). Vérifiez le domaine avant de vous identifier. Les liens ouvrent un onglet externe sans référence à l’établissement ni à ses élèves.
2. Si votre profil AGFNE permet de télécharger la liste de votre école, sélectionnez l’année et la classe appropriées. Revenez à École Africa et choisissez **J’ai mon extrait**. Contrôlez le code officiel, la classe et le fichier avant de lancer la vérification.
3. Filtrez les anomalies. Dans un navigateur avec JavaScript activé, le fichier reste sélectionné dans le formulaire et le filtre choisi est repris pour le rapport. Un rechargement de page nécessite de sélectionner à nouveau le fichier.
4. Pour une recherche individuelle, **Retrouver un matricule** ouvre le formulaire officiel du secondaire. Saisissez les informations directement dans AGFNE. Le résultat ne revient pas automatiquement dans le dossier scolaire.

Ce parcours ne partage ni compte, ni session, ni mot de passe avec le ministère. Pour un accès automatisé, le contact publié par la DESPS est infos@mena-desps.org. Demandez les conditions d’habilitation, le contrat d’interface et un environnement de test, sans joindre de données d’élèves.

## Préinscriptions et portraits

1. Dans **Configuration**, vérifiez le code officiel de l’école. Réservez la modification du code aux gestionnaires habilités.
2. Dans **Vérification DESPS**, choisissez **Préinscriptions en ligne** et utilisez un extrait autorisé pour la campagne concernée. Les colonnes CODE_ETAB et MATRICULE sont obligatoires. Le modèle vierge est une aide locale. Chaque ligne dont le code ne correspond pas est écartée avant le rapprochement.
3. Recherchez un matricule ou filtrez les dossiers à vérifier. Un élève peut être présent dans l’extrait et absent du registre local, ou inversement. STATUT_PREINSCRIPTION indique le statut déclaré par la source. Une ligne présente sans validation explicite ne prouve pas la validation. Les différences de noms pour un même matricule doivent être vérifiées avant toute correction. Les filtres ne modifient aucun dossier.
4. Le champ PHOTO_DESPS doit provenir d’un extrait habilité. Une valeur inconnue ne prouve jamais l’absence de photographie.
5. Pour les portraits obtenus légalement par l’école, ouvrez **Photos par matricule**. Utilisez des fichiers JPEG ou PNG comme MAT001.jpg ou une archive ZIP. Chaque lot accepte 50 fichiers et 4 Mo au total avant extraction. Vérifiez les miniatures et les correspondances. Tout remplacement exige une sélection explicite. Enregistrez la sélection dans les 15 minutes.
6. Les nouveaux portraits sur Vercel sont conservés en JPEG dans le schéma PostgreSQL privé. L’accès HTTP exige une session et un dossier accessible. Les anciens fichiers temporaires manquants doivent être réimportés. Remplacer une image détache l’ancienne référence sans purger automatiquement les données historiques.

La plateforme ne récupère pas de portrait sur le portail ministériel. Ce parcours ne nécessite ni mot de passe AGFNE dans École Africa ni partage de données avec un service de reconnaissance faciale.

## Importer et exporter

La page « Importer et exporter » (menu DESPS et DECO) fournit les modèles, exports et imports CSV ou Excel décrits par le guide utilisateur École Média : élèves (16 colonnes), enseignants et administratifs (11 colonnes), notes par classe. Chaque import montre un aperçu et n’écrit rien avant confirmation. La colonne Niveau ne donne pas la classe : elle se choisit à l’aperçu.

« Moyennes AGFNE » complète le fichier exporté d’AGFNE par l’école, sans changer ses colonnes ni leur ordre. Le rapprochement se fait par matricule et les élèves non trouvés sont listés.

À confirmer auprès d’École Média ou de la DRENA : le sens de « Localité » (lieu de naissance ici), la liste complète des codes de fonction et la disposition du fichier de notes. Le poids du devoir dans la moyenne reste réglé par l’école.
