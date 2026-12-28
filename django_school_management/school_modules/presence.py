"""Point d'entrée unique d'un passage, qu'il vienne d'une pointeuse, du relais, d'un code QR ou d'une saisie.

Chaque passage reçu met à jour la journée de la personne : premier passage = arrivée, dernier = départ.
Une saisie humaine (journée du personnel, appel d'un professeur) n'est jamais remplacée.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .personnel_models import ClockBadge, StaffDay
from .presence_models import HOLDERS, AccessCard, ClassHours, Passage, PresenceSettings
from .seances_models import SchoolClosure
from .vie_models import DailyAttendance

ABIDJAN = ZoneInfo('Africa/Abidjan')
IMPORTED = 'ZKTime'  # journée née d'un fichier : ses heures sont complétées, jamais réduites
CLOCKED = 'Pointeuse'  # journée entièrement recalculée à partir des passages
MARK = 'Pointage automatique'


# --- Titulaires --------------------------------------------------------------------------------------------

def _covers(card, day):
    return (not card.valid_from or card.valid_from <= day) and (not card.valid_until or card.valid_until >= day)


def valid_card(institute, day=None, **lookup):
    """Carte active de l'école, dans sa période de validité, ou None."""
    day = day or timezone.localdate()
    return AccessCard.objects.filter(
        Q(valid_from=None) | Q(valid_from__lte=day), Q(valid_until=None) | Q(valid_until__gte=day),
        institute=institute, status='active', **lookup).select_related(*HOLDERS).first()


def resolver(institute, pins):
    """Titulaire de chaque code et motif d'un refus : carte active, association ZKTime du personnel, puis carte fermée."""
    from .cartes import GONE, person_of, pupil, refusal, staff_people
    from .personnel_forms import employees
    pins, cards, closed = {pin for pin in pins if pin}, {}, {}
    for card in AccessCard.objects.filter(institute=institute, pin__in=pins).select_related(
            'institute', 'student__extended_profile', 'student__admission_student__choosen_department',
    ).order_by('created', 'pk'):
        (cards if card.status == 'active' else closed)[card.pin] = card
    badges = dict(ClockBadge.objects.filter(institute=institute, badge__in=pins).values_list('badge', 'user_id'))
    # La liste du personnel se lit une fois pour tout le lot.
    staff = {(kind, pk): person for person in staff_people(institute) for kind, keys in person.ids.items() for pk in keys
             } if badges or any(not card.student_id for card in cards.values()) else {}
    working = set(employees(institute).order_by().values_list('pk', flat=True)) if badges else set()

    def holder(card):
        if card.student_id:
            department = card.student.admission_student.choosen_department
            return pupil(card.student) if department and department.institute_id == institute.pk else person_of(card)
        return next((staff.get((name, getattr(card, name + '_id'))) for name in HOLDERS if getattr(card, name + '_id')), None)

    def find(pin, at):
        day = local(at).date()
        if pin in cards:
            return {**_card_values(cards[pin]), 'refused': refusal(cards[pin], holder(cards[pin]), day)}
        if pin in badges:
            person = staff.get(('user', badges[pin]))
            gone = badges[pin] not in working or bool(person and person.gone)
            return {'user_id': badges[pin], 'refused': GONE if gone else ''}
        if pin in closed:
            card = closed[pin]
            # Passage fait avant la fermeture et reçu après, par exemple au retour du réseau.
            before = card.status == 'revoked' and card.closed_at and at < card.closed_at and _covers(card, day)
            return {**_card_values(card), 'refused': '' if before else refusal(card, None, day)}
        return {}
    return find


def _card_values(card):
    return {'card_id': card.pk, **{name + '_id': getattr(card, name + '_id') for name in HOLDERS}}


# --- Enregistrement ----------------------------------------------------------------------------------------

@transaction.atomic
def record_passage(institute, at, *, card=None, device=None, pin='', direction='', method='other', user=None):
    """Enregistrer un passage une seule fois et mettre la journée à jour. Renvoie (passage, créé).

    Une carte donnée a déjà été contrôlée par l'appelant ; un code seul est contrôlé ici.
    """
    pin = pin or (card.pin if card else '')
    if device and device.direction != 'auto':
        direction = device.direction
    if card:
        holder = _card_values(card)
    else:
        holder = resolver(institute, [pin])(pin, at) if pin else {}
    values = dict(institute=institute, direction=direction, method=method, recorded_by=user, **holder)
    if device is None:
        passage, created = Passage.objects.create(device=None, pin=pin, at=at, **values), True
    else:
        passage, created = Passage.objects.get_or_create(device=device, pin=pin, at=at, defaults=values)
    if created:
        update_days(institute, [passage])
    return passage, created


@transaction.atomic
def record_batch(device, items):
    """Enregistrer un lot (code, instant, sens, moyen) d'une pointeuse. Un lot déjà reçu ne change rien."""
    institute = device.institute
    items = {(pin, at): (direction, method) for pin, at, direction, method in items}
    find = resolver(institute, {pin for pin, _ in items})
    known = set(Passage.objects.filter(device=device, at__in={at for _, at in items}).values_list('pin', 'at')
                ) if len(items) <= 500 else set(Passage.objects.filter(
                    device=device, at__range=(min(at for _, at in items), max(at for _, at in items))).values_list('pin', 'at'))
    fresh = [Passage(institute=institute, device=device, pin=pin, at=at, method=method,
                     direction=device.direction if device.direction != 'auto' else direction, **find(pin, at))
             for (pin, at), (direction, method) in items.items() if (pin, at) not in known]
    # Deux envois simultanés du même lot : la contrainte d'unicité écarte le second.
    Passage.objects.bulk_create(fresh, batch_size=500, ignore_conflicts=True)
    update_days(institute, fresh)
    return {'created': len(fresh), 'duplicates': len(items) - len(fresh),
            'unknown': len({p.pin for p in fresh if not any(getattr(p, name + '_id') for name in HOLDERS)})}


def unknown(institute):
    return Passage.objects.filter(institute=institute, **{name: None for name in HOLDERS}).exclude(pin='')


@transaction.atomic
def match_unknown(institute, pin=None):
    """Rattacher les passages dont le code est désormais connu et relire les refus, puis refaire leurs journées.

    Un refus n'est levé que pour la même personne, et jamais si la carte utilisée a été déclarée perdue.
    """
    refusals = Passage.objects.filter(institute=institute).exclude(refused='').exclude(card__status='lost')
    rows = (unknown(institute) | refusals).filter(**({'pin': pin} if pin else {}))
    pins = set(rows.order_by().values_list('pin', flat=True).distinct())
    find, changed = resolver(institute, pins), []
    for passage in rows.filter(pin__in=pins).iterator(chunk_size=2000):
        found = find(passage.pin, passage.at)
        if passage.refused and (found.get('refused') or not any(
                found.get(name + '_id') and found[name + '_id'] == getattr(passage, name + '_id') for name in HOLDERS)):
            continue
        if found:
            for name, value in found.items():
                setattr(passage, name, value)
            changed.append(passage)
    Passage.objects.bulk_update(changed, ['card', 'refused', *HOLDERS], batch_size=500)
    update_days(institute, changed)
    return len(changed)


# --- Lecture d'une journée ---------------------------------------------------------------------------------

def local(at):
    return at.astimezone(ABIDJAN)


def bounds(first, last=None):
    """Instants qui délimitent un ou plusieurs jours, à l'heure de Côte d'Ivoire."""
    start = datetime.combine(first, time.min, ABIDJAN)
    return start, datetime.combine((last or first) + timedelta(days=1), time.min, ABIDJAN)


def in_days(first, last=None):
    start, end = bounds(first, last)
    return Q(at__gte=start, at__lt=end)


def settings_for(institute):
    return PresenceSettings.objects.filter(institute=institute).first() or PresenceSettings(institute=institute)


class Hours:
    """Heures de cours d'une classe, un jour donné : son propre horaire, sinon celui de l'école."""

    def __init__(self, institute, rules=None):
        self.rules = rules or settings_for(institute)
        self.own = defaultdict(dict)
        for department, weekday, start, end in ClassHours.objects.filter(institute=institute).values_list(
                'department_id', 'weekday', 'start', 'end'):
            self.own[department][weekday] = (start, end)
        self.off = list(SchoolClosure.objects.filter(institute=institute))

    @property
    def known(self):
        return bool(self.own or self.rules.student_start)

    def closure(self, day):
        return next((item.label for item in self.off if item.start <= day <= item.end), '')

    def of(self, department, day):
        """(arrivée, départ), ou None si la classe n'a pas cours. Une heure non saisie vaut None."""
        if self.closure(day):
            return None
        if department in self.own:
            return self.own[department].get(day.isoweekday())
        return (self.rules.student_start, self.rules.student_end) if day.isoweekday() in self.rules.student_days else None

    def start(self, department, day):
        return (self.of(department, day) or (None, None))[0]


def summary(passages, repeat_minutes=0):
    """Arrivée, départ et présence d'une personne pour un jour, d'après ses couples (instant, sens)."""
    kept = []
    for at, direction in sorted(passages, key=lambda item: item[0]):
        # Un sens différent n'est pas une répétition : l'entrée et la sortie peuvent avoir chacune leur appareil.
        if kept and at - kept[-1][0] < timedelta(minutes=repeat_minutes) and direction == kept[-1][1]:
            continue
        kept.append((at, direction))
    entries = [at for at, direction in kept if direction != 'out']
    arrival = entries[0] if entries else None
    exits = [at for at, direction in kept if direction != 'in' and (arrival is None or at > arrival)]
    inside = False
    for _, direction in kept:
        inside = (direction or ('out' if inside else 'in')) == 'in'
    return {'arrival': local(arrival).time() if arrival else None,
            'departure': local(exits[-1]).time() if exits else None,
            'inside': inside, 'last': local(kept[-1][0]).time() if kept else None, 'count': len(kept)}


def late_minutes(arrival, start, tolerance=0):
    """Minutes de retard après l'heure prévue. Sans heure saisie par l'école, il n'y a pas de retard."""
    if not arrival or not start:
        return 0
    gap = arrival.hour * 60 + arrival.minute - start.hour * 60 - start.minute
    return gap if gap > tolerance else 0


# --- Mise à jour des journées ------------------------------------------------------------------------------

def _grouped(institute, name, keys):
    """Passages de tous les jours concernés, lus en une requête : {(titulaire, jour): [(instant, sens)]}."""
    days = [day for _, day in keys]
    found = defaultdict(list)
    for owner, at, direction in Passage.objects.filter(
            in_days(min(days), max(days)), institute=institute, refused='', **{name + '__in': {owner for owner, _ in keys}},
    ).order_by().values_list(name + '_id', 'at', 'direction'):
        key = (owner, local(at).date())
        if key in keys:
            found[key].append((at, direction))
    return found


def update_days(institute, passages):
    """Recalculer les journées touchées. Aucune absence n'est créée ici."""
    keys = {(name, getattr(p, name + '_id'), local(p.at).date()) for p in passages if not p.refused
            for name in HOLDERS if getattr(p, name + '_id')}
    if not keys:
        return
    rules = settings_for(institute)
    _update_staff(institute, {key for key in keys if key[0] != 'student'}, rules)
    if rules.mark_students:
        _update_students(institute, {(owner, day) for name, owner, day in keys if name == 'student'}, rules)


def accounts(institute):
    """Compte de connexion d'une fiche : {('teacher', id): compte, ('staff_file', id): compte}."""
    from django_school_management.payroll.models import StaffFile
    from django_school_management.teachers.models import Teacher
    from .personnel_forms import employees
    users = dict(employees(institute).order_by().values_list('pk', 'employee_or_student_id'))
    codes = {code: pk for pk, code in users.items() if code}
    found = {('teacher', pk): codes[code] for pk, code in Teacher.objects.filter(
        institute=institute).values_list('pk', 'employee_id') if code in codes}
    for pk, user, teacher in StaffFile.objects.filter(institute=institute).values_list('pk', 'user_id', 'teacher_id'):
        if user in users:
            if teacher:
                found.setdefault(('teacher', teacher), user)
        else:
            user = found.get(('teacher', teacher))
        if user:
            found['staff_file', pk] = user
    found.update({('user', pk): pk for pk in users})
    return found


def _update_staff(institute, keys, rules):
    if not keys:
        return
    links = accounts(institute)
    wanted = {(links[name, owner], day) for name, owner, day in keys if (name, owner) in links}
    if not wanted:
        return
    people, days = {user for user, _ in wanted}, {day for _, day in wanted}
    # Une même personne peut avoir pointé avec sa fiche et avec son compte.
    owners, times = defaultdict(dict), defaultdict(list)
    for (name, owner), user in links.items():
        if user in people:
            owners[name][owner] = user
    for name, users in owners.items():
        for (owner, day), rows in _grouped(institute, name, {(o, d) for o in users for d in days}).items():
            times[users[owner], day] += rows
    StaffDay.objects.bulk_create([StaffDay(institute=institute, user_id=user, date=day, source=CLOCKED)
                                  for user, day in wanted], ignore_conflicts=True, batch_size=500)
    changed = []
    for record in StaffDay.objects.select_for_update().filter(
            institute=institute, user__in=people, date__in=days, source__in=(CLOCKED, IMPORTED)):
        if (record.user_id, record.date) not in wanted:
            continue
        result = summary(times[record.user_id, record.date], rules.repeat_minutes)
        arrival, departure = result['arrival'], result['departure']
        if record.source == IMPORTED:
            known = {t for t in (record.arrival_time, record.departure_time, arrival, departure) if t}
            arrival, departure = min(known), max(known) if len(known) > 1 else None
        if (arrival, departure) != (record.arrival_time, record.departure_time):
            record.arrival_time, record.departure_time, record.modified = arrival, departure, timezone.now()
            changed.append(record)
    StaffDay.objects.bulk_update(changed, ['arrival_time', 'departure_time', 'modified'], batch_size=500)


def own_marks(institute):
    """Lignes d'appel écrites par le pointage et jamais reprises par une personne."""
    return DailyAttendance.objects.filter(institute=institute, recorded_by=None, note__startswith=MARK)


def _update_students(institute, keys, rules):
    from django_school_management.students.models import Student
    if not keys:
        return
    classes = dict(Student.objects.filter(
        pk__in={owner for owner, _ in keys}, admission_student__choosen_department__institute=institute,
    ).values_list('pk', 'admission_student__choosen_department_id'))
    keys = {key for key in keys if key[0] in classes}
    if not keys:
        return
    times = _grouped(institute, 'student', keys)
    done = {(row.student_id, row.day): row for row in DailyAttendance.objects.select_for_update().filter(
        institute=institute, student__in=classes, day__in={day for _, day in keys})}
    hours, created, changed, drafts = Hours(institute, rules), [], [], []
    for student, day in keys:
        arrival = summary(times[student, day], rules.repeat_minutes)['arrival']
        start = hours.start(classes[student], day)
        late = late_minutes(arrival, start, rules.tolerance)
        status = 'late' if late else 'present'
        note = MARK + (f' · arrivée {arrival:%H:%M}' if arrival else '')
        row = done.get((student, day))
        if row and (row.recorded_by_id or not row.note.startswith(MARK)):
            continue  # appel fait par une personne
        if row and (row.status, row.note) == (status, note):
            continue
        if not row and not start:
            continue  # pas de cours ce jour-là, ou heure non saisie
        if not row:
            created.append(DailyAttendance(institute=institute, student_id=student, day=day, status=status, note=note,
                                           department_id=classes[student]))
        else:
            row.status, row.note, row.updated_at = status, note, timezone.now()
            changed.append(row)
        drafts.append((student, day, status, arrival))
    DailyAttendance.objects.bulk_create(created, ignore_conflicts=True, batch_size=500)
    DailyAttendance.objects.bulk_update(changed, ['status', 'note', 'updated_at'], batch_size=500)
    if rules.notify_parents:
        prepare_messages(institute, drafts)


def prepare_messages(institute, rows, user=None):
    """Préparer un message par retard ou absence. Rien ne part sans un clic dans la page SMS."""
    from django_school_management.students.models import Student
    from .models import SMSMessage
    from .sms_delivery import phone_of, plain, prepare
    # Un rattrapage ancien ne doit pas produire des dizaines de messages dépassés.
    recent = local(timezone.now()).date() - timedelta(days=2)
    rows = [row for row in rows if row[1] >= recent]
    if not rows:
        return 0
    pupils = Student.objects.select_related('admission_student', 'extended_profile').in_bulk({row[0] for row in rows})
    known = defaultdict(list)
    for item in SMSMessage.objects.filter(institute=institute, student__in=pupils, category='absence').exclude(
            status__in=('cancelled', 'failed')).only('student_id', 'body', 'status', 'queued_at'):
        known[item.student_id].append(item)
    entries, outdated = [], []
    school = plain(institute.name)[:40]
    for key, day, status, arrival in rows:
        if key not in pupils:
            continue
        student, stamp = pupils[key], f'le {day:%d/%m/%Y}'
        start = plain(f'{school} - {student.admission_student.name} : ')
        previous = [item for item in known[key] if item.body.startswith(start) and stamp in item.body]
        drafts = [item for item in previous if item.status == 'pending' and not item.queued_at]
        outdated += [item.pk for item in drafts]
        if status == 'late' and arrival:
            text = f'arrivee en retard {stamp} a {arrival:%H:%M}.'
        elif status == 'absent':
            text = f"aucun passage enregistre {stamp}. Merci de contacter l'ecole."
        else:
            continue
        phone = phone_of(student)
        if phone and len(drafts) == len(previous):
            entries.append((student, start + text, phone))
    SMSMessage.objects.filter(pk__in=outdated, status='pending', queued_at=None).update(
        status='cancelled', modified=timezone.now())
    return len(prepare(institute, 'absence', entries, user))
