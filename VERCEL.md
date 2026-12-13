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
