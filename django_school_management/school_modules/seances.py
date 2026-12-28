"""Séances prévues, faites et à rattraper, calculées à la lecture.

Prévue : cours de l'emploi du temps, hors jours sans cours saisis par l'école.
Faite : la classe a une séance au cahier de textes ce jour-là dans cette matière.
Rien ici ne modifie un salaire. Une séance absente du cahier n'est pas la preuve d'un cours non fait.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from django.db.models import Q
from django.utils import timezone

from .classes_ecole import cle_classe
from .models import CahierDeTexteEntry, TimetableSlot
from .planning import visible_slots
from .seances_models import LessonFollowUp, LessonSettings, PastLesson, SchoolClosure, in_force_since

DAY = timedelta(days=1)
MAX_DAYS = 366
STATES = {'faite': 'Faite', 'remplacee': 'Assurée par un autre professeur', 'non_faite': 'Non faite',
          'du_jour': 'Aujourd’hui'}
FILTERS = {'non_faites': 'Non faites', 'a_rattraper': 'À rattraper', 'motifs': 'Motifs à examiner',
           'a_valider': 'Rattrapages à valider', 'faites': 'Faites'}


def allowed(space):
    return space.school and space.can_grade and space.can_plan


def hours(start, end):
    return Decimal((end.hour - start.hour) * 60 + end.minute - start.minute) / 60


@dataclass
class Lesson:
    department: object
    subject: object
    teacher: object
    day: date
    start: object
    end: object
    state: str = 'non_faite'
    declared: Decimal = Decimal(0)
    replacement: str = ''
    follow: Optional[LessonFollowUp] = None

    @property
    def hours(self):
        return hours(self.start, self.end)

    @property
    def state_label(self):
        return STATES[self.state]

    @property
    def missed(self):
        return self.state == 'non_faite'

    def _follow(self, name):
        return self.missed and self.follow and getattr(self.follow, name)

    @property
    def justified(self):
        return self._follow('reason_status') == 'accepted'

    @property
    def made_up(self):
        return self._follow('makeup_status') == 'validated'

    @property
    def to_make_up(self):
        return self.missed and not self.made_up and not self._follow('dispensed')

    @property
    def follow_label(self):
        if not self.missed:
            return ''
        if self.made_up:
            return f'Rattrapée le {self.follow.makeup_date:%d/%m/%Y}'
        if self._follow('dispensed'):
            return 'Sans rattrapage'
        if self._follow('makeup_status') == 'pending':
            return 'Rattrapage à valider'
        return 'À rattraper'

    def matches(self, name):
        return {'non_faites': self.missed, 'a_rattraper': self.to_make_up, 'faites': self.state in ('faite', 'remplacee'),
                'motifs': self._follow('reason_status') == 'pending',
                'a_valider': self.to_make_up and self._follow('makeup_status') == 'pending'}.get(name, True)


class Register:
    """Séances d'une école entre deux dates, limitées aux cours du professeur connecté."""

    def __init__(self, space, start, end, department=None):
        self.space, self.school = space, space.school
        self.start, self.end = start, min(end, timezone.localdate())
        config = getattr(self.school, 'configuration_ecole', None)
        if config:
            self.start = max(filter(None, (self.start, config.rentree)))
            self.end = min(filter(None, (self.end, config.fin)))
        self.department = department
        self.closed, self.extras, self.lessons = {}, [], []
        if self.start <= self.end:
            self._build()

    def _plan(self):
        """(jour, cours) prévus par l'emploi du temps en vigueur ce jour-là, pour toute la classe."""
        mine = visible_slots(self.space)
        past = PastLesson.objects.filter(department__institute=self.school, until__gte=self.start, since__lte=self.end)
        own_past = past.filter(teacher__in=self.space.teachers) if self.space.role == 'teacher' else past
        ids = {*mine.order_by().values_list('department_id', flat=True), *own_past.values_list('department_id', flat=True)}
        if self.department:
            ids &= {self.department.pk}
        related = ('department', 'subject', 'teacher')
        settings = LessonSettings.objects.filter(institute=self.school).first()
        past = list(past.filter(department__in=ids).select_related(*related))
        replaced = {}
        for row in past:
            replaced[row.slot_id] = max(row.until + DAY, replaced.get(row.slot_id, date.min))
        plan = [(row, max(row.since, self.start), min(row.until, self.end)) for row in past]
        plan += [(slot, max(replaced.get(slot.pk) or in_force_since(slot, settings), self.start), self.end)
                 for slot in TimetableSlot.objects.filter(department__in=ids).select_related(*related)]
        self.classes = ids
        for slot, first, last in plan:
            day = first + timedelta(days=(slot.day_of_week - first.isoweekday()) % 7)
            while day <= last:
                if day not in self.closed:
                    yield day, slot
                day += 7 * DAY

    def _build(self):
        for closure in SchoolClosure.objects.filter(institute=self.school, end__gte=self.start, start__lte=self.end):
            day = max(closure.start, self.start)
            while day <= min(closure.end, self.end):
                self.closed.setdefault(day, closure.label)
                day += DAY
        groups = defaultdict(list)
        for day, slot in self._plan():
            groups[day, slot.department_id, slot.subject_id].append(
                Lesson(slot.department, slot.subject, slot.teacher, day, slot.start_time, slot.end_time))
        period = dict(department__in=self.classes, department__institute=self.school)
        entries = defaultdict(list)
        for entry in CahierDeTexteEntry.objects.filter(session_date__range=(self.start, self.end), **period).select_related(
                'teacher', 'department', 'subject').defer('lesson_content', 'homework_assigned').order_by('created', 'pk'):
            entries[entry.session_date, entry.department_id, entry.subject_id].append(entry)
        follows = {(f.department_id, f.subject_id, f.day, f.start_time): f for f in LessonFollowUp.objects.filter(
            day__range=(self.start, self.end), **period)}
        today, mine = timezone.localdate(), None
        if self.space.role == 'teacher':
            mine = set(self.space.teachers.values_list('pk', flat=True))
        for key, lessons in groups.items():
            lessons.sort(key=lambda lesson: lesson.start)
            left = allocate(lessons, entries.pop(key, []))
            if left:
                entries[key] = left
            for lesson in lessons:
                if lesson.missed and lesson.day == today:
                    lesson.state = 'du_jour'
                lesson.follow = follows.get((lesson.department.pk, lesson.subject.pk, lesson.day, lesson.start))
                if mine is None or (lesson.teacher and lesson.teacher.pk in mine):
                    self.lessons.append(lesson)
        self.lessons.sort(key=lambda lesson: (lesson.day, lesson.start, cle_classe(lesson.department.name)), reverse=True)
        self.extras = [entry for rows in entries.values() for entry in rows if mine is None or entry.teacher_id in mine]


def allocate(lessons, entries):
    """Rapprocher les séances du cahier et les cours du même jour. Renvoie les séances sans cours prévu.

    Une séance du cahier couvre un cours, ou plusieurs si sa durée les contient tous.
    """
    by_teacher, spare = defaultdict(list), []
    planned = {lesson.teacher.pk for lesson in lessons if lesson.teacher}
    for entry in entries:
        (by_teacher[entry.teacher_id] if entry.teacher_id in planned else spare).append(entry)

    def cover(rows, notes, state):
        pool, length, done = sum((note.duration_hours for note in notes), Decimal(0)), Decimal(0), []
        for lesson in rows:
            if len(done) >= len(notes) and length + lesson.hours > pool:
                break
            done.append(lesson)
            length += lesson.hours
        for lesson in done:
            lesson.state = state(lesson, notes)
            lesson.declared = (lesson.hours * min(Decimal(1), pool / length)) if length else Decimal(0)
        return notes[len(done):] if notes else []

    left = []
    for key, notes in by_teacher.items():
        left += cover([row for row in lessons if row.teacher and row.teacher.pk == key], notes, lambda *_: 'faite')
    waiting = [row for row in lessons if row.missed]

    def other(lesson, notes):
        name = next((note.teacher.name for note in notes if note.teacher), '')
        if not name or not lesson.teacher:
            return 'faite'
        lesson.replacement = name
        return 'remplacee'
    return left + cover(waiting, spare, other)


COLUMNS = [('planned', 'Prévues'), ('done', 'Faites'), ('missed', 'Non faites'), ('justified', 'Dont justifiées'),
           ('made_up', 'Rattrapées'), ('todo', 'À rattraper')]


def count(lessons):
    total = Counter()
    for lesson in lessons:
        if lesson.state == 'du_jour':
            continue
        total['planned'] += 1
        total['done'] += lesson.state != 'non_faite'
        total['replaced'] += lesson.state == 'remplacee'
        for name, value in (('missed', lesson.missed), ('justified', lesson.justified), ('made_up', lesson.made_up),
                            ('todo', lesson.to_make_up)):
            total[name] += bool(value)
    return total


def summary(lessons, by):
    """Une ligne par professeur ou par classe."""
    groups = defaultdict(list)
    for lesson in lessons:
        groups[getattr(lesson, by)].append(lesson)
    rows = [dict(item=item, name=item.name.split(' · ')[0] if item else 'Sans professeur affecté', total=count(found))
            for item, found in groups.items()]
    if by == 'department':
        return sorted(rows, key=lambda row: cle_classe(row['name']))
    return sorted(rows, key=lambda row: (row['item'] is None, row['name'].casefold()))


def month_hours(space, first, last):
    """Heures d'un mois par professeur : déclarées au cahier, et rattrapages validés à leur date."""
    register = Register(space, first, last)
    rows = defaultdict(lambda: dict(planned=Decimal(0), done=Decimal(0), made_up=Decimal(0), pending=0, missed=0, double=0))
    for lesson in register.lessons:
        if not lesson.teacher or lesson.state == 'du_jour':
            continue
        row = rows[lesson.teacher]
        row['planned'] += lesson.hours
        row['missed'] += lesson.missed
        if lesson.state == 'faite':
            row['done'] += lesson.declared
    makeups = LessonFollowUp.objects.filter(
        institute=space.school, makeup_date__range=(first, last), makeup_status__in=('pending', 'validated'),
        teacher__in=space.teachers).select_related('teacher')
    late = set(CahierDeTexteEntry.objects.filter(
        department__institute=space.school, session_date__in=makeups.values('day')).values_list(
        'session_date', 'department_id', 'subject_id', 'teacher_id'))
    for item in makeups:
        row = rows[item.teacher]
        if item.makeup_status == 'pending':
            row['pending'] += 1
            continue
        row['made_up'] += hours(item.makeup_start, item.makeup_end)
        row['double'] += (item.day, item.department_id, item.subject_id, item.teacher_id) in late
    cent = Decimal('0.01')
    result = []
    for teacher, row in sorted(rows.items(), key=lambda item: item[0].name.casefold()):
        for name in ('planned', 'done', 'made_up'):
            row[name] = row[name].quantize(cent)
        result.append(dict(row, teacher=teacher, total=row['done'] + row['made_up']))
    return register, result


def clocking(space, teacher, day):
    """Présence relevée ce jour-là, montrée telle quelle. Elle ne dit pas si le cours a eu lieu."""
    from .models import Passage
    from .personnel_models import StaffDay

    if not teacher or not (space.staff_time or space.role == 'teacher'):
        return None
    linked = Q(user__employee_or_student_id=teacher.employee_id) if teacher.employee_id else Q(pk=None)
    record = StaffDay.objects.filter(linked, institute=space.school, date=day).first()
    passages = Passage.objects.filter(linked | Q(teacher=teacher), institute=space.school, at__date=day).order_by('at')
    return dict(record=record, passages=[(timezone.localtime(p.at), p.get_direction_display()) for p in passages[:12]])
