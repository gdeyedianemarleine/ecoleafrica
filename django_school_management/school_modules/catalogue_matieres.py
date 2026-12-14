"""Catalogue visible et programmes trimestriels de l’établissement sélectionné."""
import csv
from collections import defaultdict
from io import StringIO
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.academics.models import Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result, SubjectGroup

from .models import CahierDeTexteEntry, DevoirMaison, SubjectCoefficient, TeacherAssignment, TimetableSlot
from .planning import school_assignments, school_subjects, selected
from .disciplines import compact, discipline_name, identify
from .workspace import management_required


class MatiereForm(forms.Form):
    nom = forms.CharField(label='Nom de la matière', max_length=50)
    theorie = forms.IntegerField(label='Barème théorique', min_value=0, max_value=32767, initial=20)
    pratique = forms.IntegerField(label='Barème pratique', min_value=0, max_value=32767, initial=0)

    def clean_nom(self):
        name = ' '.join(self.cleaned_data['nom'].split())
        if name.startswith(('=', '+', '-', '@')) or any(not c.isprintable() for c in self.cleaned_data['nom']):
            raise ValidationError('Le nom doit être un libellé simple, sans formule ni retour à la ligne.')
        if not any(c.isalpha() for c in name):
            raise ValidationError('Le nom de la matière doit contenir des lettres.')
        return name

    def clean(self):
        data = super().clean()
        if 'theorie' in data and 'pratique' in data and not 1 <= data['theorie'] + data['pratique'] <= 32767:
            self.add_error('theorie', 'La somme des deux barèmes doit être comprise entre 1 et 32 767.')
        return data


class ProgrammeForm(forms.Form):
    matiere = forms.ModelChoiceField(label='Matière', queryset=None, empty_label='Choisir une matière')
    classes = forms.ModelMultipleChoiceField(label='Classes', queryset=None, widget=forms.CheckboxSelectMultiple)
    trimestres = forms.TypedMultipleChoiceField(
        label='Trimestres', coerce=int, choices=[(1, '1er'), (2, '2e'), (3, '3e')],
        widget=forms.CheckboxSelectMultiple, initial=[1, 2, 3],
    )
    coefficient = forms.DecimalField(
        label='Coefficient annuel facultatif', decimal_places=1, max_digits=4, min_value=Decimal('0'),
        required=False, localize=True,
    )

    def __init__(self, space, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['matiere'].queryset = school_subjects(space.school)
        self.fields['classes'].queryset = space.departments.order_by('name')
        if 'coefficients' in space.denied or not space.can_edit:
            self.fields.pop('coefficient')


def _editable_catalog(space):
    # Une matière utilisée conserve son nom et son barème historiques.
    catalog = school_subjects(space.school).filter(
        subject_template=None, created_by__institute=space.school,
    ).filter(~Exists(SubjectGroup.objects.filter(subjects=OuterRef('pk')).exclude(
        department__institute=space.school)))
    for model in (Result, TeacherAssignment, TimetableSlot, CahierDeTexteEntry, DevoirMaison):
        catalog = catalog.filter(~Exists(model.objects.filter(subject_id=OuterRef('pk'))))
    return catalog


def _save_subject(space, data, current):
    catalog = school_subjects(space.school)
    if current:
        current = selected(catalog.select_for_update(of=('self',)), str(current.pk))
        if not _editable_catalog(space).filter(pk=current.pk).exists():
            raise ValidationError('Les matières partagées ou déjà utilisées en cours et en notation sont protégées.')
        catalog = catalog.exclude(pk=current.pk)
    key = discipline_name(data['nom'])
    if any(discipline_name(label) == key for label in catalog.values_list('name', flat=True)):
        raise ValidationError('Cette matière existe déjà dans le catalogue.')
    if not current:
        # Le code interne reste unique sur la plateforme. Ne pas modifier un code fourni par un autre établissement.
        last = Subject.objects.aggregate(last=Max('subject_code'))['last'] or 0
        current = Subject(subject_code=max(last + 1, 1000), created_by=space.user)
    current.name = data['nom']
    current.theory_marks = data['theorie']
    current.practical_marks = data['pratique']
    current.full_clean()
    current.save()
    return f'Matière enregistrée · {current.name}.'


def _apply_programme(space, data):
    subject = selected(school_subjects(space.school).select_for_update(of=('self',)), str(data['matiere'].pk))
    requested = list(data['classes'])
    classes = list(space.departments.select_for_update().filter(pk__in=[item.pk for item in requested]))
    if not classes or len(classes) != len(requested):
        raise ValidationError('Sélectionnez au moins une classe de votre école.')
    added = add_subjects(space, classes, [subject], data['trimestres'])
    if data.get('coefficient') is not None:
        SubjectCoefficient.objects.bulk_create(
            [SubjectCoefficient(subject=subject, department=d, coefficient=data['coefficient']) for d in classes],
            update_conflicts=True, unique_fields=['department', 'subject'], update_fields=['coefficient', 'modified'],
        )
    return f'{subject.name} · {len(classes)} classe(s) vérifiée(s), {added} ajout(s) au programme.'


def add_subjects(space, classes, subjects, numbers, *, preserve_aliases=False):
    """Les deux formulaires verrouillent l’école et les classes avant cet ajout en lot."""
    terms = [Semester.objects.get_or_create(number=number, defaults={'created_by': space.user})[0]
             for number in sorted(set(numbers))]
    # Traiter tout le niveau en lot pour éviter plusieurs allers-retours par classe et trimestre.
    groups = SubjectGroup.objects.filter(department__in=classes, semester__in=terms).order_by('pk')
    targets = {(dept.pk, term.pk): (dept, term) for dept in classes for term in terms}
    groups_by_pair = {}
    present = defaultdict(set)
    wanted = {discipline_name(s.name): s.pk for s in subjects}
    if len(wanted) != len(subjects):
        raise ValidationError('Deux matières sélectionnées désignent la même discipline.')
    for group_id, dept_id, term_id, pk, name in groups.values_list(
            'pk', 'department_id', 'semester_id', 'subjects__pk', 'subjects__name'):
        pair = (dept_id, term_id)
        groups_by_pair.setdefault(pair, group_id)
        if not name:
            continue
        expected = wanted.get(discipline_name(name))
        if expected is not None and expected != pk and not preserve_aliases:
            dept, term = targets[pair]
            raise ValidationError(f'{dept.name} possède déjà une matière de même nom au trimestre {term.number}.')
        if expected is not None:
            present[pair].add(expected)
    missing = [SubjectGroup(department=d, semester=t) for pair, (d, t) in targets.items()
               if pair not in groups_by_pair]
    for group in SubjectGroup.objects.bulk_create(missing):
        groups_by_pair[group.department_id, group.semester_id] = group.pk
    through = SubjectGroup.subjects.through
    links = [through(subjectgroup_id=pk, subject_id=subject.pk)
             for pair, pk in groups_by_pair.items() for subject in subjects if subject.pk not in present[pair]]
    through.objects.bulk_create(links)
    return len(links)


CSV_HEADER = ['nom', 'theorie', 'pratique']
CSV_ACTIONS = {'create_csv_preview', 'create_csv_confirm'}


def _csv_rows(text, school):
    """Le contrôle est rejoué sous verrou à la confirmation, sans écrire si une ligne est invalide."""
    catalog = {discipline_name(n) for n in school_subjects(school).values_list('name', flat=True)}
    separator = ';' if ';' in text.partition('\n')[0] else ','
    reader = csv.reader(StringIO(text, newline=''), delimiter=separator, strict=True)
    rows, errors, seen = [], [], {}
    try:
        if [discipline_name(c) for c in next(reader, [])] != CSV_HEADER:
            raise ValidationError('En-tête attendu en première ligne : nom;theorie;pratique.')
        for values in reader:
            if not values:
                continue
            n = reader.line_num
            if n > 501:
                raise ValidationError('Le fichier dépasse 500 lignes de données.')
            if len(values) != len(CSV_HEADER):
                errors.append(f'Ligne {n} · Trois colonnes sont attendues.')
                continue
            form = MatiereForm(dict(zip(CSV_HEADER, values)))
            if not form.is_valid():
                for field, issues in form.errors.items():
                    errors.append(f'Ligne {n} · {form.fields[field].label} · {" ".join(issues)}')
                continue
            data = form.cleaned_data
            key = discipline_name(data['nom'])
            if key in catalog:
                errors.append(f'Ligne {n} · {data["nom"]} existe déjà dans le catalogue.')
            elif key in seen:
                errors.append(f'Ligne {n} · Doublon de la ligne {seen[key]}.')
            else:
                seen[key] = n
                rows.append(dict(data, line=n))
    except csv.Error:
        raise ValidationError(f'Ligne {reader.line_num} · Format CSV invalide.') from None
    if errors:
        raise ValidationError(errors)
    if not rows:
        raise ValidationError('Le fichier ne contient aucune matière.')
    return rows


def _import_csv(request, space, confirm):
    salt = f'matieres.csv.{space.school.pk}.{space.user.pk}'
    if not confirm:
        upload = request.FILES.get('fichier')
        if not upload or not upload.name.lower().endswith('.csv') or upload.size > 128 * 1024:
            raise ValidationError('Choisissez un fichier CSV de 128 Kio au maximum.')
        try:
            text = upload.read().decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValidationError('Enregistrez le fichier en CSV UTF-8 puis réessayez.') from None
        return {'preview': _csv_rows(text, space.school), 'token': signing.dumps(text, salt=salt, compress=True)}

    try:
        text = signing.loads(request.POST.get('token', ''), salt=salt, max_age=900)
    except signing.BadSignature:
        raise ValidationError('Aperçu expiré ou invalide. Chargez à nouveau votre fichier.') from None
    with transaction.atomic():
        InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)
        rows = _csv_rows(text, space.school)
        first = max(1000, (Subject.objects.aggregate(last=Max('subject_code'))['last'] or 0) + 1)
        if first + len(rows) - 1 > 2147483647:
            raise ValidationError('Les codes de matière disponibles sont épuisés.')
        Subject.objects.bulk_create([
            Subject(name=row['nom'], theory_marks=row['theorie'], practical_marks=row['pratique'],
                    subject_code=first + index, created_by=space.user)
            for index, row in enumerate(rows)
        ])
    messages.success(request, f'Import terminé · {len(rows)} matière(s) créée(s).')
    return {}


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def matieres(request):
    space = request.space
    if not space.school or 'profs' in space.denied:
        raise PermissionDenied
    can_create = space.can_create and space.user.institute_id == space.school.pk
    post = request.method == 'POST'
    action = request.POST.get('action')
    csv_context = {}
    if not post and request.GET.get('modele') == 'csv':
        if not can_create:
            raise PermissionDenied
        return HttpResponse('\ufeffnom;theorie;pratique\r\nRobotique;12;8\r\n', content_type='text/csv; charset=utf-8',
                            headers={'Content-Disposition': 'attachment; filename="modele-matieres.csv"'})
    if post:
        if request.POST.get('ecole') != str(space.school.pk):
            raise PermissionDenied
        if action in CSV_ACTIONS:
            if not can_create:
                raise PermissionDenied
            try:
                csv_context = _import_csv(request, space, action == 'create_csv_confirm')
            except ValidationError as exc:
                csv_context = {'import_errors': exc.messages}
            except IntegrityError:
                csv_context = {'import_errors': ['Modification simultanée. Relancez la prévisualisation.']}
            else:
                if action == 'create_csv_confirm':
                    return redirect('school_modules:matieres')
        elif not {'create_subject': can_create, 'edit_subject': space.can_edit,
                'add_programme': space.can_create}.get(action):
            raise PermissionDenied
    catalog = school_subjects(space.school).select_related('created_by')
    edit_id = request.POST.get('modifier') if post and action == 'edit_subject' else request.GET.get('modifier')
    current = selected(catalog, edit_id) if edit_id and (not post or action == 'edit_subject') else None
    if post and action == 'edit_subject' and not current:
        raise PermissionDenied
    if current and (not space.can_edit or not _editable_catalog(space).filter(pk=current.pk).exists()):
        raise PermissionDenied

    initial = dict(nom=current.name, theorie=current.theory_marks, pratique=current.practical_marks) if current else {}
    form = MatiereForm(request.POST if action in ('create_subject', 'edit_subject') else None, initial=initial)
    programme = ProgrammeForm(space, request.POST if post and action == 'add_programme' else None)
    if post and action not in CSV_ACTIONS:
        if action == 'add_programme' and request.POST.get('coefficient') and 'coefficient' not in programme.fields:
            raise PermissionDenied
        active = programme if action == 'add_programme' else form
        if active.is_valid():
            try:
                with transaction.atomic():
                    InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)
                    if active is programme:
                        message = _apply_programme(space, active.cleaned_data)
                    else:
                        message = _save_subject(space, active.cleaned_data, current)
            except ValidationError as exc:
                active.add_error(None, ' '.join(exc.messages))
            except IntegrityError:
                active.add_error(None, 'Une modification simultanée a eu lieu. Rechargez la page avant de réessayer.')
            else:
                messages.success(request, message)
                return redirect('school_modules:matieres')

    query = request.GET.get('q', '').strip()[:50]
    departments = space.departments.order_by('name')
    key = request.GET.get('classe')
    chosen = selected(departments, key) if key else None
    by_subject = defaultdict(dict)
    for subject_id, dept_id, label, term in SubjectGroup.objects.filter(
            department__in=space.departments, subjects__in=catalog, semester__number__lte=3
    ).order_by('department__name', 'semester__number').values_list(
            'subjects', 'department', 'department__name', 'semester__number'):
        by_subject[subject_id].setdefault(dept_id, {'name': label, 'terms': [], 'teachers': set()})['terms'].append(term)
    for link in school_assignments(space.school).filter(subject__in=catalog):
        dept = link.department or (link.batch.department if link.batch_id else None)
        if dept:
            by_subject[link.subject_id].setdefault(
                dept.pk, {'name': dept.name, 'terms': [], 'teachers': set()})['teachers'].add(link.teacher.name)
    if 'coefficients' not in space.denied:
        coefficients = SubjectCoefficient.objects.filter(
            department__in=space.departments, subject__in=catalog).select_related('department')
        for coeff in coefficients:
            row = by_subject[coeff.subject_id].setdefault(
                coeff.department_id, {'name': coeff.department.name, 'terms': [], 'teachers': set()})
            row['coefficient'] = coeff.coefficient
    needle = compact(query)
    family = request.GET.get('famille', '').strip()
    subjects, families = [], set()
    for subject in catalog:
        entry = identify(subject.name)
        subject.family = entry.family if entry else 'Autres matières'
        subject.long_name = (entry.full or entry.name) if entry else ''
        if subject.long_name == subject.name:
            subject.long_name = ''
        families.add(subject.family)
        if family and family != subject.family or chosen and chosen.pk not in by_subject[subject.pk]:
            continue
        names = (subject.name, str(subject.subject_code))
        if entry:
            names += (entry.name, entry.full, *entry.aliases)
        if query and (not needle or not any(needle in compact(name) for name in names)):
            continue
        subjects.append(subject)
    subjects.sort(key=lambda s: (compact(s.name), s.pk))
    editable = set(_editable_catalog(space).values_list('pk', flat=True)) if space.can_edit else set()
    for subject in subjects:
        subject.editable = subject.pk in editable
        subject.local = (not subject.subject_template_id and subject.created_by_id
                         and subject.created_by.institute_id == space.school.pk)
        subject.programmes = ([by_subject[subject.pk][chosen.pk]] if chosen else
                              sorted(by_subject[subject.pk].values(), key=lambda row: row['name']))
        for row in subject.programmes:
            row['teachers'] = sorted(row['teachers'])
            row['terms'] = sorted(set(row['terms']))
    return render(request, 'school_modules/matieres.html', {
        'form': form, 'programme': programme, 'current': current, 'space': space,
        'families': sorted(families), 'family': family, 'class_filter': chosen, 'departments': departments,
        'can_create_subject': can_create, 'subjects': subjects, 'query': query, **csv_context,
    })
