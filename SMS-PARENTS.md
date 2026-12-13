# École Africa · Alertes des familles

## Mise en service sur Vercel

Dans **Settings → Environment Variables**, ajouter ces valeurs pour la production uniquement puis redéployer. Les secrets restent dans le coffre Vercel. Ne pas les placer dans le dépôt, dans un formulaire scolaire ou dans la conversation.

| Variable | Valeur attendue |
| --- | --- |
| TWILIO_ACCOUNT_SID | Identifiant du compte Twilio commençant par AC |
| TWILIO_AUTH_TOKEN | Jeton confidentiel du même compte |
| TWILIO_MESSAGING_SERVICE_SID | Service de messagerie Twilio commençant par MG, avec expéditeur autorisé |
| TWILIO_FROM_NUMBER | Alternative au service MG, numéro Twilio SMS au format international |
| CRON_SECRET | Secret aléatoire indépendant de Twilio, au moins 32 caractères, pour la reprise quotidienne Vercel |

Si les deux expéditeurs sont configurés, le service MG est utilisé. Vérifier dans Twilio les autorisations géographiques, les règles locales d’expéditeur et le solde. Un compte d’essai peut limiter les destinataires aux numéros vérifiés. Les envois sont facturés par Twilio.

## Utilisation

1. La direction ouvre **Accès des parents** et vérifie le lien parent-enfant. Pour un nouveau compte, transmettre le lien d’activation en privé afin que le parent définisse son mot de passe.
2. Sous chaque accès actif, ouvrir **SMS**, saisir le mobile, vérifier le numéro et recueillir l’accord du parent avant activation. Répéter pour chaque enfant. Les mobiles ivoiriens à dix chiffres commençant par 01, 05 ou 07 sont convertis au format +225. Pour les autres pays, utiliser le format international avec +.
3. Le parent ouvre **/modules/parents/connexion/** et renseigne le code de l’établissement, le matricule et son mot de passe personnel. En cas de mot de passe identique pour deux responsables, utiliser la connexion classique et modifier le mot de passe.
4. Les versements directs et paiements de factures confirmés, les absences à l’appel quotidien et les décisions enregistrées dans **Annuaire → Dossier élève → Sanctions** déclenchent une alerte. Le résumé mensuel des heures d’absence ne redéclenche aucun SMS. Chaque parent activé reçoit une alerte distincte. Les détails restent dans le portail.
5. Pour retirer le consentement, choisir **Désactiver**. La révocation de l’accès coupe aussi les futurs envois. Les SMS déjà remis au fournisseur ne peuvent plus être annulés.

## Suivi

La mention « Accepté par Twilio » confirme la prise en charge par l’API. Consulter les journaux de livraison Twilio pour la réception sur le téléphone. Si la réponse est incertaine, contrôler ces journaux avant toute action manuelle. Aucun nouvel essai automatique dans ce cas.

Le traitement immédiat intervient après validation de la transaction. Chaque jour à 07 h UTC, Vercel traite au plus huit demandes en attente (configuration absente lors de la création ou limitation HTTP 429). Les demandes datant de plus de 48 heures sont annulées lors du traitement. Aucun rattrapage pour une famille sans numéro activé lors de l’événement.
