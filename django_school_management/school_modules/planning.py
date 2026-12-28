"""Affectations et propositions de cours récurrents pour une école."""
import hashlib
from collections import Counter, defaultdict
from datetime import time
from itertools import chain

from django import forms
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404

from django_school_management.academics.models import Semester, Subject
from django_school_management.students.models import Student
from .disciplines import identify
from .patrimoine_models import room_key
from .models import CYCLE_CHOICES, TeacherAssignment, TeacherUnavailability, TimetableSlot


def school_subjects(school):
    # Le catalogue national est partagé, les matières créées localement restent privées.
    subjects = Subject.objects.filter(
        Q(created_by__institute=school) | Q(created_by__institute=None) | Q(subject_template__isnull=False)
    ).filter(Q(instructor__institute=school) | Q(instructor=None)).order_by('name', 'pk')
    # Une variante locale antérieure prime sur le modèle prérempli, sans changer sa clé.
    if school:
        local = subjects.filter(
            Q(created_by__institute=school) | Q(instructor__institute=school), subject_template=None,
        ).values_list('name', flat=True)
        replaced = {entry.template_code for name in local if (entry := identify(name))}
        if replaced:
            subjects = subjects.exclude(subject_template__code__in=replaced, created_by=None, instructor=None)
    return subjects


def school_assignments(school):
    return TeacherAssignment.objects.filter(
        Q(department=None) | Q(department__institute=school),
        Q(batch=None) | Q(batch__department__institute=school),
        teacher__institute=school, subject__in=school_subjects(school),
    ).select_related('teacher', 'subject', 'department', 'batch__department').order_by(
        'teacher__name', 'department__name', 'subject__name', 'pk'
    )


def planning_assignments(space):
    """La préparation des affectations reste possible avant l’arrivée des élèves."""
    departments = space.populated_departments()
    populated_batches = Student.objects.filter(
        ac_session=space.session, batch__year=space.session, batch__department__in=departments,
        admission_student__choosen_department_id=F('batch__department_id'),
    ).order_by().values('batch_id')
    return school_assignments(space.school).filter(
        Q(department__in=departments, batch=None)
        | (Q(batch__in=populated_batches) & (Q(department=None) | Q(department_id=F('batch__department_id'))))
    )


def for_class(assignments, department):
    return assignments.filter(
        Q(department=department, batch=None) | Q(batch__department=department, department=None)
        | Q(batch__department=department, department=department)
    )


def selected(queryset, key):
    if not key or not key.isdecimal() or len(key) > 18:
        raise Http404
    return get_object_or_404(queryset, pk=key)


def validate_distinct_subjects(subjects):
    from .teaching_rules import discipline_name

    names = {discipline_name(subject.name) for subject in subjects}
    templates = [subject.subject_template_id for subject in subjects if subject.subject_template_id]
    if len(names) != len(subjects) or len(set(templates)) != len(templates):
        raise forms.ValidationError('La sélection contient plusieurs fois la même discipline.')


class BulkAssignmentForm(forms.Form):
    department = forms.ModelMultipleChoiceField(queryset=None)
    subjects = forms.ModelMultipleChoiceField(queryset=None)
    semester = forms.ModelChoiceField(queryset=Semester.objects.filter(number__in=(1, 2, 3)), required=False)
    cycle = forms.ChoiceField(choices=CYCLE_CHOICES, required=False)

    def __init__(self, data, *, space, teacher):
        super().__init__(data)
        self.teacher = teacher
        self.fields['department'].queryset = space.departments
        self.fields['subjects'].queryset = school_subjects(space.school)

    def clean_subjects(self):
        subjects = self.cleaned_data['subjects']
        validate_distinct_subjects(subjects)
        existing = set(self.teacher.class_assignments.values_list('subject_id', flat=True))
        if len(existing.union(s.pk for s in subjects)) > TeacherAssignment.MAX_SUBJECTS:
            raise forms.ValidationError(f'Chaque professeur peut enseigner {TeacherAssignment.MAX_SUBJECTS} matières distinctes au maximum.')
        return subjects

    @transaction.atomic
    def save(self):
        created = 0
        for dept in self.cleaned_data['department']:
            for subject in self.cleaned_data['subjects']:
                _, new = TeacherAssignment.objects.get_or_create(
                    teacher=self.teacher, department=dept, subject=subject,
                    semester=self.cleaned_data['semester'], batch=None,
                    defaults={'cycle': self.cleaned_data['cycle'] or 'SECONDAIRE GENERAL'},
                )
                created += new
        return created


def can_manage_unavailability(space):
    return (
        space.can_plan
        and (space.management or space.role in ('teacher', 'academic_officer', 'directeur_etudes'))
    )


def teacher_blocks(space):
    if not can_manage_unavailability(space):
        return TeacherUnavailability.objects.none()
    return TeacherUnavailability.objects.filter(teacher__in=space.teachers).select_related('teacher')


class UnavailabilityForm(forms.ModelForm):
    class Meta:
        model = TeacherUnavailability
        fields = ['teacher', 'day_of_week', 'start_time', 'end_time']
        labels = {'teacher': 'Professeur', 'day_of_week': 'Jour', 'start_time': 'Début', 'end_time': 'Fin'}
        widgets = {
            'start_time': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            'end_time': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
        }

    def __init__(self, *args, space, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['teacher']
        field.queryset = space.teachers.order_by('name')
        field.label_from_instance = lambda teacher: teacher.name


def conflict(slots, department_id, teacher_id, room, start, end):
    """Premier cours qui empêche la réservation, avec la ressource en cause."""
    for slot in slots:
        if slot.start_time >= end or slot.end_time <= start:
            continue
        if slot.department_id == department_id:
            return 'La classe est déjà occupée', slot
        if slot.teacher_id == teacher_id and teacher_id:
            return 'Le professeur a déjà un cours', slot
        if room_key(room) and room_key(slot.room) == room_key(room):
            return f'La salle {slot.room} est déjà réservée', slot
    return None


def conflicts(slots, department_id, teacher_id, room, start, end):
    found = conflict(slots, department_id, teacher_id, room, start, end)
    if not found:
        return ''
    reason, slot = found
    teacher = f' avec {slot.teacher.name}' if slot.teacher_id else ''
    return (f'{reason} : {slot.department.name}, {slot.subject.name}{teacher}, '
            f'{slot.get_day_of_week_display().lower()} de {slot.start_time:%H:%M} à {slot.end_time:%H:%M}.')


def lesson_key(slot):
    return slot.department_id, slot.teacher_id, slot.subject_id


def courses_for(assignments):
    courses = {}
    for assignment in assignments:
        dept = assignment.department or (assignment.batch and assignment.batch.department)
        if dept:
            courses.setdefault((dept.pk, assignment.teacher_id, assignment.subject_id), assignment)
    return list(courses.values())


def suggest(courses, slots, target, duration, room):
    """Répartir les séances manquantes sur la semaine, en privilégiant les jours légers."""
    occupied = defaultdict(list)
    room_id = room_key(room)
    counts = Counter()
    load = Counter()
    subject_days = Counter()

    def reserve(slot):
        day = slot.day_of_week
        occupied[day, 'class', slot.department_id].append(slot)
        occupied[day, 'teacher', slot.teacher_id].append(slot)
        if slot.room:
            occupied[day, 'room', room_key(slot.room)].append(slot)
        counts[lesson_key(slot)] += 1
        load['class', day, slot.department_id] += 1
        load['teacher', day, slot.teacher_id] += 1
        subject_days[day, slot.department_id, slot.subject_id] += 1

    for slot in slots:
        reserve(slot)

    # Une indisponibilité ne compte ni comme cours ni comme charge pédagogique.
    unavailable = defaultdict(list)
    for block in TeacherUnavailability.objects.filter(teacher_id__in={a.teacher_id for a in courses}):
        unavailable[block.day_of_week, block.teacher_id].append(block)

    from .planning_salles import teaching_windows
    school = (courses[0].department or courses[0].batch.department).institute if courses else None
    windows = teaching_windows(school)

    def periods(day):
        for opening, closing, starts in windows:
            if day == 6:
                closing = min(closing, 720)
            for minute in starts:
                if opening <= minute <= closing - duration:
                    yield time(*divmod(minute, 60)), time(*divmod(minute + duration, 60))

    proposed = []
    missing = 0
    for goal in range(1, target + 1):
        for course in courses:
            dept = course.department or course.batch.department
            tid = course.teacher_id
            if counts[dept.pk, tid, course.subject_id] >= goal:
                continue

            def rank(day):
                return (
                    subject_days[day, dept.pk, course.subject_id],
                    day == 6,
                    load['class', day, dept.pk] + load['teacher', day, tid],
                    day,
                )

            choice = next((
                (day, start, end)
                for day in sorted(range(1, 7), key=rank)
                for start, end in periods(day)
                if not any(b.start_time < end and b.end_time > start for b in unavailable[day, tid])
                if not conflict(chain(
                    occupied[day, 'class', dept.pk], occupied[day, 'teacher', tid],
                    occupied[day, 'room', room_id],
                ), dept.pk, tid, room, start, end)
            ), None)
            if not choice:
                missing += 1
                continue
            day, start, end = choice
            slot = TimetableSlot(
                department=dept, teacher=course.teacher, subject=course.subject, room=room,
                day_of_week=day, start_time=start, end_time=end,
            )
            reserve(slot)
            proposed.append(slot)

    proposed.sort(key=lambda slot: (slot.day_of_week, slot.start_time))
    # Une réservation concurrente ne doit jamais modifier l'aperçu à l'insu de l'utilisateur.
    snapshot = [(lesson_key(s), s.day_of_week, s.start_time, s.end_time, s.room) for s in proposed]
    return proposed, missing, hashlib.sha256(repr(snapshot).encode()).hexdigest()


def _school_slots(space):
    if not space.school or not space.can_plan:
        return TimetableSlot.objects.none()
    return TimetableSlot.objects.filter(
        Q(teacher=None) | Q(teacher__institute=space.school), department__in=space.populated_departments()
    )


def visible_slots(space):
    if not space.school or not space.can_plan:
        return TimetableSlot.objects.none()
    slots = _school_slots(space).filter(subject__in=school_subjects(space.school))
    if space.role in ('teacher', 'student') and not space.user.employee_or_student_id:
        return slots.none()
    if space.role == 'teacher':
        return slots.filter(teacher__in=space.teachers)
    if space.role == 'student':
        return slots.filter(department_id__in=space.current_students.values('admission_student__choosen_department_id'))
    return slots


def assignment_in_use(assignment):
    dept = assignment.department or (assignment.batch and assignment.batch.department)
    if not dept:
        return False
    related = TeacherAssignment.objects.exclude(pk=assignment.pk).filter(
        teacher=assignment.teacher, subject=assignment.subject
    )
    return TimetableSlot.objects.filter(
        department=dept, teacher=assignment.teacher, subject=assignment.subject
    ).exists() and not for_class(related, dept).exists()


def pdf_targets(space):
    """Ne jamais présenter un planning personnel filtré comme une classe entière."""
    departments = space.populated_departments()
    teachers = space.teachers.order_by('name')
    if space.role == 'teacher':
        return departments.none(), teachers if space.user.employee_or_student_id else teachers.none()
    if space.role == 'student':
        ids = space.current_students.values('admission_student__choosen_department_id')
        return departments.filter(pk__in=ids), teachers.none()
    return departments, teachers
