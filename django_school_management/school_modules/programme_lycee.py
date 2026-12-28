"""Programmes du lycée général et options décidées par l’établissement."""
from collections import defaultdict

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup
from .catalogue_matieres import add_subjects
from .disciplines import identify
from .fee_rules import level_code
from .planning import school_subjects
from .views_stats_inscription import _division
from .workspace import management_required

LEVELS = {level_code(f'{grade} {series}'): f'{grade} {series}'
          for grade in ('2nde', '1ère', 'Tle') for series in 'ACD'}
LEVEL_KEYS = {label: key for key, label in LEVELS.items()}
# Progressions DPFC 2026–2027. Les choix de langue et d'art restent propres à l’école.
# La seconde D est une variante locale de la seconde C.
COMMON = (101, 109, 108, 105, 107, 114)
OPTIONS = (110, 111, 115, 116, 117, 118, 119)


def curriculum(key):
    core = COMMON
    if key != 'TleA':
        core += (106,)
    if not key.startswith('2nde'):
        core += (112,)
    return core


def lycee_level(name):
    return LEVEL_KEYS.get(_division(name)[0])


def subject_options(catalog, key):
    available = {}
    for subject in catalog:
        entry = identify(subject.name)
        if entry:
            available.setdefault(entry.code, subject)
    core = curriculum(key)
    return ([available[c] for c in core if c in available],
            [available[c] for c in OPTIONS if c in available])


class ProgrammeLyceeForm(forms.Form):
    classes = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple)
    matieres = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple)
    trimestres = forms.TypedMultipleChoiceField(
        coerce=int, choices=((1, 'T1'), (2, 'T2'), (3, 'T3')),
        widget=forms.CheckboxSelectMultiple, initial=[1, 2, 3],
    )

    def __init__(self, classes, core, options, data=None):
        super().__init__(data)
        self.fields['classes'].choices = [(d.pk, d.nom_classe) for d in classes]
        self.fields['classes'].initial = [d.pk for d in classes]
        self.fields['matieres'].choices = [(s.pk, s.name) for s in core + options]
        self.fields['matieres'].initial = [s.pk for s in core]


@transaction.atomic
def apply(space, key, values):
    InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)
    ids = set(map(int, values['classes']))
    classes = list(space.departments.select_for_update().filter(pk__in=ids))
    if len(classes) != len(ids) or any(lycee_level(d.name) != key for d in classes):
        raise PermissionDenied
    catalog = school_subjects(space.school).select_for_update(of=('self',))
    core, options = subject_options(catalog, key)
    wanted = set(map(int, values['matieres']))
    selected = [s for s in core + options if s.pk in wanted]
    if len(selected) != len(wanted):
        raise PermissionDenied
    return add_subjects(space, classes, selected, values['trimestres'], preserve_aliases=True)


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def lycee(request):
    space = request.space
    if 'profs' in space.denied:
        raise PermissionDenied
    key = request.GET.get('niveau', '2ndeA')
    if key not in LEVELS:
        raise Http404
    post = request.method == 'POST'
    if post and (not space.can_create or request.POST.get('action') != 'add_lycee'
                 or request.POST.get('ecole') != str(space.school.pk) or request.POST.get('niveau') != key):
        raise PermissionDenied

    by_level = defaultdict(list)
    for department in space.populated_departments():
        by_level[lycee_level(department.name)].append(department)
    classes = by_level[key]
    catalog = school_subjects(space.school)
    core, options = subject_options(catalog, key)
    form = ProgrammeLyceeForm(classes, core, options, request.POST if post else None)
    if post and form.is_valid():
        try:
            added = apply(space, key, form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error(None, 'Modification simultanée. Rechargez la page avant de réessayer.')
        else:
            if added:
                messages.success(request, f'{LEVELS[key]} · {added} ajout(s) au total pour les classes et trimestres choisis.')
            else:
                messages.info(request, 'Toutes les matières cochées figurent déjà au programme.')
            return redirect(reverse('school_modules:programme_lycee') + '?niveau=' + key)

    coverage = defaultdict(lambda: defaultdict(set))
    rows = SubjectGroup.objects.filter(
        department__in=classes, subjects__in=catalog, semester__number__in=[1, 2, 3],
    ).values_list('department_id', 'semester__number', 'subjects__name')
    for pk, term, name in rows:
        coverage[pk][term].add(name)
    for department in classes:
        department.terms = [sorted(coverage[department.pk][term]) for term in (1, 2, 3)]
    items = list(form['matieres'])
    return render(request, 'school_modules/programme_lycee.html', {
        'space': space, 'key': key, 'level': LEVELS[key], 'classes': classes, 'form': form,
        'levels': [(k, label, len(by_level[k])) for k, label in LEVELS.items()],
        'core': items[:len(core)], 'options': items[len(core):],
        'incomplete': len(core) < len(curriculum(key)),
        'lv2': key.startswith('2nde') or key.endswith('A'),
    })
