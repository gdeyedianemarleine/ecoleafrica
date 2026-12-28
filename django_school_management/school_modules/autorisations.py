"""Registre des autorisations et agréments de l'établissement et des personnes."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from django_school_management.payroll import crypto
from django_school_management.payroll.forms import DocumentForm
from django_school_management.payroll.models import StaffFile
from django_school_management.teachers.models import Teacher
from .autorisations_models import AuthorizationDocument, OfficialAuthorization
from .echeances_commun import FicheForm, can_delete, ecran, exiger
from .models import SchoolConfiguration
from .planning import selected
from .services import export_tabular_response


def manages(space):
    return bool(space.school and space.management and 'etablissement' not in space.denied)


def sees_people(space):
    return manages(space) and 'personnel' not in space.denied


def visible(space):
    """Fiches de l'école ouvertes à ce compte : celles des personnes demandent aussi le droit « personnel »."""
    records = OfficialAuthorization.objects.filter(institute=space.school)
    return records if sees_people(space) else records.filter(person=False)


def state(item, today):
    if item.archived_on:
        return 'archive', 'Archivée'
    if not item.expires_on:
        return 'ok', 'Sans date d’expiration'
    days = (item.expires_on - today).days
    if days < 0:
        return 'expired', f'Expirée depuis le {item.expires_on:%d/%m/%Y}'
    if days <= item.remind_days:
        return 'soon', 'Expire aujourd’hui' if not days else f'Expire dans {days} jour{"s" if days > 1 else ""}'
    return 'ok', f'Valable jusqu’au {item.expires_on:%d/%m/%Y}'


def people(school):
    """Personnes de l'école. Une fiche du personnel reliée à un enseignant n'est proposée qu'une fois."""
    teachers = list(Teacher.objects.filter(institute=school).order_by('name'))
    staff = StaffFile.objects.filter(institute=school, teacher=None).exclude(status='left').order_by('last_name', 'first_names')
    return {**{f't{t.pk}': (t.name, dict(teacher=t, staff_file=None)) for t in teachers},
            **{f's{s.pk}': (s.name, dict(teacher=None, staff_file=s)) for s in staff}}


class AuthorizationForm(FicheForm):
    passees = ('issued_on',)
    file = forms.FileField(label='Pièce jointe PDF, PNG ou JPEG', required=False, help_text='3 Mo au plus. Chiffrée avant enregistrement.',
                           widget=forms.FileInput(attrs={'accept': '.pdf,.png,.jpg,.jpeg'}))

    class Meta:
        model = OfficialAuthorization
        fields = ['kind', 'title', 'number', 'authority', 'issued_on', 'expires_on', 'remind_days', 'note']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        item = self.instance
        self.fields['kind'].choices = item.PERSON_KINDS if item.person else item.SCHOOL_KINDS
        self.people = people(item.institute) if item.person else {}
        if item.person:
            current = f't{item.teacher_id}' if item.teacher_id else f's{item.staff_file_id}' if item.staff_file_id else ''
            if item.pk and current not in self.people:
                # Personne partie depuis : son nom reste au registre.
                self.people[current or 'x'] = (item.holder, dict(teacher=item.teacher, staff_file=item.staff_file))
            self.fields['who'] = forms.ChoiceField(label='Personne', initial=current or ('x' if item.pk else ''), choices=[
                ('', 'Choisir une personne'), *((key, name) for key, (name, _) in self.people.items())])
            self.order_fields(['who'])

    def clean_file(self):
        return DocumentForm.clean_file(self) if self.cleaned_data.get('file') else None

    def clean(self):
        data = super().clean()
        if data.get('issued_on') and data.get('expires_on') and data['expires_on'] <= data['issued_on']:
            self.add_error('expires_on', 'L’expiration doit suivre la délivrance.')
        if data.get('kind') in ('autre', 'personne') and not data.get('title'):
            self.add_error('title', 'Précisez de quelle autorisation il s’agit.')
        return data

    def save(self, user):
        item = super().save(commit=False)
        if item.person:
            item.holder, links = self.people[self.cleaned_data['who']]
            item.teacher, item.staff_file = links['teacher'], links['staff_file']
        item.updated_by = user
        item.save()
        if self.cleaned_data.get('file'):
            AuthorizationDocument.objects.create(
                authorization=item, filename=self.cleaned_data['file'].name[-150:], content_type=self.content_type,
                content=crypto.encrypt_bytes(self.content), uploaded_by=user)
        return item


class ArchiveForm(forms.Form):
    reason = forms.CharField(max_length=200)


@ecran(manages)
def autorisations(request, space):
    data = request.POST if request.method == 'POST' else request.GET
    person = data.get('registre') == 'personnes'
    if person:
        exiger(sees_people(space))
    records = visible(space).filter(person=person)
    back = reverse('school_modules:autorisations') + ('?registre=personnes' if person else '')
    today, action = timezone.localdate(), request.POST.get('action')
    if action == 'archive':
        exiger(space.can_edit)
        item, form = selected(records.filter(archived_on=None), request.POST.get('item')), ArchiveForm(request.POST)
        if form.is_valid():
            item.archived_on, item.archive_reason, item.updated_by = today, form.cleaned_data['reason'], request.user
            item.save()
            messages.success(request, 'Autorisation archivée. Elle reste consultable et n’alerte plus.')
        else:
            messages.error(request, 'Indiquez pourquoi vous archivez cette autorisation.')
        return redirect(back)
    if action == 'delete_document':
        exiger(can_delete(space))
        selected(AuthorizationDocument.objects.filter(authorization__in=records), request.POST.get('document')).delete()
        messages.success(request, 'Pièce supprimée.')
        return redirect(back)
    if action not in (None, 'add_item', 'edit_item'):
        raise PermissionDenied
    key = request.POST.get('item') if action == 'edit_item' else None if action else request.GET.get('modifier')
    item = selected(records.filter(archived_on=None), key) if key or action == 'edit_item' else None
    can_save = space.can_edit if item else space.can_create
    if action:
        exiger(can_save)
    config = None if person else SchoolConfiguration.objects.filter(institute=space.school).exclude(agrement='').first()
    initial = {}
    if config and request.GET.get('reprendre') and not item:
        initial = dict(kind='agrement', number=config.agrement, issued_on=config.date_agrement)
    form = AuthorizationForm(request.POST if action else None, request.FILES if action else None, initial=initial,
                             instance=item or OfficialAuthorization(institute=space.school, person=person))
    if action and form.is_valid():
        form.save(request.user)
        messages.success(request, 'Autorisation enregistrée.')
        return redirect(back)
    archives = request.GET.get('etat') == 'archives'
    listed = list(records.exclude(archived_on=None) if archives else records.filter(archived_on=None))
    documents = {}
    for document in AuthorizationDocument.objects.filter(authorization__in=listed).defer('content'):
        documents.setdefault(document.authorization_id, []).append(document)
    for row in listed:
        row.state, row.state_label = state(row, today)
        row.files = documents.get(row.pk, [])
    if 'export' in request.GET:
        exiger(space.can_export)
        return export_tabular_response('autorisations', [
            'Titulaire', 'Nature', 'Précision', 'Numéro', 'Autorité', 'Délivrée le', 'Expire le', 'Situation', 'Pièces',
            'Observation'], [[r.holder or space.school.name, r.get_kind_display(), r.title, r.number, r.authority,
                              r.issued_on, r.expires_on, r.state_label, len(r.files), r.note] for r in listed], 'Autorisations')
    bare = []
    if person and not archives:
        held = {r.teacher_id for r in listed if r.kind == 'enseigner'}
        bare = [name for key, (name, links) in people(space.school).items()
                if links['teacher'] and links['teacher'].pk not in held]
    return render(request, 'school_modules/autorisations.html', {
        'space': space, 'person': person, 'items': listed, 'form': form, 'editing': item if can_save else None,
        'can_save': can_save, 'open_form': bool(action or item or initial), 'archives': archives, 'bare': bare,
        'people': sees_people(space), 'can_delete': can_delete(space), 'back': back,
        'recall': config if config and not listed and not initial else None,
    })


@ecran(manages)
def autorisation_piece(request, space, pk):
    document = selected(AuthorizationDocument.objects.filter(authorization__in=visible(space)), str(pk))
    try:
        content = crypto.decrypt_bytes(document.content)
    except crypto.DecryptionError as error:
        messages.error(request, str(error))
        return redirect('school_modules:autorisations')
    extension = {'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg'}[document.content_type]
    return HttpResponse(content, content_type=document.content_type, headers={
        'Content-Disposition': f'inline; filename="autorisation-{document.pk}.{extension}"',
        'X-Content-Type-Options': 'nosniff'})


def to_renew(space, today):
    """(expirées, bientôt expirées), hors archives."""
    rows = list(visible(space).filter(archived_on=None, expires_on__isnull=False).order_by('expires_on', 'pk'))
    return ([r for r in rows if r.expires_on < today],
            [r for r in rows if today <= r.expires_on <= today + timedelta(days=r.remind_days)])
