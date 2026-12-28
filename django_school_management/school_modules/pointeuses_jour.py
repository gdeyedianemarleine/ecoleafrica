"""Passages d'un jour et bilan d'un mois, par élève ou par salarié. Lecture seule, dans les droits de l'utilisateur."""
from collections import defaultdict
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from .models import UserSchoolMembership
from .personnel_forms import employees
from .presence import HOLDERS, Hours, accounts, in_days, late_minutes, local, settings_for, summary
from .presence_models import Passage
from .vie_models import DailyAttendance

GROUPS = {'eleves': 'Élèves', 'enseignants': 'Enseignants', 'administratifs': 'Administratifs'}


def today():
    return local(timezone.now()).date()


def may_see(space, group):
    return bool(space.school and (space.academic if group == 'eleves' else space.staff_time))


def group_of(space, value):
    """Groupe demandé s'il est permis, sinon le premier groupe ouvert à cet utilisateur."""
    allowed = [group for group in GROUPS if may_see(space, group)]
    if not allowed:
        raise PermissionDenied
    return value if value in allowed else allowed[0]


def roster(space, department=None):
    students = space.current_students.order_by('admission_student__choosen_department__name',
                                               'admission_student__name', 'pk')
    return students.filter(admission_student__choosen_department=department) if department else students


def staff_people(space, group):
    """Personnel attendu, {personne: (nom, fonction)}, et correspondances : un compte et ses fiches font une personne."""
    from django_school_management.payroll.models import StaffFile
    school = space.school
    files = list(StaffFile.objects.filter(institute=school, status='active'))
    aliases = {key: ('user', user) for key, user in accounts(school).items()}
    for row in files:
        if row.teacher_id:
            teacher = ('teacher', row.teacher_id)
            aliases.setdefault(('staff_file', row.pk), aliases.get(teacher, teacher))
    roles = dict(UserSchoolMembership.objects.filter(institute=school, is_active=True).values_list('user_id', 'role'))
    labels = dict(space.user.REQUESTED_ACCOUNT_TYPE_CHOICES)
    people, teaching = {}, set()
    for user in employees(school):
        role = roles.get(user.pk, user.requested_role)
        people['user', user.pk] = (user.get_full_name() or user.username, labels.get(role, ''))
        if role == 'teacher':
            teaching.add(('user', user.pk))
    for pk, name in space.teachers.values_list('pk', 'name'):
        owner = aliases.get(('teacher', pk), ('teacher', pk))
        people.setdefault(owner, (name, 'Enseignant'))
        teaching.add(owner)
    for row in files:
        owner = aliases.get(('staff_file', row.pk), ('staff_file', row.pk))
        people.setdefault(owner, (row.name, row.job_title or row.get_function_display()))
        if row.function == 'enseignant' or row.teacher_id:
            teaching.add(owner)
    return {key: value for key, value in people.items() if (key in teaching) == (group == 'enseignants')}, aliases


def _times(space, first, last, aliases=None, students=None):
    """{(personne, jour): [(instant, sens)]}"""
    rows = Passage.objects.filter(in_days(first, last), institute=space.school, refused='')
    rows = rows.filter(student__in=students) if students is not None else rows.filter(student=None)
    found = defaultdict(list)
    for *ids, at, direction in rows.order_by().values_list(*[name + '_id' for name in HOLDERS], 'at', 'direction'):
        owner = next(((name, pk) for name, pk in zip(HOLDERS, ids) if pk), None)
        if owner:
            found[(aliases or {}).get(owner, owner), local(at).date()].append((at, direction))
    return found


def pupils(space):
    """Passages d'élèves visibles. L'école garde aussi ceux des élèves sortis, absents des listes habituelles."""
    if not space.academic:
        return Q(pk__in=[])
    if space.role in ('teacher', 'student'):
        return Q(student__in=space.students.order_by())
    return Q(student__isnull=False)


def refusals(space, group, day):
    """Passages refusés du jour. Ils ne comptent pas comme présence et restent à vérifier par l'école."""
    rows = Passage.objects.filter(in_days(day), institute=space.school).exclude(refused='')
    rows = rows.filter(pupils(space)) if group == 'eleves' else rows.filter(student=None)
    return rows.select_related('student__admission_student', 'user', 'teacher', 'staff_file', 'device')


def day_rows(space, group, day=None, department=None, state=''):
    day = day or today()
    rules = settings_for(space.school)
    if group == 'eleves':
        students = list(roster(space, department))
        people = {('student', s.pk): (s.admission_student.name, s.admission_student.choosen_department.name) for s in students}
        times = _times(space, day, day, students=[s.pk for s in students] if department or space.role == 'teacher'
                       else space.current_students.order_by().values('pk'))
        hours = Hours(space.school, rules)
        classes = {('student', s.pk): s.admission_student.choosen_department_id for s in students}
    else:
        people, aliases = staff_people(space, group)
        times, classes = _times(space, day, day, aliases), None
    rows = []
    for owner, (name, detail) in people.items():
        result = summary(times.get((owner, day), ()), rules.repeat_minutes)
        inside = result['inside'] and day == today()
        plan = hours.of(classes[owner], day) if classes else (rules.staff_start, rules.staff_end)
        # Revenu dans l'école après une sortie : le dernier passage n'est pas encore un départ.
        rows.append({**result, 'name': name, 'detail': detail, 'inside': inside, 'owner': owner, 'off': plan is None,
                     'departure': None if inside else result['departure'],
                     'late': late_minutes(result['arrival'], plan and plan[0], rules.tolerance)})
    tests = {'presents': lambda r: r['inside'], 'retards': lambda r: r['late'], 'sans': lambda r: not r['count'],
             'sortis': lambda r: r['count'] and not r['inside'], 'passages': lambda r: r['count']}
    if state in tests:
        rows = [row for row in rows if tests[state](row)]
    return rows if group == 'eleves' else sorted(rows, key=lambda row: row['name'].casefold())


def counts(rows):
    return {'total': len(rows), 'seen': sum(bool(r['count']) for r in rows), 'late': sum(bool(r['late']) for r in rows),
            'inside': sum(r['inside'] for r in rows)}


def duration(minutes):
    return f'{minutes // 60} h {minutes % 60:02}'


def month_rows(space, group, month, department=None):
    """Bilan mensuel. Les absences des élèves viennent de l'appel, jamais d'un simple défaut de passage."""
    first = month.replace(day=1)
    last = min((first + timedelta(days=32)).replace(day=1) - timedelta(days=1), max(today(), first))
    rules, absences = settings_for(space.school), defaultdict(int)
    if group == 'eleves':
        students = list(roster(space, department))
        ids = [s.pk for s in students]
        people = {('student', s.pk): (s.admission_student.name, s.admission_student.choosen_department.name) for s in students}
        times, hours = _times(space, first, last, students=ids), Hours(space.school, rules)
        classes = {('student', s.pk): s.admission_student.choosen_department_id for s in students}
        for pk in DailyAttendance.objects.filter(institute=space.school, student__in=ids, day__range=(first, last),
                                                 status__in=('absent', 'excused')).values_list('student_id', flat=True):
            absences['student', pk] += 1
    else:
        people, aliases = staff_people(space, group)
        times, classes = _times(space, first, last, aliases), None
    days = defaultdict(list)
    for (owner, day), passages in times.items():
        if owner not in people:
            continue
        found = summary(passages, rules.repeat_minutes)
        start = hours.start(classes[owner], day) if classes else rules.staff_start
        days[owner].append({**found, 'late': late_minutes(found['arrival'], start, rules.tolerance)})
    rows = []
    for owner, (name, detail) in people.items():
        found = days.get(owner, [])
        late = [n for n in (day['late'] for day in found) if n]
        arrivals = [day['arrival'].hour * 60 + day['arrival'].minute for day in found if day['arrival']]
        mean = round(sum(arrivals) / len(arrivals)) if arrivals else None
        rows.append({
            'name': name, 'detail': detail, 'days': len(found), 'late': len(late), 'late_time': sum(late),
            'open': sum(not day['departure'] for day in found), 'absences': absences[owner],
            'arrival': f'{mean // 60:02}:{mean % 60:02}' if arrivals else '',
            'time': duration(sum(
                (day['departure'].hour - day['arrival'].hour) * 60 + day['departure'].minute - day['arrival'].minute
                for day in found if day['arrival'] and day['departure'])),
        })
    return rows if group == 'eleves' else sorted(rows, key=lambda row: row['name'].casefold())


def read_day(value):
    """Jour demandé, jamais futur."""
    try:
        return min(date.fromisoformat(value or ''), today())
    except ValueError:
        return today()


def read_month(value):
    try:
        return min(date.fromisoformat((value or '') + '-01'), today().replace(day=1))
    except ValueError:
        return today().replace(day=1)
