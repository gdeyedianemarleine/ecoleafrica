-- Nouveau projet dédié. Créer d'abord le rôle de connexion ecoleafrica_app.
-- Le schéma reste en dehors de la liste des schémas exposés par la Data API.
BEGIN;
CREATE SCHEMA IF NOT EXISTS ecoleafrica;
REVOKE ALL ON SCHEMA ecoleafrica FROM PUBLIC, anon, authenticated;
GRANT USAGE, CREATE ON SCHEMA ecoleafrica TO ecoleafrica_app;
COMMIT;
