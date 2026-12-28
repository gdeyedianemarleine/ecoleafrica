"""Cartes d'accès : titulaires, création, vie de la carte et contrôle.

Une personne peut avoir un compte, une fiche enseignant et une fiche de paie : elle n'a qu'une carte.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from PIL import Image, ImageOps

from django_school_management.accounts.models import User
from django_school_management.institute.models import InstituteProfile
from django_school_management.payroll.models import StaffFile
from django_school_management.students.models import PrivatePortrait, Student
from django_school_management.teachers.models import Teacher

from .cartes_models import CardPhoto
from .classes_ecole import libelle_eleve
from .models import UserSchoolMembership
from .personnel_forms import NON_STAFF, employees
from .personnel_models import ClockBadge
from .presence import record_passage
from .presence_models import HOLDERS, AccessCard, Passage, PresenceSettings
from .role_policy import EDUCATORS

CATEGORIES = {'eleve': 'Élèves', 'enseignant': 'Enseignants', 'personnel': 'Personnel administratif'}
ONE = {'eleve': 'Élève', 'enseignant': 'Enseignant', 'personnel': 'Personnel'}
LETTERS = {'eleve': 'E', 'enseignant': 'P', 'personnel': 'A'}
# Habilitations de paie qui ouvrent déjà la liste des dossiers du personnel.
PAY_FILES = {'staff', 'salary', 'salary_approve', 'compute', 'approve'}
PIN = re.compile(r'[1-9]\d{0,8}')
FIRST_PIN = 1001  # les premiers codes sont souvent déjà pris par les administrateurs de la pointeuse
NO_PHOTO = ('', 'teacheravatar.jpg')
GONE = 'N’est plus en activité dans l’école'
# Un lecteur USB réglé en QWERTY sur un ordinateur en AZERTY déforme le jeton : on rétablit les touches.
AZERTY = str.maketrans('qawzQAWZ,?&é"\'(-è_çà)°', 'aqzwAQZWmM1234567890-_')


# --- Droits -------------------------------------------------------------------------------------------

def manages_students(space):
    return bool(space.school and (space.management or space.enrollment) and 'impressions' not in space.denied)


def manages_staff(space):
    return bool(space.school and space.management and not {'impressions', 'personnel'} & space.denied)


def controls(space):
    return bool(space.school and space.academic and (space.management or space.role in EDUCATORS))


def sees_pay_files(request):
    from django_school_management.payroll.rights import capabilities
    return bool(PAY_FILES & capabilities(request))


# --- Titulaires ---------------------------------------------------------------------------------------

@dataclass
class Person:
    category: str
    name: str
    label: str
    ids: dict  # {'user': {5}, 'teacher': {12}}
    gone: bool = False
    photos: list = field(default_factory=list)  # champs image possibles, du plus sûr au moins sûr
    card: AccessCard = None  # carte ouverte la plus récente
    extra: list = field(default_factory=list)  # autres cartes ouvertes de la même personne
    own_photo: bool = False

    @property
    def holder(self):
        """Fiche portée par la carte : le compte d'abord, car les présences du personnel en dépendent."""
        return next((kind, min(self.ids[kind])) for kind in HOLDERS if self.ids.get(kind))

    @property
    def key(self):
        return '%s-%s' % self.holder

    @property
    def pay_only(self):
        return set(self.ids) == {'staff_file'}

    @property
    def has_photo(self):
        return self.own_photo or bool(self.photos)

    def match(self):
        """Condition qui retrouve les enregistrements de cette personne, sous toutes ses fiches."""
        rule = Q(pk__in=[])
        for kind, keys in self.ids.items():
            rule |= Q(**{kind + '__in': keys})
        return rule


def usable(image):
    return bool(image) and image.name not in NO_PHOTO


def pupil(student):
    info = student.admission_student
    return Person('eleve', ' '.join(info.name.split()), libelle_eleve(student), {'student': {student.pk}},
                  gone=student.is_dropped or student.is_alumni, photos=[info.photo] if usable(info.photo) else [])


def staff_people(school):
    """Personnel de l'école, une seule entrée par personne quel que soit le nombre de ses fiches."""
    memberships = {m.user_id: m for m in UserSchoolMembership.objects.filter(institute=school)}
    active = {u.pk: u for u in employees(school).select_related('profile')}
    accounts = {u.pk: u for u in User.objects.filter(
        Q(pk__in=memberships) | Q(institute=school), is_superuser=False).select_related('profile')}

    def role(user):
        return memberships[user.pk].role if user.pk in memberships else user.requested_role

    accounts = {pk: u for pk, u in accounts.items() if role(u) not in NON_STAFF and (
        pk in active or not u.is_active or pk in memberships and not memberships[pk].is_active)}
    teachers = {t.pk: t for t in Teacher.objects.filter(institute=school).select_related('designation')}
    files = {f.pk: f for f in StaffFile.objects.filter(institute=school).only(
        'last_name', 'first_names', 'function', 'job_title', 'status', 'exit_date', 'user_id', 'teacher_id')}
    sources = {'user': accounts, 'teacher': teachers, 'staff_file': files}

    group = {(kind, pk): (kind, pk) for kind, rows in sources.items() for pk in rows}

    def root(node):
        while group[node] != node:
            node = group[node]
        return node

    def join(a, b):
        if a in group and b in group:
            group[root(a)] = root(b)

    by_code = {}
    for pk, user in accounts.items():
        if code := (user.employee_or_student_id or '').strip():
            by_code.setdefault(code, pk)
    for pk, teacher in teachers.items():
        join(('teacher', pk), ('user', by_code.get(teacher.employee_id.strip())))
    for pk, item in files.items():
        join(('staff_file', pk), ('user', item.user_id))
        join(('staff_file', pk), ('teacher', item.teacher_id))
    members = defaultdict(lambda: defaultdict(set))
    for node in group:
        members[root(node)][node[0]].add(node[1])

    today, people = timezone.localdate(), []
    for ids in members.values():
        users = [accounts[pk] for pk in sorted(ids.get('user', ()))]
        profs = [teachers[pk] for pk in sorted(ids.get('teacher', ()))]
        papers = [files[pk] for pk in sorted(ids.get('staff_file', ()))]
        user = users[0] if users else None
        left = [f.status == 'left' and (not f.exit_date or f.exit_date <= today) for f in papers]
        closed = any(u.pk not in active for u in users)
        teaches = role(user) == 'teacher' if user else bool(profs) or papers[0].function == 'enseignant'
        # La fonction de la fiche de paie ne sert que si la personne n'a aucune autre fiche.
        if profs and teaches:
            label = profs[0].designation.title
        elif user:
            label = user.get_requested_role_display() if user.pk not in memberships else memberships[user.pk].get_role_display()
        elif profs:
            label = profs[0].designation.title
        else:
            label = papers[0].job_title or papers[0].get_function_display()
        name = (profs[0].name if profs else user and (user.get_full_name() or '')) or (
            papers[0].name if papers else user.username)
        photos = [t.photo for t in profs] + [p.profile_picture for p in (getattr(u, 'profile', None) for u in users) if p]
        people.append(Person('enseignant' if teaches else 'personnel', ' '.join(name.split()), label, dict(ids),
                             gone=all(left) if papers else closed, photos=[p for p in photos if usable(p)]))
    return sorted(people, key=lambda p: p.name.casefold())


def attach(school, people):
    """Relier d'un coup les cartes ouvertes et les photos de carte aux personnes affichées."""
    owners = {(kind, pk): person for person in people for kind, keys in person.ids.items() for pk in keys}
    pupils = [pk for kind, pk in owners if kind == 'student']
    scope = Q(student__in=pupils) if pupils else Q(student=None)
    for card in AccessCard.objects.filter(scope, institute=school, status='active').order_by('-created', '-pk'):
        person = owners.get(holder_of(card))
        if person and person.card:
            person.extra.append(card)
        elif person:
            person.card = card
    if len(pupils) < len(owners):
        for item in CardPhoto.objects.filter(institute=school).defer('image'):
            if person := owners.get(holder_of(item)):
                person.own_photo = True
    return people


def holder_of(record):
    return next(((kind, getattr(record, kind + '_id')) for kind in HOLDERS if getattr(record, kind + '_id')), None)


def person_of(card):
    """Titulaire d'une carte, ou None s'il ne fait plus partie des fiches de l'école."""
    if card.student_id:
        student = Student._base_manager.select_related(
            'admission_student__choosen_department', 'extended_profile').get(pk=card.student_id)
        person = pupil(student)
        department = student.admission_student.choosen_department
        person.gone = person.gone or not department or department.institute_id != card.institute_id
        return person
    kind, pk = holder_of(card)
    return next((p for p in staff_people(card.institute) if pk in p.ids.get(kind, ())), None)


# --- Photos -------------------------------------------------------------------------------------------

def thumbnail(data, size=(330, 420)):
    with Image.open(BytesIO(data)) as source:
        if source.width * source.height > 16_000_000:
            raise ValueError
        image = ImageOps.fit(ImageOps.exif_transpose(source).convert('RGB'), size, centering=(.5, .35))
    output = BytesIO()
    image.save(output, 'JPEG', quality=82)
    return output.getvalue()


def load_photos(school, people, size=(330, 420)):
    """{clé: JPEG}. Une photo absente ou illisible n'empêche jamais d'imprimer ni de contrôler."""
    rule = Q(pk__in=[])
    for person in people:
        if person.category != 'eleve':
            rule |= person.match()
    own = {holder_of(item): item.image for item in CardPhoto.objects.filter(rule, institute=school)}
    private = {item.pk: item.image for item in PrivatePortrait.objects.filter(
        pk__in=[image.name for person in people for image in person.photos])}
    found = {}
    for person in people:
        saved = [own[kind, pk] for kind, keys in person.ids.items() for pk in keys if (kind, pk) in own]
        for source in saved + person.photos:
            try:
                if hasattr(source, 'open'):
                    data = private.get(source.name)
                    if data is None:
                        with source.open('rb') as stream:
                            data = stream.read(5_000_001)
                else:
                    data = source
                found[person.key] = thumbnail(bytes(data), size)
                break
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                continue
    return found


# --- Création -----------------------------------------------------------------------------------------

def bounds(session):
    """Année scolaire du 1er août au 31 juillet, comme dans le reste de l'application."""
    if not session:
        raise ValidationError('Choisissez d’abord l’année scolaire en cours dans Paramétrage.')
    start, end = date(session.year, 8, 1), date(session.year + 1, 7, 31)
    if end < timezone.localdate():
        raise ValidationError(f'L’année {session} est terminée. Ouvrez la nouvelle année scolaire avant de créer des cartes.')
    return start, end


def covering(end):
    """Cartes ouvertes qui valent jusqu'à la fin de l'année scolaire suivie."""
    return Q(status='active') & (Q(valid_until=None) | Q(valid_until__gte=end))


def up_to_date(card, end):
    return bool(card and card.status == 'active' and (card.valid_until is None or card.valid_until >= end))


def lock(school):
    InstituteProfile.objects.select_for_update().get(pk=school.pk)


def close(card, status, reason):
    card.status, card.closed_at, card.closed_reason = status, timezone.now(), reason[:200]
    card.save(update_fields=['status', 'closed_at', 'closed_reason', 'modified'])


class Pins:
    """Codes de pointeuse : le code ZKTime existant, puis celui de l'ancienne carte, puis le premier libre."""

    def __init__(self, school):
        self.owner = {}
        self.badges = {}
        self.previous = {}
        opened = set()
        for pin, status, *holder in AccessCard.objects.filter(institute=school).order_by('created', 'pk').values_list(
                'pin', 'status', *(kind + '_id' for kind in HOLDERS)):
            owner = next((kind, pk) for kind, pk in zip(HOLDERS, holder) if pk)
            self.previous[owner] = pin
            if pin not in opened:
                self.owner[pin] = owner
            if status == 'active':
                opened.add(pin)
        for badge, user in ClockBadge.objects.filter(institute=school).values_list('badge', 'user_id'):
            if PIN.fullmatch(badge):
                self.badges[user] = badge
                if badge not in opened:
                    self.owner[badge] = ('user', user)
            elif badge.isdecimal():
                self.owner.setdefault(str(int(badge)), None)
        # Un code inconnu reçu d'une pointeuse appartient déjà à quelqu'un : ne pas l'attribuer.
        for pin in Passage.objects.filter(institute=school, card=None).order_by().values_list('pin', flat=True).distinct():
            self.owner.setdefault(pin, None)
        self.next = FIRST_PIN

    def take(self, person):
        mine = [(kind, pk) for kind, keys in person.ids.items() for pk in sorted(keys)]
        wanted = [self.badges.get(pk) for kind, pk in mine if kind == 'user'] + [self.previous.get(item) for item in mine]
        for pin in filter(None, wanted):
            if self.owner[pin] in mine:
                return pin
        while str(self.next) in self.owner:
            self.next += 1
        self.owner[str(self.next)] = mine[0]
        return str(self.next)


@transaction.atomic
def generate(school, people, session, user):
    """Créer les cartes manquantes. Renvoie (créées, déjà à jour)."""
    start, end = bounds(session)
    lock(school)
    people = [person for person in people if not person.gone]
    for person in people:
        person.card, person.extra = None, []
    attach(school, people)
    todo = [person for person in people if not any(up_to_date(card, end) for card in [person.card, *person.extra])]
    pins, series, cards = Pins(school), {}, []
    for person in todo:
        for old in filter(None, [person.card, *person.extra]):
            close(old, 'revoked', 'Validité terminée, carte renouvelée')
        prefix = f'{LETTERS[person.category]}{start.year % 100:02}-'
        if prefix not in series:
            series[prefix] = max((int(number[len(prefix):]) for number in AccessCard.objects.filter(
                institute=school, number__startswith=prefix).values_list('number', flat=True)
                if number[len(prefix):].isdecimal()), default=0)
        series[prefix] += 1
        kind, pk = person.holder
        person.card, person.extra = AccessCard(
            institute=school, number=f'{prefix}{series[prefix]:04}', pin=pins.take(person), valid_from=start,
            valid_until=end, issued_by=user, **{kind + '_id': pk}), []
        cards.append(person.card)
    AccessCard.objects.bulk_create(cards)
    return len(cards), len(people) - len(cards)


@transaction.atomic
def replace(school, person, session, user):
    """Nouvelle carte de la même personne. Les anciennes ne passent plus, le code de pointeuse est gardé."""
    bounds(session)
    lock(school)
    if person.gone:
        raise ValidationError(GONE + '.')
    olds = list(AccessCard.objects.filter(person.match(), institute=school, status='active'))
    if not olds:
        raise ValidationError('Cette carte a déjà été fermée. Rechargez la page.')
    for old in olds:
        close(old, 'revoked', 'Remplacée')
    generate(school, [person], session, user)
    AccessCard.objects.filter(pk__in=[old.pk for old in olds]).update(
        closed_reason=f'Remplacée par {person.card.number}')
    return person.card


# --- Contrôle -----------------------------------------------------------------------------------------

def find(school, code):
    """(carte, moyen) d'après un code lu ou saisi. Une carte d'une autre école reste inconnue."""
    code = code.strip()
    if not code or len(code) > 64:
        return None, ''
    cards = AccessCard.objects.filter(institute=school).select_related('institute')
    chip = code.replace(':', '').upper()
    for method, rule in (('qr', {'token': code}), ('manual', {'number__iexact': code}),
                         ('card', {'rfid': chip or None}),
                         ('qr', {'token': code.translate(AZERTY)})):
        # Une puce peut être passée sur une nouvelle carte : la carte ouverte prime.
        if card := cards.filter(**rule).order_by('status', '-created').first():
            return card, method
    return None, ''


def refusal(card, person, today=None):
    """Motif du refus, ou une chaîne vide si la carte est acceptée."""
    today = today or timezone.localdate()
    if card.status == 'lost':
        return 'Carte déclarée perdue'
    if card.status != 'active':
        return card.closed_reason or 'Carte annulée'
    if not person or person.gone:
        return 'Élève sorti de l’école' if card.student_id else GONE
    if card.valid_from and card.valid_from > today:
        return f'Carte valable à partir du {card.valid_from:%d/%m/%Y}'
    if card.valid_until and card.valid_until < today:
        return f'Carte expirée depuis le {card.valid_until:%d/%m/%Y}'
    return ''


@transaction.atomic
def check_in(school, code, direction, user):
    """Contrôler un code et enregistrer le passage. Un refus n'est jamais compté comme une présence."""
    card, method = find(school, code)
    if not card:
        return {'accepted': False, 'reason': 'Carte inconnue dans cette école'}
    AccessCard.objects.select_for_update().get(pk=card.pk)
    card.refresh_from_db()
    person, now = person_of(card), timezone.now()
    reason = refusal(card, person)
    result = {'accepted': not reason, 'reason': reason, 'number': card.number, 'person': person, 'at': now}
    if reason:
        return result
    settings = PresenceSettings.objects.filter(institute=school).first() or PresenceSettings()
    recent = Passage.objects.filter(institute=school, card=card, refused='',
                                    at__gt=now - timedelta(minutes=settings.repeat_minutes)).order_by('-at').first()
    if recent and (not direction or recent.direction in ('', direction)):
        return {**result, 'at': recent.at, 'repeated': True}
    record_passage(school, now, card=card, direction=direction, method=method, user=user)
    return result


# --- Sorties ------------------------------------------------------------------------------------------

def _close_all(cards, reason):
    cards.filter(status='active').update(status='revoked', closed_at=timezone.now(), closed_reason=reason,
                                         modified=timezone.now())


@receiver(post_save, sender=Student, dispatch_uid='cartes_eleve_sorti')
def student_left(sender, instance, raw=False, **kwargs):
    if not raw and (instance.is_dropped or instance.is_alumni):
        _close_all(AccessCard.objects.filter(student=instance), 'Élève sorti de l’école')


@receiver(post_save, sender=StaffFile, dispatch_uid='cartes_salarie_sorti')
def staff_left(sender, instance, raw=False, **kwargs):
    if raw or instance.status != 'left' or (instance.exit_date and instance.exit_date > timezone.localdate()):
        return
    # La carte peut être portée par le compte, relié à cette fiche seulement par la fiche enseignant.
    person = next((p for p in staff_people(instance.institute) if instance.pk in p.ids.get('staff_file', ())), None)
    if person and person.gone:
        _close_all(AccessCard.objects.filter(person.match(), institute=instance.institute_id), GONE)
