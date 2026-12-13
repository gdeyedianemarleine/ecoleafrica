# Vérification mobile par rôle

Depuis la racine du dépôt, dans un environnement de développement disposant des dépendances Django, de Beautiful Soup, de Playwright et de Chromium, utiliser un répertoire temporaire neuf.

```bash
mobile_dir=$(mktemp -d)
PYTHONPATH="$PWD" python tests/mobile/render_roles.py "$mobile_dir/pages" &&
python tests/mobile/check_roles.py "$mobile_dir/pages"
```

Le premier script crée les comptes fictifs et les dossiers de démonstration dans SQLite en mémoire. Il vérifie les réponses HTML du tableau de bord, des destinations des menus principaux et des aperçus DESPS et ZKTime. L’abonné est redirigé vers son profil public. Les fichiers générés sont locaux et destinés au test uniquement.

Le second script ouvre les rendus locaux dans Chromium, vérifie l’ouverture du menu à 320 px et mesure le débordement horizontal de la page et des boutons à 320, 390 et 768 px. Avec `--quick`, il cible les pages d’accueil, les intégrations et deux liens administratifs. Les erreurs sont recensées dans `failures.log`.

Les contrôles portent sur les liens des menus et raccourcis des profils standards. Ils ne simulent ni les écrans dépendant d’un enregistrement particulier, ni toutes les combinaisons de permissions, ni les écrans physiques.
