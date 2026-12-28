"""Demandes de préinscription des familles, côté école : page publique, examen et passage à l'inscription."""
import base64
import io
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .preinscription_famille_models import FamilyRequest, FamilyRequestFile, FamilyRequestSettings
from .school_setup import levels_for
from .seances_models import journal
from .workspace import workspace

EXTENSIONS = {'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg'}


def _space(request):
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    return space


def can_configure(space):
    return space.management and space.can_edit


class PageForm(forms.ModelForm):
    levels = forms.MultipleChoiceField(label='Niveaux proposés aux familles', widget=forms.CheckboxSelectMultiple, required=False)

    class Meta:
        model = FamilyRequestSettings
        fields = ('enabled', 'opens_on', 'closes_on', 'year', 'levels', 'allow_files', 'message')
        widgets = {name: forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}) for name in ('opens_on', 'closes_on')}

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, **kwargs)
        known = levels_for(school)
        self.fields['levels'].choices = [(level, level) for level in dict.fromkeys([*known, *self.instance.levels])]

    def clean(self):
        data = super().clean()
        if data.get('enabled'):
            for name in ('opens_on', 'closes_on', 'year'):
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, 'À renseigner pour ouvrir la page.')
            if not data.get('levels') and 'levels' not in self.errors:
                self.add_error('levels', 'Choisissez au moins un niveau.')
        if data.get('opens_on') and data.get('closes_on') and data['closes_on'] < data['opens_on']:
            self.add_error('closes_on', 'La fermeture doit suivre l’ouverture.')
        if data.get('year') and abs(data['year'] - timezone.localdate().year) > 2:
            self.add_error('year', 'Indiquez l’année de la rentrée, par exemple 2027 pour 2027 - 2028.')
        return data


def _qr(address):
    import qrcode

    image = io.BytesIO()
    qrcode.make(address, border=2, box_size=10).save(image, 'PNG')
    return 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def page_settings(request):
    space = _space(request)
    if not can_configure(space):
        raise PermissionDenied
    settings = FamilyRequestSettings.objects.filter(institute=space.school).first() or FamilyRequestSettings(
        institute=space.school, year=space.session.year if space.session else None)
    form = PageForm(request.POST or None, instance=settings, school=space.school)
    if request.method == 'POST' and form.is_valid():
        form.instance.updated_by = request.user
        form.save()
        messages.success(request, 'Page des familles enregistrée.')
        return redirect('school_modules:preinscription_reglages')
    saved = FamilyRequestSettings.objects.filter(institute=space.school).first()
    link = request.build_absolute_uri(reverse('preinscription:formulaire', args=[saved.token])) if saved and saved.enabled else ''
    return render(request, 'school_modules/preinscription/reglages.html', {
        'space': space, 'form': form, 'saved': saved, 'link': link, 'qr': _qr(link) if link else ''})


@login_required
@never_cache
@require_GET
def requests(request):
    space = _space(request)
    rows = FamilyRequest.objects.filter(institute=space.school)
    counts = dict(rows.order_by().values_list('status').annotate(Count('pk')))
    state = request.GET.get('etat', '')
    statuses = dict(FamilyRequest.STATUSES)
    query = request.GET.get('q', '').strip()[:60]
    rows = rows.filter(status=state) if state in statuses else rows.exclude(status='erased')
    if query:
        for word in query.split():
            rows = rows.filter(Q(last_name__icontains=word) | Q(first_names__icontains=word)
                               | Q(number__iexact=word) | Q(phone__contains=word))
    page = Paginator(rows.annotate(pieces=Count('files')), 25).get_page(request.GET.get('page'))
    settings = FamilyRequestSettings.objects.filter(institute=space.school).first()
    return render(request, 'school_modules/preinscription/demandes.html', {
        'space': space, 'page_obj': page, 'state': state, 'query': query, 'settings': settings,
        'tabs': [(key, label, counts.get(key, 0)) for key, label in FamilyRequest.STATUSES if key != 'erased' or counts.get(key)],
        'can_configure': can_configure(space),
        'applications': space.user.requested_role in ('admin', 'academic_officer')})


class DecisionForm(forms.Form):
    message = forms.CharField(max_length=400, required=False)


def _decide(request, space, item):
    action = request.POST.get('action')
    form = DecisionForm(request.POST)
    if not form.is_valid():
        raise ValidationError('Le message à la famille est limité à 400 caractères.')
    message = form.cleaned_data['message'].strip()
    allowed = {'accepter': ('received', 'more'), 'complement': ('received', 'accepted', 'more'),
               'refuser': ('received', 'more', 'accepted'), 'rouvrir': ('accepted', 'refused'),
               'effacer': ('refused',)}
    if action not in allowed:
        raise PermissionDenied
    if item.status not in allowed[action]:
        raise ValidationError('Cette demande a changé entre-temps. Vérifiez son état.')
    if action == 'complement' and not message:
        raise ValidationError('Indiquez à la famille ce qui manque.')
    if action == 'effacer':
        if not space.management or (space.permissions and not space.permissions.can_delete):
            raise PermissionDenied
        item.files.all().delete()
        for name in ('last_name', 'first_names', 'gender', 'previous_school', 'guardian_name', 'relation', 'phone',
                     'fingerprint', 'school_message', 'family_reply'):
            setattr(item, name, '')
        item.birth_date, item.status, item.history = None, 'erased', []
        text = 'Données de la famille effacées.'
        journal(item, request.user, text)
    else:
        item.status = {'accepter': 'accepted', 'complement': 'more', 'refuser': 'refused', 'rouvrir': 'received'}[action]
        item.school_message = '' if action == 'rouvrir' else message
        text = {'accepter': 'Demande acceptée. Inscrivez l’élève quand la famille se présente.',
                'complement': 'Complément demandé. La famille le verra avec son numéro de suivi.',
                'refuser': 'Demande refusée.', 'rouvrir': 'Demande de nouveau à examiner.'}[action]
        journal(item, request.user, item.get_status_display() + (f' : {message}' if message else ''))
    item.decided_by, item.decided_at = request.user, timezone.now()
    item.save()
    return text


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def detail(request, pk):
    space = _space(request)
    rows = FamilyRequest.objects.filter(institute=space.school)
    if request.method == 'POST':
        try:
            with transaction.atomic():
                messages.success(request, _decide(request, space, get_object_or_404(rows.select_for_update(), pk=pk)))
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        except IntegrityError:
            messages.error(request, 'La famille a déposé une nouvelle demande pour cet élève. Traitez la plus récente.')
        return redirect('school_modules:demande_famille', pk=pk)
    item = get_object_or_404(rows.select_related('student__admission_student'), pk=pk)
    same, pupils = [], []
    if item.birth_date:
        same = rows.filter(last_name__iexact=item.last_name, birth_date=item.birth_date).exclude(pk=pk).exclude(status='erased')
        pupils = space.students.filter(admission_student__date_of_birth=item.birth_date,
                                       admission_student__name__istartswith=item.last_name).exclude(pk=item.student_id)[:5]
    return render(request, 'school_modules/preinscription/demande.html', {
        'space': space, 'item': item, 'same': same, 'pupils': pupils,
        'files': item.files.defer('content'), 'right_year': bool(space.session and space.session.year == item.year),
        'can_erase': space.management and space.can_edit and (not space.permissions or space.permissions.can_delete)})


@login_required
@never_cache
@require_GET
def attachment(request, pk):
    from django_school_management.payroll.crypto import DecryptionError, decrypt_bytes

    space = _space(request)
    piece = get_object_or_404(FamilyRequestFile, request__institute=space.school, pk=pk)
    try:
        content = decrypt_bytes(piece.content)
    except DecryptionError:
        messages.error(request, 'Cette pièce ne peut pas être lue. Contactez le support de l’application.')
        return redirect('school_modules:demande_famille', pk=piece.request_id)
    response = HttpResponse(content, content_type=piece.content_type)
    # Fichier venu de l'extérieur : jamais affiché dans l'application.
    response['Content-Disposition'] = f'attachment; filename="piece-{piece.pk}.{EXTENSIONS[piece.content_type]}"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


# ── Passage à l'inscription : seule l'inscription crée l'élève et, si besoin, sa classe ──

def _to_enrol(space, key):
    if not key or not str(key).isdecimal() or len(str(key)) > 18 or not space.enrollment:
        return None
    return FamilyRequest.objects.filter(institute=space.school, status='accepted', pk=key).first()


def with_request(view):
    """Préremplir la fiche d'inscription avec une demande acceptée, et la garder en cas d'erreur de saisie."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        space = workspace(request)
        item = _to_enrol(space, request.POST.get('preinscription') or request.GET.get('preinscription'))
        if item:
            relation = item.relation.lower()
            request.preinscription = {
                'preinscription': str(item.pk), 'nom': item.last_name, 'prenoms': item.first_names,
                'date_naissance': item.birth_date.isoformat(), 'idsexe': item.gender, 'niveau_label': item.level,
                'etab_passe': item.previous_school, 'telephonewh': item.phone, 'correspondant_type': item.relation,
                f'nom_{relation}': item.guardian_name, f'contact_{relation}': item.phone}
        response = view(request, *args, **kwargs)
        form = reverse('school_modules:inscription_complete')
        if item and request.method == 'POST' and getattr(response, 'url', '') == form:
            return redirect(f'{form}?preinscription={item.pk}')
        return response
    return wrapped


def attach_student(space, key, student):
    """À appeler dans la transaction d'inscription. Sans demande jointe, ne fait rien."""
    if not key:
        return
    item = _to_enrol(space, key)
    item = item and FamilyRequest.objects.select_for_update().get(pk=item.pk)
    if not item or item.status != 'accepted':
        raise ValidationError('Cette demande de préinscription n’est plus à inscrire. Vérifiez son état.')
    if student.ac_session.year != item.year:
        raise ValidationError(f'La demande concerne {item.year} - {item.year + 1}, pas l’année active de l’école.')
    item.status, item.student, item.decided_by, item.decided_at = 'enrolled', student, space.user, timezone.now()
    journal(item, space.user, 'Élève inscrit')
    item.save()
