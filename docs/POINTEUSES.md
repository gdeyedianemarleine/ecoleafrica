# Raccorder une pointeuse ZKTeco

Les passages des élèves et du personnel arrivent seuls dans l'application, par l'un de ces deux chemins.

| Chemin | Quand le choisir | Protection |
| --- | --- | --- |
| **Envoi direct** (ADMS, « Cloud Server ») | L'appareil a ce menu et accepte HTTPS | Numéro de série autorisé par la direction, clé si le modèle le permet |
| **Relais** sur un ordinateur de l'école | Appareil ancien, sans HTTPS, ou export ZKTime | Clé propre à l'appareil, toujours exigée |

L'import manuel d'un fichier reste disponible : voir [ZKTIME.md](ZKTIME.md).

## Avant d'activer l'empreinte ou le visage

- Les empreintes restent dans l'appareil. L'application ne les demande pas, ne les lit pas et ne les conserve pas.
- L'école doit vérifier ses obligations auprès de l'**ARTCI**, l'autorité ivoirienne de protection des données, et
  informer les parents et le personnel avant d'activer la biométrie.
- Selon plusieurs sources secondaires, l'article 7 de la loi n° 2013-450 du 19 juin 2013 soumet les données
  biométriques à une autorisation préalable de l'ARTCI. Le texte officiel n'a pas pu être ouvert pendant la rédaction :
  **à confirmer** auprès de l'ARTCI ou sur [le site de l'autorité](https://www.autoritedeprotection.ci/lois/).
- La **carte** ou le **code personnel** est une alternative, sans donnée biométrique.
- Le pointage sert à la gestion interne. Ce n'est pas une preuve officielle, notamment pour les subventions de l'État.

## Installer

1. **Pointage → Pointeuses → Ajouter une pointeuse.** Recopiez le numéro de série. Un informaticien peut préparer la
   fiche ; seule la direction autorise l'appareil.
2. Donnez à chaque personne, dans l'appareil, le code de sa carte. Pour le personnel, le matricule associé dans
   **Import ZKTime** convient aussi.
3. Réglez l'horloge de l'appareil sur l'heure d'Abidjan.
4. Raccordez l'appareil.

**Envoi direct.** Menu → Communication → Serveur cloud. Activez le nom de domaine et HTTPS, saisissez l'adresse du site et le
port 443, puis redémarrez. Les noms de menus changent selon les modèles. Le site redirige toute adresse HTTP vers
HTTPS : un appareil sans HTTPS doit passer par le relais.

**Relais.** Créez la clé sur la page de la pointeuse. Elle n'est affichée qu'une fois. Téléchargez `relais_pointeuse.py`
sur un ordinateur allumé pendant les cours, avec Python 3.8 ou plus et, pour lire l'appareil, `pip install pyzk`.

```text
python relais_pointeuse.py --configurer
python relais_pointeuse.py --test
python relais_pointeuse.py --boucle 60
python relais_pointeuse.py --fichier export.csv
```

`relais.ini` contient la clé : ne le partagez pas. En cas de coupure, les passages attendent dans `relais.sqlite3` et
repartent ensuite. Le relais n'efface jamais la mémoire de l'appareil.

5. Faites un passage, puis ouvrez la page de la pointeuse et actualisez le test. Contrôlez aussi l'horloge de l'appareil.

## Ce que l'application calcule

- Premier passage = arrivée, dernier = départ. Les passages répétés dans le délai réglé sont ignorés. Si l'appareil est
  réglé « entrées » ou « sorties », ce sens s'impose. Aujourd'hui, une personne revenue après une sortie est « présente ».
- **Personnel** : la journée est remplie. Une saisie manuelle, un congé ou un pointage depuis le compte n'est pas remplacé.
  Une journée venue d'un fichier ZKTime est complétée.
- **Élèves** : l'appel n'est rempli (présent ou en retard) que si l'école l'active et saisit l'heure d'arrivée. L'appel fait
  par une personne n'est jamais remplacé.
- **Horaires** : un horaire général avec ses jours de cours, et au besoin un horaire par classe et par jour de la semaine
  (double vacation). Une classe qui a son horaire n'a cours que ces jours-là. Les jours fériés et congés sont à déclarer
  dans **Horaires et retards** : l'application n'en connaît aucun.
- **Absences** : aucune n'est déduite avant le bouton **Clôturer et noter les absents**, classe par classe,
  et seulement pour une classe qui a cours ce jour-là et dont l'heure d'arrivée est passée. **Rouvrir** retire
  les absences qu'une personne n'a pas reprises. Aucune absence du personnel n'est créée.
- **Messages aux parents** : préparés dans la page SMS si le réglage est actif, jamais envoyés seuls.
- **Refus** : le passage d'une carte perdue, fermée ou expirée, ou d'une personne sortie ou désactivée, est gardé avec son motif.
  Il ne compte pas comme présence ; la clôture ne note pas non plus cet élève absent. Un passage fait avant la fermeture de la
  carte et reçu après reste valable. Après renouvellement de la carte, relisez les refus dans **Codes à rattacher**.
  L'application n'ouvre ni ne bloque la porte : retirez aussi la personne de l'appareil.
- Un code inconnu est gardé sans titulaire. Rattachez-le dans **Codes à rattacher** : ses passages sont repris.

## Alertes

La page **À traiter** signale une pointeuse sans communication depuis un jour ouvré (les jours fériés ne sont pas connus),
des dates refusées et des codes inconnus. Un passage est refusé s'il est dans le futur de plus de 5 minutes ou vieux de plus de
62 jours. L'appareil reçoit quand même un accusé, pour ne pas renvoyer le lot sans fin : les 20 derniers refus sont affichés
et doivent être saisis à la main après réglage de l'horloge.

## Sécurité et limites

- **Le numéro de série n'est pas un secret.** Il est imprimé sur l'appareil. Sans clé, une personne qui le connaît peut envoyer
  de faux passages. L'autorisation par la direction, la limite d'un mégaoctet, le débit limité et le contrôle des dates
  réduisent ce risque sans le supprimer. Le relais avec clé est plus sûr.
- Certains modèles acceptent une clé (`pushcommkey`). **Exiger la clé** la contrôle à la connexion, puis n'accepte que la même
  adresse internet. Si cette adresse change, redémarrez l'appareil. Cette option n'a pas été essayée sur un vrai appareil.
- Le frein aux inconnus est en mémoire de chaque serveur : ce n'est pas une barrière absolue.
- Les clés sont conservées sous forme d'empreinte SHA-256. Renouveler une clé annule l'ancienne.
- Ces adresses n'exigent ni session ni jeton CSRF, car un appareil n'a pas de navigateur. Aucun cookie n'y est lu.
- L'application n'envoie aucun ordre à l'appareil : ni ouverture de porte, ni création d'utilisateur.

## Protocole pour l'installateur

| Requête | Réponse |
| --- | --- |
| `GET /iclock/cdata?SN=…&options=all` | `GET OPTION FROM: <série>` puis les réglages, dont `TransFlag=TransData AttLog`, `Realtime=1`, `TimeZone=0` |
| `POST /iclock/cdata?SN=…&table=ATTLOG&Stamp=…` | `OK: <nombre de lignes>` |
| `POST` d'une autre table (OPERLOG, photos, gabarits) | `OK`, contenu ni lu ni conservé |
| `GET /iclock/getrequest`, `POST /iclock/devicecmd` | `OK` |
| Appareil inconnu, désactivé ou clé fausse | `403`, puis `429` en cas d'essais répétés |

Une ligne ATTLOG contient, séparés par des tabulations : code, `AAAA-MM-JJ HH:MM:SS`, état, vérification, code travail. L'état
n'est pas utilisé, car il dépend d'une touche rarement employée. La barre finale des adresses est facultative.

Le relais appelle `POST /api/v1/pointeuse/passages/` avec `Authorization: Bearer <clé>` :

```json
{"serial": "CGK1234567", "passages": [{"pin": "12", "at": "2027-01-04 07:31:00", "method": "card"}]}
```

500 passages au plus par envoi, à l'heure d'Abidjan. Consultation : `modules/passages/`, `modules/day-presence/` et
`modules/clock-devices/`, voir [API.md](API.md).

## Sources et vérifications

Consultées le 28 décembre 2026.

- ZKTeco, *Attendance PUSH Communication Protocol*, [copie publique](https://studylib.net/doc/27718586/ilide.info-attendance-push-communication-protocol-2020032...)
  repérée par la recherche mais **inaccessible** pendant ce travail. À relire avant de se fier à un détail rare.
- Projets publics lus pour le format des échanges, sans reprise de code :
  [s0x90/zkteco-adms](https://github.com/s0x90/zkteco-adms) (adresses, ordre des colonnes, codes de vérification),
  [Ockersz/zkteco-adms-server](https://github.com/Ockersz/zkteco-adms-server) (accusé `OK: n`, décalage d'horloge),
  [alauddin020/zkteco](https://github.com/alauddin020/zkteco) et
  [tanemrahman/zkteco-adms](https://packagist.org/packages/tanemrahman/zkteco-adms) (réglages initiaux, `pushcommkey`),
  [greatwes/biometric-attendance-pipeline](https://github.com/greatwes/biometric-attendance-pipeline) (un simple `OK` à la
  connexion laisse l'appareil muet).
- Lecture locale : [pyzk](https://github.com/fananimi/pyzk), bibliothèque non officielle sous licence GPL-2.0, à installer sur
  l'ordinateur de l'école. Elle n'est pas une dépendance du serveur.

Les échanges ont été testés avec des trames simulées. **Aucun appareil réel n'a été raccordé.** Certains micrologiciels ajoutent
8 heures à l'heure du serveur, d'après Ockersz : contrôlez l'horloge à la mise en service. Les appareils de contrôle d'accès
(« Security PUSH », version 3) utilisent un autre dialogue et ne sont pas pris en charge en envoi direct.
