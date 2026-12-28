# Obligations de l'école

Quatre suivis internes. Rien n'est transmis à l'État et aucun document produit n'est un formulaire officiel.

| Suivi | Page | Qui y accède |
| --- | --- | --- |
| Subvention de l'État | `/modules/comptabilite/subvention/` | Direction, comptable, économe. Pas la caisse |
| Autorisations et agréments | `/modules/autorisations/` | Direction. Le registre des personnes demande aussi le droit « personnel » |
| Inscriptions aux examens nationaux | `/modules/examens/inscriptions/` | Direction, secrétariat, scolarité, directeur des études |
| Échéances officielles | `/modules/echeances/` | Mêmes comptes que les inscriptions |

Les droits détaillés (créer, modifier, supprimer, imprimer, exporter) s'appliquent partout.

## Subvention des élèves affectés

1. Saisir le montant annuel par niveau, avec la référence du texte. Aucun montant n'est proposé.
2. Préparer un état : période, date de présence, part du montant annuel (tiers, moitié…).
3. Vérifier la liste. Un élève se retire avec un motif.
4. Arrêter l'état : la liste et les montants sont figés, même si un tarif change ensuite.
5. Enregistrer les mandats, puis les versements reçus, avec date et référence.

- **Écart** : attendu moins reçu. Un état en préparation ou annulé ne compte pas dans l'attendu.
- **Jamais deux fois** : les parts réclamées pour un élève ne dépassent pas l'année entière. Un état complémentaire reprend donc seulement les élèves oubliés.
- **Présence** : l'application ne connaît pas la date de sortie d'un élève. Un élève sorti de l'effectif figure donc dans la liste, retiré d'avance, à reprendre s'il était présent. L'absence à l'appel de ce jour, un dossier créé après la date, un matricule manquant ou un renoncement sont signalés.
- **Année antérieure** : un montant global se reporte d'après le document papier, sans liste d'élèves.
- **Comptabilité** : le total reçu s'affiche à part dans « Versements et dépenses » et dans la liste « Versements de l'État ». Il n'entre ni dans les recettes des familles, ni dans le solde, ni dans la caisse. Un versement de l'État ne doit donc pas être saisi aussi comme paiement d'élève ou entrée de caisse.
- Une opération erronée s'annule avec un motif et reste visible.

## Autorisations

Les pièces (PDF, PNG, JPEG, 3 Mo) sont chiffrées en base avec la clé des documents de paie, `PAYROLL_ENCRYPTION_KEYS`. Après un renouvellement, archiver l'ancienne autorisation pour arrêter son alerte. Le délai de rappel (60 jours au départ) est un réglage de l'application.

## Examens nationaux

Les candidats viennent des classes : CM2, 3ème, terminale, dernière année de CAP, BEP, BT ou BP. La dernière année d'une filière est celle que l'école y a saisie ; sans filière, seuls le CAP et le BT ont une durée connue (trois ans).

L'état découle des preuves : à faire, inscrit en ligne, droit payé, reçu vérifié, validé. Changer un reçu annule sa vérification. Le droit versé au Trésor est saisi par l'école et ne compte pas dans ses recettes. Les frais que l'école encaisse restent au guichet de la comptabilité.

## Échéances

L'école saisit l'intitulé, la date et la référence de la circulaire. L'application ne propose aucune date. Une échéance « Inscriptions aux examens » proche rend plus urgent le point sur les inscriptions inachevées.

## À confirmer par l'école

Montants de la subvention, droits d'examen de l'année, personnes devant détenir une autorisation d'enseigner, durée du BEP et du BP.
