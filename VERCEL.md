# Déployer École Africa sur Vercel

Importez le dépôt à sa racine et sélectionnez le profil Django. Laissez les commandes d’installation et de compilation définies par le dépôt. Activez les variables système de Vercel pour fournir `VERCEL=1` et les noms de domaine. Le projet utilise Python 3.12 et les dépendances web verrouillées dans `uv.lock`. Les outils de développement et de charge restent disponibles via `requirements.txt`.

## Démonstration

Sans `DATABASE_URL` ni `DB_HOST`, la compilation crée une base SQLite vide après migration. Pour créer aussi une école fictive et son compte de direction, définissez **ECOLE_DEMO_PASSWORD** comme variable privée dans Vercel avant de déployer. Choisissez un mot de passe unique et fort. Utilisez ensuite le code **4726**, l’adresse **direction@example.com** et le mot de passe choisi. Aucun identifiant n’est créé par défaut.

Chaque instance utilise sa propre copie de la base. Les modifications et les sessions peuvent être perdues dès un changement d’instance. Utilisez uniquement des données fictives.

## PostgreSQL

Dans les paramètres privés de Vercel, définissez `SECRET_KEY` avec une valeur aléatoire unique de 50 caractères au minimum. Ajoutez `DATABASE_URL` ou les variables `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` et `DB_PASSWORD`. Pour un domaine personnalisé, ajoutez son nom dans `ALLOWED_HOSTS` sans protocole. Séparez plusieurs noms avec des virgules.

Pour Supabase, créez le rôle de connexion dédié `ecoleafrica_app`, exécutez `deploy/supabase.sql` et définissez `DB_SCHEMA=ecoleafrica`. Gardez ce schéma hors des schémas exposés par la Data API. Utilisez le pooler en mode Session.

Avant le premier démarrage et après toute évolution du schéma, lancez les migrations depuis un terminal privé avec les mêmes variables et `VERCEL=1`. Les compilations Vercel ne modifient aucune base externe.

```sh
uv sync --locked --no-dev
uv run --locked --no-dev python manage.py migrate --noinput
```

Créez au besoin le premier administrateur avec `uv run --locked --no-dev python manage.py createsuperuser`. Vérifiez ensuite `/health/` et `/accounts/login/`. Gardez des bases distinctes pour les déploiements de prévisualisation et de production.

## Limites

Les médias locaux sont temporaires. Les tâches Celery sont synchrones et les courriels sont désactivés si le serveur SMTP n’est pas configuré. Avant un usage avec de vraies données scolaires, mettez Django à niveau vers une branche maintenue, configurez le stockage privé persistant, les sauvegardes et les contrôles d’accès, puis validez les services externes.

## Importer une configuration Supabase privée

Dans Vercel, ouvrez **Settings → Environment Variables → Import .env** pour le projet et sélectionnez uniquement **Production**. Utilisez un fichier local nommé `.env.vercel.production`. Il est exclu du dépôt et du paquet Vercel. Pour les variables séparées `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE`, ne définissez pas aussi `DATABASE_URL`, qui serait prioritaire. Choisissez le pooler Session sur le port 5432, `DB_SSLMODE=require` et `DB_SCHEMA=ecoleafrica`. Conservez le suffixe du projet dans le nom d’utilisateur du pooler.

Le schéma privé doit exister avant le démarrage. Pour un nouveau projet, créez le rôle dédié dans Supabase et appliquez le script SQL indiqué plus haut. Remplacez les identifiants administrateur du pooler par ceux du rôle dédié avant mise en service. Si une base contient déjà des écoles dans un autre schéma, vérifiez son contenu et préparez une migration distincte avant de changer de schéma.

Dans un terminal privé à la racine du dépôt, contrôlez les migrations puis appliquez-les sur la base prévue.

```sh
VERCEL=1 uv run --locked --no-dev --env-file .env.vercel.production python manage.py migrate --settings=config.settings.vercel --plan
VERCEL=1 uv run --locked --no-dev --env-file .env.vercel.production python manage.py migrate --settings=config.settings.vercel --noinput
```

Le préfixe `VERCEL=1` ignore les fichiers locaux de développement. Relancez ensuite le déploiement de production. L’écran de connexion doit afficher une école configurée après sa création. Aucun compte de démonstration n’est créé dans PostgreSQL.

## Paramétrer une école

Le formulaire **Configuration** et la commande ci-dessous nécessitent un compte de direction ou d’informaticien habilité. Remplacez les identifiants fictifs par ceux de l’école.

```sh
python manage.py configurer_ecole --utilisateur direction --ecole 1 --sector prive --official-code 000000 --region Abidjan --finance-mode open
```

Consultez aussi les guides [DESPS](docs/DESPS.md) et [ZKTime](docs/ZKTIME.md).

## Premier compte de plateforme

L’initialisation s’exécute pendant la compilation de production depuis la branche `main`, sur le schéma privé déjà migré. Elle exige les deux variables privées `ECOLE_INITIAL_ADMIN_EMAIL` et `ECOLE_INITIAL_ADMIN_HASH`. La seconde contient l’encodage Base64 de la valeur produite par le hacheur Django PBKDF2-SHA256. N’y inscrivez jamais de mot de passe en clair.

1. Importez le fichier privé d’initialisation dans les variables **Production** du projet. Conservez toutes les variables Django et Supabase existantes.
2. Redéployez le dernier commit de `main`. Vérifiez dans les journaux de compilation que l’initialisation est terminée.
3. Connectez-vous à `/super-admin/` avec l’adresse et le mot de passe conservé séparément.
4. Retirez uniquement les deux variables d’initialisation et redéployez. Ce retrait conserve le compte dans PostgreSQL.

Si un Super-Admin existe déjà, la commande ne change rien. Elle refuse de promouvoir un utilisateur existant et ne crée aucune école. Ne publiez aucun fichier d’accès dans Git.
