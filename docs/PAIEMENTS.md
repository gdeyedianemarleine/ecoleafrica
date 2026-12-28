# Paiements et comptabilité

## Ce que l'audit a trouvé

| Constat | Correction |
|---|---|
| `droit_examen_paye` diminuait le dû sans recette, caisse ni reçu, et se modifiait sans droit financier | Lecture seule. Affiché comme « ancien relevé », déduit une fois, jamais compté en recette |
| Un reçu par facture réglée | Un versement, un reçu, plusieurs lignes |
| Un règlement en espèces ne créait aucun mouvement de caisse, un remboursement non plus | Entrée et sortie automatiques dans la caisse ouverte de l'agent |
| Réductions et versements directs non déduits à la facturation : dû réclamé deux fois | Déduits du tarif de l'année |
| Une facture sans tarif suivait l'élève dans l'année suivante | Année enregistrée sur la facture (`ac_session`) |
| CEPE, CAP, BEP, BT et BP absents ; échéances impossibles à saisir | Droits d'examen et échéancier |
| `enrollment_calculate_fees` proposait un barème inventé | Tarif publié par l'école, sinon zéro |

Non modifié : `AdmissionStudent.paid` est une simple case du dossier d'admission. Sans fiche élève, elle ne
donne ni reçu ni recette. `Enrollment.fees_paid` et `is_paid` sont conservés mais n'alimentent aucun total.
Les anciennes factures émises avant ces déductions ne sont pas recalculées.

## Guichet

« Encaisser » (`/modules/frais/paiements/?student=…`) s'ouvre depuis le dossier de l'élève, l'inscription, la
réinscription et les examens. La page regroupe le dû par nature et répartit le montant : factures par échéance, puis frais
à facturer. L'agent peut changer chaque ligne. Les frais non facturés sont émis avec l'encaissement.

- Montants en francs entiers. Une échéance reçoit le reliquat de division, la somme reste exacte.
- Un formulaire envoyé deux fois donne un seul reçu.
- Référence obligatoire, sauf en espèces.
- Exercice clôturé : aucun encaissement.
- Sans caisse ouverte, le versement est enregistré et reste à rattacher depuis le tableau comptable.
- Remboursement intégral seulement, réservé à la direction.

## Droits d'examen

Menu Comptabilité, « Droits d'examen ». L'école saisit chaque montant : aucun n'est proposé. Pour le BEPC et le BAC, un
droit indiqué dans le tarif de la classe prime. Classes retenues : CM2, 3ème, terminales, et dernière année des formations
professionnelles d'après la durée de la filière. Durée inconnue : aucun candidat n'est proposé.

## Tableau comptable

Recettes par nature, par jour ou par mois ; attendu, encaissé, reste et taux par classe ; échéances à venir ; comparaison
entre versements en espèces et mouvements de caisse. Export Excel. Un versement remboursé sort des recettes à sa date
d'origine ; le total des remboursements de la période est affiché à part.

## Paiement en ligne

Prestataire retenu : **CinetPay**. Présent en Côte d'Ivoire, il couvre Orange Money, MTN MoMo, Moov Money et Wave, signe
chaque notification par un HMAC de son contenu et fournit une API de vérification. PayDunya convient aussi, mais sa
notification porte une empreinte fixe de la clé principale, qui ne protège pas le contenu du message.

Configuration, par la direction de chaque école : Comptabilité, Paiements en ligne, « Régler le compte ». Saisir `site_id`,
clé API et clé secrète, puis activer. Les clés sont chiffrées (`payroll/crypto.py`) et jamais réaffichées. Changer
`PAYROLL_ENCRYPTION_KEYS` sans garder l'ancienne clé oblige à les ressaisir. Sans clé, le bouton n'existe pas.

1. Le parent choisit un montant, multiple de 5 FCFA. La demande est enregistrée « en attente ».
2. CinetPay appelle `/modules/paiements/cinetpay/notification/`. La signature `x-token` est contrôlée.
3. Le serveur demande l'état à `/v2/payment/check`. Seuls `ACCEPTED`, le bon montant et XOF créent le versement et le reçu.
4. Une facture déjà soldée ou un exercice clôturé donne « À vérifier » : la comptabilité affecte l'argent ensuite.

Une notification répétée ne crée rien de plus. Les frais réels se saisissent depuis le relevé CinetPay et deviennent une
dépense. L'application ne déclenche aucun décaissement : un remboursement se fait dans l'espace CinetPay.

## À confirmer

- Les pages officielles CinetPay n'ont été lues qu'à travers un moteur de recherche. **Aucun appel réel n'a été fait** :
  les tests utilisent des réponses factices. Faire un paiement réel de faible montant avant l'ouverture aux familles.
- Vérifier avec CinetPay que le compte utilise bien l'API v2 (`apikey`, `site_id`) et que Wave y est activé.
- Taux de commission : non codé, les sources publiques divergent.

## API

Sous `/api/v1/modules/` : `student-dues/<élève>/`, `exam-fees/<examen>/`, `accounting/`, `online-payments/`. Lecture seule.
