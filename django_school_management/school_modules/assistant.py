"""Assistant « À traiter » : des règles fixes, des nombres comptés en base, un lien pour agir.

Aucun texte généré et aucun service externe. Chaque alerte reprend la règle de la page où elle se règle.
Le nombre de requêtes dépend du nombre de règles, jamais du nombre d'élèves.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from typing import Callable, Optional
from urllib.parse import urlencode

from django.db.models import (
    Case, Count, DecimalField, Exists, F, Min, OuterRef, Q, Subquery, Sum, Value, When,
)
from django.db.models.functions import Cast, Coalesce, Trim, Upper
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import Semester
from django_school_management.result.models import Result, SubjectGroup
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

from .assistant_models import AssistantSettings
from .deadlines import teacher_periods
from .devoirs import tracks_marks, with_state
from .disciplines import identify
from .fee_rules import EXAM_KINDS
from .models import (
    CahierDeTexteEntry, CashRegisterSession, ClassCapacity, DailyAttendance, DevoirMaison, GradeDeadline,
    OnlinePayment, PreviousYearBalance, ReenrollmentDerogation, StudentConductAbsence, TimetableSlot, TuitionPayment,
)
from .presence_models import ClockDevice
from .planning import school_assignments, school_subjects
from .seances_preinscriptions_points import family_requests, lessons

DOMAINS = {'scolarite': 'Scolarité', 'pedagogie': 'Pédagogie', 'suivi': 'Élèves à suivre', 'finances': 'Finances',
           'demarches': 'Démarches officielles', 'pointage': 'Pointage'}
LEVELS = {'urgent': 'Urgent', 'important': 'Important', 'prevoir': 'À prévoir'}
ORDER = {key: rank for rank, key in enumerate(LEVELS)}
TERMS = {1: '1er trimestre', 2: '2e trimestre', 3: '3e trimestre'}
LANGUAGES = ('Allemand', 'Espagnol')
CALL_DAYS = 7
CLASSROOM = 'admission_student__choosen_department'
NUMBER = DecimalField(max_digits=14, decimal_places=4)


def page(route, *args, **query):
    route = route if ':' in route else 'school_modules:' + route
    return reverse(route, args=args) + ('?' + urlencode(query) if query else '')


def plural(count, one, many):
    return f'{count} {one if count == 1 else many}'


def decimal(value):
    text = f'{value:.2f}'.replace('.', ',')
    return text.rstrip('0').rstrip(',')


def money(value):
    return f'{value:,.0f}'.replace(',', '\u202f') + ' FCFA'


def day(value):
    return f'{value:%d/%m/%Y}'


@dataclass
class Alert:
    key: str
    domain: str
    level: str
    count: int
    label: str
    reason: str
    rule: str
    url: str = ''
    action: str = 'Voir la liste'
    due: Optional[date] = None
    rows: Optional[Callable] = None  # lignes brutes, chargées seulement sur la page de détail
    lines: Optional[Callable] = None  # mise en forme des lignes de la page affichée

    def __post_init__(self):
        self.detail = page('a_traiter', regle=self.key) if self.rows else ''
        self.url = self.url or self.detail
        self.level_label = LEVELS[self.level]
        self.domain_label = DOMAINS[self.domain]


def blank(*fields):
    condition = Q()
    for field in fields:
        condition &= Q(**{field: ''}) | Q(**{field + '__isnull': True})
    return condition


def person(student, detail='', **extra):
    info = student.admission_student
    return dict(title=info.name, student=student, detail=' · '.join(filter(None, [
        str(info.choosen_department.name if info.choosen_department else ''),
        student.registration_number or 'Sans matricule', detail])), **extra)


class Assistant:
    def __init__(self, space):
        self.space = space
        self.school = space.school
        self.today = timezone.localdate()
        self.teacher = space.role == 'teacher'

    # --- Données partagées par plusieurs règles, lues une seule fois -------------------------------

    @cached_property
    def limits(self):
        return AssistantSettings.for_school(self.school)

    @cached_property
    def subjects(self):
        return list(school_subjects(self.school).values_list('pk', flat=True))

    @cached_property
    def weights(self):
        from .coefficients import weights_for
        return weights_for(self.school)

    @cached_property
    def links(self):
        """Affectations valables cette année, limitées à celles du professeur connecté."""
        rows = school_assignments(self.school).exclude(department=None, batch=None).filter(
            Q(batch=None) | Q(batch__year=self.space.session))
        return rows.filter(teacher__in=self.space.teachers) if self.teacher else rows

    @cached_property
    def pupils(self):
        if not self.teacher:
            return self.space.current_students.select_related(None).order_by()
        # L'affectation vise le trimestre évalué, pas celui de la fiche de l'élève.
        return Student.objects.filter(
            Exists(self.links.order_by().filter(
                Q(department_id=OuterRef(CLASSROOM + '_id')) | Q(department=None),
                Q(batch_id=OuterRef('batch_id')) | Q(batch=None))),
            admission_student__choosen_department__institute=self.school, ac_session=self.space.session,
        ).order_by()

    @cached_property
    def classes(self):
        return dict(self.space.departments.filter(pk__in=self.pupils.values(CLASSROOM + '_id')).order_by(
            'name').values_list('pk', 'name'))

    @cached_property
    def graded(self):
        """Classes à moyennes trimestrielles. Le primaire et le préscolaire suivent leurs compositions et bilans."""
        from .enseignements import kind_of_class
        return {pk: name for pk, name in self.classes.items() if kind_of_class(name) not in ('prescolaire', 'primaire')}

    @cached_property
    def year(self):
        """Bornes de l'année scolaire, comme pour les relevés mensuels du bulletin."""
        first = self.space.session.year if self.space.session else self.today.year - (self.today.month < 8)
        return date(first, 8, 1), date(first + 1, 7, 31)

    @cached_property
    def calendar(self):
        """Trimestres de l'année scolaire suivie. Un calendrier resté sur une autre année est ignoré."""
        start, end = self.year
        return {number: row for number, row in sorted(GradeDeadline.calendar(self.school).items())
                if (mark := row.end_date or row.entry_deadline or row.start_date) and start <= mark <= end}

    @cached_property
    def semesters(self):
        return dict(Semester.objects.filter(number__in=(1, 2, 3)).values_list('number', 'pk'))

    @cached_property
    def programme(self):
        """Matières prévues par classe et trimestre."""
        return list(SubjectGroup.objects.filter(
            department__in=self.graded, subjects__in=self.subjects, semester__number__in=(1, 2, 3),
        ).order_by('department__name', 'subjects__name', 'semester__number').values_list(
            'department_id', 'subjects__pk', 'subjects__name', 'semester__number').distinct())

    @cached_property
    def services(self):
        return [(dept or other, batch, subject, name, term) for dept, other, batch, subject, name, term
                in self.links.values_list('department_id', 'batch__department_id', 'batch_id', 'subject_id',
                                          'subject__name', 'semester__number')]

    def term_of(self, moment):
        return next((number for number, row in self.calendar.items()
                     if row.start_date and row.end_date and row.start_date <= moment <= row.end_date), None)

    def students(self, items, key='pk'):
        """Charger d'un coup les fiches des seules lignes affichées, dans leur ordre."""
        found = Student.objects.select_related(CLASSROOM).in_bulk([item[key] for item in items])
        return [(found[item[key]], item) for item in items if item[key] in found]

    # --- Scolarité ---------------------------------------------------------------------------------

    def files(self):
        space = self.space
        photos = space.management and 'photos' not in space.denied
        if not (space.enrollment or photos):
            return
        contact = blank('guardian_mobile', 'admission_student__guardian_mobile_number', *(
            'extended_profile__' + name for name in (
                'contact_pere', 'contact_mere', 'contact_tuteur', 'whatsapp_correspondant')))
        gaps = {'matricule': blank('registration_number'), 'photo': blank('admission_student__photo'),
                'naissance': Q(admission_student__date_of_birth=None), 'contact': contact}
        counts = self.pupils.aggregate(**{key: Count('pk', filter=rule) for key, rule in gaps.items()})

        def alert(key, level, one, many, reason, rule, **extra):
            def lines(students):
                return [person(s, action='Compléter la fiche', url=page(
                    'photos_hub', q=s.registration_number or s.admission_student.name) if key == 'photo' else page(
                    'modif_inscription', q=s.registration_number or s.admission_student.name)) for s in students]
            return Alert(key, 'scolarite', level, counts[key], one if counts[key] == 1 else many, reason, rule,
                         rows=lambda: self.pupils.filter(gaps[key]).select_related(CLASSROOM).order_by(
                             'admission_student__name', 'pk'), lines=lines, **extra)

        if space.enrollment:
            yield alert('matricule', 'important', 'élève sans matricule', 'élèves sans matricule',
                        'Leurs moyennes sont écartées du fichier préparé pour la DESPS.',
                        'Élèves de l’année en cours dont le matricule est vide.',
                        url=page('edition_rapide_lv2_matricules', mode='sans_matricule'),
                        action='Saisir les matricules')
            yield alert('naissance', 'important', 'élève sans date de naissance', 'élèves sans date de naissance',
                        'La date manque sur les bulletins et empêche de repérer les doublons.',
                        'Élèves de l’année en cours dont la date de naissance est vide.', action='Saisir les dates')
            yield alert('contact', 'important', 'élève sans contact parent', 'élèves sans contact parent',
                        'La famille ne peut pas être jointe.',
                        'Aucun numéro de responsable, de père, de mère, de tuteur ni WhatsApp sur la fiche.')
        if photos:
            yield alert('photo', 'prevoir', 'élève sans photo', 'élèves sans photo',
                        'Leurs documents avec photo sont incomplets.',
                        'Élèves de l’année en cours dont la fiche n’a pas de photo.',
                        url=page('photos_hub', tab='without-photo'), action='Ajouter les photos')

    def duplicates(self):
        if not self.space.enrollment:
            return
        named = self.pupils.annotate(nom=Upper(Trim('admission_student__name')), ne=F('admission_student__date_of_birth'))
        groups = {(name, birth): total for name, birth, total in named.exclude(ne=None).values('nom', 'ne').annotate(
            total=Count('pk')).filter(total__gt=1).values_list('nom', 'ne', 'total')}

        def rows():
            found = named.filter(nom__in={k[0] for k in groups}, ne__in={k[1] for k in groups})
            return [s for s in found.select_related(CLASSROOM).order_by('nom', 'ne', 'pk') if (s.nom, s.ne) in groups]

        count = sum(groups.values())
        yield Alert('doublons', 'scolarite', 'important', count, 'fiche en doublon probable' if count == 1 else
                    'fiches en doublon probable',
                    f'{plural(len(groups), "identité portée", "identités portées")} par plusieurs fiches.',
                    'Même nom complet et même date de naissance dans l’année en cours. Vérifiez avant de retirer une '
                    'fiche : deux élèves peuvent porter le même nom.',
                    rows=rows, action='Comparer les fiches', lines=lambda items: [person(
                        s, f'né(e) le {day(s.ne)}', action='Ouvrir la fiche', url=page('student_dossier', s.pk))
                        for s in items])

    def capacity(self):
        space = self.space
        if not (space.management and 'inscription' not in space.denied and space.session):
            return
        from .catalogue_classes import _counts

        limits = {}
        for dept, year, places in ClassCapacity.objects.filter(
                Q(ac_session=space.session) | Q(ac_session=None), department__institute=self.school,
        ).order_by('pk').values_list('department_id', 'ac_session_id', 'max_students'):
            limits.setdefault((dept, year), places)
        counts = _counts(self.school, space.session, list(self.classes)) if limits else {}
        rows = []
        for pk, name in self.classes.items():
            places = limits.get((pk, space.session.pk), limits.get((pk, None)))
            if places is not None and counts[pk] > places:
                rows.append(dict(title=name, detail=f'{plural(counts[pk], "élève", "élèves")} pour {places} places',
                                 url=page('class_capacity'), action='Revoir l’effectif'))
        yield Alert('effectif', 'scolarite', 'important', len(rows), 'classe au-delà du plafond' if len(rows) == 1
                    else 'classes au-delà du plafond', rows[0]['title'] + ' : ' + rows[0]['detail'] + '.' if rows else '',
                    'Comparaison avec le plafond enregistré par votre école. Une classe sans plafond n’est pas signalée.',
                    url=page('class_capacity'), action='Revoir les effectifs', rows=lambda: rows)

    def requests(self):
        space = self.space
        if not space.enrollment:
            return
        from .transfers import to_process
        from .views_reinscription import _can_approve_derogation

        def oldest(queryset, field='created'):
            data = queryset.order_by().aggregate(n=Count('pk'), first=Min(field))
            since = data['first']
            return data['n'], f'La plus ancienne date du {day(timezone.localtime(since))}.' if since else ''

        count, reason = oldest(to_process(self.school))
        yield Alert('transferts', 'scolarite', 'important', count,
                    'transfert à traiter' if count == 1 else 'transferts à traiter', reason,
                    'Demandes reçues d’une autre école, sans décision ou sans classe d’accueil.',
                    url=page('transferts_eleves'), action='Traiter les transferts')
        if _can_approve_derogation(space):
            count, reason = oldest(ReenrollmentDerogation.objects.filter(
                institute=self.school, status=ReenrollmentDerogation.STATUS_PENDING))
            yield Alert('derogations', 'scolarite', 'important', count,
                        'dérogation à décider' if count == 1 else 'dérogations à décider', reason,
                        'Demandes sans décision. L’auteur d’une demande ne peut pas l’approuver lui-même.',
                        url=page('reinscription_admin'), action='Décider')
        count, reason = oldest(space.limit(AdmissionStudent.objects.filter(
            admitted=True, paid=True, assigned_as_student=False, choosen_department__institute=self.school,
        ), 'choosen_department'))
        yield Alert('admissions', 'scolarite', 'important', count,
                    'admission à finaliser' if count == 1 else 'admissions à finaliser', reason,
                    'Candidats admis et à jour de paiement qui n’ont pas encore de fiche d’élève.',
                    url=page('students:admitted_student_list'), action='Finaliser')
        validates = space.allows('inscription', 'validate')
        waiting = space.limit(Enrollment.objects.filter(
            institute=self.school, department__institute=self.school, academic_session=space.session,
            status__in=('submitted', 'under_review')), 'department')
        count, reason = oldest(waiting)
        yield Alert('dossiers', 'scolarite', 'important', count,
                    ('dossier d’inscription' if count == 1 else 'dossiers d’inscription')
                    + (' à valider' if validates else ' en attente de la direction'), reason,
                    'Dossiers de l’année en cours soumis ou en cours de validation.' if validates
                    else 'Dossiers soumis : la direction les valide. Vérifiez qu’ils sont complets.',
                    rows=lambda: waiting.select_related('department').order_by('created', 'pk'),
                    lines=lambda items: [dict(
                        title=item.full_name or 'Dossier sans nom', action='Ouvrir le dossier',
                        detail=f'{item.department.name} · {item.get_status_display()}',
                        url=page('students:enrollment_detail', item.pk)) for item in items])

    def cards(self):
        """Muette tant que l'école n'a créé aucune carte, ou si l'année suivie est terminée."""
        from .cartes import covering, manages_students
        from .presence_models import AccessCard

        end = self.year[1]
        issued = AccessCard.objects.filter(institute=self.school).exclude(student=None)
        if not (manages_students(self.space) and self.space.session and end >= self.today and issued.exists()):
            return
        missing = self.pupils.exclude(pk__in=issued.filter(covering(end)).values('student_id'))
        count = missing.count()
        yield Alert('cartes', 'scolarite', 'prevoir', count,
                    'élève sans carte valable' if count == 1 else 'élèves sans carte valable',
                    'Leur passage est refusé au contrôle à l’entrée.',
                    'Élèves de l’année en cours sans carte ouverte jusqu’à la fin de l’année scolaire.',
                    url=page('cartes'), action='Créer les cartes',
                    rows=lambda: missing.select_related(CLASSROOM).order_by('admission_student__name', 'pk'),
                    lines=lambda items: [person(s, action='Voir la carte', url=page('carte_personne', 'student', s.pk))
                                         for s in items])

    # --- Pédagogie ---------------------------------------------------------------------------------

    def organisation(self):
        space = self.space
        if not space.management:
            return
        if 'profs' not in space.denied:
            planned = {row[0] for row in self.programme}
            empty = [dict(title=name, detail='Aucune matière au programme', action='Ajouter les matières',
                          url=page('matieres', classe=pk)) for pk, name in self.graded.items() if pk not in planned]
            yield Alert('programme', 'pedagogie', 'important', len(empty),
                        'classe sans matière au programme' if len(empty) == 1 else 'classes sans matière au programme',
                        'Leurs professeurs et leurs moyennes ne peuvent pas être contrôlés.',
                        'Classes ayant des élèves cette année et aucune matière enregistrée.', rows=lambda: empty)
            covered = {(dept, subject, term) for dept, _, subject, _, term in self.services}
            gaps = defaultdict(list)
            for dept, subject, name, term in self.programme:
                if not {(dept, subject, None), (dept, subject, term)} & covered:
                    gaps[dept, subject, name].append(term)
            rows = [dict(title=f'{self.classes[dept]} · {name}', action='Affecter un professeur',
                         detail='Trimestre ' + ', '.join(map(str, terms)), url=page('profs_hub', department=dept))
                    for (dept, _, name), terms in gaps.items()]
            total = len({key[0] for key in gaps})
            yield Alert('professeurs', 'pedagogie', 'important', len(rows),
                        'matière de classe sans professeur' if len(rows) == 1 else 'matières de classe sans professeur',
                        f'{plural(total, "classe concernée", "classes concernées")}.',
                        'Matières au programme d’une classe sans professeur affecté pour au moins un trimestre.',
                        rows=lambda: rows)
        if 'coefficients' not in space.denied:
            from .coefficients import level_of

            missing = {}
            for dept, subject, name, _ in self.programme:
                if (dept, subject) not in self.weights:
                    missing[level_of(self.classes[dept]), subject] = name
            bare = [dict(title=f'{level} · {name}', detail='Compte pour 1 dans la moyenne',
                         url=page('subject_coefficients', level=level), action='Fixer le coefficient')
                    for (level, _), name in missing.items()]
            yield Alert('coefficients', 'pedagogie', 'important', len(bare),
                        'coefficient à fixer' if len(bare) == 1 else 'coefficients à fixer',
                        'Sans réglage, la matière compte pour 1 dans la moyenne.',
                        'Matières au programme d’un niveau sans coefficient enregistré.', rows=lambda: bare)

    def homework(self):
        space = self.space
        if not space.can_grade or not tracks_marks(self.school):
            return
        delay = self.limits.delai_notes
        records = DevoirMaison.objects.filter(department__in=self.classes, subject__in=self.subjects,
                                              due_date__range=self.year)
        if self.teacher:
            own = Q(pk__in=[])
            for dept, _, subject, _, _ in set(self.services):
                own |= Q(department=dept, subject=subject)
            records = records.filter(own).filter(Q(teacher__in=space.teachers) | Q(teacher=None, created_by=space.user))
        late = with_state(records, delay, True).filter(etat='non-rendu').order_by('due_date', 'pk')
        data = late.aggregate(n=Count('pk'), first=Min('due_date'))

        def lines(items):
            result = []
            for item in items:
                query = dict(tab='evaluations', department=item.department_id, subject=item.subject_id,
                             date=item.due_date.isoformat())
                term = self.semesters.get(self.term_of(item.due_date))
                if term:
                    query['semester'] = term
                result.append(dict(
                    title=f'{item.department.name} · {item.subject.name} · {item.title}', action='Saisir les notes',
                    detail=f'{item.get_devoir_type_display()} du {day(item.due_date)} · '
                           f'{item.teacher.name if item.teacher else "enseignant non renseigné"}',
                    url=page('notes_hub', **query)))
            return result

        yield Alert('devoirs', 'pedagogie', 'urgent', data['n'],
                    'devoir passé sans note' if data['n'] == 1 else 'devoirs passés sans note',
                    f'Le plus ancien date du {day(data["first"])}.' if data['first'] else '',
                    f'Devoirs surveillés et interrogations programmés depuis plus de {delay} jours sans note à leur date, '
                    'pour la même classe et la même matière.',
                    due=data['first'] and data['first'] + timedelta(days=delay),
                    rows=lambda: late.select_related('department', 'subject', 'teacher'), lines=lines)

    def expected(self, terms):
        """Matières attendues : (classe, matière, trimestre) -> groupes concernés, None pour toute la classe."""
        wanted, names = defaultdict(set), {}
        entries = [(*row[:4], row[4]) for row in self.services if row[0] in self.graded]
        if not self.teacher:
            entries += [(dept, None, subject, name, term) for dept, subject, name, term in self.programme]
        for dept, batch, subject, name, term in entries:
            names[subject] = name
            for number in terms if term is None else {term} & set(terms):
                wanted[dept, subject, number].add(batch)
        return wanted, names

    def marks(self):
        """Moyennes manquantes à l'approche de la date limite, puis jusqu'au verrou de la direction."""
        if not self.space.can_grade:
            return
        personal = teacher_periods(self.space)
        open_terms = {}
        for number, row in self.calendar.items():
            own = personal.get(number)
            limit = own.deadline_date if own else row.entry_deadline
            if not limit or row.is_locked or (own and own.is_locked) or (row.start_date and row.start_date > self.today):
                continue
            if limit - timedelta(days=self.limits.preavis_notes) <= self.today:
                open_terms[number] = (limit, bool(own or row.institute_id))
        if not open_terms:
            return
        wanted, names = self.expected(open_terms)

        def split(queryset, prefix, *keys):
            """Effectif total et effectif par LV2, par classe et groupe."""
            place = prefix + CLASSROOM + '_id'
            fields = [place, prefix + 'batch_id', *keys]
            rows = queryset.order_by().values_list(*fields).annotate(
                total=Count(prefix + 'pk', distinct=True),
                **{f'total_{name}': Count(prefix + 'pk', distinct=True, filter=Q(**{
                    prefix + 'extended_profile__lv2': name})) for name in LANGUAGES})
            return {row[:len(fields)]: row[len(fields):] for row in rows}

        roster = split(self.pupils, '')
        graded = split(Result.objects.filter(
            Q(total_marks__isnull=False) | Q(scale_record__isnull=False), student__in=self.pupils,
            subject__in=names, semester__number__in=open_terms), 'student__', 'subject_id', 'semester__number')
        batches = defaultdict(list)
        for dept, batch in roster:
            batches[dept].append(batch)
        found = defaultdict(list)
        for (dept, subject, number), groups in wanted.items():
            # Une LV2 ne concerne que les élèves inscrits dans cette langue.
            entry = identify(names[subject])
            rank = LANGUAGES.index(entry.name) + 1 if entry and entry.name in LANGUAGES else 0
            missing = sum(
                max(0, roster[dept, batch][rank] - graded.get((dept, batch, subject, number), (0, 0, 0))[rank])
                for batch in batches[dept] if None in groups or batch in groups)
            if missing:
                found[number].append((self.classes.get(dept, ''), names[subject], dept, subject, missing))
        for number, (limit, binding) in open_terms.items():
            rows = [dict(title=f'{classroom} · {name}', detail=plural(total, 'élève sans moyenne', 'élèves sans moyenne'),
                         action='Compléter', url=page('notes_hub', tab='ungraded', department=dept, nc_subject=subject,
                                                      nc_semester=self.semesters.get(number, '')))
                    for classroom, name, dept, subject, total in sorted(found[number])]
            total = sum(row[4] for row in found[number])
            late = limit < self.today
            text = (f'{plural(total, "moyenne manquante", "moyennes manquantes")}. '
                    f'Date limite {"dépassée depuis le" if late else "le"} {day(limit)}'
                    + ('' if binding else ' (calendrier commun, indicatif)') + '.')
            if late and self.teacher and binding:
                text += ' Demandez une prolongation à la direction.'
            yield Alert(f'moyennes-{number}', 'pedagogie', 'urgent' if late else 'important', len(rows),
                        ('matière incomplète' if len(rows) == 1 else 'matières incomplètes') + f' au {TERMS[number]}', text,
                        f'Signalé {self.limits.preavis_notes} jours avant la date limite. Les élèves dispensés ou non '
                        'classés sont comptés, car l’application ne les distingue pas.',
                        due=limit, rows=lambda rows=rows: rows)

    def calls(self):
        """Appels manquants, seulement les jours où l'école a manifestement fonctionné."""
        space = self.space
        if not space.academic or not self.classes:
            return
        period = (self.today - timedelta(days=CALL_DAYS - 1), self.today)
        done = set(DailyAttendance.objects.filter(
            institute=self.school, day__range=period).order_by().values_list('day', 'department_id').distinct())
        opened = {moment for moment, _ in done} | set(CahierDeTexteEntry.objects.filter(
            department__institute=self.school, session_date__range=period,
        ).order_by().values_list('session_date', flat=True).distinct())
        planned = defaultdict(set)
        own = set(space.teachers.values_list('pk', flat=True)) if self.teacher else None
        for dept, weekday, teacher in TimetableSlot.objects.filter(
                department__in=self.classes).order_by().values_list(
                'department_id', 'day_of_week', 'teacher_id').distinct() if opened else ():
            planned[dept]  # la classe a un emploi du temps, même si ce professeur n'y figure pas
            if own is None or teacher in own:
                planned[dept].add(weekday)
        rows = []
        for moment in sorted(opened, reverse=True):
            for pk, name in self.classes.items():
                lesson = moment.isoweekday() in planned[pk] if pk in planned else moment.isoweekday() <= 5
                if lesson and (moment, pk) not in done:
                    rows.append(dict(title=f'{name} · {day(moment)}', detail='Aucun appel enregistré', moment=moment,
                                     action='Faire l’appel',
                                     url=page('daily_attendance', department=pk, day=moment.isoformat())))
        now = sum(row['moment'] == self.today for row in rows)
        yield Alert('appels', 'pedagogie', 'important', len(rows), 'appel non fait' if len(rows) == 1 else 'appels non faits',
                    f'Dont {now} aujourd’hui, sur les {CALL_DAYS} derniers jours.',
                    f'Sur {CALL_DAYS} jours, classes ayant cours ce jour-là à l’emploi du temps (du lundi au vendredi sans '
                    'emploi du temps). Seuls comptent les jours où au moins un appel ou une séance du cahier de textes a '
                    'été enregistré dans l’école : les jours fériés ne sont pas signalés.',
                    due=rows[-1]['moment'] if rows else None, rows=lambda: rows)

    def closing(self):
        if not self.space.management or 'trimestres' in self.space.denied:
            return
        for number, row in self.calendar.items():
            if row.is_locked or not row.end_date or row.end_date >= self.today:
                continue
            limit = row.end_date + timedelta(days=self.limits.rappel_cloture)
            late = limit <= self.today
            yield Alert(f'cloture-{number}', 'pedagogie', 'urgent' if late else 'prevoir', 1,
                        f'trimestre à clôturer : {TERMS[number]}',
                        f'Terminé le {day(row.end_date)}, depuis {(self.today - row.end_date).days} jours.',
                        f'Rappel renforcé après {self.limits.rappel_cloture} jours. L’application ne clôture jamais un '
                        'trimestre à votre place.', url=page('grade_deadlines'), action='Clôturer', due=limit)

    # --- Élèves à suivre ---------------------------------------------------------------------------

    @property
    def can_follow(self):
        """Liste nominative : direction et professeurs concernés seulement."""
        return self.space.can_grade and (self.space.management or self.teacher)

    @cached_property
    def results(self):
        results = Result.objects.filter(student__in=self.pupils, subject__in=self.subjects,
                                        semester__number__in=(1, 2, 3))
        if self.teacher:
            results = results.filter(Exists(self.links.order_by().filter(
                Q(department_id=OuterRef('student__' + CLASSROOM + '_id')) | Q(department=None),
                Q(batch_id=OuterRef('student__batch_id')) | Q(batch=None),
                Q(semester_id=OuterRef('semester_id')) | Q(semester=None), subject_id=OuterRef('subject_id'))))
        small = self.classes.keys() - self.graded.keys()
        if small:
            results = results.exclude(**{'student__' + CLASSROOM + '__in': small})
        return results.annotate(score=Coalesce(
            'scale_record__normalized_20', Cast('total_marks', NUMBER), output_field=NUMBER)).filter(score__isnull=False)

    @cached_property
    def graded_terms(self):
        return sorted(self.results.order_by().values_list('semester__number', flat=True).distinct())

    def ended(self, number):
        row = self.calendar.get(number)
        return bool(row and (row.is_locked or (row.end_date and row.end_date < self.today)))

    @cached_property
    def term(self):
        """Dernier trimestre terminé et noté. À défaut, le dernier trimestre noté, encore provisoire."""
        closed = [number for number in self.graded_terms if self.ended(number)]
        return max(closed or self.graded_terms or [self.term_of(self.today) or 1])

    def averages(self, terms):
        """Moyennes du bulletin, sommées en base : une ligne par élève. {élève: {trimestre: moyenne}}"""
        from .bulletins import conduct_scores, rounded

        groups = defaultdict(list)
        for (dept, subject), value in self.weights.items():
            if value != 1:
                groups[subject, value].append(dept)
        weight = Case(*[When(Q(subject=subject, **{'student__' + CLASSROOM + '__in': ids}), then=Value(value, NUMBER))
                        for (subject, value), ids in groups.items()],
                      default=Value(Decimal(1), NUMBER), output_field=NUMBER)
        sums = {}
        for number in terms:
            at = Q(semester__number=number)
            sums[f'points_{number}'] = Sum(F('score') * F('weight'), filter=at, output_field=NUMBER)
            sums[f'poids_{number}'] = Sum('weight', filter=at, output_field=NUMBER)
        rows = self.results.annotate(weight=weight).order_by().values('student_id').annotate(**sums)
        # Un professeur ne voit que ses matières, sans la conduite.
        conduct = {} if self.teacher else conduct_scores(self.space, self.pupils, terms)
        averages = {}
        for row in rows:
            values = {}
            for number in terms:
                points, total = row[f'points_{number}'], row[f'poids_{number}']
                if not total:
                    continue
                score = conduct.get((row['student_id'], number))
                if score is not None:
                    points, total = points + score, total + 1
                values[number] = rounded(points / total)
            averages[row['student_id']] = values
        return averages

    def watch(self, term):
        """Élèves dépassant au moins un seuil, avec leurs raisons."""
        limits, first = self.limits, f'{self.year[0].year}-08'
        reasons, kinds, rank = defaultdict(list), defaultdict(set), {}
        for pk, values in self.averages([n for n in (term - 1, term) if n]).items():
            average, before = values.get(term), values.get(term - 1)
            if average is None:
                continue
            rank[pk] = average
            fall = before - average if before is not None else 0
            if average < limits.moyenne:
                reasons[pk].append(('moyenne dans vos matières ' if self.teacher else 'moyenne ') + decimal(average))
                kinds[pk].add('resultats')
            if fall >= limits.baisse:
                kinds[pk].add('baisse')
                if average >= limits.moyenne:
                    reasons[pk].append(f'moyenne {decimal(average)}')
                reasons[pk].append(f'−{decimal(fall)} points')
        if self.space.offre.primaire:
            from .suivi_eleves import primary_reasons
            for pk, (average, texts, found) in primary_reasons(self).items():
                rank[pk] = average * 2
                reasons[pk] += texts
                kinds[pk] |= found
        for pk, hours in StudentConductAbsence.objects.filter(student__in=self.pupils, trimestre=term).exclude(
                month_label__regex=r'^\d{4}-\d{2}$', month_label__lt=first).order_by().values_list(
                'student_id').annotate(total=Sum('absence_hours')).filter(total__gte=limits.heures_absence):
            reasons[pk].append(f'{hours} h d’absence')
            kinds[pk].add('absences')
        row = self.calendar.get(term)
        if row and row.start_date and row.end_date:
            for pk, days in DailyAttendance.objects.filter(
                    institute=self.school, student__in=self.pupils, status=DailyAttendance.Status.ABSENT,
                    day__range=(row.start_date, row.end_date)).order_by().values_list('student_id').annotate(
                    total=Count('pk')).filter(total__gte=limits.jours_absence):
                reasons[pk].append(f'{days} jours d’absence non justifiée à l’appel')
                kinds[pk].add('absences')
        found = [dict(pk=pk, reasons=texts, kinds=kinds[pk]) for pk, texts in reasons.items()]
        return sorted(found, key=lambda item: (-len(item['reasons']), rank.get(item['pk'], Decimal(20)), item['pk']))

    def follow_up(self, term=None):
        if not self.can_follow:
            return
        number = term or self.term
        rows = self.watch(number)
        limits = self.limits
        state = '' if self.ended(number) else ' (provisoire)'
        yield Alert('suivi', 'suivi', 'important', len(rows), 'élève à suivre' if len(rows) == 1 else 'élèves à suivre',
                    f'D’après le {TERMS[number]}{state} : résultats, baisse ou absences.', self.follow_rule(),
                    rows=lambda: rows, url=page('eleves_suivis', trimestre=number), action='Ouvrir le suivi',
                    lines=lambda items: [person(
                        student, action='Voir le suivi', url=page('suivi_eleve', student.pk, trimestre=number),
                        reasons=' ; '.join(item['reasons'])) for student, item in self.students(items)])

    def follow_rule(self):
        limits, offre = self.limits, self.space.offre
        marks = []
        if offre.trimestres:
            marks.append(f'moyenne inférieure à {decimal(limits.moyenne)} sur 20, '
                         f'baisse d’au moins {decimal(limits.baisse)} points par rapport au trimestre précédent')
        if offre.primaire:
            marks.append(f'au primaire, moyenne de la dernière composition inférieure à {decimal(limits.moyenne_primaire)} '
                         f'sur 10 ou baisse d’au moins {decimal(limits.baisse_primaire)} point par rapport à la précédente')
        return ('Seuils de l’application, réglables par l’école : ' + ', '.join(marks) + (', ' if marks else '') +
                f'{limits.heures_absence} h d’absence aux relevés mensuels ou {limits.jours_absence} jours non justifiés '
                'à l’appel.' + (' Seules vos matières entrent dans la moyenne trimestrielle.' if self.teacher else ''))

    # --- Finances ----------------------------------------------------------------------------------

    def finances(self):
        space = self.space
        if not space.finance:
            return
        overdue = [invoice for invoice in space.open_invoices if invoice.overdue_amount]
        yield Alert('factures', 'finances', 'important', len(overdue),
                    'facture échue' if len(overdue) == 1 else 'factures échues',
                    f'{money(sum(invoice.overdue_amount for invoice in overdue))} restent dus sur les échéances passées.',
                    'Factures émises ou réglées en partie, dont une échéance est passée sans être couverte.',
                    url=page('fee_invoice_list', status='overdue'), action='Relancer les familles',
                    due=min((invoice.first_due for invoice in overdue), default=None))
        if 'caisse' not in space.denied:
            tills = CashRegisterSession.objects.filter(
                institute=self.school, status='open', session_date__lt=self.today).aggregate(
                n=Count('pk'), first=Min('session_date'))
            yield Alert('caisses', 'finances', 'urgent', tills['n'],
                        'caisse restée ouverte' if tills['n'] == 1 else 'caisses restées ouvertes',
                        f'Ouverte depuis le {day(tills["first"])}.' if tills['first'] else '',
                        'Sessions de caisse d’un jour précédent qui n’ont pas été clôturées.',
                        url=page('cash_register_session_list', status='open'), action='Clôturer la caisse',
                        due=tills['first'])
        exams = [invoice for invoice in space.open_invoices
                 if invoice.invoice_type in EXAM_KINDS and invoice.total_amount > invoice._allocated]
        yield Alert('droits-examen', 'finances', 'important', len(exams),
                    'droit d’examen impayé' if len(exams) == 1 else 'droits d’examen impayés',
                    f'{money(sum(invoice.total_amount - invoice._allocated for invoice in exams))} restent dus.',
                    'Factures de droit d’examen émises et non soldées.',
                    url=page('droits_examen', **({'examen': exams[0].invoice_type} if exams else {})),
                    action='Voir les candidats', due=min((invoice.first_due for invoice in exams), default=None))
        online = OnlinePayment.objects.filter(institute=self.school).filter(
            Q(status=OnlinePayment.REVIEW)
            | Q(status=OnlinePayment.PENDING, created__lt=timezone.now() - timedelta(hours=1))).count()
        yield Alert('paiements-en-ligne', 'finances', 'urgent', online,
                    'paiement en ligne à vérifier' if online == 1 else 'paiements en ligne à vérifier',
                    'De l’argent a peut-être été reçu sans être affecté.',
                    'Paiements à vérifier, ou en attente depuis plus d’une heure.',
                    url=page('paiements_en_ligne'), action='Vérifier les paiements')
        settled = Subquery(TuitionPayment.objects.filter(
            student=OuterRef('student'), ac_session=OuterRef('ac_session'), is_deleted=False,
        ).order_by().values('student').annotate(total=Sum('amount')).values('total'))
        old = PreviousYearBalance.objects.filter(institute=self.school, student__in=space.students.order_by()).annotate(
            rest=F('due') - F('reduction') - Coalesce(settled, Value(Decimal(0)), output_field=NUMBER),
        ).filter(rest__gt=0).aggregate(n=Count('pk'), total=Sum('rest'))
        count, total = old['n'], old['total'] or 0
        for invoice in space.open_invoices if space.session else ():
            pupil, year = invoice.student, invoice.year
            rest = invoice.total_amount - invoice._allocated
            if rest > 0 and year and year.year < space.session.year and not (pupil.is_dropped or pupil.is_alumni):
                count, total = count + 1, total + rest
        yield Alert('reliquats', 'finances', 'important', count,
                    'reliquat d’une année passée' if count == 1 else 'reliquats d’années passées',
                    f'{money(total)} à recouvrer.',
                    'Restes dus au titre des années antérieures par des élèves encore inscrits.',
                    url=page('finance_list', 'reliquats-passes'), action='Voir les reliquats')

    # --- Pointage ----------------------------------------------------------------------------------

    def clocks(self):
        if not self.space.staff_time:
            return
        from .pointeuses import silent
        from .presence import unknown
        owned = list(ClockDevice.objects.filter(institute=self.school))
        if not owned:
            return  # sans pointeuse, aucun code inconnu à chercher
        devices = [device for device in owned if device.enabled]
        muted = silent(devices)
        yield Alert('pointeuses-muettes', 'pointage', 'urgent', len(muted),
                    'pointeuse sans nouvelles' if len(muted) == 1 else 'pointeuses sans nouvelles',
                    ', '.join(device.name for device in muted) + '. Vérifiez le courant, le réseau et le relais.',
                    'Pointeuses autorisées sans aucune communication depuis un jour ouvré. Les jours fériés comptent.',
                    url=page('pointeuses'), action='Voir les pointeuses')
        refused = [device for device in devices if device.details.get('refused')]
        yield Alert('pointeuses-horloge', 'pointage', 'urgent', len(refused),
                    'pointeuse avec des passages refusés' if len(refused) == 1 else 'pointeuses avec des passages refusés',
                    ', '.join(device.name for device in refused) + '. L’horloge est peut-être mal réglée.',
                    'Passages dont la date est future, trop ancienne ou illisible.',
                    url=page('pointeuses'), action='Voir les pointeuses')
        codes = unknown(self.school).order_by().values('pin').distinct().count()
        yield Alert('codes-inconnus', 'pointage', 'important', codes,
                    'code de pointage inconnu' if codes == 1 else 'codes de pointage inconnus',
                    'Leurs passages sont gardés, sans être comptés pour personne.',
                    'Codes reçus d’une pointeuse sans carte active ni salarié associé.',
                    url=page('codes_inconnus'), action='Rattacher les codes')

    # -----------------------------------------------------------------------------------------------

    def alerts(self, term=None):
        """Alertes non nulles, de la plus grave à la moins grave puis par échéance."""
        from .assistant_enseignements import rules as by_type
        from .echeances_alertes import obligations

        rules = (self.files(), self.duplicates(), self.capacity(), self.requests(), self.cards(), self.organisation(),
                 self.homework(), self.marks(), self.calls(), self.closing(), self.follow_up(term), self.finances(),
                 obligations(self.space, self.today), self.clocks(), lessons(self), family_requests(self), *by_type(self))
        found = [alert for rule in rules for alert in rule if alert.count]
        return sorted(found, key=lambda item: (ORDER[item.level], item.due or date.max, item.label))


def available(space):
    return bool(space.school and (space.academic or space.finance or space.enrollment))
