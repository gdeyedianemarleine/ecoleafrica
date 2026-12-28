"""Suivi du nombre d'évaluations par classe et trimestre (circulaire n° 3034, 2026-2027)."""
from collections import defaultdict

from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from django_school_management.result.models import SubjectGroup
from . import evaluations
from .coefficients import level_of
from .models import TRIMESTRE_CHOICES, EvaluationMark
from .planning import school_subjects, selected
from .referentiel_secondaire import EVALUATIONS, YEAR, rhythm
from .secondaire import Rules
from .workspace import management_required


def count(columns):
    """(devoirs, interrogations) d'une liste de couples date et barème ; seul le barème /40 est un devoir."""
    tests = sum(scale == 40 for _, scale in columns)
    return tests, len(columns) - tests


def follow(space, department, term):
    level = level_of(department.name)
    if level not in EVALUATIONS or not Rules(space.school).applies(department.name):
        return None
    subjects = {s.pk: s.name for s in school_subjects(space.school)}
    done = defaultdict(set)
    if evaluations.available():
        for subject, day, scale in EvaluationMark.objects.filter(
            evaluated_on__isnull=False, result__semester__number=term, result__subject__in=subjects,
            result__student__in=space.students.filter(
                ac_session=space.session, admission_student__choosen_department=department),
        ).values_list('result__subject', 'evaluated_on', 'scale').distinct():
            done[subject].add((day, scale))
    programme = set(SubjectGroup.objects.filter(
        department=department, semester__number=term).values_list('subjects', flat=True))
    rows = []
    for pk in sorted((programme | done.keys()) & subjects.keys(), key=lambda key: subjects[key].casefold()):
        row = rhythm(level, subjects[pk], *count(done[pk]))
        if row:
            rows.append(dict(row, subject=subjects[pk]))
    return rows


@management_required
@never_cache
@require_safe
def suivi_evaluations(request):
    space = request.space
    if not space.school or not space.can_grade or 'notes' in space.denied:
        raise PermissionDenied
    rules = Rules(space.school)
    classes = [d for d in space.departments.order_by('name') if level_of(d.name) in EVALUATIONS and rules.applies(d.name)]
    chosen = None
    if request.GET.get('classe'):
        chosen = selected(space.departments, request.GET['classe'])
    elif len(classes) == 1:
        chosen = classes[0]
    term = int(request.GET['trimestre']) if request.GET.get('trimestre') in ('1', '2', '3') else 1
    rows = follow(space, chosen, term) if chosen else []
    return render(request, 'school_modules/suivi_evaluations.html', dict(
        space=space, classes=classes, chosen=chosen, term=term, terms=TRIMESTRE_CHOICES, rows=rows, year=YEAR,
        reached=sum(row['reached'] for row in rows or [])))
