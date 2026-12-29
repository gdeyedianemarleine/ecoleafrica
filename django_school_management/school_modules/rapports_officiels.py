"""Rapports de rentrée, de trimestre et de fin d'année, calculés sur les données enregistrées.

Aucun canevas officiel de DRENA n'a été obtenu : la présentation est propre à l'application.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from django_school_management.students.models import Student
from .bulletins import annual_cards, cards_for, class_label, rounded, school_roster
from .desps import student_data
from .docx_simple import MIME as WORD, build, paragraph, table
from .fee_rules import billing_students, student_terms
from .models import (
    AnnualAcademicResult, ClassCouncil, DailyAttendance, DecoExamCandidate, GradeDeadline, StudentTransferRequest,
    TRIMESTRE_CHOICES,
)
from .personnel_forms import employees
from .planning import school_assignments
from .role_policy import DIRECTION
from .school_setup import CYCLES, LEVELS
from .transfers import departed
from .views_stats_inscription import _division, _natural_order
from .workspace import workspace

MODEL_NOTE = 'Modèle de l’application, à comparer au canevas de votre DRENA avant envoi.'
KINDS = {'rentree': 'Rapport de rentrée', 'trimestre': 'Rapport de fin de trimestre', 'annee': 'Rapport de fin d’année'}
EDITORS = (*DIRECTION, 'directeur_etudes', 'academic_officer')
CIO_LEVELS = ('CM2', '3ème')
TERMS = dict(TRIMESTRE_CHOICES)
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


@dataclass
class Table:
    sheet: str
    title: str
    headers: list
    rows: list
    total: list = None
    note: str = ''


@dataclass
class Group:
    """Une classe de l'année choisie."""
    key: str
    name: str
    level: str
    students: list = field(default_factory=list)
    decks: tuple = ()  # fiches des trois trimestres et de l'année


def report_space(request, export=False):
    space = workspace(request)
    if not space.school or not space.can_grade or space.role not in EDITORS:
        raise PermissionDenied
    if export and not space.can_export:
        raise PermissionDenied
    return space


def level_rank(level):
    return (LEVELS.index(level) if level in LEVELS else len(LEVELS), _natural_order(level))


def class_groups(students):
    groups = {}
    students = billing_students(students).select_related(
        'ac_session', 'extended_profile', 'admission_student__choosen_department', 'batch', 'semester')
    for student in students.order_by('admission_student__name', 'pk'):
        department = student.admission_student.choosen_department
        key = f'{department.pk}:{student.section}'
        if key not in groups:
            groups[key] = Group(key, class_label(department.name, student.section),
                                _division(department.name, getattr(student, 'extended_profile', None))[0])
        groups[key].students.append(student)
    return sorted(groups.values(), key=lambda g: (level_rank(g.level), _natural_order(g.name)))


def with_total(sheet, title, headers, rows, note=''):
    total = ['Total'] + [
        sum(row[i] or 0 for row in rows) if any(isinstance(row[i], int) for row in rows) else None
        for i in range(1, len(headers))] if rows else None
    return Table(sheet, title, headers, rows, total, note)


def headcount(students):
    count = Counter()
    for student in students:
        person, profile = student.admission_student, getattr(student, 'extended_profile', None)
        count['G'] += person.gender == 'M'
        count['F'] += person.gender == 'F'
        count['total'] += 1
        count['assigned'] += student_terms(student)[1] == 'assigned'
        count['repeat'] += bool(profile and profile.est_redoublant)
    return [count['G'], count['F'], count['total'], count['assigned'], count['total'] - count['assigned'], count['repeat']]


def enrollment_tables(groups, year, ages=True):
    heads = ['Garçons', 'Filles', 'Total', 'Affectés', 'Non affectés', 'Redoublants']
    levels = defaultdict(list)
    for group in groups:
        levels[group.level].append(group)
    yield with_total('Effectifs par niveau', 'Effectifs par niveau', ['Niveau', 'Classes', *heads], [
        [level, len(items), *headcount([s for g in items for s in g.students])] for level, items in levels.items()])
    yield with_total('Effectifs par classe', 'Effectifs par classe', ['Classe', *heads],
                     [[g.name, *headcount(g.students)] for g in groups])
    if not ages:
        return
    grid = {level: Counter(year.year - s.admission_student.date_of_birth.year if s.admission_student.date_of_birth else None
                           for g in items for s in g.students) for level, items in levels.items()}
    known = sorted({age for row in grid.values() for age in row if age is not None})
    yield with_total('Âges', 'Effectifs par âge', ['Niveau', *(f'{age} ans' for age in known), 'Âge non renseigné'],
                     [[level, *(row[age] for age in known), row[None]] for level, row in grid.items()],
                     f'Âge atteint au 31 décembre {year.year}.')


def staff_people(school):
    """Un agent = un compte, un dossier de paie ou une fiche enseignant, compté une seule fois."""
    from django_school_management.payroll.models import StaffFile

    files = list(StaffFile.objects.filter(institute=school))
    by_user = {f.user_id: f for f in files if f.user_id}
    roles = dict(school.user_memberships.filter(is_active=True).values_list('user_id', 'role'))
    labels = dict(employees(school).model.REQUESTED_ACCOUNT_TYPE_CHOICES)
    title = {'monsieur': 'M', 'madame': 'F', 'mademoiselle': 'F'}
    people, seen, teachers = [], set(), set()

    def add(function, sex, civility, identifier, teacher=False):
        people.append(('Professeur' if teacher else function, sex or title.get(civility, '')))
        if identifier:
            seen.add(identifier.strip().casefold())

    for user in employees(school):
        record = by_user.get(user.pk)
        if record and record.status == 'left':
            continue
        role = roles.get(user.pk) or user.requested_role
        known = record and record.function not in ('autre', 'enseignant')
        add(record.get_function_display() if known else labels.get(role, role), user.sexe or (record.sex if record else ''),
            user.civilite or (record.civility if record else ''), user.employee_or_student_id, role == 'teacher')
        if record and record.teacher_id:
            teachers.add(record.teacher_id)
    for record in files:
        if record.status == 'left':
            teachers.add(record.teacher_id)
        elif not record.user_id and (record.matricule or '').strip().casefold() not in seen:
            add(record.get_function_display(), record.sex, record.civility, record.matricule, record.function == 'enseignant')
            teachers.add(record.teacher_id)
    for teacher in school.teachers.all():
        if teacher.pk not in teachers and (teacher.employee_id or '').strip().casefold() not in seen:
            add('', '', '', teacher.employee_id, True)
    return people


def staff_tables(school):
    functions = defaultdict(Counter)
    for function, sex in staff_people(school):
        functions[function][sex] += 1
    yield with_total('Personnel', 'Personnel par fonction et par sexe',
                     ['Fonction', 'Hommes', 'Femmes', 'Sexe non renseigné', 'Total'],
                     [[name, c['M'], c['F'], c[''], sum(c.values())] for name, c in sorted(functions.items())])
    subjects = defaultdict(set)
    for assignment in school_assignments(school):
        subjects[assignment.subject.name].add(assignment.teacher_id)
    rows = [[name, len(ids)] for name, ids in sorted(subjects.items(), key=lambda item: _natural_order(item[0]))]
    idle = school.teachers.exclude(pk__in={pk for ids in subjects.values() for pk in ids}).count()
    if idle:
        rows.append(['Sans discipline attribuée', idle])
    yield Table('Enseignants', 'Enseignants par discipline', ['Discipline', 'Enseignants'], rows, None,
                'D’après les affectations enregistrées. Un enseignant de plusieurs disciplines figure sur chaque ligne.')


def ratio(part, whole):
    return rounded(Decimal(part) * 100 / whole) if whole else None


def result_row(name, marks, size):
    high, low = sum(m >= 10 for m in marks), sum(m < Decimal('8.5') for m in marks)
    ranked, middle = len(marks), len(marks) - high - low
    return [name, size, ranked, size - ranked, high, ratio(high, ranked), middle, ratio(middle, ranked), low,
            ratio(low, ranked), rounded(sum(marks) / ranked) if marks else None,
            max(marks, default=None), min(marks, default=None)]


def results_table(sheet, title, cards, note=''):
    """`cards` : [(classe, fiches calculées par les bulletins)]."""
    rows, everyone, size = [], [], 0
    for group, items in cards:
        marks = [card['average'] for card in items if card['average'] is not None]
        rows.append(result_row(group.name, marks, len(items)))
        everyone += marks
        size += len(items)
    return Table(sheet, title, ['Classe', 'Effectif', 'Classés', 'Non classés', '≥ 10', '≥ 10 (%)', '8,50 à 9,99',
                                '8,50 à 9,99 (%)', '< 8,50', '< 8,50 (%)', 'Moyenne', 'Plus forte', 'Plus faible'],
                 rows, result_row('Établissement', everyone, size) if rows else None, note)


def period(space, year, term=None):
    """Dates du trimestre, ou de l'année, si le calendrier réglé correspond à l'année choisie."""
    first, last = date(year.year, 8, 1), date(year.year + 1, 7, 31)
    if term is None:
        return first, last
    row = GradeDeadline.calendar(space.school).get(term)
    if row and row.start_date and row.end_date and first <= row.start_date <= row.end_date <= last:
        return row.start_date, row.end_date
    return None


def attendance_table(space, year, groups, cards, dates, title):
    """`cards` : fiches par trimestre ; les heures viennent des relevés de conduite et absences."""
    calls = defaultdict(Counter)
    if dates:
        for student, status, count in DailyAttendance.objects.filter(
                institute=space.school, student__ac_session=year, day__range=dates).order_by().values_list(
                    'student_id', 'status').annotate(n=Count('pk')):
            calls[student][status] = count
    rows = []
    for index, group in enumerate(groups):
        hours = Counter()
        for term in cards:
            for card in term[index][1]:
                hours[card['student'].pk] += card['absence_hours'] or 0
        total = sum((calls[s.pk] for s in group.students), Counter())
        rows.append([group.name, sum(hours.values()), sum(h > 0 for h in hours.values()),
                     *([total['absent'], total['excused'], total['late']] if dates else [None] * 3)])
    note = 'Heures : relevés de conduite et absences. Absences et retards : appels enregistrés'
    note += f' du {dates[0]:%d/%m/%Y} au {dates[1]:%d/%m/%Y}.' if dates else (
        ', non comptés car les dates de ce trimestre ne sont pas réglées pour cette année.')
    return with_total('Assiduité', title, ['Classe', 'Heures d’absence', 'Élèves concernés', 'Absences non justifiées',
                                           'Absences justifiées', 'Retards'], rows, note)


def movements_table(space, year):
    mine = space.limit(Student._base_manager.filter(
        admission_student__choosen_department__institute=space.school, ac_session=year))
    gone = mine.filter(is_dropped=True)
    moved = departed(gone)
    arrivals = Student._base_manager.filter(pk__in=StudentTransferRequest.objects.filter(
        to_institute=space.school, status=StudentTransferRequest.STATUS_APPROVED,
        new_student__ac_session=year).values('new_student'))

    def row(label, students):
        sexes = Counter(students.order_by().values_list('admission_student__gender', flat=True))
        return [label, sexes['M'], sexes['F'], sum(sexes.values())]

    return Table('Transferts et abandons', 'Transferts et abandons', ['Mouvement', 'Garçons', 'Filles', 'Total'], [
        row('Arrivées par transfert', arrivals), row('Départs par transfert', moved),
        row('Départs sans transfert enregistré', gone.exclude(pk__in=moved.values('pk'))),
    ], None, 'Un départ sans transfert peut être un abandon, une exclusion ou un départ non déclaré : précisez le motif.')


def exams_table(space, year):
    scope = Q(ac_session=year)
    if space.session and year.pk == space.session.pk:
        scope |= Q(ac_session=None)
    counts = defaultdict(Counter)
    for exam, series, gender in DecoExamCandidate.objects.filter(scope, institute=space.school).order_by().values_list(
            'exam_type', 'serie_exam', 'gender'):
        counts[exam, series][(gender or '').strip().upper()[:1]] += 1
    rows = [[f'{exam} {series}'.strip(), c['M'] + c['G'], c['F'], sum(c.values()), None, None]
            for (exam, series), c in sorted(counts.items())]
    return Table('Examens', 'Candidats aux examens', ['Examen', 'Garçons', 'Filles', 'Total', 'Présents (à compléter)',
                                                      'Admis (à compléter)'], rows, None,
                 'L’application n’enregistre pas les résultats officiels des examens : complétez-les après la proclamation.')


def decisions_table(space, year, groups):
    kept = (('admis', 'Admis'), ('redoublant', 'Redoublants'), ('oriente', 'Orientés'), ('exclu', 'Exclus'),
            ('fin_cycle', 'Fin de cycle'))
    closed = dict(AnnualAcademicResult.objects.filter(
        institute=space.school, academic_session=year, council_closed=True,
        validation_status__in=[AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED],
    ).values_list('student_id', 'council_decision'))
    rows = []
    for group in groups:
        count = Counter(closed.get(s.pk) for s in group.students)
        known = [count[key] for key, _ in kept]
        other = sum(count[key] for key in ('absent_eval', 'interruption'))
        rows.append([group.name, *known, other, len(group.students) - sum(known) - other])
    return with_total('Décisions', 'Décisions de fin d’année',
                      ['Classe', *(label for _, label in kept), 'Absents ou interruption', 'Sans décision validée'], rows)


def councils_table(space, year, terms):
    rows = []
    for council in ClassCouncil.objects.filter(
            institute=space.school, ac_session=year, term__in=terms).select_related('department'):
        given = Counter(p['distinction'] for p in (council.minutes or {}).get('pupils', []) if p['distinction'])
        rows.append([class_label(council.department.name, council.section), council.get_term_display(),
                     council.held_on, *([given[k] for k in ('Tableau d’honneur', 'Encouragements', 'Félicitations')]
                                        if council.signed_at else [None] * 3),
                     'Signé' if council.signed_at else 'En préparation'])
    return Table('Conseils de classe', 'Conseils de classe', [
        'Classe', 'Période', 'Date', 'Tableau d’honneur', 'Encouragements', 'Félicitations', 'Procès-verbal'], rows)


def identity(space, year):
    from .models import SchoolConfiguration
    config = SchoolConfiguration.objects.filter(institute=space.school).first()
    policy = space.policy
    place = ', '.join(filter(None, [config.commune, config.ville])) if config else ''
    return [
        ('Établissement', space.school.name), ('Code établissement', policy.official_code), ('DRENA', policy.region),
        ('Inspection', config.inspection if config else ''),
        ('Statut', policy.get_sector_display() if policy.sector else ''),
        ('Enseignement', config.get_enseignement_display() if config and config.enseignement else ''),
        ('Localité', place), ('Téléphone', config.telephone if config else ''),
        ('Chef d’établissement', config.directeur if config else ''), ('Année scolaire', str(year)),
    ]


def warnings_for(space, year, groups, facts, tables):
    students = [s for g in groups for s in g.students]
    checks = [
        (sum(not v for _, v in facts), 'information(s) de l’établissement à renseigner'),
        (sum(s.admission_student.gender not in ('M', 'F') for s in students), 'élève(s) sans sexe renseigné'),
        (sum(not s.admission_student.date_of_birth for s in students), 'élève(s) sans date de naissance'),
        (sum(not s.registration_number for s in students), 'élève(s) sans matricule'),
    ]
    notes = [f'{count} {label}.' for count, label in checks if count]
    if space.session and year.pk != space.session.pk:
        notes.insert(0, 'Année passée : les élèves réinscrits ou repris depuis dans une autre année ne sont plus comptés ici.')
    if any(g.level in CYCLES['Primaire'] for g in groups) and any(t.sheet == 'Résultats annuels' for t in tables):
        notes.append('Primaire : la moyenne annuelle officielle repose sur les compositions, vérifiez les résultats affichés.')
    return notes


def build_report(space, year, students, kind, term):
    groups = class_groups(students)
    facts = identity(space, year)
    tables = [*enrollment_tables(groups, year, ages=kind != 'trimestre')]
    if kind != 'trimestre':
        tables += staff_tables(space.school)
    if kind == 'trimestre':
        cards = [(g, cards_for(space, g.students, term)) for g in groups]
        tables += [results_table('Résultats', f'Résultats par classe · {TERMS[term]}', cards),
                   attendance_table(space, year, groups, [cards], period(space, year, term), f'Assiduité · {TERMS[term]}'),
                   councils_table(space, year, [term])]
    elif kind == 'annee':
        by_term = [[(g, cards_for(space, g.students, n)) for g in groups] for n in (1, 2, 3)]
        annual = [(g, annual_cards(space, g.students, [by_term[n][i][1] for n in range(3)]))
                  for i, g in enumerate(groups)]
        tables += [results_table(f'Résultats T{n}', f'Résultats par classe · {TERMS[n]}', by_term[n - 1]) for n in (1, 2, 3)]
        # Moyenne générale annuelle du secondaire général : circulaire n°3027/MENAET/DPFC du 11/09/2026.
        tables += [results_table('Résultats annuels', 'Résultats annuels par classe', annual,
                                 'Moyenne validée par l’école, sinon calcul selon la règle de la classe : (T1 + 2 × T2 + 2 × T3) / 5 '
                                 'au secondaire général.'),
                   decisions_table(space, year, groups),
                   attendance_table(space, year, groups, by_term, period(space, year), 'Assiduité de l’année'),
                   councils_table(space, year, (1, 2, 3))]
    tables.append(movements_table(space, year))
    if kind == 'annee':
        tables.append(exams_table(space, year))
    title = KINDS[kind] + (f' · {TERMS[term]}' if kind == 'trimestre' else '')
    return dict(title=title, facts=facts, tables=tables, notes=warnings_for(space, year, groups, facts, tables))


def write_cell(sheet, row, column, value):
    cell = sheet.cell(row, column, value)
    if isinstance(value, str):
        cell.data_type = 's'  # un nom commençant par « = » reste du texte
    elif isinstance(value, date):
        cell.number_format = 'dd/mm/yyyy'
    return cell


def add_sheet(book, item):
    sheet = book.create_sheet(item.sheet[:31])
    write_cell(sheet, 1, 1, item.title).font = Font(bold=True, size=14)
    write_cell(sheet, 2, 1, item.note)
    for i, header in enumerate(item.headers, 1):
        cell = write_cell(sheet, 4, i, header)
        cell.font, cell.fill = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='18345C')
        cell.alignment = Alignment(wrap_text=True, vertical='center')
        width = max([10, *(len(str(r[i - 1] if r[i - 1] is not None else '')) + 2 for r in item.rows)])
        sheet.column_dimensions[get_column_letter(i)].width = min(width, 45)
    for j, values in enumerate([*item.rows, *([item.total] if item.total else [])], 5):
        for i, value in enumerate(values, 1):
            cell = write_cell(sheet, j, i, value)
            if item.total and j == 5 + len(item.rows):
                cell.font = Font(bold=True)
    sheet.freeze_panes = 'B5'
    sheet.page_setup.orientation, sheet.page_setup.paperSize = 'landscape', 9
    sheet.page_setup.fitToHeight, sheet.sheet_properties.pageSetUpPr.fitToPage = 0, True
    return sheet


def attachment(content, mime, name):
    response = HttpResponse(content, content_type=mime)
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def book_response(book, name):
    output = BytesIO()
    book.save(output)
    return attachment(output.getvalue(), XLSX, name + '.xlsx')


def as_excel(report, name):
    book = Workbook()
    front = book.active
    front.title = 'Établissement'
    write_cell(front, 1, 1, report['title']).font = Font(bold=True, size=14)
    write_cell(front, 2, 1, MODEL_NOTE)
    lines = [*report['facts'], ('Édité le', timezone.localdate()), *(('À vérifier', n) for n in report['notes'])]
    for j, (label, value) in enumerate(lines, 4):
        write_cell(front, j, 1, label).font = Font(bold=True)
        write_cell(front, j, 2, value or '')
    front.column_dimensions['A'].width, front.column_dimensions['B'].width = 26, 60
    for item in report['tables']:
        add_sheet(book, item)
    return book_response(book, name)


def word_cell(value):
    return '—' if value is None else f'{value:%d/%m/%Y}' if isinstance(value, date) else value


def as_word(report, name):
    parts = [paragraph(report['title'], 'Title'), paragraph(MODEL_NOTE, 'Note'),
             paragraph('1. Établissement', 'Heading1'),
             table(['Rubrique', 'Information'], [[k, v or 'À compléter'] for k, v in report['facts']])]
    for number, item in enumerate(report['tables'], 2):
        parts.append(paragraph(f'{number}. {item.title}', 'Heading1'))
        if item.note:
            parts.append(paragraph(item.note, 'Note'))
        parts.append(table(item.headers, [[word_cell(v) for v in row] for row in item.rows],
                           item.total and [word_cell(v) for v in item.total])
                     if item.rows else paragraph('Aucune donnée enregistrée.'))
        parts.append(paragraph('Commentaires : à compléter'))
    parts += [paragraph('Difficultés rencontrées', 'Heading1'), paragraph('À compléter'),
              paragraph('Propositions et besoins', 'Heading1'), paragraph('À compléter'),
              paragraph('Fait à ……………………………, le ……………………………', right=True),
              paragraph('Le chef d’établissement', bold=True, right=True)]
    return attachment(build(parts, f'{report["title"]} · {MODEL_NOTE}'), WORD + '.document', name + '.docx')


def current_term(space):
    today = timezone.localdate()
    started = [n for n, row in GradeDeadline.calendar(space.school).items() if row.start_date and row.start_date <= today]
    return max(started, default=1)


@login_required
@never_cache
@require_GET
def rapports_officiels(request):
    params = request.GET
    output = params.get('format', '')
    space = report_space(request, export=output in ('xlsx', 'docx'))
    years, year_id, students = school_roster(space, params)
    year = next((y for y in years if y.pk == year_id), None)
    kind, raw = params.get('type', ''), params.get('trimestre') or str(current_term(space))
    kinds = {key: label for key, label in KINDS.items() if key != 'trimestre' or space.offre.trimestres}
    context = dict(space=space, years=years, year=year_id, kinds=kinds.items(), kind=kind, term=raw,
                   terms=TRIMESTRE_CHOICES, model_note=MODEL_NOTE)
    if not kind:
        return render(request, 'school_modules/rapports/rapport.html', context)
    try:
        if kind not in kinds or raw not in ('1', '2', '3'):
            raise ValidationError('Choisissez un rapport et un trimestre.')
        if not year:
            raise ValidationError('Choisissez une année scolaire disponible.')
        if not students.exists():
            raise ValidationError('Aucun élève inscrit pour cette année scolaire.')
        report = build_report(space, year, students, kind, int(raw))
    except ValidationError as exc:
        context['error'] = exc.messages[0]
        return render(request, 'school_modules/rapports/rapport.html', context, status=400)
    name = f'rapport-{kind}' + (f'-{raw}' if kind == 'trimestre' else '') + f'-{year.year}-{year.year + 1}'
    if output == 'xlsx':
        return as_excel(report, name)
    if output == 'docx':
        return as_word(report, name)
    query = params.copy()
    query.pop('format', None)
    return render(request, 'school_modules/rapports/rapport.html', dict(context, report=report, query=query.urlencode()))


IDENTITY = ('MATRICULE', 'NOM_PRENOMS', 'CLASSE', 'SEXE', 'DATE_NAISSANCE', 'LIEU_NAISSANCE', 'STATUT')


def cio_sheet(sheet, title, decks, subjects, annual=False):
    """Identité, moyennes par discipline et moyenne générale. `decks` : [(classe, fiches)]."""
    order = sorted(subjects, key=lambda pk: _natural_order(subjects[pk]))
    rows = []
    for group, cards in decks:
        for card in cards:
            student, profile = card['student'], getattr(card['student'], 'extended_profile', None)
            data = dict(student_data(student, ''), CLASSE=group.name)
            marks = card['subject_means'] if annual else {r.subject_id: r.score_20 for r in card['results']}
            rows.append([*(data[key] or None for key in IDENTITY), getattr(profile, 'nationalite', ''),
                         'Oui' if profile and profile.est_redoublant else 'Non', getattr(profile, 'lv2', '') or None,
                         *(marks.get(pk) for pk in order), card['average'], card['rank'],
                         *([*card['terms'], card['decision']] if annual else [card['conduct_score'], card['absence_hours']])])
    tail = ['T1', 'T2', 'T3', 'DECISION'] if annual else ['CONDUITE', 'ABSENCES_H']
    return Table(sheet, title, [*IDENTITY, 'NATIONALITE', 'REDOUBLANT', 'LV2', *(subjects[pk] for pk in order),
                                'MOYENNE', 'RANG', *tail], rows, None, MODEL_NOTE)


@login_required
@never_cache
@require_GET
def rapports_cio(request):
    """États pour le Centre d'information et d'orientation (affectation en 6ème et orientation en 2nde)."""
    params = request.GET
    export = params.get('format') == 'xlsx'
    space = report_space(request, export=export)
    years, year_id, students = school_roster(space, params)
    groups = [g for g in class_groups(students) if g.level in CIO_LEVELS]
    levels = [level for level in CIO_LEVELS if any(g.level == level for g in groups)]
    context = dict(space=space, years=years, year=year_id, levels=levels, terms=TRIMESTRE_CHOICES,
                   model_note=MODEL_NOTE, excel=space.management and space.can_export)
    try:
        rows = []
        for group in groups:
            by_term = [cards_for(space, group.students, n) for n in (1, 2, 3)]
            group.decks = by_term, annual_cards(space, group.students, by_term)
            people = [(s, getattr(s, 'extended_profile', None)) for s in group.students]
            rows.append(dict(group=group, size=len(people), third=group.level == '3ème', checks=[
                sum(not s.registration_number for s, _ in people),
                sum(not s.admission_student.date_of_birth for s, _ in people),
                sum(not (p and p.lieu_naissance) for _, p in people),
                *(sum(card['average'] is None for card in cards) for cards in by_term)]))
        if export:
            level = params.get('niveau') or (levels[0] if len(levels) == 1 else '')
            if level not in levels:
                raise ValidationError('Choisissez un niveau d’orientation présent dans votre établissement.')
            chosen = [g for g in groups if g.level == level]
            book = Workbook()
            book.remove(book.active)
            subjects = {r.subject_id: r.subject.name for g in chosen for cards in g.decks[0]
                        for card in cards for r in card['results']}
            for n in (1, 2, 3):
                add_sheet(book, cio_sheet(f'Trimestre {n}', f'CIO · {level} · {TERMS[n]}',
                                          [(g, g.decks[0][n - 1]) for g in chosen], subjects))
            add_sheet(book, cio_sheet('Année', f'CIO · {level} · Bilan annuel',
                                      [(g, g.decks[1]) for g in chosen], subjects, annual=True))
            return book_response(book, f'cio-{"3eme" if level == "3ème" else "cm2"}')
        context['rows'] = rows
    except ValidationError as exc:
        context['error'] = exc.messages[0]
        return render(request, 'school_modules/rapports/cio.html', context, status=400)
    return render(request, 'school_modules/rapports/cio.html', context)
