# Séances à rattraper et préinscription par les familles

## Séances prévues, faites, à rattraper

Menu « Cours et planning » : « Séances et rattrapages » et « Jours fériés et congés ».

| État | Règle |
|---|---|
| Prévue | Cours de l'emploi du temps, hors jours sans cours saisis par l'école |
| Faite | Le cahier de textes contient une séance de la classe et de la matière ce jour-là |
| Assurée par un autre professeur | Même règle, avec un autre auteur. Non créditée au professeur absent |
| Aujourd'hui | Cours du jour sans saisie. Jamais compté comme non fait avant le lendemain |
| Non faite | Aucune saisie. Cela peut être un simple oubli de saisie |
| À rattraper | Non faite, sans rattrapage validé ni dispense de la direction |

- Un cours compte à partir de son ajout. « Début du suivi » permet d'indiquer une date antérieure.
- Un horaire modifié ou supprimé est conservé pour les dates passées (`PastLesson`).
- Le professeur ne voit que ses cours. Il transmet un motif et déclare un rattrapage. La direction décide, jamais sur ses propres cours.
- Le pointage est affiché à titre d'information, sans conclusion.
- « Heures du mois » ne calcule aucune retenue. Une personne habilitée peut proposer les heures à la paie : elles arrivent à valider dans `MonthlyVariable`. Une valeur saisie ou validée n'est jamais remplacée.

## Préinscription en ligne par les familles

La direction active la page dans « Inscriptions », « Préinscriptions des familles » : dates, année, niveaux, pièces, message. Elle partage ensuite le lien ou le code QR.

1. La famille remplit `/preinscription/<jeton>/`, donne son accord et reçoit un numéro de suivi.
2. L'école accepte, demande un complément ou refuse. Aucun message n'est envoyé automatiquement.
3. La famille suit sa demande sur `/preinscription/suivi/` avec le numéro et son téléphone. La page n'affiche ni le nom de l'enfant ni le téléphone.
4. « Inscrire l'élève » ouvre la fiche d'inscription préremplie. Seul cet enregistrement crée l'élève et, si besoin, sa classe.

La demande ne remplace pas l'inscription officielle de la DESPS. La page l'indique.

### Protection

- Champ piège, délai minimal de 3 secondes, formulaire signé valable 6 heures, protection CSRF.
- Limites : 20 demandes par heure et par connexion, 5 par téléphone et par année, 500 par jour et par école. Suivi : 15 essais par quart d'heure.
- La limite par connexion utilise le cache de l'application, propre à chaque instance sur Vercel. Les limites par téléphone et par école sont lues en base.
- Un doublon exact est refusé par une contrainte en base. Même nom et même naissance avec un autre téléphone : signalé à l'école.
- Pièces facultatives : PDF, JPEG ou PNG, 2 Mo chacune, contenu contrôlé. Elles sont chiffrées en base avec la clé de la paie et servies en téléchargement. Aucun antivirus n'est branché.
- Une demande refusée peut être effacée : données et pièces supprimées, seul le numéro reste.

## Points « À traiter »

Rattrapages à valider, motifs à examiner, séances à renseigner ou à rattraper (4 semaines, seulement si le cahier de textes sert), demandes à examiner, élèves acceptés à inscrire.

## À confirmer

- Dates officielles des congés et jours fériés : à saisir par l'école.
- Durée de conservation des demandes et formalités auprès de l'ARTCI pour les données de mineurs.
- Texte de l'accord, à faire relire par l'école.
- Règles de l'école sur le paiement des heures rattrapées.

## Déploiement

Migration `school_modules/0041_seances_preinscriptions` : sept tables ajoutées, aucune donnée modifiée. Aucune nouvelle variable d'environnement.
