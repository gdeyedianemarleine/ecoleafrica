"""Échéances individuelles et groupées de saisie des moyennes."""
from datetime import date

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone

from .catalogue_enseignants import teacher_accounts
from .models import GradeDeadline, TeacherGradeDeadline, TRIMESTRE_CHOICES
from .planning import school_assignments
from .workspace import management_required


# Notes et affectations partagent le même numéro de période (Semester.number).
PERIODS = (
    (1, '1er Trimestre / 1er Semestre'),
    (2, '2e Trimestre / 2e Semestre'),
    TRIMESTRE_CHOICES[2],
)


class DeadlineForm(forms.Form):
    trimestre = forms.TypedChoiceField(label='Période', choices=PERIODS, coerce=int)
    deadline_date = forms.DateField(label="Date d’expiration", widget=forms.DateInput(
        format='%Y-%m-%d', attrs={'type': 'date'}))
    deadline_time = forms.TimeField(label='Heure (facultative)', required=False,
                                    widget=forms.TimeInput(format='%H:%M:%S', attrs={'type': 'time', 'step': 1}))
    observation = forms.CharField(label='Observation', required=False, max_length=200)


def deadline_state(calendar, personal, now):
    if (calendar and calendar.is_locked) or (personal and personal.is_locked):
        return 'Verrouillée'
    if personal:
        day, hour = personal.deadline_date, personal.deadline_time
        if day < now.date() or (day == now.date() and hour and hour <= now.time()):
            return 'Expirée'
    elif calendar and calendar.institute_id and calendar.entry_deadline and calendar.entry_deadline < now.date():
        # Le calendrier commun n'est qu'indicatif : seule la date fixée par l'école ferme la saisie.
        return 'Expirée'
    return 'Ouverte'


def term_state(space, calendar, personal, now):
    """La direction n'est arrêtée que par le verrou, jamais par la date limite des enseignants."""
    if space.management:
        return 'Verrouillée' if calendar and calendar.is_locked else 'Ouverte'
    return deadline_state(calendar, personal, now)


def teacher_periods(space):
    if space.role != 'teacher':
        return {}
    items = TeacherGradeDeadline.objects.filter(teacher__in=space.teachers)
    return {item.trimestre: item for item in items if not outdated(item, space.session)}


def outdated(item, session):
    """Une échéance d'une année précédente ne ferme pas le même trimestre de l'année en cours."""
    return bool(session and not item.is_locked and item.deadline_date < date(session.year, 8, 1))


@transaction.atomic
def save_deadlines(request, values, ids):
    teachers = list(request.space.teachers.select_for_update().filter(pk__in=ids).order_by('pk'))
    if len(teachers) != len(ids):
        raise PermissionDenied
    term = values['trimestre']
    for teacher in teachers:
        TeacherGradeDeadline.objects.update_or_create(
            teacher=teacher, trimestre=term,
            defaults={'deadline_date': values['deadline_date'], 'deadline_time': values['deadline_time'],
                      'observation': values['observation'], 'set_by': request.user},
        )


@management_required
def teacher_deadlines_view(request):
    space = request.space
    teachers = space.teachers.order_by('name', 'pk')
    action = request.POST.get('action') if request.method == 'POST' else None
    form = DeadlineForm(request.POST if action else None)
    preview = False
    if action and form.is_valid():
        if action in ('bulk_all', 'preview'):
            preview = True
        elif action in ('single', 'apply'):
            ids = request.POST.getlist('teacher')
            if not ids or ids == ['']:
                form.add_error(None, 'Sélectionnez au moins un professeur.')
                preview = action == 'apply'
            elif ((action == 'single' and len(ids) != 1)
                  or any(not i.isdecimal() or len(i) > 18 for i in ids)):
                raise PermissionDenied
            else:
                save_deadlines(request, form.cleaned_data, ids)
                messages.success(request, f'Échéance enregistrée pour {len(ids)} professeur(s).')
                return redirect('school_modules:teacher_deadlines')
        else:
            raise PermissionDenied

    accounts = dict(teacher_accounts(space.school).exclude(employee_or_student_id='').values_list(
        'employee_or_student_id', 'username'))
    deadlines = list(TeacherGradeDeadline.objects.filter(teacher__institute=space.school)
                     .select_related('teacher__designation', 'set_by').order_by('teacher__name', 'trimestre'))
    calendar = GradeDeadline.calendar(space.school)
    now = timezone.localtime()
    for item in deadlines:
        item.period = dict(PERIODS).get(item.trimestre)
        item.login = accounts.get(item.teacher.employee_id)
        item.state = 'Année précédente' if outdated(item, space.session) else deadline_state(
            calendar.get(item.trimestre), item, now)
    if preview:
        term = form.cleaned_data['trimestre']
        assigned = set(school_assignments(space.school).filter(
            Q(semester=None) | Q(semester__number=term),
            Q(department__isnull=False) | Q(batch__isnull=False),
        ).values_list('teacher_id', flat=True))
        current = {d.teacher_id: d for d in deadlines if d.trimestre == term}
        for teacher in teachers:
            teacher.login = accounts.get(teacher.employee_id)
            teacher.assigned = teacher.pk in assigned
            teacher.current = current.get(teacher.pk)
    return render(request, 'school_modules/teacher_deadlines.html', {
        'teachers': teachers, 'trimestres': PERIODS, 'deadlines': deadlines,
        'form': form, 'preview': preview, 'zone': timezone.get_current_timezone_name(),
        'period': dict(PERIODS)[term] if preview else None,
    })
