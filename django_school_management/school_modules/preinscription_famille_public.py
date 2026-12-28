"""Pages ouvertes aux familles sans compte : demande de préinscription et suivi."""
import io
import re
import secrets
from datetime import timedelta

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods
from PIL import Image

from django_school_management.accounts.views_school_auth import check_rate_limit, get_client_ip

from .preinscription_famille_models import FamilyRequest, FamilyRequestFile, FamilyRequestSettings
from .seances_models import journal
from .views_stats_inscription import _local_number

SALT, TRACK_SALT = 'preinscription.formulaire', 'preinscription.suivi'
MIN_SECONDS, MAX_AGE = 3, 6 * 3600
# Réglages techniques contre l'abus. Vercel refuse tout envoi de plus de 4,5 Mo.
FILE_LIMIT, MAX_FILES = 2 * 1024 ** 2, 4
SENT_BY_IP, SENT_BY_PHONE, SENT_BY_SCHOOL = 20, 5, 500
TRACK_ATTEMPTS, TRACK_WINDOW = 15, 900
PUBLIC = {
    'received': 'Reçue, en attente d’examen par l’école', 'more': 'Complément demandé par l’école',
    'accepted': 'Acceptée. Présentez-vous à l’école pour inscrire votre enfant',
    'refused': 'Non retenue par l’école', 'enrolled': 'Élève inscrit dans l’école'}
CONSENT = ('Je suis le parent ou le responsable légal de cet enfant. J’accepte que l’école {school} enregistre les '
           'informations et les pièces de cette demande, uniquement pour l’examiner et me répondre. Je peux demander à '
           'l’école de les consulter, de les corriger ou de les effacer.')


def _public(view):
    @never_cache
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
    return wrapped


def _settings(token):
    """Page activée d'une école active, sinon introuvable."""
    page = FamilyRequestSettings.objects.select_related('institute', 'institute__access_code_entry').filter(
        token=token, enabled=True, institute__active=True).first()
    access = page and getattr(page.institute, 'access_code_entry', None)
    if not page or (access and not access.is_usable):
        raise Http404
    return page


def _words(value):
    return ' '.join(value.split())


def read_file(upload):
    """Contrôler taille et contenu réel. Renvoie (type, octets)."""
    from django_school_management.payroll.forms import DOCUMENT_TYPES

    if upload.size > FILE_LIMIT:
        raise ValidationError('Fichier trop lourd : 2 Mo maximum.')
    content = upload.read(FILE_LIMIT + 1)
    kind = next((name for magic, name in DOCUMENT_TYPES.items() if content.startswith(magic)), None)
    if kind == 'application/pdf' and b'%%EOF' in content[-2048:]:
        return kind, content
    if kind in ('image/png', 'image/jpeg'):
        try:
            with Image.open(io.BytesIO(content), formats=['PNG', 'JPEG']) as image:
                if image.width * image.height > 25_000_000:
                    raise ValueError
                image.verify()
            return kind, content
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            pass
    raise ValidationError('Fichier refusé. Envoyez un PDF ou une photo JPEG ou PNG lisible.')


class PieceFields(forms.Form):
    """Pièces facultatives, présentes seulement si l'école les accepte."""
    PIECES = [('acte', 'Acte de naissance'), ('bulletin', 'Dernier bulletin')]

    def __init__(self, *args, files, **kwargs):
        super().__init__(*args, **kwargs)
        self.pieces = []
        if files:
            for name, label in self.PIECES:
                self.fields[name] = forms.FileField(
                    label=f'{label} (facultatif)', required=False, help_text='PDF, JPEG ou PNG, 2 Mo maximum.',
                    widget=forms.FileInput(attrs={'accept': '.pdf,.jpg,.jpeg,.png'}))

    def clean(self):
        data = super().clean()
        for name, label in self.PIECES:
            if data.get(name):
                try:
                    self.pieces.append((label, *read_file(data[name])))
                except ValidationError as error:
                    self.add_error(name, error)
        return data

    def store(self, item):
        from django_school_management.payroll.crypto import encrypt_bytes

        if item.files.count() + len(self.pieces) > MAX_FILES:
            raise ValidationError(f'Une demande contient {MAX_FILES} pièces au plus. Remettez les autres à l’école.')
        for label, kind, content in self.pieces:
            FamilyRequestFile.objects.create(request=item, label=label, content_type=kind, size=len(content),
                                             content=encrypt_bytes(content))


class RequestForm(PieceFields):
    last_name = forms.CharField(label='Nom de l’élève', max_length=50)
    first_names = forms.CharField(label='Prénoms de l’élève', max_length=49)
    birth_date = forms.DateField(label='Date de naissance', input_formats=['%Y-%m-%d'],
                                 widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    gender = forms.ChoiceField(label='Sexe', choices=[('', 'Choisir'), ('F', 'Féminin'), ('M', 'Masculin')])
    level = forms.ChoiceField(label='Niveau demandé')
    previous_school = forms.CharField(label='École actuelle ou précédente (facultatif)', max_length=150, required=False)
    guardian_name = forms.CharField(label='Votre nom et vos prénoms', max_length=100,
                                    widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    relation = forms.ChoiceField(label='Votre lien avec l’élève', choices=[('', 'Choisir'), *FamilyRequest.RELATIONS])
    phone = forms.CharField(label='Votre téléphone', max_length=20, help_text='10 chiffres, avec ou sans +225.',
                            widget=forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'}))
    consent = forms.BooleanField(error_messages={'required': 'Votre accord est nécessaire pour envoyer la demande.'})
    # Champ piège : invisible pour une personne, rempli par les robots.
    site = forms.CharField(required=False, max_length=200)
    cle = forms.CharField(widget=forms.HiddenInput, max_length=200)

    def __init__(self, *args, page, **kwargs):
        super().__init__(*args, files=page.allow_files, **kwargs)
        self.fields['level'].choices = [('', 'Choisir'), *((level, level) for level in page.levels)]
        self.fields['consent'].label = CONSENT.format(school=page.institute.name)

    def shown(self, *names):
        return [self[name] for name in names if name in self.fields]

    def pupil(self):
        return self.shown('last_name', 'first_names', 'birth_date', 'gender', 'level', 'previous_school')

    def guardian(self):
        return self.shown('guardian_name', 'relation', 'phone')

    def files_shown(self):
        return self.shown('acte', 'bulletin')

    def _name(self, key):
        value = _words(self.cleaned_data[key]).upper()
        if not re.search(r'[^\W\d_]', value) or re.search(r'[<>{}\[\]\\/@|=]|HTTP', value):
            raise ValidationError('Vérifiez ce nom.')
        return value

    def clean_last_name(self):
        return self._name('last_name')

    def clean_first_names(self):
        return self._name('first_names')

    def clean_guardian_name(self):
        return self._name('guardian_name')

    def clean_previous_school(self):
        return _words(self.cleaned_data['previous_school'])

    def clean_birth_date(self):
        value, today = self.cleaned_data['birth_date'], timezone.localdate()
        if value >= today or value.year < today.year - 60:
            raise ValidationError('Vérifiez la date de naissance.')
        return value

    def clean_phone(self):
        number = _local_number(self.cleaned_data['phone'])
        if not re.fullmatch(r'[0-9]{10}', number):
            raise ValidationError('Indiquez un numéro à dix chiffres, avec ou sans +225.')
        return number

    def clean(self):
        data = super().clean()
        if data.get('site'):
            raise ValidationError('Demande non enregistrée. Laissez vide le champ « Ne pas remplir ».')
        try:
            self.key = signing.loads(data.get('cle') or '', salt=SALT, max_age=MAX_AGE)
            try:
                signing.loads(data['cle'], salt=SALT, max_age=MIN_SECONDS)
                early = True
            except signing.SignatureExpired:
                early = False
        except signing.BadSignature:
            self.data = self.data.copy()
            self.data['cle'] = new_key()
            raise ValidationError('La page est restée ouverte trop longtemps. Vérifiez vos réponses, puis envoyez de nouveau.')
        if early:
            raise ValidationError('Envoi trop rapide. Vérifiez vos réponses, puis envoyez de nouveau.')
        return data


def new_key():
    return signing.dumps(secrets.token_urlsafe(24), salt=SALT)


def fingerprint(data):
    text = '|'.join((data['last_name'], data['first_names'], data['birth_date'].isoformat(), data['phone']))
    return salted_hmac('preinscription.doublon', text, algorithm='sha256').hexdigest()


def _save(form, page, request):
    """Enregistrer une demande. Un second envoi du même formulaire renvoie la même demande."""
    data, school = form.cleaned_data, page.institute
    mark = fingerprint(data)
    again = FamilyRequest.objects.filter(form_key=form.key).first()
    if again:
        if again.institute_id == school.pk and again.fingerprint == mark:
            return again
        raise ValidationError('Ce formulaire a déjà servi. Ouvrez de nouveau la page pour une autre demande.')
    if not check_rate_limit(f'preinscription:{school.pk}', get_client_ip(request), SENT_BY_IP, 3600)[0]:
        raise ValidationError('Trop de demandes depuis cette connexion. Réessayez dans une heure ou contactez l’école.')
    rows = FamilyRequest.objects.filter(institute=school)
    if rows.filter(created__gte=timezone.now() - timedelta(days=1)).count() >= SENT_BY_SCHOOL:
        raise ValidationError('La page reçoit trop de demandes aujourd’hui. Réessayez demain ou contactez l’école.')
    active = rows.filter(year=page.year).exclude(status__in=FamilyRequest.CLOSED)
    known = 'Une demande existe déjà pour cet enfant avec ce téléphone. Suivez-la avec votre numéro, ou demandez-le à l’école.'
    if active.filter(fingerprint=mark).exists():
        raise ValidationError(known)
    if rows.filter(phone=data['phone'], year=page.year).count() >= SENT_BY_PHONE:
        raise ValidationError('Ce téléphone a déjà servi à plusieurs demandes. Contactez l’école pour en ajouter une.')
    item = FamilyRequest(
        institute=school, year=page.year, fingerprint=mark, form_key=form.key, consent_at=timezone.now(),
        consent=CONSENT.format(school=school.name), **{name: data[name] for name in (
            'last_name', 'first_names', 'birth_date', 'gender', 'level', 'previous_school', 'guardian_name', 'relation', 'phone')})
    journal(item, None, 'Demande envoyée')
    try:
        with transaction.atomic():
            item.save()
            form.store(item)
    except IntegrityError:
        raise ValidationError(known)
    return item


@_public
@sensitive_post_parameters()
@require_http_methods(['GET', 'POST'])
def apply(request, token):
    page = _settings(token)
    context = {'page': page, 'school': page.institute, 'today': timezone.localdate()}
    if not page.is_open:
        return render(request, 'school_modules/preinscription/public_fermee.html', context,
                      status=403 if request.method == 'POST' else 200)
    form = RequestForm(request.POST or None, request.FILES or None, page=page, initial={'cle': new_key()})
    status = 200
    if request.method == 'POST':
        if form.is_valid():
            try:
                item = _save(form, page, request)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                request.session['preinscription_recue'] = item.pk
                return redirect('preinscription:recue')
        status = 400
    return render(request, 'school_modules/preinscription/public_formulaire.html', {**context, 'form': form}, status=status)


@_public
@require_GET
def received(request):
    """Accusé de réception, visible seulement dans le navigateur qui a envoyé la demande."""
    item = FamilyRequest.objects.select_related('institute').filter(
        pk=request.session.get('preinscription_recue'), status='received', created__gte=timezone.now() - timedelta(hours=2)).first()
    if not item:
        return redirect('preinscription:suivi')
    return render(request, 'school_modules/preinscription/public_recue.html', {'item': item, 'school': item.institute})


class TrackForm(forms.Form):
    number = forms.CharField(label='Numéro de suivi', max_length=30, widget=forms.TextInput(
        attrs={'autocomplete': 'off', 'placeholder': 'PF-XXXXX-XXXXX'}))
    phone = forms.CharField(label='Téléphone indiqué dans la demande', max_length=20,
                            widget=forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'}))


class ReplyForm(PieceFields):
    reply = forms.CharField(label='Votre réponse', max_length=500, widget=forms.Textarea(attrs={'rows': 4}))


def _tracked(form, request):
    """Même refus pour un numéro inconnu et un mauvais téléphone."""
    raw = re.sub(r'[^A-Z0-9]', '', form.cleaned_data['number'].upper()).removeprefix('PF')
    if not all(check_rate_limit(scope, key, TRACK_ATTEMPTS, TRACK_WINDOW)[0] for scope, key in (
            ('preinscription_suivi', get_client_ip(request)), ('preinscription_numero', raw[:10]))):
        raise ValidationError('Trop de tentatives. Réessayez dans un quart d’heure.')
    item = FamilyRequest.objects.select_related('institute').filter(
        number=f'PF-{raw[:5]}-{raw[5:]}', phone=_local_number(form.cleaned_data['phone']) or None,
        institute__active=True).exclude(status='erased').first()
    if not item:
        raise ValidationError('Aucune demande ne correspond à ce numéro et à ce téléphone.')
    return item


@_public
@sensitive_post_parameters()
@require_http_methods(['GET', 'POST'])
def track(request):
    """L'état seul est affiché : ni le nom de l'enfant, ni le téléphone, ni les pièces."""
    form, item, reply, sent = TrackForm(), None, None, False
    if request.method == 'POST' and 'acces' in request.POST:
        try:
            key = signing.loads(request.POST['acces'], salt=TRACK_SALT, max_age=1800)
        except signing.BadSignature:
            form = TrackForm({})
            form.errors.clear()
            form.add_error(None, 'La page est restée ouverte trop longtemps. Saisissez de nouveau votre numéro.')
        else:
            with transaction.atomic():
                item = FamilyRequest.objects.select_for_update().get(pk=key)
                accepts = FamilyRequestSettings.objects.filter(institute=item.institute_id, allow_files=True).exists()
                reply = ReplyForm(request.POST, request.FILES, files=accepts)
                if item.status != 'more':
                    reply = None
                elif reply.is_valid():
                    try:
                        with transaction.atomic():
                            reply.store(item)
                            item.family_reply, item.status = reply.cleaned_data['reply'], 'received'
                            journal(item, None, f'Complément : {item.family_reply}')
                            item.save()
                        reply, sent = None, True
                    except ValidationError as error:
                        item.refresh_from_db()
                        reply.add_error(None, error)
    elif request.method == 'POST':
        form = TrackForm(request.POST)
        if form.is_valid():
            try:
                item = _tracked(form, request)
            except ValidationError as error:
                form.add_error(None, error)
    if item and item.status == 'more' and not reply:
        reply = ReplyForm(files=FamilyRequestSettings.objects.filter(institute=item.institute_id, allow_files=True).exists())
    return render(request, 'school_modules/preinscription/public_suivi.html', {
        'form': form, 'item': item, 'state': item and PUBLIC.get(item.status), 'reply': reply, 'sent': sent,
        'school': item and item.institute, 'acces': signing.dumps(item.pk, salt=TRACK_SALT) if reply else ''})
