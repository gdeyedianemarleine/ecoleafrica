"""Barèmes scolaires partagés par niveau et série, dans l'établissement actif."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from .disciplines import discipline_name
from .models import LevelCoefficient, SubjectCoefficient
from .planning import school_subjects, selected
from .school_setup import CYCLES
from .views_stats_inscription import _division
from .workspace import management_required


def level_of(name):
    return _division(name)[0]


def groups_for(school):
    grouped = defaultdict(list)
    for pk, name in school.departments.order_by('name').values_list('pk', 'name'):
        grouped[level_of(name)].append(pk)
    return grouped


def defaults(level, subjects):
    from .management.commands.seed_ecole_referentiel import COEFFICIENTS_BY_LEVEL

    mapping = COEFFICIENTS_BY_LEVEL.get(level, {})
    values = {discipline_name(name): Decimal(value) for name, value in mapping.items()}
    return {subject.pk: values[discipline_name(subject.name)] for subject in subjects
            if discipline_name(subject.name) in values}


def level_grid(school, groups):
    index = {pk: level for level, ids in groups.items() for pk in ids}
    values = defaultdict(set)
    weights = {}
    for dept, subject, value in SubjectCoefficient.objects.filter(
        department__institute=school, department_id__in=index.keys()
    ).values_list('department_id', 'subject_id', 'coefficient'):
        values[index[dept], subject].add(value)
        weights[dept, subject] = value
    overrides = {}
    for level, subject, value in LevelCoefficient.objects.filter(institute=school).values_list(
            'level', 'subject_id', 'coefficient'):
        overrides[level, subject] = value
    return values, overrides, weights


def weights_for(school, department_id=None):
    """Un réglage de niveau prime sur les anciens barèmes sans modifier leurs lignes."""
    groups = groups_for(school)
    if department_id is not None:
        groups = {level: ids for level, ids in groups.items() if department_id in ids}
    values, overrides, weights = level_grid(school, groups)
    # En cas de divergence historique, préserver chaque ancienne valeur jusqu’à arbitrage.
    shared = {key: next(iter(items)) for key, items in values.items() if len(items) == 1}
    shared.update(overrides)
    for (level, subject), value in shared.items():
        for pk in groups.get(level, []):
            weights[pk, subject] = value
    if department_id is not None:
        return {subject: value for (pk, subject), value in weights.items() if pk == department_id}
    return weights


def parse_value(raw):
    return forms.DecimalField(min_value=0, max_digits=4, decimal_places=1).clean(raw.strip().replace(',', '.'))


def save_grid(data, subjects):
    changes = {}
    for subject in subjects:
        key = f'coef_{subject.pk}'
        raw = data.get(key, '').strip()
        if not raw:
            continue
        try:
            value = parse_value(raw)
        except ValidationError:
            raise ValidationError(f'{subject.name} · saisissez une valeur entre 0 et 999,9 avec une décimale au maximum.')
        changes[subject.pk] = value
    return changes


def store_levels(school, changes):
    LevelCoefficient.objects.bulk_create([
        LevelCoefficient(institute=school, level=level, subject_id=subject, coefficient=value)
        for (level, subject), value in changes.items()
    ], update_conflicts=True, unique_fields=['institute', 'level', 'subject'],
        update_fields=['coefficient', 'modified'])


def count_levels(school):
    legacy, overrides, _ = level_grid(school, groups_for(school))
    return len(legacy.keys() | overrides.keys())


def available_levels(groups):
    ordered = [level for cycle in CYCLES.values() for level in cycle]
    return ordered + sorted(groups.keys() - set(ordered))


def handle_changes(request, space, groups, subjects, level, grid, overrides):
    data = request.POST
    action = data.get('action', 'save_one')
    if action in ('delete_one', 'delete_level'):
        if space.permissions and not space.permissions.can_delete:
            raise PermissionDenied
        if action == 'delete_one':
            old = selected(SubjectCoefficient.objects.filter(
                department__institute=space.school, subject__in=subjects).select_related('department'),
                data.get('coeff_id'))
            level, subject = level_of(old.department.name), old.subject_id
        else:
            subject = selected(subjects, data.get('subject')).pk
        LevelCoefficient.objects.filter(institute=space.school, level=level, subject_id=subject).delete()
        messages.success(request, f'{level} · Coefficient retiré pour tout le niveau.')
        return level
    if not space.can_edit:
        raise PermissionDenied
    if action == 'apply_mena_defaults':
        targets = [level] if data.get('level') else available_levels(groups)
        changes = {(label, pk): value for label in targets for pk, value in defaults(label, subjects).items()
                   if (label, pk) not in grid}
    elif action == 'save_one':
        if not data.get('level') and not data.get('department'):
            raise PermissionDenied
        if data.get('department'):
            department = selected(space.departments, data.get('department'))
            if data.get('level') and level != level_of(department.name):
                raise PermissionDenied
            level = level_of(department.name)
        subject = selected(subjects, data.get('subject'))
        changes = {(level, subject.pk): parse_value(data.get('coefficient', ''))}
    elif action == 'save_grid':
        changes = {(level, pk): value for pk, value in save_grid(data, subjects).items()
                   if overrides.get((level, pk)) != value}
    else:
        raise PermissionDenied
    store_levels(space.school, changes)
    messages.success(request, f'{len(changes)} coefficient(s) mis à jour.' if changes else 'Aucune modification.')
    return level


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def subject_coefficients_view(request):
    from .views_academic import MENA_HORAIRES_TABLE

    space = request.space
    post = request.method == 'POST'
    if 'coefficients' in space.denied:
        raise PermissionDenied
    if post:
        if request.POST.get('ecole', str(space.school.pk)) != str(space.school.pk):
            raise PermissionDenied
        InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)
    groups = groups_for(space.school)
    levels = available_levels(groups)
    subjects = school_subjects(space.school)
    initial = next((name for name in levels if name in groups), '6ème')
    level = (request.POST if post else request.GET).get('level') or initial
    if (post and request.POST.get('action') in ('save_grid', 'delete_level')
            and (not request.POST.get('level') or not request.POST.get('ecole'))):
        raise PermissionDenied
    if level and level not in levels:
        raise Http404
    legacy, overrides, _ = level_grid(space.school, groups)
    grid = {**legacy, **{key: {val} for key, val in overrides.items()}}
    snapshot = sorted((pk, sorted(values)) for (name, pk), values in grid.items() if name == level)
    revision = sha256(repr((level, snapshot)).encode()).hexdigest()
    if post:
        if request.POST.get('revision', revision) != revision:
            messages.error(request, 'Le barème a changé. Vérifiez les valeurs actuelles avant de les modifier.')
            return redirect(reverse('school_modules:subject_coefficients') + '?' + urlencode({'level': level}))
        try:
            level = handle_changes(request, space, groups, subjects, level, grid, overrides)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            return redirect(reverse('school_modules:subject_coefficients') + '?' + urlencode({'level': level}))

    suggestions = defaults(level, subjects)
    rows = []
    for subject in subjects:
        values = grid.get((level, subject.pk), set())
        value = next(iter(values)) if len(values) == 1 else None
        rows.append({
            'subject': subject, 'saved': (level, subject.pk) in overrides, 'values': sorted(values),
            'legacy': (level, subject.pk) in legacy,
            'value': request.POST.get(f'coef_{subject.pk}', str(value) if value is not None else ''),
            'suggested': suggestions.get(subject.pk),
        })
    return render(request, 'school_modules/subject_coefficients.html', {
        'revision': revision, 'space': space, 'level': level, 'rows': rows, 'class_count': len(groups.get(level, [])),
        'levels': levels, 'mena_horaires': MENA_HORAIRES_TABLE, 'has_defaults': bool(suggestions),
        'can_delete': not space.permissions or space.permissions.can_delete,
    })
