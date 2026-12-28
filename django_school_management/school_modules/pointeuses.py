"""Réception des passages : envoi direct d'une pointeuse ZKTeco (ADMS / iClock) et relais installé à l'école.

Protocole, sources publiques et limites : docs/POINTEUSES.md. Aucune empreinte, aucun visage et aucune photo n'est
demandé, lu ni conservé. Aucun ordre n'est envoyé à la pointeuse.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta

from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .presence import ABIDJAN, record_batch
from .presence_models import ClockDevice

MAX_BODY = 1024 * 1024
MAX_PASSAGES = 500  # par envoi du relais
POSTS_PER_MINUTE = 120
STRANGERS_PER_MINUTE = 30
AHEAD = timedelta(minutes=5)
BEHIND = timedelta(days=62)
KEPT_REFUSALS = 20
PIN = re.compile(r'[A-Za-z0-9_-]{1,32}')
SERIAL = re.compile(r'[A-Za-z0-9_-]{4,40}')
# Codes relevés dans deux projets publics cités dans docs/POINTEUSES.md. Les autres restent « Autre ».
METHODS = {'0': 'pin', '1': 'finger', '2': 'card', '4': 'card', '15': 'face'}


# --- Clé, adresse et état d'une pointeuse ------------------------------------------------------------------

def _digest(secret):
    # La clé est tirée au hasard : une empreinte SHA-256 suffit, sans la lenteur utile aux mots de passe.
    return hashlib.sha256(secret.encode()).hexdigest()


def new_key(device):
    """Créer ou renouveler la clé. Elle n'est renvoyée qu'ici : seule son empreinte est conservée."""
    secret = secrets.token_hex(10) if device.mode == 'push' else f'{device.pk}.{secrets.token_urlsafe(32)}'
    device.key_hash = _digest(secret)
    device.details = {key: value for key, value in device.details.items() if key != 'key_address'}
    device.save(update_fields=['key_hash', 'details', 'modified'])
    return secret


def key_matches(device, secret):
    return bool(device.key_hash and secret and constant_time_compare(device.key_hash, _digest(secret)))


def address_of(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
    return (forwarded or request.META.get('REMOTE_ADDR', ''))[:64]


def _too_many_strangers(request):
    """Freiner les essais de numéros ou de clés. La mémoire est propre à chaque serveur : c'est un frein, pas un mur."""
    key = 'pointeuse-inconnue:' + _digest(address_of(request))
    cache.add(key, 0, 60)
    try:
        return cache.incr(key) > STRANGERS_PER_MINUTE
    except ValueError:
        return False


def _seen(device, request, stored=None, **extra):
    """Noter la dernière communication, au plus une fois par minute si rien n'a changé (`stored` : état en base)."""
    now, before = timezone.now(), device.details if stored is None else stored
    device.details = {**device.details, 'address': address_of(request), **extra}
    if device.details == before and device.last_seen and now - device.last_seen < timedelta(minutes=1):
        return
    device.last_seen = now
    device.save(update_fields=['last_seen', 'details', 'last_stamp', 'modified'])


def _over_limit(device):
    minute = timezone.now().strftime('%Y%m%d%H%M')
    known, count = device.details.get('rate') or ['', 0]
    device.details = {**device.details, 'rate': [minute, count + 1 if known == minute else 1]}
    return device.details['rate'][1] > POSTS_PER_MINUTE


# --- Lecture d'un passage ----------------------------------------------------------------------------------

def read_stamp(text):
    """Heure affichée par la pointeuse, réglée sur la Côte d'Ivoire."""
    return datetime.strptime(str(text).strip().replace('T', ' ')[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=ABIDJAN)


def check(pin, stamp, now):
    """Renvoie (instant, motif de refus)."""
    if not PIN.fullmatch(pin) or not pin.strip('0'):
        return None, 'Code illisible'
    try:
        at = read_stamp(stamp)
    except (ValueError, OverflowError):
        return None, 'Date illisible'
    if at > now + AHEAD:
        return None, 'Date future'
    if at < now - BEHIND:
        return None, f'Date de plus de {BEHIND.days} jours'
    return at, ''


def _receive(device, rows):
    """Enregistrer des lignes (code, date, sens, moyen) et garder une trace courte des lignes refusées."""
    now, good, refused = timezone.now(), [], []
    for pin, stamp, direction, method in rows:
        at, reason = check(pin, stamp, now)
        if reason:
            refused.append({'code': re.sub(r'[^\w-]', '', pin)[:32], 'date': re.sub(r'[^\d :T-]', '', str(stamp))[:19],
                            'motif': reason})
        else:
            good.append((pin, at, direction, method))
    result = record_batch(device, good) if good else {'created': 0, 'duplicates': 0, 'unknown': 0}
    if refused:
        past = device.details.get('refused') or {'count': 0, 'rows': []}
        fresh = [row for row in refused if row not in past['rows']]
        if fresh:
            device.details = {**device.details, 'refused': {
                'count': past['count'] + len(fresh), 'at': now.isoformat(timespec='seconds'),
                'rows': (past['rows'] + fresh)[-KEPT_REFUSALS:]}}
    return {**result, 'refused': len(refused)}


# --- Envoi direct (ADMS / iClock) --------------------------------------------------------------------------

def _text(body, status=200):
    return HttpResponse(body, status=status, content_type='text/plain; charset=utf-8')


def _device(request, lock=False):
    """Pointeuse autorisée par une école active, ou réponse de refus identique dans tous les cas."""
    serial = request.GET.get('SN', '')
    device = None
    if SERIAL.fullmatch(serial):
        rows = ClockDevice.objects.select_for_update(of=('self',)) if lock else ClockDevice.objects
        device = rows.select_related('institute').filter(
            serial=serial, enabled=True, mode='push', institute__active=True).first()
    if device and device.details.get('require_key'):
        given = request.GET.get('pushcommkey', '')
        # Les envois suivants ne répètent pas toujours la clé : ils doivent venir de la même adresse internet.
        if not (key_matches(device, given) if given else device.details.get('key_address') == address_of(request)):
            device = None
    if device:
        return device, None
    return None, _text('Too many requests\n', 429) if _too_many_strangers(request) else _text('Unauthorized device\n', 403)


def _options(device):
    """Réglages renvoyés à l'appareil : seulement les passages, dès qu'ils ont lieu, à l'heure d'Abidjan (UTC+0)."""
    stamp = device.last_stamp or '0'
    return '\n'.join([
        f'GET OPTION FROM: {device.serial}', f'Stamp={stamp}', f'ATTLOGStamp={stamp}', 'OpStamp=9999',
        'OPERLOGStamp=9999', 'ATTPHOTOStamp=9999', 'ErrorDelay=60', 'Delay=60', 'TransTimes=00:00;14:05',
        'TransInterval=1', 'TransFlag=TransData AttLog', 'TimeZone=0', 'Realtime=1', 'Encrypt=0']) + '\n'


def attlog_rows(body):
    """Lignes ATTLOG : code, date, état, vérification, code travail, séparés par des tabulations."""
    for line in body.decode('utf-8', 'replace').splitlines():
        if line.strip():
            cells = [cell.strip() for cell in line.split('\t')] + [''] * 4
            # L'état (entrée ou sortie) dépend d'une touche rarement utilisée : le sens vient du réglage de l'école.
            yield cells[0], cells[1], '', METHODS.get(cells[3], 'other')


# La pointeuse n'a ni navigateur ni session : elle ne peut pas présenter de jeton CSRF. Aucun cookie n'est lu ici.
@csrf_exempt
@never_cache
def cdata(request):
    if request.method not in ('GET', 'POST'):
        return _text('Method not allowed\n', 405)
    if request.method == 'GET' or request.GET.get('table', '').upper() != 'ATTLOG':
        with transaction.atomic():
            device, refusal = _device(request, lock=True)
            if refusal:
                return refusal
            extra = {}
            version = re.sub(r'[^\w. -]', '', request.GET.get('pushver', ''))[:20]
            if version:
                extra['version'] = version
            if device.details.get('require_key') and request.GET.get('pushcommkey'):
                extra['key_address'] = address_of(request)
            _seen(device, request, **extra)
        # OPERLOG, photos et gabarits biométriques : acquittés sans être lus, pour que l'appareil ne les renvoie pas.
        return _text(_options(device) if request.method == 'GET' and request.GET.get('options') else 'OK\n')
    try:
        size = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        size = 0
    if size > MAX_BODY:
        return _text('Payload too large\n', 413)
    with transaction.atomic():
        device, refusal = _device(request, lock=True)
        if refusal:
            return refusal
        stored = device.details
        if _over_limit(device):
            return _text('Too many requests\n', 429)
        rows = list(attlog_rows(request.body))
        _receive(device, rows)
        stamp = request.GET.get('Stamp', '')
        if stamp.isascii() and stamp.isdecimal() and len(stamp) <= 20:
            device.last_stamp = stamp
        _seen(device, request, stored)
    # L'appareil attend le nombre de lignes reçues, sinon il renvoie le même lot sans fin.
    return _text(f'OK: {len(rows)}\n')


@csrf_exempt
@never_cache
def heartbeat(request):
    """`getrequest` et `devicecmd` : l'application n'envoie aucun ordre aux pointeuses."""
    with transaction.atomic():
        device, refusal = _device(request, lock=True)
        if refusal:
            return refusal
        _seen(device, request)
    return _text('OK\n')


# --- Relais installé à l'école -----------------------------------------------------------------------------

class SmallJSON(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        request = (parser_context or {}).get('request')
        if request and int(request.META.get('CONTENT_LENGTH') or 0) > MAX_BODY:
            raise ParseError('Envoi trop volumineux.')
        return super().parse(stream, media_type, parser_context)


class RelayView(APIView):
    """Passages envoyés par le relais de l'école. Clé d'appareil dans `Authorization: Bearer`.

    `GET` vérifie la clé. `POST` reçoit `{"serial": "…", "passages": [{"pin": "12", "at": "2027-01-04 07:31:00"}]}`,
    500 passages au plus, à l'heure de Côte d'Ivoire. Renvoyer le même lot ne crée aucun doublon."""
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []
    parser_classes = [SmallJSON]

    def _device(self, lock=False):
        scheme, _, secret = self.request.headers.get('Authorization', '').partition(' ')
        secret = secret.strip()
        number = secret.split('.')[0]
        device = None
        if scheme.lower() == 'bearer' and number.isascii() and number.isdecimal() and len(number) <= 18:
            rows = ClockDevice.objects.select_for_update(of=('self',)) if lock else ClockDevice.objects
            device = rows.select_related('institute').filter(
                pk=number, enabled=True, mode='bridge', institute__active=True).first()
        if device and key_matches(device, secret):
            return device, None
        if _too_many_strangers(self.request):
            return None, Response({'detail': 'Trop d’essais. Patientez une minute.'}, status=429)
        return None, Response({'detail': 'Clé refusée ou pointeuse désactivée.'}, status=401)

    @transaction.atomic
    def get(self, request):
        device, refusal = self._device(lock=True)
        if refusal:
            return refusal
        _seen(device, request)
        return Response({'device': device.name, 'serial': device.serial,
                         'time': timezone.now().astimezone(ABIDJAN).strftime('%Y-%m-%d %H:%M:%S')})

    @transaction.atomic
    def post(self, request):
        device, refusal = self._device(lock=True)
        if refusal:
            return refusal
        stored = device.details
        if _over_limit(device):
            return Response({'detail': 'Trop d’envois. Patientez une minute.'}, status=429)
        data = request.data
        rows = data.get('passages') if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > MAX_PASSAGES or not all(isinstance(row, dict) for row in rows):
            return Response({'detail': f'Une liste de {MAX_PASSAGES} passages au plus est attendue.'}, status=400)
        if data.get('serial') != device.serial:
            return Response({'detail': 'Le numéro de série ne correspond pas à cette clé.'}, status=400)
        methods = tuple(set(METHODS.values()))
        result = _receive(device, [(
            str(row.get('pin', '')), row.get('at', ''), row.get('direction') if row.get('direction') in ('in', 'out') else '',
            row.get('method') if row.get('method') in methods else 'other') for row in rows])
        _seen(device, request, stored, version=re.sub(r'[^\w. -]', '', str(data.get('version', '')))[:20])
        return Response({'received': len(rows), **result})


# --- Alertes -----------------------------------------------------------------------------------------------

def last_working_moment(now):
    """Même heure, un jour ouvré plus tôt. Les jours fériés ne sont pas connus de l'application."""
    moment = now.astimezone(ABIDJAN) - timedelta(days=1)
    while moment.isoweekday() > 5:
        moment -= timedelta(days=1)
    return moment


def silent(devices, now=None):
    """Pointeuses autorisées sans aucune communication depuis un jour ouvré."""
    limit = last_working_moment(now or timezone.now())
    return [device for device in devices if device.enabled and (device.last_seen or device.modified) < limit]
