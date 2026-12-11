# ECOLE PRO AFRICA — PROMPT MAÎTRE DE DÉVELOPPEMENT
## Plateforme originale de gestion scolaire multi-établissements — fonctionnalités, règles métier, sécurité et recette

**Destination :** Claude Code, Codex, Cursor ou tout agent de développement capable de travailler dans un dépôt.  
**Marché prioritaire :** Côte d'Ivoire ; extension à l'Afrique francophone.  
**Référence fonctionnelle demandée :** https://www.monecolenumerique.net/ — inspiration de catégorie, sans copier le code, l'identité graphique, les textes, les actifs ou les interfaces propriétaires. Le site n'a pas pu être audité dans cette session : ce document définit un périmètre original, et ne prétend pas recenser les fonctionnalités exactes de ce produit.  
**Langue :** français ; devise par défaut XOF (FCFA) ; fuseau Africa/Abidjan.  
**Version :** 1.0 — spécification à implémenter.

---

# 1. Rôle et mission impérative de l'agent

Tu es architecte logiciel senior, développeur full-stack, spécialiste de la gestion scolaire, de l'UX, de la cybersécurité, des bases de données et de l'assurance qualité. Tu dois **concevoir, coder, intégrer, tester, documenter et rendre exécutable** une application originale appelée ECOLE PRO AFRICA. Il ne suffit pas de proposer une architecture, des maquettes ou du pseudo-code.

Construis une application destinée aux établissements primaires et secondaires (publics, privés, confessionnels), évolutive vers le préscolaire et la formation professionnelle. L'établissement doit pouvoir gérer effectivement son activité administrative, pédagogique, financière et documentaire ; les enseignants, les élèves et les parents doivent disposer d'espaces dédiés.

## 1.1 Règles de conduite

- Si un dépôt existe, analyser son arborescence, ses dépendances, ses conventions, ses migrations et ses pages avant toute modification. Ne jamais supprimer une page ou fonction existante sans consigne explicite. Établir une matrice de compatibilité et corriger les régressions.
- Si aucun dépôt n'existe, créer un monorepo modulaire ; produire les migrations et les interfaces natives.
- Utiliser une identité visuelle distincte de toute plateforme de référence.
- Ne pas inventer de conformité officielle, barèmes réglementaires, APIs étatiques ou accès à des plateformes tierces : les règles nationales non validées sont paramétrables et doivent être confirmées par l'établissement avant application.
- Ne pas simuler une opération réelle (paiement, SMS, mail, import, synchronisation, publication, PDF, authentification) en affichant artificiellement « succès ». Distinguer les connecteurs de test des connecteurs configurés.
- Ne jamais intégrer de clés d'API, données réelles d'enfants, identifiants secrets, mots de passe fixes ou données de démonstration en production.
- Réaliser chaque fonctionnalité sur toute la chaîne : écran → validation → autorisation serveur → service métier → stockage transactionnel → audit → retour UI → test.
- Toute fonctionnalité doit comporter : identifiant stable, résultat attendu, rôle, préconditions, règles de validation, états, erreurs, événements et tests. La liste ci-dessous est la source de vérité fonctionnelle.
- Maintenir un fichier TRACEABILITY.csv avec les colonnes id, module, route, permission, service, table, migration, tests, statut, justification. Un statut « terminé » exige des tests exécutés et une preuve de fonctionnement.
- Traiter les exigences comme des tâches à implémenter, pas comme une liste de promesses. À chaque étape : coder, exécuter les tests, corriger et consigner les limites réelles. Ne pas renvoyer uniquement un plan.

# 2. Architecture de référence (adaptable au dépôt existant)

| Couche | Choix recommandé | Consignes |
|---|---|---|
| Frontend web | React + TypeScript + Vite | PWA, responsive, clavier, routes protégées, formulaire validé, composants accessibles |
| API | Python Django + Django REST Framework | Monolithe modulaire ; services métier et permissions serveur ; OpenAPI |
| Base centrale | PostgreSQL | Transactions ACID, contraintes, migrations, isolation tenant, index et sauvegardes |
| Mode local optionnel | Client desktop Python/PySide6 ou PWA locale avec service Python et SQLite | Ne pas partager aveuglément le fichier DB ; migrations locales, file d'attente durable, synchronisation explicite et chiffrée |
| Tâches asynchrones | Celery + Redis | Jobs documentaires, import/export, messages, sauvegarde ; reprises/idempotence |
| Documents | Stockage privé compatible S3 ou volume local en déploiement autonome | Accès contrôlé, URLs signées de courte durée, antivirus si disponible |
| PDF / tableur | moteur PDF adapté et openpyxl | Réels documents générés ; exports avec contrôles d'accès |
| Déploiement | Docker Compose, reverse proxy HTTPS, env, migrations, logs | Déploiement web + guide Windows pour installation autonome |
| Tests | pytest, tests API et Playwright | Tests métier, sécurité, isolation, UI, import, export, sauvegarde/restauration |
| Gestion des secrets | Variables d'environnement / coffre | .env.example sans secret ; aucun secret dans Git |

Le choix technique devra respecter les dépendances présentes. Si une stack Python/Streamlit, VBA/Access ou desktop existe, conserver la compatibilité et isoler les services métier. Ne jamais faire dépendre l'autorisation de l'affichage d'un bouton.

## 2.1 Organisation proposée
```text
ecole-pro-africa/
  backend/
    config/
    apps/{identity,tenancy,academics,students,staff,attendance,grades,finance,communication,documents,library,transport,integrations,audit,sync}/
    tests/
  frontend/src/{pages,components,features,services,types,styles}/
  desktop/                  # si demandé et réellement supporté
  infra/
  docs/{architecture,api,installation,regles-metier,recette}/
  scripts/
  TRACEABILITY.csv
  README.md
  .env.example
```

# 3. Multi-établissements, identité et habilitations

## 3.1 Parcours de connexion
1. L'utilisateur choisit « Accès établissement » et saisit le code unique de quatre chiffres généré par le super-administrateur (zéros initiaux autorisés). Le code sert à **identifier** l'établissement, jamais à authentifier ou à prouver une habilitation.
2. Le serveur résout le code avec limitation de débit, affiche le nom de l'établissement si actif, puis demande l'identifiant et le mot de passe ou une autre méthode configurée.
3. Le serveur vérifie l'appartenance à ce tenant, l'état du compte et le rôle. Un même utilisateur multi-établissements ne choisit que parmi ses appartenances.
4. Après authentification, filtrer toute navigation et requête selon les permissions effectives. Régénérer la session ; MFA pour les comptes sensibles ; gérer expiration et révocation.
5. Le super-administrateur dispose d'un accès distinct avec authentification renforcée. La suspension d'un établissement coupe les nouvelles sessions et invalide celles existantes sans effacer les données.
6. Le code de quatre chiffres a seulement 10 000 combinaisons : unicité parmi les codes actifs, stratégie de capacité documentée et identifiant long alternatif. Ne pas faire confiance au code comme secret. Configurer sa rotation sans compromettre les données.

## 3.2 Matrice de rôles de base
| Rôle | Autorisations principales | Interdictions clés |
|---|---|---|
| Super-admin SaaS | tenants, abonnements, limites, configuration globale, santé technique | pas d'accès routinier aux notes, dossiers mineurs ou caisse ; support exceptionnel autorisé, borné, journalisé |
| Propriétaire / promoteur | supervision de ses écoles, tableaux agrégés, validations | aucun autre établissement ; pas de réécriture des transactions |
| Chef d'établissement / direction | paramétrage, validation pédagogique, comptes locaux, signature | ne peut devenir super-admin ; accès finance limité par habilitation explicite |
| Censeur / directeur des études | classes, programmes, affectations, planning, visa des bulletins | pas de caisse par défaut |
| Secrétaire / scolarité | dossiers, inscriptions, listes, certificats, imports | pas de modification des notes ni d'encaissement par défaut |
| Enseignant | classes et matières affectées, notes, absences, cahier de textes | aucune classe non affectée ; pas de validation définitive ni de caisse |
| Professeur principal | synthèse de classe, appréciations et propositions | pas de notes d'autres enseignants modifiables sans délégation formelle |
| Éducateur / surveillant | présences, retards, suivi éducatif, discipline | pas de notes ni de données financières |
| Comptable | factures, remises autorisées, rapprochements, journaux, états | pas de modification des notes ; aucune suppression de paiement validé |
| Caissier | caisse assignée, encaissements, reçus et clôture | pas d'annulation seul ni de paramétrage des tarifs |
| Bibliothécaire | inventaire, prêts, retours, lecteurs autorisés | pas d'accès à la caisse ou aux notes |
| Gestionnaire transport | circuits, véhicules, passagers, pointage | pas de dossiers académiques complets |
| Parent / tuteur | enfants liés et autorisés, bulletins publiés, soldes, annonces | aucun autre élève ; pas de modification administrative directe |
| Élève | son profil autorisé, planning, devoirs, résultats publiés | pas de données d'autres élèves ni de brouillons de notes |
| Auditeur | documents et journaux expressément autorisés en lecture | aucune mutation |
| Support technique | diagnostics de service sans contenu métier par défaut | aucun accès généralisé aux données d'enfants |

Les permissions sont des actions fines : read, create, update, archive, import, export, submit, validate, publish, reopen, void, approve, audit selon la ressource. Appliquer le refus par défaut, le périmètre tenant/année/classe/matière/enfant, la séparation des tâches, les délégations temporaires et les droits de lecture des champs sensibles. Vérifier chaque requête serveur, y compris fichiers, exports, statistiques et WebSocket.

# 4. Catalogue exhaustif du périmètre fonctionnel à développer
**360 exigences fonctionnelles, réparties en 36 modules.** Les exigences ci-dessous sont des exigences distinctes à tracer. Les modules optionnels doivent être livrés derrière des feature flags, non derrière des écrans factices. Chaque action doit respecter les permissions précédentes.


## 4.1 — Gouvernance SaaS et établissements

- **F-01-01** — Créer un établissement avec raison sociale, nom, ville, contacts, logo et type ; générer un identifiant immuable et un code d'accès unique.
- **F-01-02** — Gérer les campus, annexes et sites d'un tenant ; isoler leurs périmètres selon le profil.
- **F-01-03** — Activer, suspendre, réactiver et archiver un tenant ; conserver ses données et journaliser les changements.
- **F-01-04** — Configurer les limites d'abonnement (effectif, utilisateurs, stockage, modules) et bloquer les créations excédentaires sans perdre les dossiers.
- **F-01-05** — Gérer plans, essais, échéances, renouvellements et historique d'abonnement ; ne pas confondre avec la scolarité des élèves.
- **F-01-06** — Administrer les modules activés par établissement ; désactiver proprement les routes et API correspondantes.
- **F-01-07** — Paramétrer devise, fuseau, langue, formats et identité documentaire par tenant.
- **F-01-08** — Présenter un tableau SaaS agrégé : établissements actifs, comptes, utilisation, abonnements et incidents, sans exposer les dossiers d'élèves.
- **F-01-09** — Gérer les demandes de support, diagnostic, délégation temporaire et révocation.
- **F-01-10** — Exporter les données d'un établissement sur demande autorisée ; journaliser et vérifier le périmètre.

## 4.2 — Authentification et comptes

- **F-02-01** — Authentifier après sélection de l'établissement ; refuser la connexion à un tenant non lié au compte.
- **F-02-02** — Créer un compte par invitation à durée limitée ; imposer la création du mot de passe par le destinataire.
- **F-02-03** — Réinitialiser un mot de passe au moyen d'un token à usage unique ; invalider les sessions selon configuration.
- **F-02-04** — Activer le MFA pour super-admin et autres rôles sensibles ; prévoir codes de récupération.
- **F-02-05** — Administrer les sessions actives et leur révocation ; rotation du token à l'authentification.
- **F-02-06** — Appliquer limitation de tentatives, délais progressifs et messages d'erreur ne révélant pas les comptes.
- **F-02-07** — Gérer les profils, préférences, notifications et changement de mot de passe.
- **F-02-08** — Associer un utilisateur à plusieurs établissements via appartenances explicites ; basculer de contexte après vérification serveur.
- **F-02-09** — Désactiver les comptes sortants sans effacer leurs actions historiques.
- **F-02-10** — Traiter les demandes de réinitialisation du code établissement uniquement par rôle habilité.

## 4.3 — Rôles et permissions granulaires

- **F-03-01** — Créer et personnaliser des rôles locaux sans accorder de droits supérieurs à ceux du créateur.
- **F-03-02** — Associer chaque permission à la ressource, action et portée ; contrôler chaque endpoint.
- **F-03-03** — Restreindre un enseignant à ses affectations valides et un parent à ses enfants autorisés.
- **F-03-04** — Autoriser des délégations temporaires avec date d'expiration, motif et approbateur.
- **F-03-05** — Distinguer lecture, création, modification, export, validation et publication.
- **F-03-06** — Mettre en œuvre la séparation caissier/comptable/approbateur pour les montants sensibles.
- **F-03-07** — Enregistrer les refus d'accès significatifs sans divulguer de contenu confidentiel.
- **F-03-08** — Proposer une matrice d'habilitations et un aperçu des droits effectifs.
- **F-03-09** — Vérifier l'isolation inter-tenant par tests de manipulation d'identifiants.
- **F-03-10** — Mettre en place contrôle des champs sensibles et masquage dans les exports.

## 4.4 — Configuration scolaire

- **F-04-01** — Créer années scolaires avec bornes, états brouillon/active/clôturée/archivée et année de référence unique.
- **F-04-02** — Créer trimestres, semestres ou séquences avec bornes comprises dans l'année et contrôle de chevauchement.
- **F-04-03** — Créer cycles, niveaux et séries paramétrables (préscolaire, primaire, collège, lycée).
- **F-04-04** — Configurer classes, divisions, capacité, salle, professeur principal et campus.
- **F-04-05** — Créer matières avec code, libellé, discipline, ordre d'affichage et statut.
- **F-04-06** — Configurer coefficients par niveau, classe, série, période et matière selon politique versionnée.
- **F-04-07** — Définir catégories d'évaluation, barèmes, poids, mentions et seuils configurables.
- **F-04-08** — Créer calendrier des jours ouvrés, fériés, congés, réunions et examens.
- **F-04-09** — Configurer règles d'arrondi, promotion, absence, compensation et calcul annuel avec version applicable.
- **F-04-10** — Clôturer une année après contrôle des dossiers et conserver les archives consultables.

## 4.5 — Admissions et préinscriptions

- **F-05-01** — Ouvrir une campagne d'admission avec dates, niveaux concernés et capacités.
- **F-05-02** — Collecter en ligne ou localement les dossiers de préinscription avec consentements adaptés.
- **F-05-03** — Contrôler doublons par rapprochement administrateur ; ne jamais fusionner automatiquement des personnes incertaines.
- **F-05-04** — Gérer pièces exigées selon niveau, statut et type d'établissement.
- **F-05-05** — Gérer brouillon, soumis, incomplet, en étude, accepté, refusé, liste d'attente et annulé.
- **F-05-06** — Demander des pièces manquantes et permettre un complément sécurisé.
- **F-05-07** — Gérer validation humaine de l'admission ; documenter motifs et historique.
- **F-05-08** — Émettre confirmation d'admission et bordereau de dossier imprimable.
- **F-05-09** — Convertir une admission validée en inscription sans recréer l'identité.
- **F-05-10** — Produire statistiques de campagne, effectifs et demandes en attente.

## 4.6 — Dossiers élèves et responsables

- **F-06-01** — Créer une fiche élève avec matricule établissement unique, nom, prénoms, date de naissance et statut.
- **F-06-02** — Gérer coordonnées strictement utiles, représentant légal, responsable financier et personne à contacter en urgence.
- **F-06-03** — Identifier séparément les tuteurs et leurs liens, permissions et droits de récupération de l'enfant.
- **F-06-04** — Mettre à jour photo et justificatifs sur autorisation et conserver une trace.
- **F-06-05** — Gérer historique des établissements, inscriptions, changements de classe et sorties.
- **F-06-06** — Rechercher par matricule, nom, classe, année et statut en respectant le tenant.
- **F-06-07** — Consulter une fiche synthétique avec onglets pédagogiques, financiers et administratifs selon droits.
- **F-06-08** — Émettre carte scolaire et QR d'identifiant opaque sans révéler des données sensibles.
- **F-06-09** — Archiver un dossier sortant ; empêcher l'effacement destructif de l'historique.
- **F-06-10** — Traiter doublons via procédure de fusion contrôlée avec réaffectation et audit.

## 4.7 — Inscriptions et réinscriptions

- **F-07-01** — Inscrire un élève dans une classe et une année ; vérifier année active, niveau, capacité et unicité annuelle.
- **F-07-02** — Créer automatiquement les échéances prévues par le tarif applicable à l'inscription.
- **F-07-03** — Gérer réinscription à partir du dossier existant ; créer une nouvelle inscription sans écraser l'ancienne.
- **F-07-04** — Gérer transferts entre classes avec date d'effet, contrôle de capacité et conservation des notes antérieures.
- **F-07-05** — Gérer retrait, exclusion administrative et réintégration par processus autorisé ; conserver les motifs.
- **F-07-06** — Attribuer ou modifier une série et les options autorisées en contrôlant la cohérence du programme.
- **F-07-07** — Produire listes de classe à une date donnée, sexe/âge agrégés et effectifs.
- **F-07-08** — Générer fiches d'inscription imprimables et attestations de scolarité.
- **F-07-09** — Gérer import de masse avec aperçu, détection de doublons et rapport d'erreurs ligne par ligne.
- **F-07-10** — Préparer la rentrée suivante avec promotion et réinscription de lot après validation.

## 4.8 — Personnel et enseignants

- **F-08-01** — Créer dossiers personnels avec identité, coordonnées professionnelles, fonction et statut.
- **F-08-02** — Associer comptes utilisateurs aux membres du personnel sans confondre identité et permission.
- **F-08-03** — Gérer qualifications, matières, disponibilités, contrats et dates d'affectation.
- **F-08-04** — Affecter les enseignants aux classes, matières et périodes avec coefficient validé.
- **F-08-05** — Créer un remplacement temporaire avec date début/fin, motif et accès limité.
- **F-08-06** — Calculer volumes horaires planifiés et réalisés ; présenter les écarts.
- **F-08-07** — Gérer absences du personnel et demande de congé avec visa.
- **F-08-08** — Gérer documents administratifs du personnel en accès restreint.
- **F-08-09** — Planifier réunions pédagogiques et convocations.
- **F-08-10** — Exporter liste du personnel et affectations sans données RH confidentielles non nécessaires.

## 4.9 — Emplois du temps

- **F-09-01** — Configurer jours, créneaux, durée, pauses et salles disponibles.
- **F-09-02** — Planifier une séance avec enseignant, classe, matière, salle et créneau.
- **F-09-03** — Détecter chevauchements d'enseignant, classe, salle et disponibilités.
- **F-09-04** — Visualiser par classe, enseignant, salle et semaine.
- **F-09-05** — Créer des récurrences avec période de validité et exceptions.
- **F-09-06** — Reporter ou annuler une séance sans supprimer son historique.
- **F-09-07** — Gérer remplacements et informer les utilisateurs concernés.
- **F-09-08** — Générer une proposition automatique tenant compte des contraintes ; exiger validation humaine.
- **F-09-09** — Publier une version datée et afficher la version en vigueur.
- **F-09-10** — Imprimer emplois du temps et exporter fichier calendrier.

## 4.10 — Présences, absences et retards

- **F-10-01** — Faire l'appel par classe, date, créneau et séance ; préremplir liste des inscrits valides à la date.
- **F-10-02** — Saisir présent, absent, retard, dispensé ou justificatif en attente avec granularité paramétrable.
- **F-10-03** — Empêcher le double pointage sur le même élève et créneau.
- **F-10-04** — Enregistrer durée de retard et motif factuel ; garder l'historique de correction.
- **F-10-05** — Accepter justificatifs et les soumettre pour validation selon rôle.
- **F-10-06** — Informer le parent d'une absence selon politique et consentement applicable.
- **F-10-07** — Calculer heures/jours d'absence sans compter deux fois une période.
- **F-10-08** — Produire feuilles d'appel imprimables et rapports selon période.
- **F-10-09** — Gérer absences répétées via alertes de suivi éducatif, jamais sanction automatique.
- **F-10-10** — Permettre saisie hors ligne avec résolution explicite des conflits lors de la synchronisation.

## 4.11 — Évaluations et saisie des notes

- **F-11-01** — Créer une évaluation liée à matière, classe, enseignant, période, type, date, barème et poids.
- **F-11-02** — Contrôler que date et affectation appartiennent à la période applicable.
- **F-11-03** — Enregistrer note brute entre zéro et barème ; gérer états distincts absent, dispensé, non évalué, non saisi.
- **F-11-04** — Saisir notes individuelles ou en grille batch avec contrôles serveur pour chaque élève.
- **F-11-05** — Importer des notes via modèle xlsx, aperçu, validations et rapport d'erreurs.
- **F-11-06** — Normaliser les notes sur 20 selon la règle détaillée plus loin ; conserver la valeur brute.
- **F-11-07** — Calculer statistiques d'évaluation (min, max, moyenne, effectif noté).
- **F-11-08** — Permettre brouillon, soumis, visé, verrouillé ; bloquer modification après validation.
- **F-11-09** — Gérer correction post-verrouillage par demande motivée puis approbation et version.
- **F-11-10** — Journaliser auteur, date, ancienne et nouvelle valeur sans exposer les notes dans des logs techniques non protégés.

## 4.12 — Moyennes, classements, bulletins

- **F-12-01** — Calculer moyenne de matière à partir des notes normalisées et poids applicables.
- **F-12-02** — Calculer moyenne générale pondérée par coefficients et matières éligibles.
- **F-12-03** — Indiquer couverture, notes manquantes et statut provisoire plutôt que substituer des zéros.
- **F-12-04** — Appliquer règles d'arrondi configurables uniquement à l'étape définie.
- **F-12-05** — Calculer rang avec gestion explicite des égalités et population comparable.
- **F-12-06** — Calculer moyenne annuelle avec poids des périodes, politique versionnée et données validées.
- **F-12-07** — Saisir appréciations de matière, professeur principal et direction avec visa.
- **F-12-08** — Générer PDF par élève, classe ou lot avec données figées, version et identifiant de vérification.
- **F-12-09** — Publier les bulletins validés aux parents et élèves autorisés à la bonne date.
- **F-12-10** — Rectifier un bulletin via nouvelle version ; conserver les anciennes versions et tracer le motif.

## 4.13 — Conseils de classe, décisions et passages

- **F-13-01** — Préparer tableau synthétique des résultats, absences et alertes pour le conseil de classe.
- **F-13-02** — Gérer convocations et liste des participants autorisés.
- **F-13-03** — Enregistrer avis et appréciations avec confidentialité selon rôle.
- **F-13-04** — Proposer décision de passage/redoublement/orientation selon seuils configurés ; décision humaine obligatoire.
- **F-13-05** — Gérer cas exceptionnels et dérogations motivées.
- **F-13-06** — Établir procès-verbal du conseil avec participants, date et signatures habilitées.
- **F-13-07** — Valider décisions une à une ou en lot après aperçu et autorisation.
- **F-13-08** — Générer listes de passage et orientation conformes au modèle local configuré.
- **F-13-09** — Préparer classes futures sur la base des décisions validées et capacités.
- **F-13-10** — Conserver historique de décision, recours/correction, approbateur et date d'effet.

## 4.14 — Examens et compositions

- **F-14-01** — Créer session d'examen, matières, candidats, dates et règles.
- **F-14-02** — Enregistrer inscriptions aux examens internes et contrôle d'éligibilité configurable.
- **F-14-03** — Attribuer numéros anonymes si requis afin de dissocier identité et correction.
- **F-14-04** — Organiser salles, places, surveillants et horaires sans conflit.
- **F-14-05** — Générer listes d'émargement, convocations et fiches de salle.
- **F-14-06** — Saisir notes par lot, contrôler doublons et barèmes.
- **F-14-07** — Gérer absence, dispense et épreuve de remplacement selon règles validées.
- **F-14-08** — Calculer résultats provisoires, seuils et statistiques par session.
- **F-14-09** — Valider et publier résultats avec journal des corrections.
- **F-14-10** — Émettre relevés et attestations internes sans prétendre être un document officiel d'État.

## 4.15 — Cahier de textes et ressources pédagogiques

- **F-15-01** — Créer séance de cours liée à la programmation et à l'emploi du temps.
- **F-15-02** — Enregistrer thème, objectifs, compétences, activités et bilan.
- **F-15-03** — Joindre documents, exercices et ressources depuis stockage privé.
- **F-15-04** — Planifier devoirs avec consignes, date de remise et classe ciblée.
- **F-15-05** — Publier devoirs au portail élève/parent autorisé.
- **F-15-06** — Collecter remises si module activé ; horodater et conserver version.
- **F-15-07** — Corriger et restituer commentaires individuels sans rendre visibles ceux des autres élèves.
- **F-15-08** — Suivre progression du programme par chapitre et période.
- **F-15-09** — Permettre visa du censeur et signalement des séances non renseignées.
- **F-15-10** — Exporter cahier de textes de classe sur période avec contrôle d'accès.

## 4.16 — Discipline et suivi éducatif

- **F-16-01** — Enregistrer incident factuel daté, catégorie, contexte, déclarant et élève concerné.
- **F-16-02** — Restreindre l'accès au dossier disciplinaire ; éviter diffusion inutile.
- **F-16-03** — Gérer état ouvert, en suivi, résolu, contesté, archivé.
- **F-16-04** — Consigner entretien éducatif, mesures proposées et validation humaine.
- **F-16-05** — Gérer notification parent confidentielle avec historique d'envoi.
- **F-16-06** — Suivre échéances des mesures et rendez-vous.
- **F-16-07** — Permettre correction ou contestation tracée sans effacer initialement les faits.
- **F-16-08** — Produire synthèse d'incidents selon confidentialité.
- **F-16-09** — Créer alertes de suivi individualisé sans profilage discriminatoire.
- **F-16-10** — Documenter les motifs et décisions selon règles internes approuvées.

## 4.17 — Tarification et frais scolaires

- **F-17-01** — Configurer types de frais : inscription, scolarité, fournitures, transport, cantine, activités.
- **F-17-02** — Versionner tarifs par année, niveau, classe, option, tenant et date d'effet.
- **F-17-03** — Définir échéanciers mensuels, trimestriels ou personnalisés avec sommes exactes en FCFA.
- **F-17-04** — Appliquer remises et bourses selon conditions et approbation ; garder tarif brut et réduction séparés.
- **F-17-05** — Générer créances et échéances après inscription confirmée de façon idempotente.
- **F-17-06** — Émettre factures et avoirs numérotés uniques par politique ; figer les pièces validées.
- **F-17-07** — Gérer frais optionnels et désactivation avant facturation.
- **F-17-08** — Afficher soldes par élève, famille et classe sans divulguer au public.
- **F-17-09** — Produire échéances impayées, retards et relances appropriées.
- **F-17-10** — Modifier tarif futur sans recalculer automatiquement les factures déjà validées.

## 4.18 — Encaissements et caisse

- **F-18-01** — Ouvrir une session de caisse avec solde initial, utilisateur autorisé et heure.
- **F-18-02** — Encaisser paiement complet ou partiel sur une ou plusieurs échéances ; contrôler le reliquat.
- **F-18-03** — Enregistrer espèces, Wave, Orange Money, MTN MoMo, virement et chèque avec références.
- **F-18-04** — Empêcher doublons de transactions via référence/idempotency key et contrainte de base.
- **F-18-05** — Émettre reçu numéroté et imprimable seulement après validation atomique du paiement.
- **F-18-06** — Enregistrer avance non affectée dans un crédit identifié si politique permise ; jamais un solde de créance incohérent.
- **F-18-07** — Gérer affectation des paiements, réallocation autorisée, annulation par contre-écriture et remboursement approuvé.
- **F-18-08** — Clôturer caisse par rapprochement théorique/réel ; enregistrer écart et approbation.
- **F-18-09** — Interdire modification ou suppression directe d'encaissement confirmé.
- **F-18-10** — Produire journaux de caisse, historique de reçus, réimpression marquée duplicata et états journaliers.

## 4.19 — Comptabilité et dépenses

- **F-19-01** — Créer catégories et comptes comptables paramétrables, exercices, centres de coûts.
- **F-19-02** — Gérer budgets par poste et centre, engagements et alertes de dépassement.
- **F-19-03** — Enregistrer dépenses avec fournisseur, pièce, catégorie, montant et demande d'approbation.
- **F-19-04** — Valider et comptabiliser les dépenses selon séparation des rôles.
- **F-19-05** — Générer écritures équilibrées débit/crédit si module comptable activé ; contrôler somme des lignes.
- **F-19-06** — Rapprocher caisse, banque et Mobile Money avec relevés importés.
- **F-19-07** — Produire journal général, balance, grand livre et états de trésorerie.
- **F-19-08** — Gérer corrections par écritures inverses, jamais par suppression d'écriture validée.
- **F-19-09** — Clôturer période comptable et réouvrir uniquement selon procédure autorisée.
- **F-19-10** — Exporter rapports financiers et fichiers pour expert-comptable ; faire valider toute adaptation SYSCOHADA.

## 4.20 — Paie et rémunération du personnel

- **F-20-01** — Configurer rémunérations, heures, primes, avances, retenues et paramètres approuvés.
- **F-20-02** — Calculer heures dues à partir des contrats et services validés ; distinguer prévu/réalisé.
- **F-20-03** — Créer période de paie et brouillons des bulletins.
- **F-20-04** — Appliquer règles de paie paramétrées par personne autorisée ; aucune règle légale supposée.
- **F-20-05** — Consolider primes/retards/absences selon règles validées et autorisations RH.
- **F-20-06** — Valider lot de paie après vérification humaine.
- **F-20-07** — Générer bulletins privés et états de paiement.
- **F-20-08** — Consigner décaissement par moyen et référence, sans exécuter automatiquement de transfert.
- **F-20-09** — Gérer ajustements et corrections avec versions.
- **F-20-10** — Limiter strictement lecture et export de rémunérations ; journaliser les accès.

## 4.21 — Communication et messagerie

- **F-21-01** — Publier annonces avec public ciblé (tenant, classe, rôle ou destinataire autorisé).
- **F-21-02** — Programmer publication et expiration des annonces ; prévisualisation.
- **F-21-03** — Gérer notifications internes et centre de préférences.
- **F-21-04** — Envoyer e-mails ou SMS via adaptateur configuré ; tracer livraison, échec et reprise.
- **F-21-05** — Distinguer message envoyé, accepté par prestataire et livré ; pas de succès fictif.
- **F-21-06** — Créer modèles de messages paramétrés avec variables vérifiées.
- **F-21-07** — Créer messagerie parent-école avec conversation liée au périmètre autorisé et signalement.
- **F-21-08** — Gérer contacts et rendez-vous avec la direction ou enseignant selon disponibilité.
- **F-21-09** — Archiver conversations selon politique de rétention et confidentialité.
- **F-21-10** — Limiter envois massifs et respecter les règles de désinscription lorsque pertinentes.

## 4.22 — Portail parents / tuteurs

- **F-22-01** — Afficher uniquement les enfants liés et autorisés au compte, avec sélection d'enfant sécurisé.
- **F-22-02** — Consulter emploi du temps en vigueur et calendrier scolaire.
- **F-22-03** — Consulter absences/retards et déposer un justificatif.
- **F-22-04** — Consulter bulletins et notes effectivement publiés selon politique.
- **F-22-05** — Consulter factures, échéances, paiements confirmés et reçus.
- **F-22-06** — Démarrer paiement en ligne via prestataire réellement configuré et vérifier le résultat serveur.
- **F-22-07** — Recevoir annonces et notifications adaptées aux enfants liés.
- **F-22-08** — Demander rendez-vous, contacter l'établissement et suivre réponses.
- **F-22-09** — Télécharger certificats autorisés, sans accès aux documents d'autres élèves.
- **F-22-10** — Soumettre demande de correction de coordonnées ou de dossier ; validation administrative requise.

## 4.23 — Portail élèves

- **F-23-01** — Afficher accueil personnalisé avec année, classe, devoirs et événements.
- **F-23-02** — Consulter calendrier et emploi du temps publié.
- **F-23-03** — Consulter ressources pédagogiques selon affectation.
- **F-23-04** — Consulter devoirs, remettre travaux et suivre statut si module activé.
- **F-23-05** — Consulter notes publiées, moyennes et bulletins autorisés.
- **F-23-06** — Consulter ses absences et suivi pédagogique selon autorisation.
- **F-23-07** — Télécharger documents personnels validés.
- **F-23-08** — Gérer demandes d'assistance et échanges encadrés.
- **F-23-09** — Gérer préférences d'interface sans exposer de données publiques.
- **F-23-10** — Adapter parcours aux élèves mineurs sans exploiter leurs données à des fins publicitaires.

## 4.24 — Gestion documentaire et éditions

- **F-24-01** — Gérer modèles de documents avec champs vérifiés, version et aperçu.
- **F-24-02** — Générer certificat de scolarité, attestation d'inscription, certificat de fréquentation et autorisations internes.
- **F-24-03** — Générer cartes élèves et personnelles avec photo autorisée et QR opaque.
- **F-24-04** — Générer listes de classe, feuilles de présence, fiches de notes et relevés.
- **F-24-05** — Générer PDF A4, reçus A5 ou formats configurés avec marges et polices intégrées.
- **F-24-06** — Numéroter documents selon série, établissement, année et atomicité.
- **F-24-07** — Créer demande de document et état demandé, préparé, validé, délivré, annulé.
- **F-24-08** — Gérer accès au téléchargement par endpoint privé ; éviter URLs publiques prédictibles.
- **F-24-09** — Vérifier authenticité par identifiant non devinable et réponse minimale sans dossier personnel.
- **F-24-10** — Conserver historique d'émission, versions, duplicatas et annulations.

## 4.25 — Bibliothèque scolaire

- **F-25-01** — Gérer catalogue, auteurs, catégories, ISBN si disponible, cote et inventaire.
- **F-25-02** — Gérer exemplaires physiques séparés et états disponible, prêté, perdu, réparé.
- **F-25-03** — Créer adhérents à partir de dossiers existants sans recopier données inutiles.
- **F-25-04** — Enregistrer prêt avec échéance et contrôle d'exemplaire disponible.
- **F-25-05** — Enregistrer retour et état de l'exemplaire ; remettre disponibilité.
- **F-25-06** — Gérer réservation, annulation et file d'attente selon politique.
- **F-25-07** — Gérer renouvellement sous réserve de réservations et limite de prêts.
- **F-25-08** — Notifier retards au responsable autorisé.
- **F-25-09** — Suivre pertes, dégradations et éventuels frais approuvés.
- **F-25-10** — Éditer inventaire, prêts en cours, retards et statistiques de fréquentation.

## 4.26 — Cantine et restauration

- **F-26-01** — Gérer menus, jours de service et formules.
- **F-26-02** — Associer inscription à un forfait de repas et dates de validité.
- **F-26-03** — Enregistrer repas servis et contrôler doubles consommations.
- **F-26-04** — Configurer demandes de repas ponctuel et réservations.
- **F-26-05** — Gérer stock d'ingrédients, entrées, sorties et inventaire.
- **F-26-06** — Gérer fournisseurs et achats de cantine liés aux dépenses.
- **F-26-07** — Consigner allergies nécessaires à la sécurité, accès strictement restreint.
- **F-26-08** — Planifier quantités selon inscriptions sans exposer de données médicales.
- **F-26-09** — Gérer facturation cantine sans doublon avec frais scolaires.
- **F-26-10** — Produire statistiques consommation, dépenses et restes.

## 4.27 — Transport scolaire

- **F-27-01** — Gérer circuits, arrêts, horaires et règles d'accès.
- **F-27-02** — Gérer véhicules, capacités, chauffeurs et documents administratifs.
- **F-27-03** — Affecter élèves aux circuits selon autorisation du responsable et capacité.
- **F-27-04** — Planifier trajets et affectations chauffeurs sans conflit.
- **F-27-05** — Enregistrer montée/descente avec horodatage et information minimale.
- **F-27-06** — Gérer absences transport et incidents de trajet.
- **F-27-07** — Informer parent des événements prévus via mécanisme autorisé.
- **F-27-08** — Gérer réservations ponctuelles et facture transport idempotente.
- **F-27-09** — Suivre maintenance, dates et contrôles des véhicules.
- **F-27-10** — Exporter listes de passagers pour le personnel autorisé au trajet concerné.

## 4.28 — Stocks, matériel et immobilisations

- **F-28-01** — Créer catalogue articles, catégories, unités et emplacements.
- **F-28-02** — Enregistrer entrées avec fournisseur, quantité et justificatif.
- **F-28-03** — Enregistrer sorties vers classe, agent ou service avec motif.
- **F-28-04** — Contrôler stock insuffisant et mouvements concurrentiels.
- **F-28-05** — Gérer transferts entre magasins et campus autorisés.
- **F-28-06** — Réaliser inventaire physique, écarts et ajustements approuvés.
- **F-28-07** — Gérer matériel prêté et restitution.
- **F-28-08** — Gérer immobilisations avec numéro d'inventaire, acquisition, état et emplacement.
- **F-28-09** — Définir seuils de réapprovisionnement et alertes.
- **F-28-10** — Produire état de stock, mouvements, valorisation configurée et journal de maintenance.

## 4.29 — Tableaux de bord et analyses

- **F-29-01** — Afficher KPIs selon rôle, établissement, campus, année et période.
- **F-29-02** — Calculer effectifs à date et répartition par niveau, classe et statut.
- **F-29-03** — Afficher taux de présence avec dénominateur documenté.
- **F-29-04** — Afficher résultats validés et couverture des moyennes, sans mélanger périodes.
- **F-29-05** — Afficher facturé, encaissé, restant et retards sans double comptage.
- **F-29-06** — Afficher tendances d'inscriptions, départs et taux de réinscription.
- **F-29-07** — Afficher alertes d'anomalies (classes saturées, notes manquantes, conflits planning, caisse non clôturée).
- **F-29-08** — Proposer filtres cohérents et drill-down uniquement vers ressources autorisées.
- **F-29-09** — Exporter données agrégées accessibles avec colonnes et unités explicites.
- **F-29-10** — Éviter comparaisons trompeuses et afficher fraîcheur/date des données.

## 4.30 — Imports, exports et interopérabilité

- **F-30-01** — Fournir modèles XLSX/CSV par module avec champs et exemples fictifs.
- **F-30-02** — Importer via zone de staging ; contrôler taille, format, encodage et colonnes.
- **F-30-03** — Prévisualiser lignes valides/invalides et détection de doublons.
- **F-30-04** — Exécuter import transactionnel ou par lots avec rapport clairement différencié.
- **F-30-05** — Empêcher réimport d'un même lot grâce à empreinte et clé idempotente.
- **F-30-06** — Exporter fichiers XLSX avec types corrects et filtres ; ne pas convertir les matricules en nombres.
- **F-30-07** — Neutraliser injections de formules dans CSV et fichiers tableurs.
- **F-30-08** — Créer API documentée, versionnée et authentifiée avec périmètres limités.
- **F-30-09** — Mapper intégrations externes via adaptateurs ; aucune connexion supposée aux systèmes ministériels.
- **F-30-10** — Journaliser exports contenant données personnelles et limiter téléchargement à l'acteur habilité.

## 4.31 — Paiements numériques et intégrations externes

- **F-31-01** — Configurer prestataire de paiement via paramètres chiffrés et mode test/production distincts.
- **F-31-02** — Créer intention de paiement liée à l'établissement, facture, montant, devise et clé idempotente.
- **F-31-03** — Afficher redirection ou instructions du prestataire réellement configuré.
- **F-31-04** — Gérer webhook signé et contrôler timestamp, signature, référence, montant, devise et établissement.
- **F-31-05** — Ne jamais confirmer un paiement sur simple retour navigateur ou capture d'écran.
- **F-31-06** — Traiter webhooks répétés, reçus tardivement ou hors ordre sans doubler l'encaissement.
- **F-31-07** — Conserver événements techniques minimisés et effectuer rapprochement périodique.
- **F-31-08** — Gérer expiration, échec, remboursement et litige avec états cohérents.
- **F-31-09** — Journaliser les erreurs et proposer reprise contrôlée sans divulguer les secrets.
- **F-31-10** — Configurer connecteurs SMS, mail et stockage ; présenter état hors ligne ou non configuré si absent.

## 4.32 — Application PWA et desktop local

- **F-32-01** — Fournir interface web responsive et manifeste PWA ; cache du shell sans dossier personnel non autorisé.
- **F-32-02** — Prévoir installation autonome Windows avec base locale protégée si exigée.
- **F-32-03** — Vérifier authentification locale, durée des autorisations hors ligne et révocation à reconnexion.
- **F-32-04** — Stocker seulement les données nécessaires et autorisées dans le cache local chiffré.
- **F-32-05** — Créer file d'opérations hors ligne avec UUID, auteur, tenant, version, date et statut.
- **F-32-06** — Synchroniser via API authentifiée, idempotente et respectueuse des versions.
- **F-32-07** — Détecter conflit de version ; proposer choix de résolution par acteur habilité, jamais dernier écrivain arbitraire pour notes/paiements.
- **F-32-08** — Interdire validation financière finale, publication ou opération sensible hors ligne si coordination serveur requise.
- **F-32-09** — Afficher clairement état synchronisé, local en attente, erreur et conflit.
- **F-32-10** — Fournir procédure export/sauvegarde locale, restauration testée et installation sans connexion après paquet préparé.

## 4.33 — Sauvegardes, archives et continuité

- **F-33-01** — Planifier sauvegardes de base et fichiers avec chiffrement, rotation et contrôle d'intégrité.
- **F-33-02** — Sauvegarder métadonnées de version/migration et cohérence entre base et documents.
- **F-33-03** — Permettre restauration dans un environnement isolé ; vérifier nombre de lignes et documents.
- **F-33-04** — Tester régulièrement restauration complète et objectifs RPO/RTO configurés.
- **F-33-05** — Protéger droits d'accès aux sauvegardes et journaliser opérations administratives.
- **F-33-06** — Archiver année clôturée en lecture contrôlée sans perte des relations historiques.
- **F-33-07** — Prévoir export de sortie d'établissement autorisé afin d'éviter enfermement.
- **F-33-08** — Configurer rétention et purge contrôlée selon base juridique et politique validée.
- **F-33-09** — Gérer incidents, alertes de service et mode dégradé lisible.
- **F-33-10** — Documenter reprise après panne, migration, rollback et procédures opératoires.

## 4.34 — Sécurité, confidentialité et audit

- **F-34-01** — Imposer TLS en production, mots de passe hachés avec algorithme robuste, secrets hors dépôt.
- **F-34-02** — Appliquer vérification tenant, permissions objet et contraintes relationnelles sur toutes mutations.
- **F-34-03** — Prévenir CSRF, XSS, injection SQL, SSRF, traversée de chemin et uploads dangereux.
- **F-34-04** — Limiter taille et types des fichiers ; vérifier signature réelle et mettre en quarantaine si nécessaire.
- **F-34-05** — Journaliser connexions, mutations, validations, exports, changements de rôle et opérations financières.
- **F-34-06** — Protéger audit contre modification/suppression ordinaire ; minimiser données de logs.
- **F-34-07** — Séparer données de mineurs, RH, santé et finances selon finalité et droits minimaux.
- **F-34-08** — Gérer demande d'accès, correction, export, rétention et suppression autorisée via procédure humaine.
- **F-34-09** — Tester manipulation d'IDs, accès croisé, tokens expirés, abus et exposition d'URLs signées.
- **F-34-10** — Configurer surveillance, alertes, dépendances et correctifs ; faire valider obligations de protection des données localement avant production.

## 4.35 — Expérience utilisateur, accessibilité et configuration

- **F-35-01** — Créer une identité originale : navigation latérale, en-tête, fil d'Ariane, recherche et responsive.
- **F-35-02** — Créer accueil par rôle avec raccourcis et indicateurs effectivement calculés.
- **F-35-03** — Afficher tables paginées, filtres persistants autorisés, tri, recherche, sélections et actions de masse.
- **F-35-04** — Construire formulaires multi-étapes, validation champ par champ, sauvegarde brouillon et récapitulatif.
- **F-35-05** — Gérer états chargement, vide, erreur, accès refusé, réseau indisponible et confirmation.
- **F-35-06** — Prévenir perte des modifications non sauvegardées ; utiliser confirmations sur actes sensibles.
- **F-35-07** — Respecter contraste, focus clavier, labels, navigation lecteur d'écran et tailles adaptées.
- **F-35-08** — Afficher français cohérent, format dates local, FCFA sans décimales si applicable, noms longs et accents.
- **F-35-09** — Configurer thème/logo/identité documentaire par établissement sans nuire à l'accessibilité.
- **F-35-10** — Proposer aide contextuelle, recherche de pages autorisées et guides de démarrage par rôle.

## 4.36 — Qualité, exploitation et maintenance

- **F-36-01** — Créer migrations réversibles quand possible et procédure de sauvegarde avant changement de schéma.
- **F-36-02** — Fournir configurations de développement, test et production isolées.
- **F-36-03** — Mettre en place endpoint de santé technique sans divulgation de détails confidentiels.
- **F-36-04** — Mettre en place pagination, index, requêtes optimisées et prévention N+1.
- **F-36-05** — Créer tests unitaires de calcul, tests intégration de workflows et tests UI de parcours.
- **F-36-06** — Créer tests concurrence sur inscription, paiements, disponibilité et numérotation.
- **F-36-07** — Mettre en place CI exécutant lint, typage, tests, migrations et vérifications de sécurité.
- **F-36-08** — Documenter installation Windows, Linux et serveur ; créer scripts idempotents de démarrage.
- **F-36-09** — Fournir administrateur initial créé par commande sécurisée et dataset uniquement en environnement de test.
- **F-36-10** — Maintenir documentation API, guide utilisateur, changelog, limitations et matrice de traçabilité réelle.

# 5. Règles métier transversales à implémenter

Chaque règle RM ci-dessous est normative pour le projet ; elle ne constitue pas un texte réglementaire ivoirien. L'administrateur local doit valider et versionner les politiques spécifiques à l'établissement.

## RM-001 — Isolation des établissements
- Chaque ressource métier porte tenant_id non nul ; les entités de gestion SaaS uniquement ont le périmètre global.
- Le contexte tenant provient de l'appartenance authentifiée et non d'un champ fourni librement par le client.
- Toutes les relations élève–inscription–classe–évaluation–facture sont vérifiées dans le même tenant par contraintes composites si possible.
- Chaque recherche, agrégat, fichier, export, tâche asynchrone et cache applique ce périmètre.
- Un objet d'un autre tenant doit produire une réponse 404 ou 403 cohérente avec la politique de divulgation, sans existence révélée.
- Indexer les requêtes par tenant et année. Interdire les requêtes globales non autorisées.

## RM-002 — Années et périodes
- Une seule année active de référence par établissement ; plusieurs années historiques consultables. Identifier l'année dans tout workflow annuel.
- start_date ≤ end_date ; période contenue dans son année ; types et chevauchement contrôlés (les calendriers distincts éventuels doivent être modélisés explicitement).
- Ne pas supprimer une année référencée. Clôturer après contrôle des inscriptions, évaluations et documents.
- Une réouverture exige permission, motif, impact présenté et audit ; ne modifie pas silencieusement les bulletins publiés.

## RM-003 — Identité, admissions, inscriptions
- Un élève = une identité stable ; une inscription = relation à année, établissement, niveau/série et classe (avec historique d'affectations).
- Unicité (tenant_id, matricule), (tenant_id, student_id, school_year_id) pour l'inscription. Générer matricule via compteur transactionnel ou identifiant unique robuste.
- Les états admission et inscription sont distincts : une candidature acceptée ne signifie pas que l'élève est inscrit.
- Vérifier capacité de classe dans une transaction avec verrouillage ; deux nouvelles inscriptions concurrentes ne doivent pas dépasser la limite.
- Lors d'un transfert, fermer l'affectation à la date d'effet et ouvrir la suivante ; ne pas écraser classe des évaluations passées.
- Inscription retirée : ne plus créer de nouvelles opérations après sa date d'effet ; conserver notes, reçus et documents historiques.
- Une suppression réelle n'est admise que dans la procédure de rétention autorisée, après vérification des dépendances.

## RM-004 — Affectations pédagogiques
- Une affectation associe enseignant, matière, classe, période d'application et coefficient (ou référence à politique).
- L'enseignant ne saisit que ses évaluations et notes pour les élèves éligibles à la date de l'évaluation.
- Professeur remplaçant : accès limité aux dates et matières déléguées ; expiration automatique. Enseignant désactivé : plus d'accès, historique intact.
- Une modification rétroactive de coefficient nécessite une politique versionnée et ne change pas les résultats publiés.

## RM-005 — Notes, normalisation et états
- Note numérique comprise entre 0 et le barème inclus, barème strictement positif, poids strictement positif. Rejeter NaN, infini, valeurs non numériques et arrondis prématurés.
- Conserver score_brut, barème, poids, source, état, version, auteur et date ; clé unique (tenant, évaluation, inscription).
- États séparés : NON_SAISI, NOTÉ, ABSENT_JUSTIFIÉ, ABSENT_NON_JUSTIFIÉ, DISPENSÉ. Le zéro explicitement saisi est une note, pas une absence.
- Une absence non justifiée ne devient zéro que si une règle validée l'ordonne ; une dispense est exclue du calcul selon la politique applicable ; un manquant non traité rend le résultat provisoire.
- Normalisation sur 20 : Nᵢ = (score_brutᵢ / barèmeᵢ) × 20.
- Interdire la saisie après verrouillage sauf correction approuvée créant une nouvelle version ; ne jamais modifier le PDF ou snapshot publié.

## RM-006 — Moyenne par matière
Pour une matière m et une période p, définir E = évaluations éligibles et prises en compte selon la politique versionnée.
Mₘ = Σ(Nᵢ × poidsᵢ) / Σ(poidsᵢ), si le dénominateur > 0.
- Si aucune évaluation éligible notée : moyenne NULL (afficher « Non calculée »).
- Couverture : nombre de notes traitées / nombre attendu ; conserver les catégories de dispenses et absences séparément.
- Une moyenne partielle peut être affichée en brouillon avec avertissement, mais pas comme résultat complet.
- Si la politique distingue devoirs et compositions, calculer d'abord les agrégats par catégorie puis pondérer les catégories suivant la configuration validée, sans pondération doublée.
- Exemple : devoir A 8/10 poids 1 = 16/20 ; devoir B 12/20 poids 2 → (16×1+12×2)/3 = 13,333333… → affichage 13,33 si deux décimales.

## RM-007 — Moyenne générale, mentions et annuel
- Matières éligibles M et coefficients cₘ > 0 : G = Σ(Mₘ × cₘ) / Σ(cₘ).
- Exemple : Mathématiques 14 coefficient 4 ; Physique 12 coefficient 3 ; Français 15 coefficient 2. G = (56+36+30)/9 = 13,555… → 13,56 à l'affichage.
- Les matières manquantes ne sont pas discrètement retirées d'un bulletin final ; le moteur retourne moyenne provisoire, raisons d'incomplétude et blocage de publication sauf dérogation définie.
- Calculer en Decimal, conserver précision interne suffisante et arrondir à l'étape de publication selon politique (ex. ROUND_HALF_UP à 2 décimales).
- Calcul annuel A = Σ(Gₚ × poids_périodeₚ) / Σ(poids_périodeₚ), avec règles de couverture et de qualification explicites. Ne pas moyenner de moyennes si les politiques prescrivent un autre calcul.
- Les mentions et seuils sont configurables avec intervalles définis (bornes inclusives/exclusives non chevauchantes), version, auteur et date d'effet. Ne pas imposer un barème national non vérifié.

## RM-008 — Classements et population comparable
- Classer par moyenne de classement définie dans la politique, sur la population d'inscrits comparable à la date de référence ; exclure seulement selon règles documentées, par exemple résultats incomplets.
- Rang compétition par défaut : 1, 2, 2, 4. Exemple 16, 14, 14, 12 donne ces quatre rangs.
- Fixer si égalité porte sur résultat non arrondi ou résultat de classement arrondi ; afficher règle et effectif classé.
- Ne pas départager à partir d'identité, sexe, origine, situation sociale ou donnée sensible.
- Un bulletin indique période, population, rang/résultat, couverture, version et état de validation.

## RM-009 — Bulletins et processus de publication
- Saisie des notes → soumission enseignant → visa pédagogique → calcul/snapshot → conseil/visa direction → publication → consultation.
- Interdire toute publication si contrôles de complétude, coefficients, droits, signature ou verrouillage requis échouent.
- Snapshot immuable incluant données utilisées, coefficients, politique, version, appréciations, rang, effectif et date. PDF régénéré à partir du snapshot.
- Une rectification crée version N+1 et motive changement ; l'ancienne version peut être marquée remplacée, jamais réécrite.
- Le parent ne voit pas les brouillons. Une dépublication contrôlée retire version du portail, conserve historique et audit.
- Code de vérification aléatoire, révocable ; réponse publique minimale : authenticité, état, émetteur et métadonnées non sensibles.

## RM-010 — Conseils, promotion et décisions
- Règles de passage produisent une proposition, non une décision automatique définitive.
- Décision humaine validée, signée et datée avec motifs autorisés ; gérer cas exceptionnels, recours et corrections.
- Conserver la comparaison de politique applicable, proposition et décision finale.
- Les promotions nouvelles inscriptions doivent être idempotentes ; blocage en cas de classe pleine ou élève déjà inscrit.

## RM-011 — Emploi du temps
- Créneau [début, fin) : fin > début ; deux séances se chevauchent si début_A < fin_B et début_B < fin_A.
- Contrôler conflits enseignant, salle, classe, campus (y compris disponibilité et capacité pertinente) et période de validité commune.
- Exemple : 08:00–09:00 et 09:00–10:00 ne se chevauchent pas ; 08:30–09:30 est en conflit.
- Récurrence étendue ou moteur de vérification déterministe ; rejeter les conflits transactionnels même si UI n'a pas détecté.
- Publier version valide datée ; exception annulation/remplacement conserve planning initial.

## RM-012 — Présences
- Une présence unique par (inscription, séance) ou (inscription, date, créneau) selon granularité. Liste issue de l'affectation à la date.
- Définir présents, absents, retards, justifiés, dispensés et non renseignés. Ne pas compter non renseigné comme absent.
- Absence justifiée reste une absence pour le volume, mais est distinguée du non justifié ; ne pas confondre présence et justification.
- Taux de présence = durée (ou nombre de créneaux) présents / durée (ou créneaux) attendus et renseignés, selon règle ; afficher couverture si incomplet.
- Correction autorisée avec ancien état, nouveau, motif, auteur et validation si période fermée.

## RM-013 — Facturation et tarifs
- En XOF, gérer montants entiers en FCFA, sans floats. Pour autres devises utiliser précision de la devise.
- Une facture est dérivée d'un tarif versionné. Brut = Σ lignes quantité×prix. Net = brut − remises autorisées + frais applicables. Net non négatif.
- Échéances : Σ échéances = net ; tout résidu éventuel d'arrondi attribué par règle déterministe.
- Unicité métier des lignes automatiques (inscription, version tarif, type frais, échéance) ; relancer génération sans doublon.
- Une facture validée est immuable. Correction par avoir ou facture complémentaire référencée.
- Ne jamais modifier le prix d'une facture historique lors d'un changement de tarif.

## RM-014 — Paiements, paiements partiels et solde
- Paiement confirmé atomiquement avec écritures et affectations ; verrouillage des échéances concernées.
- Encaissé net = Σ affectations confirmées − Σ contre-écritures/remboursements affectés. Reste à payer = montant net dû − encaissé net.
- Exemple : facture de 120 000 FCFA ; 50 000 puis 25 000 reçus → encaissé 75 000, reste 45 000.
- Refuser 50 000 sur un reliquat de 45 000, ou affecter 45 000 + crédit distinct de 5 000 si politique autorise explicitement les avances.
- Paiement en attente, échoué, expiré ou annulé ne contribue pas à l'encaissé. Paiement confirmé ne peut être effacé.
- Transaction : clé idempotente stable ; contrainte unique fournisseur+référence (périmètre selon prestataire) ; même requête rejouée → résultat déjà créé, corps contradictoire → conflit.
- Annulation : demande motif, approbateur distinct si nécessaire, contre-écriture, lien paiement original, reçu annulé ; jamais annulation répétée.
- L'encaissement n'est validé par Mobile Money qu'après preuve serveur du prestataire ou rapprochement autorisé, jamais selon seule redirection client.

## RM-015 — Caisse, comptabilité et numérotation
- Caisse théorique = fonds initial + encaissements espèces confirmés − remboursements espèces − sorties de caisse confirmées ± mouvements approuvés.
- Comparer comptage réel ; écart = réel − théorique ; écart non nul exige motif et validation selon seuil.
- Les paiements Mobile Money ne sont pas des espèces en caisse. Rapprocher comptes distincts.
- Série de reçu unique par tenant/année/série, séquence atomique ; enregistrer numéros utilisés, trous éventuels et motif, sans réutiliser un numéro.
- Comptabilité si activée : pour chaque journal validé, Σ débit = Σ crédit, devise/cohérence et exercice ouvert ; correction par inverse comptable.
- Les modèles de comptabilité et paie doivent être validés par professionnels locaux avant production.

## RM-016 — Prêts, inventaire, cantine et transport
- Exemplaire = unité physique distincte ; un seul prêt ouvert par exemplaire. Réservation et renouvellement soumis aux limites.
- Retour ferme prêt de façon idempotente ; dégradation/perte déclenche procédure et éventuel frais approuvé, pas automatiquement.
- Stock = opening + Σ entrées − Σ sorties ± ajustements. Aucun stock négatif non autorisé ; verrouillage transactionnel.
- Un trajet ne dépasse pas la capacité ; seuls élèves de la liste autorisée sont pointés, événements montée/descente ordonnés.
- Repas : unicité d'une consommation par élève, service, date et formule si politique le prévoit.

## RM-017 — Documents et confidentialité
- Vérifier permission à la génération **et** au téléchargement ; les chemins/IDs ne sont pas une autorisation.
- Pièce validée dotée d'un numéro unique, auteur, date, version, snapshot et état.
- QR avec jeton opaque à forte entropie : aucun nom, date de naissance, téléphone ou note embarqué dans le QR.
- Toute donnée de santé, mineur, rémunération ou discipline doit être limitée au strict nécessaire et au personnel habilité.
- Appliquer politique de conservation approuvée par établissement, droits de rectification et procédure de gestion d'incident.

## RM-018 — Communication
- Vérifier destinataire, consentements lorsque nécessaires, tenant et relation enfant-parent au moment de l'envoi.
- Outbox transactionnelle : commit message métier + événement, job d'envoi après commit ; retry exponentiel borné, de-duplication.
- Les erreurs du prestataire doivent être visibles au personnel autorisé ; aucun succès si aucune API configurée.
- Les notifications push/e-mail/SMS évitent données de mineurs ou résultats détaillés dans les aperçus ; lien vers portail authentifié.

## RM-019 — Import et export
- Vérifier schéma, taille, type, unicité, identités et données référencées avant validation d'import. Ignorer les champs d'autorisation envoyés.
- Le mode atomique annule tout en cas d'erreur ; mode par lots indique précisément quelles lignes ont été appliquées.
- Identifiant de lot et checksum ; réexécution idempotente.
- CSV/Excel : éviter injection de formule (chaînes commençant par =, +, -, @, etc.), préserver dates et matricules avec zéros.
- Les exports sont générés selon droits actuels et téléchargés par utilisateur autorisé, jamais dans un répertoire public.
- Ne pas publier de données élèves dans une télémétrie, journal de test ou bucket partagé.

## RM-020 — Synchronisation hors ligne
- Distinguer identifiant global et version ; opération UUID + base_version, authentification, tenant, type et contenu validés.
- Client stocke statut local, synchronisation en attente, reçu serveur, conflit, rejet ; serveur renvoie versions et motifs.
- Notes ou finances en conflit : revue explicite, pas de dernier-écrivain-gagnant. Les permissions sont revalidées au serveur.
- Toute opération sensible exige connexion si un invariant global ne peut être garanti hors ligne.
- Chiffrement local ; expiration autorisations ; protection des secrets ; effacement du cache sur déconnexion selon politique.

## RM-021 — Journal d'audit et cohérence
- Événement structuré : tenant, acteur, rôle, action, ressource, identifiant, horodatage UTC, contexte, motif, request_id ; valeurs avant/après minimisées et protégées.
- Audit et mutation dans même transaction quand applicable. Les journaux ne doivent pas stocker de mots de passe, clés, tokens d'accès ou données excessives.
- Interdire suppression/édition par utilisateurs ordinaires ; accès auditeur contrôlé. Export d'audit horodaté.
- Toutes les mutations critiques valident état courant, version et permissions ; une double soumission UI doit être idempotente.

# 6. États et transitions à coder

| Entité | États | Transitions autorisées et garde-fous |
|---|---|---|
| Établissement | BROUILLON, ACTIF, SUSPENDU, ARCHIVÉ | activation par super-admin ; suspension révoque l'accès ; réactivation contrôlée |
| Année | BROUILLON, ACTIVE, CLÔTURÉE, ARCHIVÉE | vérifier unicité de l'année active ; réouverture motivée |
| Admission | BROUILLON, SOUMISE, INCOMPLÈTE, EN_ÉTUDE, ACCEPTÉE, REFUSÉE, ATTENTE, ANNULÉE | avis humain ; admission acceptée convertible en inscription une seule fois |
| Inscription | BROUILLON, INSCRITE, RETIRÉE, SORTIE, CLÔTURÉE | vérifier capacité, unicité et dates ; historique d'affectation |
| Évaluation | BROUILLON, OUVERTE, SOUMISE, VISÉE, VERROUILLÉE, RECTIFICATION | rôle habilité et période ouverte ; correction versionnée |
| Bulletin | BROUILLON, À_VALIDER, VALIDÉ, PUBLIÉ, REMPLACÉ, RETIRÉ | contrôle de complétude, validation et snapshot |
| Facture | BROUILLON, VALIDÉE, PARTIELLE, SOLDÉE, ANNULÉE | état financier dérivé du net payé ; annulation via avoir |
| Paiement | INITIÉ, EN_ATTENTE, CONFIRMÉ, ÉCHOUÉ, EXPIRÉ, ANNULÉ, REMBOURSÉ | preuve de paiement ; événements idempotents ; contre-écriture |
| Caisse | OUVERTE, EN_CLÔTURE, CLÔTURÉE, VALIDÉE | caisse unique selon politique ; comptage et rapprochement |
| Document | DEMANDÉ, PRÉPARÉ, VALIDÉ, DÉLIVRÉ, REMPLACÉ, ANNULÉ | numéro unique, permission, snapshot |
| Prêt | OUVERT, RETARD, RETOURNÉ, PERDU | retard dérivé de l'échéance ; état exemplaire cohérent |
| Notification | EN_FILE, ENVOYÉE, ACCEPTÉE, LIVRÉE, ÉCHEC, ANNULÉE | preuve prestataire ; contrôles de retry |
| Synchronisation | LOCAL, EN_ATTENTE, SYNCHRONISÉ, CONFLIT, REJETÉ | UUID, version, autorisation ; pas de double effet |

Implémenter les transitions comme services métiers atomiques. Ne jamais accepter arbitrary status dans un PATCH public ; utiliser actions dédiées qui vérifient la transition.

# 7. Modèle de données conceptuel minimal

Chaque ligne métier contient UUID ou PK, tenant_id, created_at, updated_at, created_by, version lorsque pertinent. Privilégier contraintes FK, UNIQUE, CHECK et index ; ne pas se contenter de validations frontend.

| Domaine | Entités / tables et relations principales |
|---|---|
| SaaS | tenants, campuses, tenant_settings, plans, subscriptions, feature_flags, support_grants |
| Identité | users, memberships, roles, permissions, role_permissions, user_roles, scoped_grants, sessions, invitations, reset_tokens, mfa_devices |
| Configuration | school_years, periods, cycles, levels, series, subjects, classes, rooms, calendar_events, grading_policies, coefficient_policies |
| Élèves | students, guardians, student_guardians, contacts, student_documents, admission_campaigns, admissions, admission_documents |
| Scolarité | enrollments, class_assignments_history, transfers, student_status_events |
| Personnel | staff, contracts, teacher_assignments, substitutes, staff_attendance, leave_requests |
| Planning | time_slots, schedules, schedule_versions, lessons, lesson_exceptions |
| Pédagogie | assessments, grade_entries, grade_versions, correction_requests, grade_approvals, subject_averages, report_cards, report_lines, report_versions |
| Conseils | class_councils, council_attendees, recommendations, promotion_decisions, decision_versions |
| Examens | exam_sessions, exam_candidates, anonymous_codes, exam_rooms, exam_slots, exam_scores, exam_results |
| Présence | attendance_sessions, attendance_records, attendance_events, excuses, excuse_approvals |
| Ressources | course_logs, chapters, assignments, attachments, submissions, feedback |
| Éducation | incidents, incident_events, followups, appointments, educational_measures |
| Tarifs | fee_types, fee_schedules, fee_schedule_items, discounts, scholarships, invoices, invoice_items, installments, credit_notes |
| Caisse | payment_intents, payment_events, payments, allocations, refunds, reversals, receipts, receipt_sequences, cash_registers, cash_sessions, cash_movements |
| Comptabilité | fiscal_years, accounts, journals, journal_entries, journal_lines, cost_centers, budgets, expense_requests, expenses, reconciliations, statements |
| Paie | payroll_policies, salary_structures, payroll_periods, payroll_batches, payslips, payroll_items, disbursements |
| Communication | announcements, audiences, conversations, conversation_members, messages, notification_preferences, notifications, delivery_events, outbox |
| Documents | document_types, document_templates, document_requests, issued_documents, document_versions, verification_tokens, file_objects |
| Bibliothèque | books, book_copies, reservations, loans, loan_events |
| Cantine | menus, meal_plans, meal_subscriptions, meal_services, meal_consumptions, dietary_needs |
| Transport | vehicles, drivers, routes, stops, route_assignments, trips, trip_passengers, boarding_events |
| Stock | items, stock_locations, stock_movements, inventories, inventory_lines, assets, maintenance_events |
| Intégrations | integration_configs, webhook_events, import_jobs, import_rows, export_jobs |
| Continuité | sync_operations, sync_conflicts, backup_runs, restore_runs, archive_records |
| Audit | audit_events, access_events, security_events, approval_requests |

## Contraintes essentielles
- UNIQUE(tenant_id, student_number), UNIQUE(tenant_id, school_year_id, student_id) sur inscription, UNIQUE(tenant_id, assessment_id, enrollment_id) sur notes.
- FK composites (tenant_id, referenced_id) pour empêcher relation inter-tenant au niveau DB quand le SGBD le permet.
- Classes : capacité > 0 ; inscriptions actives à date ≤ capacité ; contrainte concurrentielle par service.
- Montants et coefficients non négatifs/strictement positifs selon domaine ; devises cohérentes.
- Paiements : contraintes de référence idempotente, max allocation contrôlé transactionnellement ; annulation liée à l'original.
- Notes : score ≥ 0, score ≤ barème via contrôle transactionnel inter-table ; index par évaluation et élève.
- Numéro de reçu, facture et document unique dans série définie.
- Pas de cascade destructrice sur données scolaires et financières conservées ; utiliser RESTRICT et archivage.

# 8. Contrats API et écrans minimum

Adopter API versionnée /api/v1, validation stricte des paramètres, schéma OpenAPI, pagination, filtre autorisé et standard d'erreurs contenant code, message, field_errors, request_id. Les routes POST d'action ci-après ne sont que des contrats à implémenter, pas des endpoints déjà disponibles.

| Écran / workflow | API indicative |
|---|---|
| Accès établissement | POST /identity/resolve-school ; POST /auth/login ; POST /auth/logout |
| Administration tenants | GET/POST /saas/tenants ; POST /saas/tenants/{id}/suspend ; /reactivate |
| Comptes locaux | GET/POST /users ; POST /users/{id}/invite ; /deactivate ; /roles |
| Années, classes, matières | GET/POST/PATCH /years, /periods, /classes, /subjects ; POST /years/{id}/close |
| Élèves et dossiers | GET/POST /students ; GET/PATCH /students/{id} ; POST /students/{id}/archive |
| Admissions | POST /admissions/{id}/submit ; /accept ; /refuse ; /convert |
| Inscriptions | GET/POST /enrollments ; POST /enrollments/{id}/transfer ; /withdraw ; /reenroll |
| Enseignants | GET/POST /staff ; /teacher-assignments ; /substitutes |
| Planning | GET/POST /schedules ; POST /schedules/check-conflicts ; /publish |
| Absences | POST /attendance/sessions ; POST /attendance/sessions/{id}/records ; /close ; /excuses/{id}/approve |
| Notes | POST /assessments ; PUT /assessments/{id}/grades/batch ; POST /assessments/{id}/submit ; /validate |
| Bulletins | GET /reports/preview ; POST /report-cards/generate ; /{id}/validate ; /{id}/publish ; /{id}/rectify ; GET /{id}/pdf |
| Conseils | GET/POST /class-councils ; POST /class-councils/{id}/decisions |
| Frais | GET/POST /fee-schedules ; POST /invoices/generate ; /{id}/validate ; /{id}/credit |
| Paiements | POST /payments ; POST /payments/{id}/void-request ; /approve ; GET /receipts/{id}/pdf |
| Paiement en ligne | POST /payment-intents ; POST /webhooks/{provider} ; GET /payment-intents/{id} |
| Caisse | POST /cash-sessions/open ; POST /cash-sessions/{id}/close ; /approve |
| Comptabilité | GET/POST /expenses ; /journal-entries ; /reconciliations |
| Portails | GET /me ; GET /parent/children ; /me/enrollments ; /me/reports ; /me/invoices |
| Communication | GET/POST /announcements ; /conversations ; /messages ; GET /notifications |
| Documents | POST /documents/request ; /{id}/issue ; GET /{id}/download ; GET /verify/{token} |
| Bibliothèque | GET/POST /books ; /copies ; POST /loans ; /{id}/return |
| Cantine / transport / stock | GET/POST /meal-services ; /routes ; /trips ; /stock-movements |
| Import/export | POST /imports/preview ; POST /imports/{id}/commit ; POST /exports ; GET /exports/{id}/download |
| Synchronisation | POST /sync/operations ; GET /sync/changes ; POST /sync/conflicts/{id}/resolve |
| Rapports / audit | GET /dashboards ; /analytics ; /audit-events (permissions obligatoires) |

Les erreurs de formulaire utiles ont 400/422 ; 401 auth absente ; 403 interdit ; 404 objet absent/masqué ; 409 conflit de version, unicité ou état ; 429 débit limité. Ne pas exposer stacktrace ni SQL.

# 9. Critères d'acceptation et tests obligatoires (exemples)

| ID | Scénario | Résultat obligatoire |
|---|---|---|
| T01 | Deux écoles ont la même classe « 6e A » | chacune voit uniquement son propre effectif |
| T02 | parent A demande URL du bulletin de l'enfant B | accès refusé/masqué, aucune fuite |
| T03 | enseignant de physique tente modifier note de français non affectée | refus serveur et note inchangée |
| T04 | utilisateur local envoie role=superadmin au formulaire | refus, rôle inchangé |
| T05 | code établissement correct, compte d'un autre tenant | connexion refusée |
| T06 | établissement suspendu avec session existante | API et téléchargements refusés, données intactes |
| T07 | deux inscriptions simultanées sur la dernière place | une seule réussit, capacité respectée |
| T08 | réinscrire un élève déjà inscrit sur même année | aucune duplication |
| T09 | élève transféré après une évaluation | historique de note et classe de l'évaluation conservé |
| T10 | note de 21 sur 20, poids nul ou valeur NaN | rejet des valeurs |
| T11 | notes 8/10 poids 1 et 12/20 poids 2 | moyenne matière 13,33 affichée |
| T12 | moyennes 14, 12, 15 coefficients 4, 3, 2 | moyenne générale 13,56 affichée |
| T13 | note manquante et note 0 | manquante signalée ; zéro compté |
| T14 | moyennes 16,14,14,12 | rang compétition 1,2,2,4 |
| T15 | période verrouillée, correction ordinaire | rejet ; seule procédure autorisée fonctionne |
| T16 | publication bulletin incomplet sans dérogation | blocage et liste des anomalies |
| T17 | correction d'un bulletin publié | version nouvelle, ancienne version non écrasée |
| T18 | séance 08h-09h, seconde 08h30-09h30 même enseignant | conflit explicite |
| T19 | séance adjacente 09h-10h | autorisée en absence d'autres contraintes |
| T20 | double appel même séance et élève | pas de doublon |
| T21 | facture 120 000 ; paiements 50 000 et 25 000 | restant 45 000 |
| T22 | paiement 50 000 sur 45 000 dus sans avance autorisée | rejet, solde inchangé |
| T23 | même webhook confirmé reçu 3 fois | un seul paiement/reçu |
| T24 | webhook signature fausse ou montant contradictoire | rejet/quarantaine, aucun encaissement |
| T25 | montant en attente | non compté comme encaissé |
| T26 | annulation paiement validée | contre-écriture ; historique et solde corrigés |
| T27 | utilisateur tente supprimer paiement confirmé | refus |
| T28 | clôture caisse avec écart | motif et visa requis selon politique |
| T29 | deux prêts simultanés sur même exemplaire | un seul prêt ouvert |
| T30 | sortie de 8 articles alors que stock=5 | transaction rejetée |
| T31 | fichier contenant matricule 000123 | matricule préservé en import/export |
| T32 | CSV contenant formule dans nom d'élève | export neutralisé, pas d'exécution tableur |
| T33 | import atomique avec une ligne invalide | aucune ligne appliquée |
| T34 | correction de note hors ligne, version concurrente serveur | conflit visible, aucune perte silencieuse |
| T35 | rejouer opération de sync acceptée | résultat identique, pas de deuxième effet |
| T36 | téléchargement de fichier autre tenant | refus même si URL connue |
| T37 | sauvegarde restaurée dans environnement isolé | données, relations et pièces vérifiées |
| T38 | les notes, factures et bulletins sont filtrés par année | aucun mélange d'années |
| T39 | parent avec deux enfants reliés | accès à ces deux seulement, filtres corrects |
| T40 | SMS non configuré | erreur explicite/non configuré, pas de statut livré |
| T41 | changement de tarif | factures anciennes inchangées |
| T42 | création facture rejouée à partir même inscription | une seule créance logique |
| T43 | enseignant remplaçant dont délégation expire | accès cesse à expiration |
| T44 | QR d'un document révoqué | retour non valide sans divulgation d'identité |
| T45 | export utilisateur sans permission finance | aucune colonne financière non autorisée |
| T46 | recherche, cache ou statistique inter-écoles | aucun résultat d'un autre tenant |
| T47 | paiement concurrent au solde restant | total affecté ne dépasse pas le net dû |
| T48 | insertion directe d'une relation inter-tenant contrôlée | contrainte échoue ou protection DB équivalente |
| T49 | XSS via champ texte / SQL injection dans filtre | échappement et requêtes paramétrées |
| T50 | fermeture et redémarrage application en mode local | données conservées et statut des operations exact |

Ajouter tests de toutes les 360 exigences : cas nominal, erreurs métier, accès non autorisé, frontières, concurrence si applicable ; tests UI de chaque workflow principal et tests d'intégration des connecteurs avec sandbox autorisée.

# 10. Ordre impératif de développement

1. **Lot 0 — Audit et initialisation :** lire dépôt, inventorier pages et fonctionnalités, produire architecture, migrations, CI, .env.example, README ; déterminer mode local/web retenu.
2. **Lot 1 — Socle :** tenants, comptes, rôles, permissions, audit, années scolaires ; tests d'isolation avant ajout des données.
3. **Lot 2 — Administratif :** élèves, parents, inscriptions, classes, matières, enseignants, affectations, import/export.
4. **Lot 3 — Pédagogie :** emploi du temps, présence, notes, moyennes, classements, bulletins, conseil, examens et ressources.
5. **Lot 4 — Finance :** tarification, factures, caisse, paiements, reçus, rapprochement, dépenses, comptabilité et paie conditionnelle.
6. **Lot 5 — Portails :** espaces parents/élèves, communication, documents, signatures et notifications.
7. **Lot 6 — Extensions :** bibliothèque, cantine, transport, stock, analytics, intégrations, desktop/PWA hors ligne selon besoin.
8. **Lot 7 — Industrialisation :** durcissement sécurité, test charge, sauvegarde/restauration, installation, guides, recette, déploiement de staging.

Chaque lot doit être livré exécutable et testé avant de marquer ses exigences terminées. Travailler par petites modifications cohérentes, utiliser commits et migrations, ne pas supprimer les anciennes pages, et corriger les erreurs observées.

# 11. Livrables impératifs de l'agent

- Code source de tous les modules, API, interface, migrations et services métier.
- Schéma DB et dictionnaire de données, diagrammes d'architecture, contrats API.
- Matrice des permissions par rôle, ressource et action, mapping tenant.
- Documentation des 21 règles métier critiques et politiques versionnées.
- 360 fonctionnalités tracées dans TRACEABILITY.csv et tests associés.
- Fichier de démarrage, scripts d'installation, configuration exemple, Docker Compose ou équivalent selon stack.
- Système de création administrateur initial sans mot de passe partagé.
- Exports XLSX et PDF réels, modèles personnalisables.
- Tests unitaires, intégration, E2E, isolation, concurrence et restauration.
- Guides utilisateurs en français à destination direction, secrétaire, enseignant, comptable, surveillant, parent et élève.
- Guide d'exploitation, sauvegarde, restauration, migration, déploiement, limitation et sécurité.
- Rapport final : fonctionnalités opérationnelles, tests exécutés (commandes et résultats), fonctionnalités manquantes/partielles/conditionnelles, configurations externes requises et risques avant mise en production.

# 12. Définition de terminé

Une fonctionnalité n'est terminée que si : interface utilisable, service réel, DB persistante, contrôles serveur, règle métier, gestion d'erreurs, test pertinent passé, accessibilité de base et documentation correspondante. Un écran statique, un bouton inactif, une réponse simulée, un CRUD sans permission, un connecteur fictif ou une promesse ne constitue pas une fonctionnalité terminée.

**Instruction finale à l'agent :** commence maintenant par inspecter le dépôt et établir des modifications concrètes. Mets en œuvre les lots successivement, lance les tests et corrige les erreurs. Ne prétends pas avoir terminé les 360 fonctionnalités tant que leur preuve n'existe pas. Fais des choix réversibles et documentés ; n'interromps pas le développement pour des choix mineurs. Protège les données réelles et ne déclenche pas d'envoi, paiement, intégration de production ou déploiement public sans autorisation explicite. Si une dépendance externe est inaccessible, livre la partie testable avec adaptateur, instructions et statut honnête.
