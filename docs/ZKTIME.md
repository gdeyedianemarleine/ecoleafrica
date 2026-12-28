# Importer les pointages ZKTime dans École Pro Africa

Ce guide concerne le transfert **par fichier** depuis ZKTime.Net, pour le personnel. La pointeuse communique avec son logiciel habituel. Cet import ne demande ni mot de passe de l’appareil, ni empreinte, ni photo.

Pour recevoir les passages automatiquement, élèves compris, suivez [POINTEUSES.md](POINTEUSES.md). Une journée déjà remplie par une pointeuse raccordée est protégée : le fichier ne la modifie pas.

## Préparer le journal

1. Dans ZKTime.Net 3.0, ouvrez **Reports → Records**. Sélectionnez la période et le personnel de l’établissement, puis cliquez sur **Search**. Vérifiez les pointages. Le journal peut aussi contenir des saisies manuelles.
2. Cliquez sur **Export**. Conservez les en-têtes et une ligne par passage. Gardez uniquement le matricule du salarié et l’horodatage local, réunissant la date et l’heure ou les présentant dans deux colonnes distinctes. Excluez les données biométriques.
3. Choisissez un format disponible dans votre version du logiciel. Un fichier peut contenir jusqu’à **10 000 lignes de pointage** et peser **2 Mo**.

| Format | Préparation |
| --- | --- |
| CSV, TXT ou TSV | Utilisez UTF-8, avec ou sans indicateur d’encodage, ou UTF-16 avec indicateur. Choisissez dans l’application le séparateur correspondant au fichier, y compris pour un TXT ou un TSV. |
| Excel XLSX | Conservez une seule feuille de valeurs, sans formules ni erreurs. Les dates et heures natives du tableur sont reconnues. Le classeur décompressé est limité à 20 Mo et 300 éléments. |
| Excel XLS | La lecture de cet ancien format nécessite le composant facultatif `xlrd` fourni dans `requirements.txt`. Si le serveur signale son absence, enregistrez une copie XLSX ou CSV dans le tableur. Changer l’extension seule ne suffit pas. |

Dans Excel, conservez les matricules au format texte afin de préserver les zéros initiaux. Un format numérique simple comme `000` est également reconnu. Les identifiants `001` et `1` désignent deux codes différents.

## Exemples fictifs

Avec les réglages initiaux, utilisez au choix un horodatage unique ou une date et une heure séparées. Les deux exemples donnent la même journée.

```csv
PIN;DateTime
001;2025-01-10 08:30:00
001;2025-01-10 17:00:00
```

```csv
PIN;Date;Heure
001;2025-01-10;08:30
001;2025-01-10;17:00
```

## Configurer l’école et importer

1. Dans l’établissement sélectionné, ouvrez **Pointage → Import ZKTime** avec un compte autorisé à gérer les pointages.
2. Donnez un nom à la pointeuse et cochez **Autoriser les imports**. Choisissez le point-virgule, la virgule ou la tabulation pour les fichiers texte. Le séparateur est ignoré pour Excel.
3. Indiquez les en-têtes du matricule et de l’horodatage. Par défaut, ce sont `PIN` et `DateTime`. Les majuscules et l’ordre des colonnes sont indifférents. Les en-têtes `Date` et `Heure` ou `Date` et `Time` sont reconnus automatiquement pour trois colonnes. Pour des titres différents, configurez le titre de la date à l’étape 1 et renseignez **Colonne heure séparée** à l’import.
4. Choisissez par défaut `AAAA-MM-JJ` ou `JJ/MM/AAAA`. **Dates de ce fichier** permet de modifier le format pour un import et propose aussi `JJ-MM-AAAA`, `AAAA/MM/JJ` et `MM/JJ/AAAA`. Pour les dates ambiguës, contrôlez le mois dans l’aperçu. En texte, utilisez `HH:MM` ou `HH:MM:SS`, sur 24 heures ou avec AM/PM. Dans une colonne combinée, séparez date et heure par une espace ou `T`. Les heures restent locales.
5. Associez chaque matricule au compte actif du salarié. Le code accepte de 1 à 32 caractères parmi les lettres latines sans accent, les chiffres, le tiret et le tiret bas.
6. Cliquez sur **Vérifier sans importer**. Le site contrôle le fichier entier, compte les passages distincts et montre jusqu’à dix journées, avec les horaires prévus après regroupement et les saisies protégées. Cette vérification n’écrit aucune présence et ne conserve pas le fichier pour l’étape suivante.
7. Sélectionnez à nouveau le même fichier et cliquez sur **Importer**. La validation est répétée avant l’écriture. Vérifiez la journée dans **Présences**. Avec les exemples, le registre du 10 janvier indique 8 h 30 de présence.

## Vérifier le résultat

- Un matricule inconnu, une colonne supplémentaire, une date future ou un horodatage invalide bloque tout le fichier. Corrigez la source ou l’association, puis relancez l’import.
- Pour un salarié et une date, le site conserve le premier et le dernier pointage distincts, en tenant compte des imports précédents. Réimporter le même fichier ne double aucune journée. Une seule heure indique une arrivée sans sortie.
- Un fichier corrigé ne retire pas les heures extrêmes déjà importées. Utilisez **Saisir ou corriger une journée** pour les rectifier. Les journées saisies manuellement ou pointées depuis le compte du salarié sont préservées lors des imports suivants.
- Le calcul couvre l’intervalle entre arrivée et sortie. Les pauses intermédiaires ne sont pas soustraites. Les services de nuit qui franchissent minuit doivent être contrôlés séparément. Une journée sans pointage reste sans statut jusqu’à sa saisie. Aucune retenue de paie ne découle automatiquement d’un pointage absent.

## Sources officielles et portée

- [ZKTeco India, ZKTime.Net 3.0](https://www.zkteco.in/time-attendance-software/ZKTime.Net-3.0) publie le [manuel utilisateur en anglais](https://d1agmp9y4cki1i.cloudfront.net/files/20230816/ZKTime.Net%203.0%20User%20Manual.pdf). La section 9.1, *Attendance Records*, pages imprimées 103–104 (PDF 109–110), documente la recherche, l’import et l’export des pointages. Dans ce guide, l’école utilise le sens **export ZKTime → import sur le site**.
- L’annexe 1, *Common Operations*, sections 3 et 4, pages imprimées 119–123 (PDF 125–129), illustre les assistants sur des **fiches de salariés**. Elle présente notamment les formats CSV et texte, le choix des champs et les formats de date et d’heure. Le manuel ne garantit ni les noms `PIN` et `DateTime` ni le format exact des colonnes pour tous les journaux. Ces exigences proviennent de [l’importeur de l’application](../django_school_management/school_modules/personnel_import.py).
- [ZKTeco India, ZKTime.Net 3.3](https://www.zkteco.in/time-attendance-software/ZKTime.Net-3.3) présente une autre version. Les menus et formats de cette version ou d’une autre gamme peuvent différer. L’import a été testé avec des fichiers synthétiques. La compatibilité d’un export réel doit être vérifiée sur la version installée dans l’école.
