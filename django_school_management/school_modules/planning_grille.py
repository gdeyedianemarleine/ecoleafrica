"""Grille hebdomadaire par classe, enseignant ou salle, et plages horaires de l'école."""
from collections import Counter
from datetime import datetime, timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from .forms import TimetableForm
from .models import TeacherUnavailability, TimetableSlot
from .patrimoine_models import Room, TimetablePeriod, room_key
from .planning import courses_for, for_class, pdf_targets, planning_assignments, selected, visible_slots
from .planning_salles import add_warnings, free_rooms, minutes, school_periods, used_rooms
from .services_reinscription import class_headcount
from .workspace import workspace

VIEWS = {'classe': 'department', 'enseignant': 'teacher', 'salle': 'salle'}
DAYS = TimetableSlot.DAY_CHOICES


def lock(space):
    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)


class SlotQuery(forms.Form):
    jour = forms.TypedChoiceField(coerce=int, choices=DAYS)
    debut = forms.TimeField(input_formats=['%H:%M'])
    fin = forms.TimeField(input_formats=['%H:%M'])

    def clean(self):
        data = super().clean()
        if not self.errors and data['debut'] >= data['fin']:
            raise ValidationError('La fin doit suivre le début.')
        return data


def grid_rows(periods, week):
    """Une ligne par plage. Un cours long reste visible sur chaque plage couverte."""
    rows, placed = [], set()
    for period in periods:
        cells = []
        for day, label in DAYS:
            lessons = [s for s in week if s.day_of_week == day
                       and s.start_time < period.end_time and s.end_time > period.start_time]
            if period.teaching:
                placed.update(s.pk for s in lessons)
            else:
                lessons = []
            cells.append((day, label, [(s, s.start_time < period.start_time) for s in lessons]))
        rows.append({'period': period, 'cells': cells})
    others = [s for s in week if s.pk not in placed]
    if others:
        rows.append({'period': None, 'cells': [
            (day, label, [(s, False) for s in others if s.day_of_week == day]) for day, label in DAYS]})
    return rows


def lesson_form(space, department, courses, query, slot, bound):
    """Choix utiles pour ce créneau précis : matière avec son professeur, salles réellement libres."""
    day, start, end = query['jour'], query['debut'], query['fin']
    overlap = dict(day_of_week=day, start_time__lt=end, end_time__gt=start)
    exclude = slot.pk if slot else None
    busy = set(TimetableSlot.objects.filter(
        department__institute=space.school, **overlap).exclude(pk=exclude).values_list('teacher_id', flat=True))
    busy.update(TeacherUnavailability.objects.filter(
        teacher__institute=space.school, **overlap).values_list('teacher_id', flat=True))
    size = class_headcount(department, space.session)
    rooms = free_rooms(space.school, department, size, day, start, end, exclude)
    if bound:
        room, course = bound.get('room', ''), bound.get('assignment', '')
    elif slot:
        room = slot.room
        course = next((str(c.pk) for c in courses
                       if (c.teacher_id, c.subject_id) == (slot.teacher_id, slot.subject_id)), '')
    else:
        room = next((r.name for r in rooms if r.usual and not r.small), '')
        course = str(courses[0].pk) if len(courses) == 1 else ''
    options = [{
        'value': r.name,
        'label': r.name + (f' · {r.capacity} place{"s" if r.capacity > 1 else ""}' if r.capacity else '')
                 + (f' · trop petite pour {size} élèves' if r.small else ''),
    } for r in rooms]
    key = room_key(room)
    match = next((r.name for r in rooms if r.key == key), None)
    if match:
        room = match
    elif key:
        # Ancien nom de salle ou choix refusé : le conserver visible.
        options.insert(0, {'value': room, 'label': f'{room} · non proposée'})
    return {
        'slot': slot, 'day': day, 'start': start, 'end': end, 'course': course, 'room': room,
        'rooms': options, 'headcount': size,
        'courses': [(c, c.teacher_id in busy) for c in courses],
        'busy': [c.pk for c in courses if c.teacher_id in busy],
    }


def save_lesson(request, space, department, courses, slot):
    data = {key: request.POST.get(key, '') for key in ('day_of_week', 'start_time', 'end_time', 'room')}
    course = next((c for c in courses if str(c.pk) == request.POST.get('assignment')), None)
    if not course:
        raise ValidationError('Choisissez une matière attribuée à un professeur dans cette classe.')
    data.update(department=department.pk, teacher=course.teacher_id, subject=course.subject_id)
    form = TimetableForm(data, instance=slot, space=space)
    if not form.is_valid():
        raise ValidationError([error for errors in form.errors.values() for error in errors])
    return form.save()


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def schedule_grid(request):
    space = workspace(request)
    if not space.school or not space.can_plan:
        raise PermissionDenied
    classes, teachers = pdf_targets(space)
    personal = space.role in ('teacher', 'student')
    rooms = Room.objects.none() if personal else Room.objects.filter(institute=space.school)
    targets = {'classe': classes, 'enseignant': teachers, 'salle': rooms}
    modes = [mode for mode in VIEWS if mode in ('classe', 'enseignant') and targets[mode].exists() or
             mode == 'salle' and not personal]
    mode = next((m for m in VIEWS if request.GET.get(m)), None) or request.GET.get('vue')
    if not request.GET.get(mode) and mode not in modes:
        mode = modes[0] if modes else 'classe'
    key = request.GET.get(mode)
    if key:
        target = selected(targets[mode], key)
    else:
        # Une seule possibilité : l'afficher sans demander de la choisir.
        only = list(targets[mode][:2])
        target = only[0] if len(only) == 1 else None

    planner = space.management or space.role in ('academic_officer', 'directeur_etudes')
    rights = space.permissions
    can_add = planner and space.can_create
    can_edit = planner and space.can_edit
    can_delete = planner and (not rights or rights.can_delete)
    url = reverse('school_modules:schedule_grid')
    here = f'{url}?{urlencode({mode: target.pk})}' if target else url
    editing = target is not None and mode == 'classe'
    courses, form, errors = [], None, []
    slots = visible_slots(space)

    if request.method == 'POST' and not (editing and key and planner):
        raise PermissionDenied
    if editing and planner:
        courses = sorted(courses_for(for_class(planning_assignments(space), target)),
                         key=lambda c: (c.subject.name, c.teacher.name))
    if request.method == 'POST':
        action = request.POST.get('action')
        if not {'add_lesson': can_add, 'edit_lesson': can_edit, 'delete_lesson': can_delete}.get(action):
            raise PermissionDenied
        with transaction.atomic():
            lock(space)
            slot = None
            if action != 'add_lesson':
                slot = selected(slots.filter(department=target), request.POST.get('slot_id'))
            if action == 'delete_lesson':
                slot.delete()
                messages.success(request, 'Cours retiré de la semaine.')
                return redirect(here)
            try:
                with transaction.atomic():
                    saved = save_lesson(request, space, target, courses, slot)
            except ValidationError as exc:
                errors = list(dict.fromkeys(exc.messages))
            else:
                messages.success(request, f'{saved.subject.name} · {saved.teacher.name} · '
                                 f'{saved.get_day_of_week_display()} de {saved.start_time:%H:%M} à {saved.end_time:%H:%M}.')
                for warning in add_warnings(space.school, space.session, [saved]):
                    messages.warning(request, warning)
                return redirect(here)
        if slot:
            slot = slots.get(pk=slot.pk)
        query = SlotQuery({'jour': request.POST.get('day_of_week'), 'debut': request.POST.get('start_time'),
                           'fin': request.POST.get('end_time')})
        if query.is_valid():
            form = lesson_form(space, target, courses, query.cleaned_data, slot, request.POST)
    elif editing and planner and (request.GET.get('cours') or 'jour' in request.GET):
        slot = None
        if request.GET.get('cours'):
            slot = selected(slots.filter(department=target), request.GET['cours'])
        query = SlotQuery({
            'jour': request.GET.get('jour') or (slot and slot.day_of_week),
            'debut': request.GET.get('debut') or (slot and slot.start_time.strftime('%H:%M')),
            'fin': request.GET.get('fin') or (slot and slot.end_time.strftime('%H:%M')),
        })
        if query.is_valid() and (can_edit if slot else can_add):
            form = lesson_form(space, target, courses, query.cleaned_data, slot, None)
        if 'salles' in request.GET:
            return JsonResponse({
                'rooms': form['rooms'] if form else [], 'busy': form['busy'] if form else [],
                'valid': bool(form),
            })

    week = []
    if target:
        week = slots.select_related('department', 'subject', 'teacher').order_by('day_of_week', 'start_time', 'pk')
        week = [s for s in week if room_key(s.room) == target.key] if mode == 'salle' else list(
            week.filter(**{VIEWS[mode]: target}))
    counts = {}
    if not target and mode != 'salle':
        counts = dict(slots.order_by().values_list(VIEWS[mode]).annotate(total=Count('pk')))
    elif not target:
        counts = Counter(room_key(name) for name in slots.values_list('room', flat=True))
    total = sum(minutes(s.end_time) - minutes(s.start_time) for s in week)
    periods = school_periods(space.school)
    return render(request, 'school_modules/planning_grille.html', {
        'space': space, 'mode': mode, 'modes': modes, 'target': target, 'days': DAYS,
        'choices': [(item, counts.get(item.key if mode == 'salle' else item.pk, 0)) for item in targets[mode]],
        'rows': grid_rows(periods, week) if target else [], 'defined': bool(periods[0].pk),
        'week': week, 'hours': f'{total // 60} h {total % 60:02}', 'form': form, 'errors': errors, 'here': here,
        'can_add': can_add and editing and bool(courses), 'can_edit': can_edit and editing,
        'can_delete': can_delete and editing, 'planner': planner, 'courses': courses,
        'warnings': add_warnings(space.school, space.session, week) if planner else [],
        'has_rooms': rooms.exists(), 'known_rooms': used_rooms(space.school).values() if form else [],
        'pdf_key': VIEWS[mode],
    })


class PeriodForm(forms.ModelForm):
    class Meta:
        model = TimetablePeriod
        fields = ['label', 'kind', 'start_time', 'end_time']
        widgets = {key: forms.TimeInput(format='%H:%M', attrs={'type': 'time'}) for key in ('start_time', 'end_time')}


def next_period(periods):
    """Enchaîner : la plage suivante commence à la fin de la précédente et dure autant qu'un cours."""
    lessons = [p for p in periods if p.teaching]
    initial = {'label': f'Heure {len(lessons) + 1}', 'kind': 'cours'}
    if periods:
        last = periods[-1]
        initial['start_time'] = last.end_time
        if last.kind == TimetablePeriod.Kind.NOON or any(p.kind == 'apres_midi' for p in periods):
            initial['kind'] = 'apres_midi'
        if lessons:
            length = minutes(lessons[-1].end_time) - minutes(lessons[-1].start_time)
            if minutes(last.end_time) + length < 1440:
                initial['end_time'] = (datetime.combine(datetime.min, last.end_time) + timedelta(minutes=length)).time()
    return initial


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def schedule_periods(request):
    space = workspace(request)
    if not space.school or not (space.can_plan and (
            space.management or space.role in ('academic_officer', 'directeur_etudes'))):
        raise PermissionDenied
    periods = TimetablePeriod.objects.filter(institute=space.school)
    rights = space.permissions
    allowed = {'add_period': space.can_create, 'edit_period': space.can_edit,
               'delete_period': not rights or rights.can_delete}
    action = request.POST.get('action')
    if request.method == 'POST' and not allowed.get(action):
        raise PermissionDenied
    with transaction.atomic():
        if request.method == 'POST':
            lock(space)
        key = request.POST.get('period') if action in ('edit_period', 'delete_period') else request.GET.get('modifier')
        editing = selected(periods, key) if key or action in ('edit_period', 'delete_period') else None
        if action == 'delete_period':
            editing.delete()
            messages.success(request, 'Plage retirée. Les cours déjà placés sont conservés.')
            return redirect('school_modules:schedule_periods')
        form = PeriodForm(request.POST if action else None, instance=editing or TimetablePeriod(institute=space.school),
                          initial=None if editing else next_period(list(periods)))
        if action and form.is_valid():
            form.save()
            messages.success(request, f'Plage « {form.instance.label} » enregistrée.')
            return redirect('school_modules:schedule_periods')
    return render(request, 'school_modules/plages_horaires.html', {
        'space': space, 'periods': periods, 'form': form, 'editing': editing,
        'can_save': allowed['edit_period' if editing else 'add_period'],
        'can_edit': allowed['edit_period'], 'can_delete': allowed['delete_period'],
    })
