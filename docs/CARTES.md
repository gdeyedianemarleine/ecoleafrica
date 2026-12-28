# Cartes d'accès

Menu **Scolarité → Cartes d'accès**. Les anciens badges restent dans Impressions.

## Créer

1. Ouvrez **Cartes**, puis Élèves, Enseignants ou Personnel administratif.
2. Cliquez sur **Créer les cartes manquantes**, pour toute la catégorie, pour une classe ou depuis la fiche d'une personne.

- Une carte à jour n'est jamais recréée. Les listes signalent qui n'a pas de carte et qui n'a pas de photo.
- La carte vaut du 1er août au 31 juillet de l'année scolaire en cours. Si cette année est terminée, ouvrez d'abord la nouvelle.
- Une personne qui a un compte, une fiche enseignant et une fiche de paie n'a qu'une carte. Le rapprochement suit les liens de la fiche de paie, puis le matricule commun au compte et à la fiche enseignant.
- Le code de pointeuse reprend le matricule ZKTime s'il est numérique et sans zéro initial, sinon celui de l'ancienne carte, sinon le premier code libre à partir de 1001.
- La photo d'un élève vient de sa fiche. Celle d'un membre du personnel s'ajoute sur la page de sa carte.
- Une personne connue seulement par son dossier de paie n'apparaît qu'aux responsables de la paie.

## Imprimer

- **Imprimante à cartes** : une page de 85,60 × 53,98 mm par face, recto puis verso.
- **Planche A4** : dix cartes par feuille, repères de coupe, verso inversé.

Imprimez à 100 %, recto verso, en retournant sur le bord long. Faites un essai sur papier ordinaire. Un fichier contient 100 cartes au plus. Le téléphone et l'adresse du verso viennent de **Paramétrage → Configuration**. La couleur de l'école vient des modèles de documents financiers.

Le QR ne contient qu'un jeton tiré au hasard, sans nom ni matricule.

## Carte perdue, remplacée ou annulée

Sur la page de la carte :

- **Déclarer la carte perdue** la bloque aussitôt. Une carte retrouvée ne se rouvre pas.
- **Remplacer la carte** ferme l'ancienne et garde le code de pointeuse.
- **Annuler la carte** demande un motif.
- **Numéro de puce** : cliquez dans la case et passez la carte sur un lecteur USB.

L'historique reste affiché. La carte d'un élève sorti ou d'un salarié marqué « Sorti » est fermée automatiquement. Pour un salarié sans fiche de paie, la désactivation du compte ou de l'appartenance suffit à la refuser au contrôle.

Une pointeuse garde ses propres puces et empreintes : retirez-y aussi la puce perdue et le salarié sorti.

## Contrôler à l'entrée

La direction et les éducateurs ouvrent **Contrôle à l'entrée** sur un téléphone ou une tablette.

- **Caméra** : en https, autorisez-la à la première utilisation. Placez le QR au centre de l'image. L'image n'est pas envoyée au serveur.
- **Navigateurs** : le lecteur intégré sert quand il existe, comme dans Chrome sur Android. Sinon, notamment avec Safari sur iPhone et Firefox, l'application charge son propre lecteur, jsQR 1.4.0 (licence Apache-2.0, `static/vendor/jsQR.js`).
- **Sans caméra** : tapez le numéro de la carte.
- **Lecteur USB** : il doit envoyer « Entrée » après la lecture. Un lecteur resté en clavier américain est reconnu.

Seul un passage accepté est enregistré. Un second passage dans le délai fixé par l'école (2 minutes par défaut) n'est pas compté deux fois.

## API

`GET /api/v1/modules/access-cards/`, lecture seule, avec `?status=`, `?student=` et `?search=`. Le jeton, le code de pointeuse et la puce n'y figurent pas.
