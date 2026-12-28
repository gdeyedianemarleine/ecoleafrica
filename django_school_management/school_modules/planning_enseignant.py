"""Saisie hebdomadaire à partir des affectations d’un enseignant."""
from collections import Counter
from datetime import time

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from .forms import TimetableForm
from .models import TimetableSlot
from .patrimoine_models import Room
from .planning import courses_for, planning_assignments, selected, teacher_blocks, visible_slots
from .planning_salles import add_warnings, minutes, school_periods, used_rooms
from .workspace import workspace


class LessonForm(forms.Form):
    assignment = forms.ChoiceField(label='Classe et matière', widget=forms.RadioSelect)
    day_of_week = forms.TypedChoiceField(label='Jour', coerce=int, choices=TimetableSlot.DAY_CHOICES)
    # Raccourci de saisie. Seuls les horaires réellement choisis définissent le cours.
    period = forms.ChoiceField(label='Séance', required=False)
    duration = forms.IntegerField(label='Durée (min)', min_value=1, max_value=1439, initial=60)
    start_time = forms.TimeField(label='Début', required=False, input_formats=['%H:%M'],
                                 widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))
    end_time = forms.TimeField(label='Fin', required=False, input_formats=['%H:%M'],
                               widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))
    room = forms.CharField(label='Salle (facultatif)', max_length=50, required=False,
                           widget=forms.TextInput(attrs={'list': 'salles-connues'}))

    def __init__(self, data, courses, periods):
        super().__init__(data)
        self.fields['period'].choices = [('', 'Horaire libre'), *(
            (f'{p.start_time:%H:%M}', f'{p.label} · {p.start_time:%H:%M} – {p.end_time:%H:%M}') for p in periods)]
        self.courses = {str(c.pk): c for c in courses}
        self.fields['assignment'].choices = [(key, c.subject.name) for key, c in self.courses.items()]
        if len(courses) == 1:
            self.initial['assignment'] = courses[0].pk

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        start = data['start_time']
        if data['period']:
            start = time.fromisoformat(data['period'])
            if data['start_time'] and start != data['start_time']:
                self.add_error('period', 'Choisissez « Horaire libre » pour modifier le début.')
                return data
        if not start:
            self.add_error('start_time', 'Choisissez une séance ou une heure de début.')
            return data
        finish = start.hour * 60 + start.minute + data['duration']
        if finish >= 1440:
            self.add_error('duration', 'La séance doit se terminer le même jour.')
        elif data['end_time'] and data['end_time'] != time(*divmod(finish, 60)):
            self.add_error('end_time', 'La fin doit correspondre à la durée saisie.')
        else:
            data['start_time'], data['end_time'] = start, time(*divmod(finish, 60))
        return data

    def save(self, space):
        course = self.courses[self.cleaned_data['assignment']]
        data = {field: self.cleaned_data[field] for field in ('day_of_week', 'start_time', 'end_time', 'room')}
        data.update(teacher=course.teacher_id, subject=course.subject_id,
                    department=course.department_id or course.batch.department_id)
        slot = TimetableForm(data, space=space)
        if not slot.is_valid():
            raise ValidationError([msg for errors in slot.errors.values() for msg in errors])
        return slot.save()


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def teacher_schedule(request):
    space = workspace(request)
    if not space.can_create_schedule:
        raise PermissionDenied
    teachers = space.teachers.order_by('name', 'pk')
    key = request.GET.get('teacher')
    post = request.method == 'POST'
    if post and (not key or request.POST.get('teacher') != key or request.POST.get('action') != 'add_lesson'
                 or request.POST.get('ecole') != str(space.school.pk)):
        raise PermissionDenied
    teacher = selected(teachers, key) if key else None
    context = {'space': space, 'teachers': teachers, 'teacher': teacher}
    if teacher:
        periods = [p for p in school_periods(space.school) if p.teaching]
        labels = {p.start_time: p.label for p in periods}
        with transaction.atomic():
            if post:
                InstituteProfile.objects.select_for_update().get(pk=space.school.pk, active=True)
            courses = courses_for(planning_assignments(space).filter(teacher=teacher))
            form = LessonForm(request.POST if post else None, courses, periods)
            if post and form.is_valid():
                try:
                    slot = form.save(space)
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    messages.success(request, f'{slot.department.name} · {slot.subject.name} · '
                                     f'{slot.get_day_of_week_display()} de {slot.start_time:%H:%M} à {slot.end_time:%H:%M}.')
                    for warning in add_warnings(space.school, space.session, [slot]):
                        messages.warning(request, warning)
                    return redirect(reverse('school_modules:teacher_schedule') + f'?teacher={teacher.pk}')

        week = list(visible_slots(space).filter(teacher=teacher).select_related('department', 'subject'))
        for slot in week:
            slot.period_label = labels.get(slot.start_time, 'Horaire libre')
            slot.minutes = ((slot.end_time.hour - slot.start_time.hour) * 60
                            + slot.end_time.minute - slot.start_time.minute)
        counts = Counter((s.department_id, s.subject_id) for s in week)
        groups = {}
        for course, radio in zip(courses, form['assignment']):
            department = course.department or course.batch.department
            groups.setdefault(department, []).append((radio, counts[department.pk, course.subject_id]))
        lengths = {f'{p.start_time:%H:%M}': minutes(p.end_time) - minutes(p.start_time) for p in periods if p.pk}
        rooms = {**used_rooms(space.school), **dict(Room.objects.filter(institute=space.school).values_list('key', 'name'))}
        context.update(lengths=lengths, rooms=sorted(rooms.values()))
        context.update(form=form, groups=sorted(groups.items(), key=lambda item: item[0].name),
                       week=week, blocks=teacher_blocks(space).filter(teacher=teacher))
    return render(request, 'school_modules/planning_enseignant.html', context)
