"""Simulation locale des absences. Aucun changement du planning publié."""
from collections import defaultdict
from datetime import date

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .models import TeacherUnavailability
from .planning import school_assignments, school_subjects, visible_slots


def duration(slot):
    return (slot.end_time.hour - slot.start_time.hour) * 60 + slot.end_time.minute - slot.start_time.minute


def overlaps(slot, intervals):
    return any(start < slot.end_time and end > slot.start_time for start, end in intervals)


def analyse(space, absent, day):
    teachers = {t.pk: t for t in space.teachers.order_by('name', 'pk')}
    specialists = defaultdict(set)
    familiar = defaultdict(set)
    for assignment in school_assignments(space.school):
        specialists[assignment.subject_id].add(assignment.teacher_id)
        department = assignment.department_id or (assignment.batch and assignment.batch.department_id)
        familiar[department].add(assignment.teacher_id)

    busy = defaultdict(list)
    load = defaultdict(int)
    for block in TeacherUnavailability.objects.filter(teacher__institute=space.school):
        busy[block.day_of_week, block.teacher_id].append((block.start_time, block.end_time))
    week = list(visible_slots(space).select_related('department', 'subject', 'teacher')
                .order_by('day_of_week', 'start_time', 'pk'))
    for slot in week:
        busy[slot.day_of_week, slot.teacher_id].append((slot.start_time, slot.end_time))
        load[slot.teacher_id] += duration(slot)

    # Un cours d'une matière hors périmètre occupe le professeur sans être affiché.
    allowed = set(school_subjects(space.school).values_list('pk', flat=True))
    risks, affected = [], []
    for slot in week:
        if slot.subject_id not in allowed:
            continue
        pool = specialists[slot.subject_id].intersection(teachers) - {slot.teacher_id}
        free = {pk for pk in pool if not overlaps(slot, busy[slot.day_of_week, pk])}
        if not slot.teacher_id or not free:
            if not slot.teacher_id:
                reason = 'Aucun titulaire'
            elif not pool:
                reason = 'Aucun autre enseignant affecté à cette matière'
            else:
                reason = 'Tous les autres enseignants de la matière sont occupés'
            risks.append((slot, reason))
        if day == slot.day_of_week and slot.teacher_id in absent:
            affected.append((slot, free - absent))

    # Traiter les créneaux les plus contraints avant de répartir la charge.
    reserved = defaultdict(list)
    rows = []
    covered = minutes = 0
    for slot, options in sorted(affected, key=lambda pair: len(pair[1])):
        available = [pk for pk in options if not overlaps(slot, reserved[pk])]
        if not available:
            reason = 'Déjà mobilisé sur un remplacement simultané' if options else 'Aucun spécialiste disponible'
            rows.append((slot, None, reason))
            continue
        known = familiar[slot.department_id]
        chosen = min(available, key=lambda pk: (pk not in known, load[pk], teachers[pk].name, pk))
        reserved[chosen].append((slot.start_time, slot.end_time))
        load[chosen] += duration(slot)
        covered += 1
        minutes += duration(slot)
        reason = 'Connaît la classe' if chosen in known else 'Enseigne la matière'
        rows.append((slot, teachers[chosen], reason))
    rows.sort(key=lambda row: (row[0].start_time, row[0].pk))
    return dict(teachers=teachers.values(), risks=risks, rows=rows, covered=covered,
                missing=len(rows) - covered, minutes=minutes, week_count=len(week))


@never_cache
def continuity_view(request, space, can_edit):
    if not can_edit or not space.school:
        raise PermissionDenied
    absent = set()
    keys = set(request.GET.getlist('absent'))
    if keys:
        if any(not key.isascii() or not key.isdecimal() or len(key) > 18 for key in keys):
            raise PermissionDenied
        absent = {int(key) for key in keys}
        if space.teachers.filter(pk__in=absent).count() != len(absent):
            raise PermissionDenied
    target = timezone.localdate()
    error = ''
    if 'date' in request.GET:
        try:
            target = date.fromisoformat(request.GET['date'])
        except ValueError:
            error = 'Choisissez une date valide.'
        if not error and target.isoweekday() == 7:
            error = 'Le planning couvre uniquement le lundi au samedi.'
        if not error and not absent:
            error = 'Sélectionnez au moins un enseignant absent.'
    elif absent:
        error = 'Choisissez une date.'
    context = analyse(space, absent, None if error else target.isoweekday())
    page = Paginator(context.pop('risks'), 12).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    context.update(page=page, query=params.urlencode(), absent=absent, target=target, error=error)
    return render(request, 'school_modules/continuity.html', context)
