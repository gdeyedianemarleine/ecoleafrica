# Importer les pointages ZKTime dans École Pro Africa

Ce guide concerne le transfert **par fichier** depuis ZKTime.Net. La pointeuse communique avec son logiciel habituel. Le site de l’école ne se connecte pas au terminal et ne demande ni mot de passe de l’appareil, ni empreinte, ni photo.

## Préparer le journal

1. Dans ZKTime.Net 3.0, ouvrez **Reports → Records**. Sélectionnez la période et le personnel de l’établissement, puis cliquez sur **Search**. Vérifiez les pointages. Le journal peut aussi contenir des saisies manuelles.
2. Cliquez sur **Export**. Choisissez CSV ou texte si l’assistant le propose. Gardez seulement le matricule de la pointeuse et la date avec l’heure de chaque pointage. Chaque ligne doit représenter un seul passage.
3. Si le logiciel fournit un classeur ou sépare date et heure, préparez une copie locale dans un tableur. Importez le matricule comme texte pour conserver les zéros initiaux. Regroupez la date et l’heure dans une colonne, supprimez toutes les autres données et enregistrez les deux colonnes avec leurs en-têtes en **CSV UTF-8**. Renommer un classeur en `.csv` ne convertit pas son contenu.

Exemple fictif prêt pour les paramètres par défaut de l’application

```csv
PIN;DateTime
001;2025-01-10 08:30:00
001;2025-01-10 17:00:00
```

## Configurer l’école et importer

1. Dans l’établissement sélectionné, ouvrez **Présences du personnel → ZKTime** avec un compte autorisé à gérer les pointages.
2. Donnez un nom à la pointeuse, cochez **Autoriser les imports** et indiquez les deux en-têtes exacts. Par défaut, le site utilise `PIN` et `DateTime`. Ces noms sont configurables. Le séparateur peut être un point-virgule, une virgule ou une tabulation.
3. Choisissez le format de date `AAAA-MM-JJ` ou `JJ/MM/AAAA`. Après la date, placez une espace et l’heure locale sur 24 heures au format `HH:MM` ou `HH:MM:SS`. Le site ne convertit pas les fuseaux horaires.
4. Associez chaque matricule au compte actif du salarié. Le code accepte de 1 à 32 caractères parmi les lettres latines sans accent, les chiffres, le tiret et le tiret bas. `001` et `1` correspondent à des codes différents.
5. Cliquez sur **Importer**. Limitez chaque fichier à 2 Mo et 10 000 lignes de pointage. Commencez par une journée connue et vérifiez-la dans **Présences** avant d’importer le reste. Pour l’exemple, le registre du 10 janvier doit indiquer 8 h 30 de présence.

## Vérifier le résultat

- Un matricule inconnu, une colonne supplémentaire, une date future ou un horodatage invalide bloque tout le fichier. Corrigez la source ou l’association, puis relancez l’import.
- Pour un salarié et une date, le site conserve le premier et le dernier pointage distincts, en tenant compte des imports précédents. Réimporter le même fichier ne double aucune journée. Une seule heure indique une arrivée sans sortie.
- Un fichier corrigé ne retire pas les heures extrêmes déjà importées. Utilisez **Saisir ou corriger une journée** pour les rectifier. Les journées saisies manuellement ou pointées depuis le compte du salarié sont préservées lors des imports suivants.
- Le calcul couvre l’intervalle entre arrivée et sortie. Les pauses intermédiaires ne sont pas soustraites. Les services de nuit qui franchissent minuit doivent être contrôlés séparément. Une journée sans pointage reste sans statut jusqu’à sa saisie. Aucune retenue de paie ne découle automatiquement d’un pointage absent.

## Sources officielles et portée

- [ZKTeco India, ZKTime.Net 3.0](https://www.zkteco.in/time-attendance-software/ZKTime.Net-3.0) publie le [manuel utilisateur en anglais](https://d1agmp9y4cki1i.cloudfront.net/files/20230816/ZKTime.Net%203.0%20User%20Manual.pdf). La section 9.1, *Attendance Records*, pages imprimées 103–104 (PDF 109–110), documente la recherche, l’import et l’export des pointages. Dans ce guide, l’école utilise le sens **export ZKTime → import sur le site**.
- L’annexe 1, *Common Operations*, sections 3 et 4, pages imprimées 119–123 (PDF 125–129), illustre les assistants sur des **fiches de salariés**. Elle présente notamment les formats CSV et texte, le choix des champs et les formats de date et d’heure. Le manuel ne garantit ni les noms `PIN` et `DateTime` ni le format exact à deux colonnes pour tous les journaux. Ces exigences proviennent de [l’importeur de l’application](../django_school_management/school_modules/personnel_forms.py).
- [ZKTeco India, ZKTime.Net 3.3](https://www.zkteco.in/time-attendance-software/ZKTime.Net-3.3) présente une autre version. Les menus et formats de cette version ou d’une autre gamme peuvent différer. L’import a été testé avec des fichiers synthétiques. La compatibilité d’un export réel doit être vérifiée sur la version installée dans l’école.
