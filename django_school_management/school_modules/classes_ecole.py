"""Classes de l'école : libellé, ordre pédagogique, liste unique et ouverture à l'inscription.

Une classe naît à l'inscription d'un élève (niveau + indice). Partout ailleurs, on choisit
une classe existante complète, par exemple « 6ème A ».
"""
import re
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.db.models.functions import Coalesce, Left, Length, StrIndex

from django_school_management.academics.models import Batch, Department
from django_school_management.students.models import Enrollment, Student

from .fee_rules import level_code
from .models import CLASS_INDICES_ALPHA, CLASS_INDICES_NUMERIC, ClassCapacity
from .niveaux import TECHNICAL, VOCATIONAL, parse
from .school_setup import CYCLES, LEVELS, class_name, class_plan, indices, levels_for

MAX_INDICES = 26
CYCLES_TECHNIQUES = {'Lycée technique': [level for level in TECHNICAL if level not in LEVELS],
                     'Formation professionnelle': VOCATIONAL}
ORDRE = [level for levels in (*CYCLES.values(), *CYCLES_TECHNIQUES.values()) for level in levels]
_RANG = {level: rank for rank, level in enumerate(ORDRE)}
_PAR_LONGUEUR = sorted(ORDRE, key=len, reverse=True)
_PAR_CODE = {level_code(level): level for level in ORDRE}
# Anciennes écritures : « 6e A », « Terminale D ».
_ANCIENS = (('6', '6ème'), ('5', '5ème'), ('4', '4ème'), ('3', '3ème'), ('2', '2nde A'), ('Sec', '2nde A'),
            ('1', '1ère A'), ('Prem', '1ère A'), ('Term', 'Tle A'))


def nom_court(name):
    """« 6ème A · 42 » devient « 6ème A »."""
    return ' '.join((name or '').split(' · ')[0].split())


def decouper(name):
    """Séparer le niveau et l'indice : « Tle D 2 » donne (« Tle D », « 2 »)."""
    name = nom_court(name)
    found = parse(name)
    if found:
        return found.level, found.index
    folded = name.casefold()
    for level in _PAR_LONGUEUR:
        if folded == level.casefold():
            return level, ''
        if folded.startswith(level.casefold() + ' '):
            return level, name[len(level) + 1:]
    head, _, tail = name.rpartition(' ')
    if head and level_code(head) in _PAR_CODE:
        return _PAR_CODE[level_code(head)], tail
    match = re.fullmatch(r'(.*\d(?:e|è|eme|ème)?)([A-DF-Za-df-z]|(?<=e)\d+)', name)
    if match and level_code(match[1]) in _PAR_CODE:
        return _PAR_CODE[level_code(match[1])], match[2]
    # « Terminale D » n'a pas d'indice, « Tle A2 » en a un.
    match = re.fullmatch(r'[ACD]([A-Z]|\d+)', tail, re.I)
    return _PAR_CODE.get(level_code(name), name), match[1] if match and level_code(name) in _PAR_CODE else ''


def libelle(name, section=''):
    """Nom affiché. L'indice de la fiche ne sert que si la classe porte seulement le nom du niveau."""
    level, index = decouper(name)
    return nom_court(name) if index or not section else class_name(nom_court(name), section)


def libelle_eleve(student):
    department = student.admission_student.choosen_department
    if not department:
        return ''
    return libelle(department.name, getattr(getattr(student, 'extended_profile', None), 'classe_indice', ''))


def cle_classe(name, section=''):
    """Clé de tri : PS … Tle, puis indice (« 2 » avant « 10 »)."""
    level, index = decouper(name)
    index = index or section
    rang = _RANG.get(level)
    if rang is None:
        found = parse(level)  # « CAP 1 Couture » se range avec « CAP 1 »
        rang = _RANG.get(found.canonical if found and found.professional else None, len(ORDRE))
    return rang, level if level not in _RANG else '', len(index), index


def par_ordre(departments):
    """Le même ordre dans la base, pour les listes et formulaires alimentés par un queryset."""
    whens = [When(name__istartswith=level, then=Value(_RANG[level])) for level in _PAR_LONGUEUR]
    whens += [When(name__istartswith=start, then=Value(_RANG[level])) for start, level in _ANCIENS]
    clean = Case(When(name__contains=' · ', then=Left('name', StrIndex('name', Value(' · ')) - 1)), default=F('name'))
    return departments.order_by(
        Case(*whens, default=Value(len(ORDRE)), output_field=IntegerField()), Length(clean), clean, 'pk')


def classes_de(students):
    """Classes ayant des élèves dans cette liste, en un seul choix par classe : value, label, count."""
    rows = students.order_by().values_list(
        'admission_student__choosen_department_id', 'admission_student__choosen_department__name',
        Coalesce('extended_profile__classe_indice', Value(''))).annotate(total=Count('pk', distinct=True))
    groups = defaultdict(dict)
    for pk, name, section, total in rows:
        if pk:
            section = '' if decouper(name)[1] else section
            groups[pk, name][section] = groups[pk, name].get(section, 0) + total
    found = [
        dict(value=f'{pk}:{section}' if len(sections) > 1 else str(pk), label=libelle(name, section),
             count=count, key=cle_classe(name, section))
        for (pk, name), sections in groups.items() for section, count in sections.items()
    ]
    return sorted(found, key=lambda row: (row['key'], row['value']))


def lire_classe(value):
    """« 12 » ou « 12:A » : identifiant de classe et section, ou (None, '') si la valeur est illisible."""
    pk, _, section = str(value or '').partition(':')
    return (int(pk), section) if pk.isdecimal() and len(pk) < 19 else (None, '')


def filtrer(students, value, indice=''):
    """Appliquer le choix de classe. `indice` reste accepté pour les anciennes adresses."""
    if value:
        pk, section = lire_classe(value)
        if pk is None:
            return students.none()
        students = students.filter(admission_student__choosen_department_id=pk)
        if ':' in str(value):
            students = (students.filter(extended_profile__classe_indice=section) if section else students.filter(
                Q(extended_profile=None) | Q(extended_profile__classe_indice='')))
    if indice:
        students = students.filter(extended_profile__classe_indice=indice)
    return students


def choix_retenu(classes, value, indice=''):
    """Valeur à présélectionner, y compris pour une ancienne adresse « classe + indice »."""
    pk, section = lire_classe(value)
    values = {row['value'] for row in classes}
    for candidate in (value, f'{pk}:{section or indice}', str(pk)):
        if candidate in values:
            return candidate
    return ''


# ── Ouverture à l'inscription ──

def etat_classes(school, year):
    """{(niveau, indice): classe, effectif, plafond} de toute l'école pour l'année donnée."""
    departments = list(par_ordre(Department.objects.filter(institute=school)))
    ids = [d.pk for d in departments]
    counts, pending, limits = defaultdict(dict), {}, {}
    if year:
        for pk, section, total in Student.objects.filter(
            admission_student__choosen_department__in=ids, ac_session=year,
        ).order_by().values_list('admission_student__choosen_department_id', Coalesce(
                'extended_profile__classe_indice', Value(''))).annotate(total=Count('pk')):
            counts[pk][section] = total
        pending = dict(Enrollment.objects.filter(
            department__in=ids, academic_session=year, status__in=('approved', 'completed'), student=None,
        ).order_by().values_list('department').annotate(total=Count('pk')))
    for pk, session, maximum in ClassCapacity.objects.filter(
            Q(ac_session=year) | Q(ac_session=None), department__in=ids).order_by('pk').values_list(
            'department_id', 'ac_session_id', 'max_students'):
        limits.setdefault(pk, {}).setdefault(session, maximum)
    result, shared = {}, []
    for dept in departments:
        level, index = decouper(dept.name)
        caps = limits.get(dept.pk, {})
        total = max(sum(counts[dept.pk].values()), pending.get(dept.pk, 0))
        row = dict(department=dept, count=total, total=total, limit=caps.get(getattr(year, 'pk', None), caps.get(None)))
        sections = {} if index else {s: n for s, n in counts[dept.pk].items() if s}
        if sections:
            shared.append((level, row, counts[dept.pk]))
        else:
            result.setdefault((level, index), row)
    # Ancien fonctionnement : un seul niveau enregistré, partagé par les indices des fiches élèves.
    for level, row, sections in shared:
        for section, count in sections.items():
            result.setdefault((level, section), {**row, 'count': count})
    return result


def _conventions(school):
    config = class_plan(school)
    if config:
        return indices(config['nommage'], MAX_INDICES), False
    return CLASS_INDICES_ALPHA + CLASS_INDICES_NUMERIC, True


def niveaux_par_cycle(school, etat):
    """Niveaux des types d'enseignement et des filières de l'école ; les cycles déjà ouverts d'abord."""
    used = {level for level, _ in etat}
    offered = list(dict.fromkeys([*levels_for(school), *used.intersection(ORDRE)]))
    groups = {name: [level for level in levels if level in offered] for name, levels in CYCLES.items()}
    rest = [level for level in offered if not any(level in levels for levels in groups.values())]
    for level in rest + sorted(used.difference(offered)):
        found = parse(level)
        name = ('Autres niveaux de l’école' if not found else
                'Formation professionnelle' if found.professional else 'Lycée technique')
        groups.setdefault(name, []).append(level)
    return dict(sorted(((name, levels) for name, levels in groups.items() if levels),
                       key=lambda item: not used.intersection(item[1])))


class ChoixClasse:
    """Choix « niveau + indice » d'une inscription, réinscription, correction ou arrivée par transfert."""

    def __init__(self, school, year, niveaux=None):
        self.school, self.year = school, year
        self.etat = etat_classes(school, year)
        self.indices, self.libre = _conventions(school)
        self.cycles = {}
        for name, levels in niveaux_par_cycle(school, self.etat).items():
            levels = [level for level in levels if niveaux is None or niveaux(level)]
            if levels:
                self.cycles[name] = levels
        self.niveaux = [level for levels in self.cycles.values() for level in levels]

    def indices_de(self, level):
        existing = [index for (name, index) in self.etat if name == level and index not in self.indices and index]
        plain = self.libre or (level, '') in self.etat
        return [*self.indices, *existing, *([''] if plain else [])]

    def donnees(self):
        """Données du sélecteur : effectif et plafond des classes déjà ouvertes."""
        classes = defaultdict(dict)
        for (level, index), row in self.etat.items():
            classes[level][index] = [row['count'], row['limit'], row['total']]
        return {'indices': self.indices, 'libre': self.libre, 'classes': classes}

    def lire(self, level, index):
        level, index = ' '.join((level or '').split()), (index or '').strip()
        index = '' if index == '-' else index  # « sans indice », choisi explicitement
        if level not in self.niveaux and not index:
            # Les anciennes fiches envoient « 6ème A » dans un seul champ.
            level, index = decouper(level)
        index = {value.casefold(): value for value in self.indices_de(level)}.get(index.casefold())
        if level not in self.niveaux or index is None:
            raise ValidationError('Choisissez un niveau et un indice de classe dans les listes.')
        return level, index

    def propositions(self, nouvelles=6):
        """Classes ouvertes puis prochaines classes à ouvrir, en une liste (réinscription collective)."""
        opened, new = [], []
        for level in self.niveaux:
            free = []
            for index in self.indices_de(level):
                row = self.etat.get((level, index))
                if row:
                    full = row['limit'] is not None and row['total'] >= row['limit']
                    places = f"{row['total']}/{row['limit']}" if row['limit'] is not None else str(row['count'])
                    opened.append(dict(value=f'{level}|{index}', full=full,
                                       label=f"{class_name(level, index)} ({places}{', complète' if full else ''})"))
                elif index:
                    free.append(dict(value=f'{level}|{index}', label=class_name(level, index)))
            new += free[:nouvelles]
        return dict(ouvertes=opened, nouvelles=new)


def ouvrir_classe(school, user, level, index, year=None):
    """Classe correspondant au niveau et à l'indice, créée si elle n'existe pas encore."""
    row = etat_classes(school, year).get((level, index))
    if row:
        return row['department']
    label = class_name(level, index)
    # Le nom est unique dans le schéma historique, même entre écoles.
    name = f'{label} · {school.pk}' if Department.objects.filter(name=label).exists() else label
    code = Department.objects.order_by('-code').values_list('code', flat=True).first() or 100
    return Department.objects.create(
        name=name, code=code + 1, institute=school, created_by=user,
        short_name=re.sub('[^A-Z0-9]', '', label.upper())[:5] or 'CL')


def niveau_dossier(level):
    """Code du niveau dans le dossier d'inscription : « 2nde C » donne « 2nde », « CP2 » donne « CP »."""
    from .services_reinscription import enrollment_level, normalize_level_and_serie
    return enrollment_level(normalize_level_and_serie(level)[0]) or level[:10]


def classes_primaires(school):
    """Classes du primaire et du préscolaire : notées par compositions, jamais par trimestre sur 20."""
    from .primaire import LEVELS
    from .services_reinscription import normalize_level_and_serie
    return [pk for pk, name in Department.objects.filter(institute=school).values_list('pk', 'name')
            if normalize_level_and_serie(name)[0] in LEVELS]


def lot_annuel(department, year):
    """Groupe de la classe pour l'année, sans en créer un second."""
    batches = Batch.objects.filter(department=department, year=year)
    return batches.filter(number=1).first() or batches.order_by('number', 'pk').first() or Batch.objects.create(
        department=department, year=year, number=1)


def sans_doublon(libelle):
    """« 6ème A A », enregistré autrefois avec l'indice répété, se lit « 6ème A »."""
    mots = (libelle or '').split()
    return ' '.join(mots[:-1] if len(mots) > 2 and mots[-1] == mots[-2] else mots)
