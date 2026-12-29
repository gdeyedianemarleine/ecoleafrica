"""Évaluations datées, saisie de classe et consolidation trimestrielle."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import connection, transaction
from django.db.models import Count, F, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from django_school_management.result.models import Result
from .models import DailyAttendance, DeletedGradeLog, EvaluationMark, ExchangeSettings, GradeDeadline, GradeScaleRecord
from .planning import for_class

TYPES = {10: 'Interrogation /10', 20: 'Interrogation /20', 40: 'Devoir /40'}


def available():
    return EvaluationMark._meta.db_table in connection.introspection.table_names()


def has_evaluations(result_id):
    return available() and EvaluationMark.objects.filter(result_id=result_id).exists()


def courses(assignments):
    if assignments is None:
        return None
    return [dict(dept=d or b, term=t, subject=s) for d, b, t, s in assignments.values_list(
        'department_id', 'batch__department_id', 'semester_id', 'subject_id'
    )]


def check_date(space, semester, date):
    """La date appartient à l'année scolaire, au trimestre arrêté par l'école et n'est pas future."""
    if date > timezone.localdate():
        raise ValidationError('La date de l’évaluation ne peut pas être future.')
    if space.session and date.year not in (space.session.year, space.session.year + 1):
        raise ValidationError('La date doit appartenir à l’année scolaire sélectionnée.')
    period = GradeDeadline.calendar(space.school).get(semester.number)
    if period and period.institute_id and period.start_date and period.end_date and not (
            period.start_date <= date <= period.end_date):
        raise ValidationError(f'Cette date est hors du trimestre {semester.number}, arrêté du '
                              f'{period.start_date:%d/%m/%Y} au {period.end_date:%d/%m/%Y}.')


def homework_weight(school):
    return ExchangeSettings.for_school(school).homework_weight


def average_of(marks, weight):
    """Moyenne sur 20 de couples (note, barème). Le devoir sur 40 suit le coefficient choisi par l'école."""
    total = sum((Decimal(score) * 20 / scale * (weight if scale == 40 else 1) for score, scale in marks), Decimal(0))
    count = sum(weight if scale == 40 else 1 for _, scale in marks)
    return (total / count).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def record(result, history, average, date, scale, value, user, weight):
    """Ajoute ou corrige une évaluation datée puis recalcule la moyenne du trimestre."""
    if result.exam_id:
        raise ValidationError('Cette matière contient déjà un résultat d’examen distinct.')
    if not history and average is not None:
        if not 0 <= average <= 20:
            raise ValidationError('Une ancienne moyenne est hors barème. Vérifiez-la avant de continuer.')
        history.append(EvaluationMark.objects.create(result=result, score=average, scale=20))
    mark, _ = EvaluationMark.objects.update_or_create(result=result, evaluated_on=date, scale=scale,
        defaults=dict(score=value, recorded_by_id=user.pk))
    history[:] = [m for m in history if m.pk != mark.pk] + [mark]
    return consolidate(result, history, user, weight)


def consolidate(result, history, user, weight):
    average = average_of([(m.score, m.scale) for m in history], weight)
    result.theory_marks = int(average.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    result.practical_marks = 0
    result.save()
    GradeScaleRecord.objects.update_or_create(result=result,
        defaults=dict(raw_score=average, scale=20, normalized_20=average, recorded_by=user))
    return average


def erase(result, history, mark, school, user, weight):
    """Retirer une note saisie par erreur, avec sa trace. Sans autre note, l'élève redevient « sans note »."""
    DeletedGradeLog.objects.create(
        student_name=result.student.admission_student.name, subject_name=result.subject.name[:100],
        semester_label=str(result.semester), previous_marks=f'{mark.score}/{mark.scale}',
        reason=f'[École {school.pk}] Note du {mark.evaluated_on:%d/%m/%Y} retirée', deleted_by=user)
    history[:] = [m for m in history if m.pk != mark.pk]
    mark.delete()
    if history:
        consolidate(result, history, user, weight)
    else:
        result.delete()


def register(query, results):
    """Grouper les notes datées après restriction aux résultats accessibles."""
    from .views_academic import _pk

    department = 'result__student__admission_student__choosen_department'
    marks = EvaluationMark.objects.filter(
        result__in=results, evaluated_on__isnull=False,
        result__student__is_dropped=False, result__student__is_alumni=False,
    )
    filters = {}
    for key, field in [('department', department), ('semester', 'result__semester'), ('subject', 'result__subject')]:
        value = query.get('ev_' + key, query.get(key, ''))
        if value:
            filters['ev_' + key] = _pk(value)
            marks = marks.filter(**{field: filters['ev_' + key]})
    grouped = marks.values(
        'evaluated_on', 'scale', department=F(department + '_id'), classroom=F(department + '__name'),
        semester=F('result__semester_id'), term=F('result__semester__number'),
        subject=F('result__subject_id'), course=F('result__subject__name'),
    ).annotate(total=Count('pk')).order_by('-evaluated_on', 'department', 'semester', 'subject', 'scale')
    page = Paginator(grouped, 12).get_page(query.get('ev_page'))
    for row in page:
        row['label'] = TYPES[row['scale']]
        row['query'] = urlencode(dict(tab='evaluations', department=row['department'], semester=row['semester'],
                                      subject=row['subject'], date=row['evaluated_on'].isoformat(), scale=row['scale']))
    return dict(page=page, query=urlencode(dict(tab='evaluations', **filters)), **filters)


def grid(request, space, students, assignments, semesters, subjects, read_only=False):
    from .views_academic import _pk, _assignment_students, _check_deadline

    data = request.POST if request.method == 'POST' else request.GET
    today = timezone.localdate()
    ctx = dict(types=TYPES, today=today.isoformat(), date=data.get('date') or today.isoformat(),
               scale=data.get('scale', '20'), courses=courses(assignments))
    if request.method == 'POST' and not (data.get('date') and data.get('scale')):
        raise ValidationError('Précisez la date et le type de l’évaluation.')
    if not all(data.get(key) for key in ('department', 'semester', 'subject')):
        return ctx
    dept, term, subject = (_pk(data[key]) for key in ('department', 'semester', 'subject'))
    if not space.departments.filter(pk=dept).exists() or not subjects.filter(pk=subject).exists():
        raise PermissionDenied
    semester = semesters.filter(pk=term).first()
    if not semester:
        raise PermissionDenied
    if assignments is not None:
        links = for_class(assignments, dept).filter(Q(semester=semester) | Q(semester=None), subject_id=subject)
        if not links.exists():
            raise PermissionDenied
        students = _assignment_students(students, links, subject, term)
    students = list(students.filter(admission_student__choosen_department_id=dept, is_dropped=False,
                                    is_alumni=False).select_related('admission_student').order_by('admission_student__name', 'pk'))
    if ctx['scale'] not in ('10', '20', '40'):
        raise ValidationError('Choisissez une interrogation sur 10 ou 20, ou un devoir sur 40.')
    date = forms.DateField(input_formats=['%Y-%m-%d']).clean(data.get('date', ctx['date']))
    overview = request.method == 'GET' and not data.get('date')
    if not overview:
        # Signalée avant la saisie, et sans perdre les notes tapées si elle survient à l'enregistrement.
        try:
            check_date(space, semester, date)
        except ValidationError as error:
            ctx['date_error'] = error.messages[0]
    scale = int(ctx['scale'])
    result_qs = Result.objects.filter(student__in=students, semester=semester, subject_id=subject)
    if request.method == 'POST':
        result_qs = result_qs.select_for_update(of=('self',))
    results = {r.student_id: r for r in result_qs.select_related('scale_record')}
    marks = defaultdict(list)
    for mark in EvaluationMark.objects.filter(result__in=results.values()).order_by('evaluated_on', 'pk'):
        mark.label = TYPES[mark.scale] if mark.evaluated_on else 'Moyenne antérieure'
        marks[mark.result_id].append(mark)
    away = set() if overview else set(DailyAttendance.objects.filter(
        institute=space.school, student__in=students, day=date, status__in=('absent', 'excused'),
    ).values_list('student_id', flat=True))
    rows = []
    columns = sorted({(m.evaluated_on, m.scale) for history in marks.values() for m in history if m.evaluated_on})
    versions = []
    weight = homework_weight(space.school)
    factor = lambda k: weight if k == 40 else 1  # noqa: E731
    for st in students:
        result = results.get(st.pk)
        history = marks[result.pk] if result else []
        previous = next((m for m in history if m.evaluated_on == date and m.scale == scale), None)
        score = getattr(getattr(result, 'scale_record', None), 'normalized_20', getattr(result, 'total_marks', None))
        # Units of 1/200 preserve exact half-cent values for marks out of 40.
        others = [m for m in history if m != previous]
        base = [int(m.score * 4000 / m.scale) * factor(m.scale) for m in others]
        count = sum(factor(m.scale) for m in others)
        if not history and score is not None:
            base.append(int(score * 200))
            count = 1
        scores = {(m.evaluated_on, m.scale): m.score for m in history}
        rows.append(dict(student=st, away=st.pk in away, history=history, result=result, average=score, previous=previous,
                         base_sum=sum(base), base_count=count,
                         cells=[scores.get(key) for key in columns] if overview else [],
                         value=str(previous.score) if previous else ''))
        versions.append((st.pk, getattr(result, 'modified', None), score, getattr(previous, 'modified', None)))
    params = dict(tab='evaluations', department=dept, semester=term, subject=subject, date=date.isoformat(), scale=scale)
    selection = dict(tab='evaluations', department=dept, semester=term, subject=subject)
    ctx.update(overview=overview, selection=selection, overview_query=urlencode(selection),
               columns=[dict(date=day, label=TYPES[k], query=urlencode(dict(selection, date=day, scale=k)))
                        for day, k in columns])
    if columns:
        from .suivi_evaluations import count, level_of, rhythm, Rules
        classroom = space.departments.get(pk=dept).name
        if Rules(space.school).applies(classroom):
            ctx['rhythm'] = rhythm(level_of(classroom), subjects.get(pk=subject).name, *count(columns))
    revision = sha256(repr((space.school.pk, params, versions)).encode()).hexdigest()
    ctx.update(weight=factor(scale), homework_weight=weight)
    ctx.update(semester=term, subject=subject, rows=rows, params=params, revision=revision, ready=True,
               locked=read_only or not _check_deadline(space, semester), read_only=read_only)
    return ctx


@transaction.atomic
def save_grid(request, space, ctx):
    if not ctx.get('ready') or not space.can_edit:
        raise PermissionDenied
    scale = ctx['params']['scale']
    date = ctx['params']['date']
    keys = {f"mark_{row['student'].pk}": row for row in ctx['rows']}
    if any(key not in keys for key in request.POST if key.startswith('mark_')):
        raise PermissionDenied
    # Remettre d'abord la saisie dans la grille : aucun refus ne doit faire retaper les notes.
    for key, row in keys.items():
        if key in request.POST:
            row['value'] = request.POST[key].strip()
    if ctx['locked']:
        raise ValidationError('La saisie de ce trimestre est verrouillée ou la date limite est dépassée.')
    if ctx.get('date_error'):
        raise ValidationError(ctx['date_error'])
    if request.POST.get('revision') != ctx['revision']:
        raise ValidationError('La grille a changé. Vérifiez les notes avant de réessayer.')
    field = forms.DecimalField(min_value=0, max_value=scale, max_digits=4, decimal_places=2)
    pending, emptied = [], []
    for key, row in keys.items():
        if key not in request.POST:
            continue
        raw = row['value']
        if not raw:
            if row['previous']:
                emptied.append(row)
            continue
        try:
            value = field.clean(raw.replace(',', '.'))
        except ValidationError:
            row['error'] = f'Saisissez une note de 0 à {scale} avec deux décimales au maximum.'
            continue
        if not row['previous'] or row['previous'].score != value:
            pending.append((row, value))
    if any(row.get('error') for row in keys.values()):
        raise ValidationError('Corrigez les notes signalées. La grille n’a pas été enregistrée.')
    if emptied:
        ctx['emptied'] = len(emptied)
        if space.permissions and not space.permissions.can_delete:
            raise ValidationError('Votre compte ne peut pas retirer une note. Remettez sa valeur ou contactez la direction.')
        if request.POST.get('retirer') != 'on':
            raise ValidationError(f'{len(emptied)} note(s) déjà enregistrée(s) ont été vidées. '
                                  'Confirmez leur retrait en bas de la grille, ou remettez leur valeur.')
    for row in emptied:
        erase(row['result'], row['history'], row['previous'], space.school, request.user, ctx['homework_weight'])
    for row, value in pending:
        result = row['result']
        if not result:
            result = Result.objects.create(student=row['student'], semester_id=ctx['semester'], subject_id=ctx['subject'])
        record(result, row['history'], row['average'], date, scale, value, request.user, ctx['homework_weight'])
    done = ', '.join(f'{len(rows)} note(s) {text}' for rows, text in (
        (pending, 'enregistrée(s)'), (emptied, 'retirée(s)')) if rows)
    messages.success(request, done + '. Moyennes trimestrielles actualisées.' if done
                     else 'Aucune modification à enregistrer.')
    return redirect(reverse('school_modules:notes_hub') + '?' + urlencode(ctx['params']) + '#tab-evaluations')
