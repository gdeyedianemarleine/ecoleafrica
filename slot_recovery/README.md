# Slot Recovery V3 — branche de développement
Base : ffdc100b1b55add1f0f00fa394269a3bfd4718f7.

Ce module indépendant est désactivé par défaut : aucun changement aux settings,
aux routes historiques, au déploiement, aux migrations existantes ou aux données.
Sur une copie de développement uniquement, ajouter
slot_recovery.apps.SlotRecoveryConfig à INSTALLED_APPS et
path('gestion-creneaux/', include('slot_recovery.urls')) à config/urls.py.
Générer et relire les migrations avec python manage.py makemigrations slot_recovery.
Appliquer uniquement sur la base de test. Attribuer les permissions explicites.
Configurer RoomProfile sur la base de test via le shell Django ou une interface
administrative de confiance, avec l'établissement, le nom et la capacité.

Fonctions : détection des séances résiduelles, conflits, libération par lot,
réattribution, restauration de l'ancien créneau si classe peuplée, déplacement
contrôlé, journal avant/après, CSV, simulation de génération équilibrée/compacte,
capacité des salles configurées, charges hebdomadaires. Les créneaux résiduels
continuent de bloquer le planning tant que leur libération n'est pas confirmée.

Contrôles : rôle + permissions Django et espace établissement, signature 15 min,
transaction atomique, verrou Institut partagé avec TeachingWrite, TimetableForm
et validation native à chaque mutation. Aucun SMS ni notification externe.
Le journal est protégé par les méthodes ORM usuelles mais pas par un trigger SQL.
Une session enregistrée est celle de l'opération, pas une année historique prouvée
du TimetableSlot (le modèle source ne la stocke pas).

Tests : python -m unittest slot_recovery.test_rules ; puis python manage.py test
slot_recovery en environnement Django local. Les tests d'intégration et de
concurrence ne sont pas validés sur cette branche. Avant activation : vérifier
le verrou partagé avec les inscriptions/transferts/sorties, la protection SQL
du journal et les changements de permissions concurrents. Tester les cascades
et les routes existantes, les PDF, les affectations et la restauration.
Le générateur est heuristique, plafonné à 100 affectations et 300 séances,
sans garantie de solution optimale. Les volumes configurés sont des nombres de
séances, pas des quotas réglementaires. Les laboratoires/équipements sont des
métadonnées, pas encore des contraintes du moteur.

Restant : migration relue et versionnée, tests PostgreSQL, historique multi-année
autorisé, administration des salles, remplacements datés, notifications internes,
glisser-déposer, quotas par matière, comparaison persistée des simulations,
réattribution par lots et audit SQL. Ne pas fusionner avant recette.
