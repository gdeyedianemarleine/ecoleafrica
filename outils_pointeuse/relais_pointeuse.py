#!/usr/bin/env python3
"""Relais de pointeuse : lit une pointeuse ZKTeco du réseau de l'école, ou un fichier exporté, et envoie les passages.

    python relais_pointeuse.py --configurer          répondre aux questions une première fois
    python relais_pointeuse.py --test                vérifier la clé et l'appareil
    python relais_pointeuse.py                       lire l'appareil et envoyer une fois
    python relais_pointeuse.py --boucle 60           recommencer toutes les 60 secondes
    python relais_pointeuse.py --fichier export.csv  envoyer un export ZKTime ou une copie sur clé USB

Python 3.8 ou plus. La lecture directe de l'appareil demande aussi : pip install pyzk
Seuls le code, la date et le moyen de pointage sont lus. Ni les empreintes ni les visages ne sont demandés.
La mémoire de l'appareil n'est jamais effacée. Les passages attendent dans « relais.sqlite3 » en cas de coupure.
"""
import argparse
import configparser
import csv
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

VERSION = '1.0'
DOSSIER = Path(__file__).resolve().parent
LOT = 500
ANCIEN = timedelta(days=62)  # au-delà, l'école refuse le passage
MOYENS = {0: 'pin', 1: 'finger', 2: 'card', 4: 'card', 15: 'face'}
FORMATS = ('%Y-%m-%d', '%d/%m/%Y', '%Y/%m/%d', '%d-%m-%Y')
CODE = re.compile(r'[A-Za-z0-9_-]{1,32}')


class Erreur(Exception):
    """Problème expliqué à l'utilisateur, sans trace technique."""


def configurer(chemin):
    print('Recopiez les valeurs affichées sur la page de la pointeuse.')
    config = configparser.ConfigParser(interpolation=None)
    config['relais'] = {nom: input(question + ' : ').strip() for nom, question in (
        ('adresse', 'Adresse d’envoi (https://…)'), ('serie', 'Numéro de série'), ('cle', 'Clé de la pointeuse'),
        ('appareil', 'Adresse IP de l’appareil, vide si vous envoyez des fichiers'),
        ('mot_de_passe', 'Mot de passe de communication de l’appareil, vide si aucun'))}
    droits = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with os.fdopen(os.open(str(chemin), droits, 0o600), 'w', encoding='utf-8') as sortie:
        config.write(sortie)
    print(f'Réglages enregistrés dans {chemin}. Ce fichier contient la clé : ne le partagez pas.')


def reglages(chemin):
    config = configparser.ConfigParser(interpolation=None)
    if not config.read(str(chemin), encoding='utf-8') or 'relais' not in config:
        raise Erreur('Lancez d’abord : python relais_pointeuse.py --configurer')
    valeurs = dict(config['relais'])
    if not all(valeurs.get(nom) for nom in ('adresse', 'serie', 'cle')):
        raise Erreur('L’adresse, le numéro de série et la clé sont obligatoires.')
    adresse = urlsplit(valeurs['adresse'])
    if adresse.scheme != 'https' and adresse.hostname not in ('localhost', '127.0.0.1'):
        raise Erreur('L’adresse doit commencer par https:// pour protéger la clé.')
    return valeurs


# --- File d'attente ----------------------------------------------------------------------------------------

def ouvrir(chemin):
    base = sqlite3.connect(str(chemin))
    base.execute('CREATE TABLE IF NOT EXISTS passages (serie TEXT, code TEXT, instant TEXT, moyen TEXT,'
                 ' envoye INTEGER DEFAULT 0, PRIMARY KEY (serie, code, instant))')
    base.commit()
    return base


def ajouter(base, serie, passages):
    avant = base.total_changes
    with base:
        base.executemany('INSERT OR IGNORE INTO passages (serie, code, instant, moyen) VALUES (?, ?, ?, ?)',
                         [(serie, *passage) for passage in passages])
    return base.total_changes - avant


class SansRedirection(urllib.request.HTTPRedirectHandler):
    """Une redirection enverrait la clé à une autre adresse."""
    def redirect_request(self, *args, **kwargs):
        return None


def appeler(valeurs, donnees=None):
    demande = urllib.request.Request(valeurs['adresse'], headers={
        'Authorization': 'Bearer ' + valeurs['cle'], 'Content-Type': 'application/json',
        'User-Agent': 'relais-pointeuse/' + VERSION}, data=json.dumps(donnees).encode() if donnees is not None else None)
    try:
        with urllib.request.build_opener(SansRedirection).open(demande, timeout=30) as reponse:
            return json.loads(reponse.read().decode())
    except urllib.error.HTTPError as erreur:
        if erreur.code == 401:
            raise Erreur('Clé refusée, ou pointeuse désactivée par l’école. Renouvelez la clé sur la page de la pointeuse.')
        try:
            detail = json.loads(erreur.read().decode()).get('detail', '')
        except (ValueError, AttributeError):
            detail = ''
        raise Erreur(f'L’école a refusé l’envoi (code {erreur.code}). {detail}')
    except (urllib.error.URLError, OSError, ValueError) as erreur:
        raise Erreur(f'École injoignable : {getattr(erreur, "reason", erreur)}. Les passages restent en attente.')


def envoyer(base, valeurs):
    """Envoyer la file par lots. Un lot n'est marqué envoyé qu'après la réponse de l'école."""
    total = 0
    while True:
        lot = base.execute('SELECT code, instant, moyen FROM passages WHERE serie = ? AND envoye = 0 '
                           'ORDER BY instant LIMIT ?', (valeurs['serie'], LOT)).fetchall()
        if not lot and total:
            return total
        # Une file vide envoie un signe de vie : l'école voit que le relais fonctionne.
        reponse = appeler(valeurs, {'serial': valeurs['serie'], 'version': VERSION, 'passages': [
            {'pin': code, 'at': instant, 'method': moyen} for code, instant, moyen in lot]})
        if reponse.get('received') != len(lot):
            raise Erreur('Réponse inattendue de l’école. Les passages restent en attente.')
        if reponse.get('refused'):
            print(f"{reponse['refused']} passage(s) refusé(s) par l’école : vérifiez l’horloge de l’appareil.")
        with base:
            base.executemany('UPDATE passages SET envoye = 1 WHERE serie = ? AND code = ? AND instant = ?',
                             [(valeurs['serie'], code, instant) for code, instant, _ in lot])
        total += len(lot)
        if len(lot) < LOT:
            return total


# --- Lecture -----------------------------------------------------------------------------------------------

def lire_appareil(valeurs):
    try:
        from zk import ZK
    except ImportError:
        raise Erreur('Installez la bibliothèque de lecture : pip install pyzk')
    if not valeurs.get('appareil'):
        raise Erreur('Indiquez l’adresse IP de l’appareil avec --configurer, ou utilisez --fichier.')
    hote, _, port = valeurs['appareil'].partition(':')
    try:
        connexion = ZK(hote, port=int(port or 4370), timeout=15,
                       password=int(valeurs.get('mot_de_passe') or 0), ommit_ping=True).connect()
        try:
            serie = str(connexion.get_serialnumber()).strip()
            if serie != valeurs['serie']:
                raise Erreur(f'L’appareil joint porte le numéro {serie}, pas {valeurs["serie"]}.')
            ecart = abs(connexion.get_time() - datetime.utcnow())  # Abidjan suit le temps universel
            if ecart > timedelta(minutes=5):
                print('Attention : l’horloge de l’appareil n’est pas à l’heure d’Abidjan. Corrigez-la.')
            limite = datetime.utcnow() - ANCIEN
            return [(str(p.user_id).strip(), p.timestamp.strftime('%Y-%m-%d %H:%M:%S'), MOYENS.get(p.status, 'other'))
                    for p in connexion.get_attendance() if p.timestamp > limite]
        finally:
            connexion.disconnect()
    except Erreur:
        raise
    except Exception as erreur:  # pyzk emploie plusieurs familles d'erreurs selon les modèles
        raise Erreur(f'Appareil injoignable ou illisible : {erreur}')


def instant(texte, formats):
    texte = ' '.join(texte.replace('T', ' ').split())
    for jour in formats:
        for heure in ('%H:%M:%S', '%H:%M'):
            try:
                return datetime.strptime(texte, f'{jour} {heure}').strftime('%Y-%m-%d %H:%M:%S')
            except ValueError:
                pass
    return ''


def lire_fichier(chemin, format_date=''):
    """Colonnes attendues : code puis date et heure, ensemble ou séparées. Les colonnes suivantes sont ignorées."""
    brut = Path(chemin).read_bytes()
    codage = 'utf-16' if brut[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    try:
        texte = brut.decode(codage)
    except UnicodeDecodeError:
        texte = brut.decode('cp1252', 'replace')
    lignes = [ligne for ligne in texte.splitlines() if ligne.strip()]
    if not lignes:
        raise Erreur('Le fichier est vide.')
    separateur = max('\t;,', key=lignes[-1].count)
    formats = (format_date,) if format_date else FORMATS
    passages = []
    for numero, cellules in enumerate(csv.reader(lignes, delimiter=separateur), 1):
        cellules = [cellule.strip() for cellule in cellules] + ['', '']
        moment = instant(cellules[1], formats) or instant(cellules[1] + ' ' + cellules[2], formats)
        if CODE.fullmatch(cellules[0]) and moment:
            passages.append((cellules[0], moment, 'other'))
        elif numero > 1:
            raise Erreur(f'Ligne {numero} illisible. Attendu : code, puis date et heure. Rien n’a été envoyé.')
    if not passages:
        raise Erreur('Aucun passage lisible dans ce fichier.')
    return passages


def executer(base, valeurs, options):
    echec = None
    if not options.fichier:
        try:
            nouveaux = ajouter(base, valeurs['serie'], lire_appareil(valeurs))
        except Erreur as erreur:
            echec, nouveaux = erreur, 0
    else:
        nouveaux = ajouter(base, valeurs['serie'], lire_fichier(options.fichier, options.format_date))
    # Un appareil éteint n'empêche pas d'envoyer ce qui attend, mais ne doit pas passer pour un relais en service.
    attente = base.execute('SELECT COUNT(*) FROM passages WHERE serie = ? AND envoye = 0', (valeurs['serie'],)).fetchone()[0]
    envoyes = envoyer(base, valeurs) if attente or not echec else 0
    print(f'{datetime.now():%d/%m/%Y %H:%M:%S} · {nouveaux} nouveau(x) passage(s), {envoyes} envoyé(s).')
    if echec:
        raise echec


def main(arguments=None):
    lecteur = argparse.ArgumentParser(description='Envoie les passages d’une pointeuse à l’école.')
    lecteur.add_argument('--configurer', action='store_true', help='enregistrer les réglages')
    lecteur.add_argument('--test', action='store_true', help='vérifier la clé, puis l’appareil')
    lecteur.add_argument('--fichier', help='export CSV, TXT ou DAT à envoyer')
    lecteur.add_argument('--format-date', default='', help='format de date du fichier, par exemple %%m/%%d/%%Y')
    lecteur.add_argument('--boucle', type=int, metavar='SECONDES', help='recommencer sans fin (30 secondes au moins)')
    lecteur.add_argument('--reglages', default=str(DOSSIER / 'relais.ini'), help='fichier de réglages')
    lecteur.add_argument('--file', default=str(DOSSIER / 'relais.sqlite3'), help='file d’attente')
    options = lecteur.parse_args(arguments)
    try:
        if options.configurer:
            configurer(Path(options.reglages))
            return 0
        valeurs = reglages(Path(options.reglages))
        if options.test:
            print('École jointe :', appeler(valeurs)['device'])
            if valeurs.get('appareil'):
                print('Appareil joint :', len(lire_appareil(valeurs)), 'passage(s) récents en mémoire.')
            return 0
        with closing(ouvrir(options.file)) as base:
            while True:
                try:
                    executer(base, valeurs, options)
                except Erreur as erreur:
                    if not options.boucle:
                        raise
                    print(erreur, file=sys.stderr)
                if not options.boucle:
                    return 0
                time.sleep(max(30, options.boucle))
    except Erreur as erreur:
        print(erreur, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
