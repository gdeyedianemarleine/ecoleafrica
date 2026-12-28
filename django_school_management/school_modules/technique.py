"""Filières techniques et professionnelles, matières et coefficients par filière, stages en entreprise."""
from io import BytesIO
from xml.sax.saxutils import escape

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from django_school_management.academics.models import AcademicSession
from django_school_management.institute.models import InstituteProfile
from .catalogue_matieres import add_subjects
from .coefficients import parse_value, store_levels
from .models import FeeSchedule, LevelCoefficient
from .niveaux import BAC, MAX_YEARS, parse
from .planning import school_subjects, selected
from .school_setup import teaching_types
from .technique_models import Filiere, MatiereFiliere, Stage
from .views_stats_inscription import _division, student_matches
from .workspace import management_required, workspace


class DateInput(forms.DateInput):
    def __init__(self):
        super().__init__(format='%Y-%m-%d', attrs={'type': 'date'})


def _locked(space):
    """Sérialiser les écritures de l’école, comme les autres pages de réglage."""
    InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)


def _classes(space, levels):
    return [dept for dept in space.departments.order_by('name') if _division(dept.name)[0] in levels]


def _undeclared(request, space):
    return render(request, 'school_modules/technique/non_declare.html', {'space': space})


class FiliereForm(forms.ModelForm):
    stages_attendus = forms.TypedMultipleChoiceField(
        label='Années avec un stage en entreprise', coerce=int, required=False, widget=forms.CheckboxSelectMultiple,
        choices=[(n, f'Année {n}') for n in range(1, MAX_YEARS + 1)],
        help_text='Un élève de ces années sans stage est signalé dans « À traiter ». Sans choix, rien n’est signalé.')

    class Meta:
        model = Filiere
        fields = ['nom', 'diplome', 'sigle', 'serie_2nde', 'annees', 'seuil', 'stages_attendus', 'active']

    def __init__(self, space, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.space = space
        self.instance.institute = space.school
        self.before = set(self.instance.levels) if self.instance.pk else set()
        types = teaching_types(space.school)
        self.fields['diplome'].choices = [
            (key, label) for key, label in Filiere._meta.get_field('diplome').choices
            if ('technique' if key == BAC else 'professionnel') in types or key == self.instance.diplome]
        self.fields['annees'].required = False
        if 'technique' in types:
            self.fields['annees'].help_text = 'Trois années pour un baccalauréat technique (2nde, 1ère, Tle).'

    def clean_sigle(self):
        return ' '.join(self.cleaned_data['sigle'].split())

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data['diplome'] == BAC:
            data['sigle'], data['serie_2nde'] = data['sigle'].upper(), data['serie_2nde'].strip().upper()
            data['annees'] = 3
        else:
            data['serie_2nde'] = ''
            if not data.get('annees'):
                self.add_error('annees', 'Indiquez le nombre d’années de la formation.')
                return data
        if any(year > data['annees'] for year in data['stages_attendus']):
            self.add_error('stages_attendus', f'La formation dure {data["annees"]} an(s).')
        track = Filiere(diplome=data['diplome'], sigle=data['sigle'], serie_2nde=data['serie_2nde'], annees=data['annees'])
        found = [parse(level) for level in track.levels]
        if any(not item or item.level != level or item.index for item, level in zip(found, track.levels)):
            self.add_error('sigle', 'Série attendue : B, E ou une lettre F, G, H, T suivie d’un chiffre, comme F2.'
                           if data['diplome'] == BAC else
                           'Le nom court ne peut pas se terminer par une lettre seule ou un nombre : '
                           'il se confondrait avec l’indice de la classe.')
            return data
        if Filiere.objects.filter(institute=self.space.school, diplome=track.diplome, sigle__iexact=track.sigle,
                                  serie_2nde=track.serie_2nde).exclude(pk=self.instance.pk).exists():
            self.add_error('sigle', 'Cette filière existe déjà.')
        if _used(self.space, self.before - set(track.levels)):
            raise ValidationError('Des classes, des coefficients ou des tarifs portent déjà ces niveaux. '
                                  'Créez une nouvelle filière au lieu de renommer celle-ci.')
        return data


def _used(space, levels):
    # Une autre filière peut encore porter le même niveau.
    return bool(levels) and bool(
        _classes(space, levels) or LevelCoefficient.objects.filter(institute=space.school, level__in=levels).exists()
        or FeeSchedule.objects.filter(institute=space.school, level__in=levels).exists())


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def filieres(request):
    space = request.space
    if not space.technical:
        return _undeclared(request, space)
    tracks = Filiere.objects.filter(institute=space.school)
    action = request.POST.get('action')
    if request.method == 'POST' and request.POST.get('ecole') != str(space.school.pk):
        raise PermissionDenied
    if action == 'delete_track':
        with transaction.atomic():
            _locked(space)
            track = selected(tracks, request.POST.get('filiere'))
            others = {level for item in tracks.exclude(pk=track.pk) for level in item.levels}
            if _used(space, set(track.levels) - others):
                messages.error(request, 'Cette filière est utilisée. Retirez-la plutôt des inscriptions.')
            else:
                track.delete()
                messages.success(request, f'Filière {track.nom} supprimée.')
        return redirect('school_modules:filieres')
    key = request.POST.get('filiere') if action == 'edit_track' else request.GET.get('modifier')
    if request.method == 'POST' and action not in ('create_track', 'edit_track'):
        raise PermissionDenied
    current = selected(tracks, key) if key or action == 'edit_track' else None
    with transaction.atomic():
        if request.method == 'POST':
            _locked(space)
        form = FiliereForm(space, request.POST or None, instance=current)
        if request.method == 'POST' and form.is_valid():
            track = form.save()
            messages.success(request, f'Filière {track.nom} enregistrée. Ajoutez maintenant ses matières.')
            return redirect('school_modules:filiere', pk=track.pk)
    rows = list(tracks.prefetch_related('matieres'))
    for track in rows:
        track.classes = _classes(space, set(track.levels))
    return render(request, 'school_modules/technique/filieres.html', {
        'space': space, 'form': form, 'current': current, 'tracks': rows,
        'can_write': space.can_edit if current else space.can_create,
        'can_delete': not space.permissions or space.permissions.can_delete,
    })


def _save_subjects(request, space, track, subjects):
    types = dict(MatiereFiliere.TYPES)
    changes = {}
    for row in track.matieres.all():
        kind = request.POST.get(f'type_{row.pk}')
        if kind in types and kind != row.type:
            row.type = kind
            row.save(update_fields=['type'])
        for number, level in enumerate(track.levels):
            raw = request.POST.get(f'coef_{row.pk}_{number}', '').strip()
            if raw and 'coefficients' not in space.denied:
                try:
                    changes[level, row.subject_id] = parse_value(raw)
                except ValidationError:
                    raise ValidationError(f'{row.subject.name}, {level} : saisissez un coefficient entre 0 et 999,9.')
    if request.POST.get('matiere'):
        subject = selected(subjects, request.POST['matiere'])
        if request.POST.get('type') not in types:
            raise ValidationError('Choisissez le type de la matière à ajouter.')
        if track.matieres.filter(subject=subject).exists():
            raise ValidationError(f'{subject.name} figure déjà dans cette filière.')
        track.matieres.create(subject=subject, type=request.POST['type'])
    if changes:
        store_levels(space.school, changes)


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def filiere(request, pk):
    space = request.space
    if not space.technical:
        return _undeclared(request, space)
    track = get_object_or_404(Filiere, institute=space.school, pk=pk)
    subjects = school_subjects(space.school)
    if request.method == 'POST':
        if request.POST.get('ecole') != str(space.school.pk):
            raise PermissionDenied
        action = request.POST.get('action')
        try:
            with transaction.atomic():
                _locked(space)
                if action == 'save_subjects':
                    _save_subjects(request, space, track, subjects)
                    message = 'Matières et coefficients enregistrés.'
                elif action == 'remove_subject':
                    selected(track.matieres, request.POST.get('ligne')).delete()
                    message = 'Matière retirée de la filière. Les notes et coefficients existants sont conservés.'
                elif action == 'add_programme':
                    classes = _classes(space, set(track.levels))
                    chosen = [row.subject for row in track.matieres.select_related('subject')]
                    if not classes or not chosen:
                        raise ValidationError('Il faut au moins une matière et une classe ouverte dans cette filière.')
                    added = add_subjects(space, classes, chosen, [1, 2, 3])
                    message = f'{len(classes)} classe(s) vérifiée(s), {added} ajout(s) au programme.'
                else:
                    raise PermissionDenied
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(request, message)
        return redirect('school_modules:filiere', pk=track.pk)
    levels = track.levels
    saved = {(level, subject): value for level, subject, value in LevelCoefficient.objects.filter(
        institute=space.school, level__in=levels).values_list('level', 'subject_id', 'coefficient')}
    rows = list(track.matieres.select_related('subject'))
    for row in rows:
        row.weights = [(number, level, saved.get((level, row.subject_id))) for number, level in enumerate(levels)]
    return render(request, 'school_modules/technique/filiere.html', {
        'space': space, 'track': track, 'levels': levels, 'rows': rows, 'types': MatiereFiliere.TYPES,
        'subjects': subjects.exclude(pk__in=[row.subject_id for row in rows]),
        'classes': _classes(space, set(levels)), 'weights_visible': 'coefficients' not in space.denied,
        'can_delete': not space.permissions or space.permissions.can_delete,
    })


class StageForm(forms.ModelForm):
    class Meta:
        model = Stage
        fields = ['student', 'entreprise', 'adresse', 'tuteur', 'contact', 'debut', 'fin', 'convention',
                  'convention_date', 'note', 'appreciation']
        labels = {'student': 'Élève'}
        widgets = {'debut': DateInput, 'fin': DateInput, 'convention_date': DateInput,
                   'appreciation': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, space, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            del self.fields['student']
        else:
            ids = [pk for pk, name in space.departments.values_list('pk', 'name') if parse(name)]
            field = self.fields['student']
            field.queryset = space.current_students.filter(
                is_dropped=False, admission_student__choosen_department__in=ids).order_by('admission_student__name')
            field.empty_label = 'Choisir un élève'
            field.label_from_instance = lambda s: (
                f'{s.admission_student.name} · {s.admission_student.choosen_department.name.split(" · ")[0]}')
        if not space.can_grade:
            # Le secrétariat suit la convention ; la note revient aux personnes qui saisissent les notes.
            del self.fields['note'], self.fields['appreciation']

    def clean(self):
        data = super().clean()
        start, end, today = data.get('debut'), data.get('fin'), timezone.localdate()
        if data.get('convention_date') and data['convention_date'] > today:
            self.add_error('convention_date', 'La date de signature ne peut pas être future.')
        if not start or not end:
            return data
        if end < start:
            self.add_error('fin', 'La fin du stage doit suivre son début.')
            return data
        if data.get('note') is not None and end > today:
            self.add_error('note', 'La note se saisit une fois le stage terminé.')
        student = self.instance.student if self.instance.pk else data.get('student')
        if student and Stage.objects.filter(student=student, debut__lte=end, fin__gte=start).exclude(
                pk=self.instance.pk).exists():
            self.add_error('debut', 'Cet élève a déjà un stage sur cette période.')
        return data


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def stages(request):
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    if not space.technical:
        return _undeclared(request, space)
    records = Stage.objects.filter(institute=space.school)
    action = request.POST.get('action')
    post = request.method == 'POST'
    if post and (request.POST.get('ecole') != str(space.school.pk)
                 or action not in ('create_stage', 'edit_stage', 'delete_stage')):
        raise PermissionDenied
    if action == 'delete_stage':
        selected(records, request.POST.get('stage')).delete()
        messages.success(request, 'Stage supprimé.')
        return redirect('school_modules:stages')
    key = request.POST.get('stage') if action == 'edit_stage' else request.GET.get('modifier')
    current = selected(records, key) if key or action == 'edit_stage' else None
    with transaction.atomic():
        if post:
            _locked(space)
        form = StageForm(space, request.POST if post else None, instance=current)
        if post and form.is_valid():
            stage = form.save(commit=False)
            if not current:
                stage.institute, stage.created_by = space.school, request.user
                stage.ac_session = stage.student.ac_session
                stage.classe = stage.student.admission_student.choosen_department.name.split(' · ')[0][:80]
            stage.save()
            messages.success(request, 'Stage enregistré.')
            return redirect('school_modules:stages')

    years = AcademicSession.objects.filter(
        Q(pk__in=records.order_by().values('ac_session')) | Q(pk=space.session and space.session.pk)).order_by('-year')
    year = selected(years, request.GET['annee']) if request.GET.get('annee') else space.session
    rows = records.filter(ac_session=year).select_related('student__admission_student')
    classes = sorted(set(rows.order_by().values_list('classe', flat=True)))
    classe, query = request.GET.get('classe', ''), request.GET.get('q', '').strip()[:100]
    if classe:
        rows = rows.filter(classe=classe)
    if query:
        matches = student_matches(query)
        rows = [row for row in rows if matches(row.student) or query.casefold() in row.entreprise.casefold()]
    return render(request, 'school_modules/technique/stages.html', {
        'space': space, 'form': form, 'current': current, 'years': years, 'year': year, 'classes': classes,
        'classe': classe, 'query': query, 'today': timezone.localdate(),
        'page': Paginator(rows, 30).get_page(request.GET.get('page')),
        'can_write': space.can_edit if current else space.can_create,
        'can_delete': not space.permissions or space.permissions.can_delete,
    })


def _attestation(stage, school):
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    person = stage.student.admission_student
    config = getattr(school, 'configuration_ecole', None)
    body = ParagraphStyle('corps', fontName='Helvetica', fontSize=11.5, leading=18, spaceAfter=10)
    center = ParagraphStyle('centre', parent=body, alignment=TA_CENTER)
    title = ParagraphStyle('titre', parent=center, fontName='Helvetica-Bold', fontSize=17, leading=24, spaceAfter=22)
    right = ParagraphStyle('droite', parent=body, alignment=TA_RIGHT)

    def text(value):
        return escape(str(value))

    born = f', né(e) le {person.date_of_birth:%d/%m/%Y}' if person.date_of_birth else ''
    number = stage.student.registration_number
    parts = [
        Paragraph(f'<b>{text(school.name)}</b>', center),
        Paragraph(f'Année scolaire {text(stage.ac_session)}', center), Spacer(1, 26),
        Paragraph('ATTESTATION DE STAGE', title),
        Paragraph(f'Le responsable de l’établissement {text(school.name)} atteste que '
                  f'<b>{text(person.name)}</b>{born}{f", matricule {text(number)}" if number else ""}, '
                  f'élève en classe de <b>{text(stage.classe)}</b>, a effectué un stage dans l’entreprise '
                  f'<b>{text(stage.entreprise)}</b>{f", {text(stage.adresse)}" if stage.adresse else ""}, '
                  f'du {stage.debut:%d/%m/%Y} au {stage.fin:%d/%m/%Y}.', body),
        Paragraph(f'Tuteur en entreprise : {text(stage.tuteur)}.', body),
    ]
    if stage.convention or stage.convention_date:
        signed = f', signée le {stage.convention_date:%d/%m/%Y}' if stage.convention_date else ''
        parts.append(Paragraph(f'Convention de stage {text(stage.convention)}{signed}.', body))
    if stage.note is not None:
        parts.append(Paragraph(f'Note obtenue : <b>{str(stage.note).replace(".", ",")} / 20</b>.', body))
    if stage.appreciation:
        parts.append(Paragraph('Appréciation : ' + text(stage.appreciation).replace('\n', '<br/>'), body))
    town = config.ville if config and config.ville else ''
    parts += [
        Spacer(1, 26), Paragraph(f'Fait{f" à {text(town)}" if town else ""}, le {timezone.localdate():%d/%m/%Y}', right),
        Paragraph('Le responsable de l’établissement', right), Spacer(1, 46),
        Paragraph(text(config.directeur) if config else '', right),
    ]
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, leftMargin=62, rightMargin=62, topMargin=62, bottomMargin=50,
                      title='Attestation de stage', author=school.name).build(parts)
    return output.getvalue()


@login_required
@require_GET
@never_cache
def print_stage(request, pk):
    space = workspace(request)
    if not space.school or not space.enrollment or not space.can_print:
        raise PermissionDenied
    stage = get_object_or_404(
        Stage.objects.select_related('student__admission_student', 'ac_session'), institute=space.school, pk=pk)
    if stage.fin > timezone.localdate():
        messages.error(request, 'L’attestation sera disponible à la fin du stage.')
        return redirect('school_modules:stages')
    return HttpResponse(_attestation(stage, space.school), content_type='application/pdf', headers={
        'Content-Disposition': f'inline; filename="attestation-stage-{stage.pk}.pdf"', 'X-Content-Type-Options': 'nosniff'})
