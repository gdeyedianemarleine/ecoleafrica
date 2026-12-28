"""Aides à la décision : répartition des professeurs, effectifs et prévision de l'année suivante."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import ceil

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from django_school_management.academics.models import Subject

from . import primaire
from .assistant import Assistant, page
from .catalogue_classes import _rows
from .classes_ecole import cle_classe, decouper, par_ordre
from .disciplines import identify
from .enseignements_models import TeacherService, WeeklyHours
from .models import LEVEL_PROGRESSION_MAP, AnnualAcademicResult as Annual, TimetableSlot
from .planning import school_assignments, school_subjects
from .services_reinscription import normalize_level_and_serie
from .workspace import management_required

CLASSROOM = 'admission_student__choosen_department'
TABS = {'professeurs': 'Professeurs', 'effectifs': 'Effectifs', 'previsions': 'Année suivante'}

# Heures par semaine du secondaire général 2026-2027, circulaire n°3032/MENAET/DPFC du 11/09/2026.
# Codes de `disciplines.py`. Cours tenus une semaine sur deux : moyenne hebdomadaire.
# En 1ère et Tle A, les mathématiques diffèrent entre A1 et A2 : l'école les saisit.
_COLLEGE = {109: 3, 'arts': 1, 113: 1, 114: 2, 105: 4, 117: 1}
_LYCEE = {'arts': 1, 114: 2, 108: 4}
OFFICIAL = {
    '6ème': {**_COLLEGE, 101: 5, 108: 2, 106: '1.5', 107: '1.5'},
    '5ème': {**_COLLEGE, 101: 5, 108: 2, 106: '1.5', 107: '1.5'},
    '4ème': {**_COLLEGE, 101: 6, 108: 3, 'lv2': 3, 106: '1.5', 107: '1.5'},
    '3ème': {**_COLLEGE, 101: 6, 108: 4, 'lv2': 3, 106: 2, 107: 2},
    '2nde A': {**_LYCEE, 109: 3, 101: 4, 'lv2': 3, 105: 3, 106: '3.5', 107: '1.5'},
    '2nde C': {**_LYCEE, 109: 3, 101: 4, 'lv2': 3, 105: 5, 106: 5, 107: 2},
    '1ère A': {**_LYCEE, 109: 3, 101: 4, 'lv2': 3, 112: 3, 106: '1.75', 107: '1.75'},
    '1ère C': {**_LYCEE, 109: 3, 101: 3, 'lv2': 2, 105: 6, 112: 2, 106: '5.5', 107: 2},
    '1ère D': {**_LYCEE, 109: 3, 101: 3, 'lv2': 2, 105: 5, 112: 2, 106: '4.5', 107: 3},
    'Tle A': {**_LYCEE, 109: 3, 101: 4, 'lv2': 3, 112: 8, 107: 2},
    'Tle C': {**_LYCEE, 109: 2, 101: 3, 'lv2': 2, 105: 8, 112: 3, 106: 6, 107: 2},
    'Tle D': {**_LYCEE, 109: 2, 101: 3, 'lv2': 2, 105: 6, 112: 3, 106: 5, 107: 5},
}


def official(level, subjects):
    """{matière: heures} officielles reconnues. Deux matières d'arts se partagent une heure : l'école tranche."""
    table = OFFICIAL.get(level, {})
    codes = {pk: found.code for pk, name in subjects.items() if (found := identify(name))}
    arts = [pk for pk, code in codes.items() if code in (115, 116)]
    result = {}
    for pk, code in codes.items():
        value = table.get('lv2') if code in (110, 111) else (
            table.get('arts') if code in (115, 116) and len(arts) == 1 else table.get(code))
        if value:
            result[pk] = Decimal(value)
    return result


def length(slot):
    start, end = (datetime.combine(datetime.min, value) for value in (slot.start_time, slot.end_time))
    return Decimal((end - start).seconds) / 3600


class Teaching:
    """Affectations de l'année, volumes saisis et emploi du temps."""

    def __init__(self, space):
        self.space, self.school = space, space.school
        self.classes = {d.pk: d.name for d in par_ordre(space.populated_departments())}
        self.hours = {(level, subject): value for level, subject, value in WeeklyHours.objects.filter(
            institute=self.school).values_list('level', 'subject_id', 'hours')}
        self.slots = list(TimetableSlot.objects.filter(department__in=self.classes).select_related(
            'subject', 'teacher', 'department').order_by('day_of_week', 'start_time', 'pk'))
        self.courses = {}
        for item in school_assignments(self.school).order_by('pk'):
            if item.batch_id and item.batch.year_id != getattr(space.session, 'pk', None):
                continue
            dept = item.department_id or (item.batch.department_id if item.batch_id else None)
            if dept in self.classes:
                # Un même cours réparti sur plusieurs trimestres ne compte qu'une fois par semaine.
                self.courses.setdefault((item.teacher_id, dept, item.subject_id), item)

    def volume(self, dept, subject):
        return self.hours.get((decouper(self.classes[dept])[0], subject))

    def teachers(self):
        due = dict(TeacherService.objects.filter(institute=self.school).values_list('teacher_id', 'hours'))
        planned = defaultdict(Decimal)
        for slot in self.slots:
            planned[slot.teacher_id] += length(slot)
        rows = []
        for teacher in self.space.teachers.order_by('name', 'pk'):
            mine = [key for key in self.courses if key[0] == teacher.pk]
            values = [self.volume(dept, subject) for _, dept, subject in mine]
            assigned = sum((value for value in values if value is not None), Decimal(0))
            unknown = sum(value is None for value in values)
            contract = due.get(teacher.pk)
            rows.append(dict(
                teacher=teacher, courses=len(mine), assigned=assigned if len(mine) > unknown else None, unknown=unknown,
                planned=planned.get(teacher.pk), due=contract,
                # Un volume manquant rendrait l'écart faux.
                gap=assigned - contract if contract is not None and not unknown else None))
        return rows

    def gaps(self):
        """Cours dont l'emploi du temps ne donne pas le volume saisi, pour les classes qui en ont un."""
        planned = defaultdict(Decimal)
        for slot in self.slots:
            planned[slot.department_id, slot.subject_id] += length(slot)
        scheduled = {dept for dept, _ in planned}
        names = {subject: item.subject.name for (_, _, subject), item in self.courses.items()}
        wanted = {(dept, subject) for _, dept, subject in self.courses if dept in scheduled}
        rows = []
        for dept, subject in sorted(wanted, key=lambda key: (cle_classe(self.classes[key[0]]), names[key[1]])):
            volume, real = self.volume(dept, subject), planned.get((dept, subject), Decimal(0))
            if volume is not None and volume != real:
                rows.append(dict(classe=self.classes[dept], subject=names[subject], volume=volume, planned=real,
                                 gap=real - volume, url=page('schedule_grid', classe=dept)))
        return rows

    def overlaps(self):
        """Deux cours au même moment pour un professeur, une classe ou une salle."""
        found = {}
        groups = defaultdict(list)
        for slot in self.slots:
            for kind, key in (('Professeur', slot.teacher_id), ('Classe', slot.department_id),
                              ('Salle', ' '.join(slot.room.casefold().split()))):
                if key:
                    groups[kind, key, slot.day_of_week].append(slot)
        for (kind, _, _), slots in groups.items():
            for n, first in enumerate(slots):
                for second in slots[n + 1:]:
                    if second.start_time >= first.end_time:
                        break
                    name = {'Professeur': first.teacher and first.teacher.name, 'Classe': first.department.nom_classe,
                            'Salle': first.room}[kind]
                    row = found.setdefault((first.pk, second.pk), dict(first=first, second=second, causes=[]))
                    row['causes'].append(f'{kind} {name}')
        return sorted(found.values(), key=lambda row: (row['first'].day_of_week, row['first'].start_time, row['first'].pk))


def masterless(space):
    return [item.label for item in primaire.classes(space).values() if not item.teacher]


# --- Prévision ----------------------------------------------------------------------------------------

LEAVING = {Annual.DECISION_EXCLU: 'Exclus', Annual.DECISION_FIN_CYCLE: 'Fin de cycle',
           Annual.DECISION_INTERRUPTION: 'Interruption de scolarité'}


def short(level, serie=''):
    return f'{"Tle" if level == "Terminale" else level} {serie}'.strip()


def next_level(space, level, record, tracks):
    """Niveau suivant d'un élève admis ou orienté. Une série qui reste à choisir est dite."""
    from .technique_rules import passage

    canonical, serie = normalize_level_and_serie(level)
    if record.oriented_level:
        target, chosen = record.oriented_level, record.oriented_serie
    else:
        rule = passage(space.school, canonical, serie, None, tracks)
        target = rule.suivant if rule else LEVEL_PROGRESSION_MAP.get(canonical)
        if not target:
            return None
        chosen = record.oriented_serie or (next(iter(rule.series)) if rule and len(rule.series) == 1 else '')
        if not chosen and not rule and canonical in ('2nde', '1ère') and serie != 'C':
            chosen = serie  # A vers A, D vers D ; après une 2nde C, la 1ère C ou D reste à choisir
        elif not chosen and canonical == '1ère' and serie == 'C':
            chosen = serie
    if target in ('2nde', '1ère', 'Terminale') and not chosen:
        return short(target) + ' (série à choisir)'
    return short(target, chosen)


def forecast(space):
    from .technique_rules import tracks_of

    tracks, offered = tracks_of(space.school), set(space.offre.levels)
    students = space.current_students.filter(is_dropped=False, is_alumni=False)
    records = {}
    for record in Annual.objects.filter(
            institute=space.school, academic_session=space.session,
            validation_status__in=(Annual.STATUS_VALIDATED, Annual.STATUS_CORRECTED),
            student__in=students.order_by().values('pk')).order_by('version', 'pk'):
        records[record.student_id] = record
    now, up, again, waiting, leaving = Counter(), Counter(), Counter(), Counter(), Counter()
    for pk, name in students.order_by().values_list('pk', CLASSROOM + '__name'):
        level = decouper(name)[0]
        now[level] += 1
        record = records.get(pk)
        decision = record and record.council_decision
        if decision in LEAVING:
            leaving[LEAVING[decision]] += 1
        elif decision == Annual.DECISION_REDOUBLANT:
            again[level] += 1
        elif decision in (Annual.DECISION_ADMIS, Annual.DECISION_ORIENTE):
            target = next_level(space, level, record, tracks)
            if not target:
                leaving['Fin de cycle'] += 1
            elif target in offered or ('(' in target and any(
                    item.startswith(target.split(' (')[0]) for item in offered)):
                up[target] += 1
            else:
                leaving['Niveau suivant absent de l’école'] += 1
        else:
            waiting[level] += 1
    limits, count = defaultdict(set), Counter()
    for row in _rows(space):
        level = decouper(row['department'].name)[0]
        if row['count']:
            count[level] += 1
            limits[level].add(row['limit'])
    rows = []
    for level in sorted({*now, *up, *again}, key=cle_classe):
        total = up[level] + again[level]
        caps = limits[level]
        cap = next(iter(caps)) if len(caps) == 1 else None
        rows.append(dict(level=level, now=now[level], up=up[level], again=again[level], waiting=waiting[level], total=total,
                         classes=count[level], cap=cap, needed=ceil(total / cap) if cap and total else None))
    return dict(rows=rows, leaving=sorted(leaving.items()), total=sum(up.values()) + sum(again.values()),
                waiting=sum(waiting.values()), now=sum(now.values()), decided=sum(now.values()) - sum(waiting.values()))


@management_required
@never_cache
@require_GET
def pilotage(request):
    space = request.space
    tab = request.GET.get('vue') if request.GET.get('vue') in TABS else 'professeurs'
    context = dict(space=space, tab=tab, tabs=TABS)
    if tab == 'professeurs':
        teaching = Teaching(space)
        uncovered = next((a for a in Assistant(space).organisation() if a.key == 'professeurs'), None)
        context.update(teachers=teaching.teachers(), gaps=teaching.gaps(), overlaps=teaching.overlaps(),
                       uncovered=uncovered.rows() if uncovered else [], masterless=masterless(space),
                       hours=bool(teaching.hours))
    elif tab == 'effectifs':
        rows = [row for row in _rows(space) if row['count']]
        context.update(rows=sorted(rows, key=lambda row: not row['over']), over=sum(row['over'] for row in rows),
                       uncapped=sum(row['limit'] is None for row in rows))
    else:
        context['forecast'] = forecast(space)
    return render(request, 'school_modules/enseignements/pilotage.html', context)


# --- Saisie des volumes -------------------------------------------------------------------------------

def hours_value(raw, maximum):
    """None pour une case vide. Quarts d'heure seulement."""
    raw = raw.strip().replace(',', '.')
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError
    if not value.is_finite() or not Decimal('0.25') <= value <= maximum or value % Decimal('0.25'):
        raise ValueError
    return value


def level_subjects(space, level):
    """Matières au programme ou enseignées à ce niveau, et celles qui ont déjà un volume."""
    departments = [pk for pk, name in space.departments.values_list('pk', 'name') if decouper(name)[0] == level]
    from django_school_management.result.models import SubjectGroup
    allowed = school_subjects(space.school).values('pk')
    ids = set(SubjectGroup.objects.filter(department__in=departments).values_list('subjects', flat=True))
    ids |= set(school_assignments(space.school).filter(department__in=departments).values_list('subject_id', flat=True))
    known = dict(WeeklyHours.objects.filter(institute=space.school, level=level).values_list('subject_id', 'hours'))
    subjects = dict(Subject.objects.filter(pk__in=ids | set(known)).filter(pk__in=allowed).order_by(
        'name', 'pk').values_list('pk', 'name'))
    return subjects, known


def _store(model, lookup, value, user):
    if value is None:
        model.objects.filter(**lookup).delete()
    else:
        model.objects.update_or_create(**lookup, defaults={'hours': value, 'updated_by': user})


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def volumes_horaires(request):
    space = request.space
    levels = list(dict.fromkeys(decouper(name)[0] for name in par_ordre(space.populated_departments()).values_list(
        'name', flat=True)))
    level = request.POST.get('niveau') or request.GET.get('niveau') or (levels[0] if levels else '')
    if level and level not in levels:
        raise Http404
    subjects, known = level_subjects(space, level) if level else ({}, {})
    teachers = list(space.teachers.order_by('name', 'pk'))
    action = request.POST.get('action')
    if request.method == 'POST':
        errors = []
        with transaction.atomic():
            if action == 'proposer':
                added = 0
                for pk, value in official(level, subjects).items():
                    if pk not in known:
                        _store(WeeklyHours, dict(institute=space.school, level=level, subject_id=pk), value, request.user)
                        added += 1
                messages.success(request, f'{added} volume(s) officiel(s) repris. Vos saisies n’ont pas été modifiées.')
            elif action in ('volumes', 'services'):
                targets = subjects.items() if action == 'volumes' else [(t.pk, t.name) for t in teachers]
                for pk, name in targets:
                    if f'h_{pk}' not in request.POST:
                        continue
                    try:
                        value = hours_value(request.POST[f'h_{pk}'], 40 if action == 'volumes' else 60)
                    except ValueError:
                        errors.append(name)
                        continue
                    if action == 'volumes':
                        _store(WeeklyHours, dict(institute=space.school, level=level, subject_id=pk), value, request.user)
                    else:
                        _store(TeacherService, dict(institute=space.school, teacher_id=pk), value, request.user)
                if errors:
                    messages.error(request, 'Non enregistré pour ' + ', '.join(errors[:8]) +
                                   ' : saisissez des heures par quart d’heure, par exemple 1,5.')
                else:
                    messages.success(request, 'Heures enregistrées.')
            else:
                raise Http404
        return redirect(page('volumes_horaires', niveau=level) + ('#services' if action == 'services' else ''))
    services = dict(TeacherService.objects.filter(institute=space.school).values_list('teacher_id', 'hours'))
    proposal = official(level, subjects)
    return render(request, 'school_modules/enseignements/volumes.html', dict(
        space=space, levels=levels, level=level,
        rows=[dict(pk=pk, name=name, hours=known.get(pk), official=proposal.get(pk)) for pk, name in subjects.items()],
        total=sum(known.values(), Decimal(0)), proposal=any(pk not in known for pk in proposal),
        teachers=[dict(pk=t.pk, name=t.name, hours=services.get(t.pk)) for t in teachers]))
