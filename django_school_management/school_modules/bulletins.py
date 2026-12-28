"""Bulletins trimestriels : un calcul partagé entre l'aperçu et le PDF."""
import re
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from django_school_management.academics.models import AcademicSession
from django_school_management.result.models import Result
from .models import (ProfesseurPrincipal, SchoolModuleSettings, StudentConductAbsence,
                     TRIMESTRE_CHOICES)
from .niveaux import parse
from .planning import school_assignments, school_subjects
from .services_reinscription import normalize_level_and_serie
from .classes_ecole import cle_classe
from .technique_rules import passage
from .workspace import workspace

CYCLES = {'1': {'6ème', '5ème', '4ème', '3ème'}, '2': {'2nde', '1ère', 'Terminale'},
          '9': {'3ème', 'Terminale'}, 'pro': set()}


def in_cycle(school, name, cycle):
    found = parse(name)
    if found and found.professional:
        # La dernière année d’une formation prépare l’examen du diplôme.
        rule = passage(school, found.canonical, found.serie, None) if cycle == '9' else None
        return cycle == 'pro' or bool(rule and rule.fin)
    return normalize_level_and_serie(name)[0] in CYCLES[cycle]


def can_issue(space):
    return (space.school and space.can_grade and 'impressions' not in space.denied
            and (space.management or space.role in ('directeur_etudes', 'academic_officer'))
            and (not space.permissions or space.permissions.can_print))


def pupils(space):
    return space.students.annotate(section=Coalesce('extended_profile__classe_indice', Value('')))


def school_roster(space, params):
    """Conserver l’année active même à effectif nul. Les archives exigent un choix explicite."""
    eligible = pupils(space)
    active = space.session.pk if space.session else None
    sessions = AcademicSession.objects.filter(
        Q(pk=active) | Q(pk__in=eligible.order_by().values('ac_session_id'))
    ).order_by('-year')
    years = [item for item in sessions if item.pk == active or (
        'archives' not in space.denied and (
            not space.permissions or str(item) in space.permissions.archive_sessions))]
    requested = params.get('year') or str(active)
    year = next((item.pk for item in years if str(item.pk) == requested), None)
    selected = eligible.filter(ac_session_id=year) if year else eligible.none()
    return years, year, selected


def class_label(name, section):
    name = name.split(' · ')[0].strip()
    return name if not section or name.endswith(' ' + section) else f'{name} {section}'


def menu(space, params):
    years, year, eligible = school_roster(space, params)
    cycle = params.get('cycle') or SchoolModuleSettings.for_school(space.school).bulletin_cycle
    if cycle not in CYCLES:
        cycle = 'all'
    classes = []
    rows = eligible.order_by().values_list(
        'admission_student__choosen_department_id', 'admission_student__choosen_department__name', 'section').distinct()
    for pk, name, index in sorted(rows, key=lambda row: (cle_classe(*row[1:]), row[0], row[2])):
        if cycle == 'all' or in_cycle(space.school, name, cycle):
            classes.append((f'{pk}:{index}', class_label(name, index)))
    return dict(years=years, year=year, cycle=cycle, classes=classes,
                students=eligible.order_by('admission_student__name'))


def selection(space, params):
    _, year, eligible = school_roster(space, params)
    if not year:
        raise ValidationError('Année scolaire indisponible.')
    students = eligible.select_related('ac_session', 'extended_profile', 'admission_student__choosen_department')
    key = params.get('student')
    code = params.get('idee', '').strip()
    group = params.get('classe')
    dept = params.get('department')
    if sum(bool(v) for v in (key, code, group, dept)) != 1:
        raise ValidationError('Choisissez une seule classe ou indiquez un seul élève.')
    if code or key:
        if key:
            if not key.isdecimal() or len(key) > 18:
                raise ValidationError('Identifiant invalide.')
            matches = students.filter(pk=key)
        else:
            matches = students.filter(Q(registration_number__iexact=code) | Q(temporary_id__iexact=code)
                                      | Q(roll__iexact=code) | Q(admission_student__name__iexact=code))
        found = list(matches[:2])
        if len(found) != 1:
            raise ValidationError('Élève introuvable ou ambigu. Vérifiez le matricule et l’année scolaire.')
        student = found[0]
        dept = student.admission_student.choosen_department_id
        students = students.filter(ac_session_id=student.ac_session_id, section=student.section)
        key = student.pk
    elif group:
        dept, sep, index = group.partition(':')
        if not sep:
            raise ValidationError('Choisissez la classe.')
        students = students.filter(section=index)
    if not str(dept).isdecimal() or len(str(dept)) > 18:
        raise ValidationError('Classe invalide.')
    students = students.filter(admission_student__choosen_department_id=dept)
    groups = list(students.order_by().values_list('ac_session_id', 'section').distinct()[:2])
    if len(groups) != 1:
        raise ValidationError('Classe vide ou ambiguë. Précisez l’année et la classe.')
    return list(students.order_by('admission_student__name', 'pk')), key


def rounded(number):
    return number.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def ranks(values):
    ordered = sorted(values.items(), key=lambda item: -item[1])
    result = {}
    previous = None
    for position, (pk, value) in enumerate(ordered, 1):
        if value != previous:
            rank = position
        result[pk] = rank
        previous = value
    return result


def of_year(month_label, session):
    """Écarter les relevés mensuels d'une scolarité antérieure du même élève."""
    return not (session and re.fullmatch(r'\d{4}-\d{2}', month_label) and month_label < f'{session.year}-08')


def conduct_scores(space, students, terms=(1, 2, 3)):
    """Note de conduite retenue par élève et trimestre, si l'école l'inclut dans la moyenne générale."""
    if not SchoolModuleSettings.for_school(space.school).include_conduite_in_average:
        return {}
    records = StudentConductAbsence.objects.filter(
        student__in=students, trimestre__in=terms, conduct_score__isnull=False,
    ).select_related('student__ac_session').order_by('created', 'pk')
    return {(r.student_id, r.trimestre): r.conduct_score for r in records
            if of_year(r.month_label, r.student.ac_session)}


def cards_for(space, students, term):
    first = students[0]
    dept = first.admission_student.choosen_department
    ids = [s.pk for s in students]
    principals = ProfesseurPrincipal.objects.filter(
        Q(ac_session_id=first.ac_session_id) | Q(ac_session=None), department=dept,
        teacher__institute=space.school, classe_indice__in=['', first.section],
    ).select_related('teacher')
    pp = max(principals, key=lambda p: (p.ac_session_id is not None, bool(p.classe_indice)), default=None)
    from .coefficients import weights_for
    coeffs = weights_for(space.school, dept.pk)
    teachers = {}
    for a in school_assignments(space.school).filter(
            Q(department=dept) | Q(batch__department=dept), Q(semester=None) | Q(semester__number=term)):
        teachers[a.subject_id, a.batch_id] = a.teacher.name
    by_student = defaultdict(list)
    by_subject = defaultdict(dict)
    grades = Result.objects.filter(student_id__in=ids, semester__number=term,
                                   subject__in=school_subjects(space.school)).select_related(
                                       'subject__instructor', 'scale_record').order_by('subject__name')
    for grade in grades:
        mark = grade.scale_record.normalized_20 if hasattr(grade, 'scale_record') else grade.total_marks
        if mark is None:
            continue
        if not 0 <= mark <= 20:
            raise ValidationError(f'Note hors barème en {grade.subject.name}. Vérifiez la conversion sur 20.')
        grade.score_20 = Decimal(mark)
        grade.coeff = coeffs.get(grade.subject_id, Decimal(1))
        if grade.coeff < 0:
            raise ValidationError('Vérifiez les coefficients négatifs avant impression.')
        grade.weighted_score = grade.score_20 * grade.coeff
        by_student[grade.student_id].append(grade)
        by_subject[grade.subject_id][grade.student_id] = grade.score_20
    subject_ranks = {pk: ranks(marks) for pk, marks in by_subject.items()}
    attendance = defaultdict(list)
    for item in StudentConductAbsence.objects.filter(student_id__in=ids, trimestre=term).order_by('-created', '-pk'):
        if of_year(item.month_label, first.ac_session):
            attendance[item.student_id].append(item)
    include = SchoolModuleSettings.for_school(space.school).include_conduite_in_average
    cards, averages = [], {}
    for student in students:
        rows = by_student[student.pk]
        for grade in rows:
            teacher = grade.subject.instructor
            grade.teacher_name = (teachers.get((grade.subject_id, student.batch_id))
                                  or teachers.get((grade.subject_id, None))
                                  or (teacher.name if teacher and teacher.institute_id == space.school.pk else ''))
            grade.rank = subject_ranks[grade.subject_id][student.pk]
        records = attendance[student.pk]
        conduct = next((r.conduct_score for r in records if r.conduct_score is not None), None)
        total = sum((r.weighted_score for r in rows), Decimal(0))
        weights = sum((r.coeff for r in rows), Decimal(0))
        counted = bool(weights and include and conduct is not None)
        if counted:
            total += conduct
            weights += 1
        if weights:
            averages[student.pk] = rounded(total / weights)
        cards.append(dict(student=student, results=rows, absence_hours=sum(r.absence_hours for r in records) if records else None,
                          conduct_score=conduct, counted=counted, total_weighted=total, total_coeffs=weights,
                          appreciation=next((r.appreciation for r in records if r.appreciation), ''),
                          average=averages.get(student.pk), prof_principal=pp,
                          classroom=class_label(dept.name, student.section)))
    ranking = ranks(averages)
    mean = rounded(sum(averages.values()) / len(averages)) if averages else None
    for card in cards:
        card.update(rank=ranking.get(card['student'].pk), size=len(cards), ranked=len(averages), mean=mean)
    return cards


@never_cache
def issue(request):
    space = workspace(request)
    if not can_issue(space):
        raise PermissionDenied
    params = request.GET
    pdf = params.get('format') == 'pdf'
    try:
        raw = params.get('trimestre', '' if pdf else '1')
        if raw not in ('1', '2', '3', 'annuel'):
            raise ValidationError('Choisissez le premier, deuxième ou troisième trimestre.')
        term = None if raw == 'annuel' else int(raw)
        students, key = selection(space, params)
        classic = params.get('modele') == 'trimestriel'
        if not term:
            cards = annual_cards(space, students)
        elif classic:
            terms = [cards_for(space, students, n) for n in range(1, term + 1)]
            cards = terms[-1]
            marks = [c['average'] for c in cards if c['average'] is not None]
            annual = annual_cards(space, students, terms) if term == 3 else None
            for i, card in enumerate(cards):
                card.update(low=min(marks, default=None), high=max(marks, default=None),
                            first=terms[0][i]['average'], annual_summary=annual[i] if annual else None)
        else:
            cards = cards_for(space, students, term)
        if key:
            cards = [card for card in cards if card['student'].pk == key]
        elif params.get('sort') != 'alpha':
            cards.sort(key=lambda card: card['rank'] or len(students) + 1)
    except ValidationError as exc:
        return render(request, 'school_modules/bulletin_summary.html', {'error': exc.messages[0]},
                      status=400 if pdf or any(params.get(k) for k in ('student', 'idee', 'classe', 'department')) else 200)
    label = dict(TRIMESTRE_CHOICES)[term] if term else 'Bilan annuel'
    if pdf:
        if term and classic:
            from .quarter_pdf import document
            data = document(space, cards, term)
        else:
            from .bulletin_pdf import document
            data = document(space, cards, label)
        response = HttpResponse(data, content_type='application/pdf')
        name = f'bulletins-trimestre-{term}' if term else 'bulletins-annuels'
        response['Content-Disposition'] = f'inline; filename="{name}.pdf"'
        return response
    query = params.copy()
    query['format'] = 'pdf'
    query['trimestre'] = raw
    return render(request, 'school_modules/bulletin_summary.html',
                  dict(student_cards=cards, term=label, query=query.urlencode()))


def annual_mean(values, weighted):
    if None in values:
        return None
    a, b, c = values
    return rounded((a + 2*b + 2*c)/5 if weighted else (a+b+c)/3)


def annual_cards(space, students, terms=None):
    """Classement de la classe entière avant sélection d'un bulletin individuel.

    La règle annuelle est celle de l'école (circulaire n° 3027 au secondaire général).
    """
    from .models import AnnualAcademicResult
    from .secondaire import EXAM_LEVELS, Rules

    rules = Rules(space.school)
    class_name = students[0].admission_student.choosen_department.name
    weighted = rules.weights(class_name) == (1, 2, 2)
    exam = (rules.applies(class_name) and normalize_level_and_serie(class_name)[0] in EXAM_LEVELS
            and students[0].ac_session and students[0].ac_session.year >= 2026)

    terms = terms or [cards_for(space, students, number) for number in (1, 2, 3)]
    records = {r.student_id: r for r in AnnualAcademicResult.objects.filter(
        institute=space.school, academic_session_id=students[0].ac_session_id,
        student_id__in=[s.pk for s in students],
        validation_status__in=[AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED],
    )}
    averages = {}
    cards = []
    for parts in zip(*terms):
        card = parts[0].copy()
        student = card['student']
        record = records.get(student.pk)
        values = [part['average'] for part in parts]
        decision = 'En attente de validation du conseil'
        if record:
            saved = [record.avg_t1, record.avg_t2, record.avg_t3]
            values = [official if official is not None else live for official, live in zip(saved, values)]
            if record.council_closed:
                decision = record.decision_text
                if record.orientation_approved and record.oriented_level:
                    decision += f' — {record.oriented_level} {record.oriented_serie}'.rstrip()
                if exam and not record.exam_mention:
                    decision += ' · Mention en cas d’échec à préciser par le conseil'
        if any(v is not None and not 0 <= v <= 20 for v in values):
            raise ValidationError('Vérifiez les moyennes trimestrielles publiées sur 20.')
        # Moyenne validée sans trimestres : bilan du primaire ou résultat repris à la main.
        official = record and record.mga is not None and values.count(None) == 3
        if None not in values or official:
            average = None if official else annual_mean(values, weighted)
            if record and record.mga is not None:
                average = record.mga
            if not 0 <= average <= 20:
                raise ValidationError('Vérifiez la moyenne annuelle corrigée.')
            averages[student.pk] = average
        subjects = {}
        for index, part in enumerate(parts):
            for grade in part['results']:
                row = subjects.setdefault(grade.subject_id, [grade.subject.name, None, None, None, grade.coeff])
                row[index+1] = grade.score_20
        rows = []
        for name, a, b, c, coeff in sorted(subjects.values(), key=lambda r: r[0].casefold()):
            mean = annual_mean((a, b, c), weighted)
            rows.append((name, a, b, c, coeff, mean))
        hours = [part['absence_hours'] for part in parts]
        card.update(annual=True, weighted=weighted, published=bool(record and record.mga is not None),
                    terms=values, decision=decision, annual_rows=rows,
                    subject_means={pk: annual_mean(row[1:4], weighted) for pk, row in subjects.items()},
                    annual_absences=hours, average=averages.get(student.pk),
                    corrected=bool(record and record.validation_status == record.STATUS_CORRECTED
                                   and record.mga is not None and None not in values))
        cards.append(card)
    order = ranks(averages)
    mean = rounded(sum(averages.values()) / len(averages)) if averages else None
    for card in cards:
        card.update(rank=order.get(card['student'].pk), ranked=len(order), mean=mean)
    return cards
