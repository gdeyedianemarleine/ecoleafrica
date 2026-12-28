"""Données pédagogiques du portail des familles, en lecture seule."""
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby
from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.utils import timezone

from django_school_management.result.models import Result
from .models import (
    AnnualAcademicResult, DailyAttendance, DevoirMaison, StudentConductAbsence,
    TimetableSlot,
)
from .planning import school_subjects
from .school_setup import school_session


def _average(values):
    total = sum(weight for _, weight in values)
    if not total:
        return None
    return (sum(mark * weight for mark, weight in values) / total).quantize(
        Decimal('0.01'), rounding=ROUND_HALF_UP
    )


def _grades(school, student, department_id, details, only=None):
    from .bulletins import conduct_scores
    from .coefficients import weights_for
    from .secondaire import Rules
    weights = weights_for(school, department_id)
    results = Result.objects.filter(
        student=student, subject__in=school_subjects(school),
    ).select_related('semester', 'subject', 'scale_record').order_by('semester__number', 'subject__name', 'pk')
    if only is not None:
        results = results.filter(pk__in=only)
    # Même moyenne que le bulletin : la conduite compte si l'école l'a choisi.
    conduct = conduct_scores(SimpleNamespace(school=school), [student])
    year_weights = Rules(school).weights(student.admission_student.choosen_department.name)
    terms = []
    averages = []
    for number, records in groupby(results, key=lambda result: result.semester.number):
        grades = []
        for result in records:
            scale = getattr(result, 'scale_record', None)
            mark = scale.normalized_20 if scale else result.total_marks
            if mark is None:
                continue
            grades.append({
                'subject': result.subject.name,
                'score': Decimal(mark),
                'raw': scale.raw_score if scale else mark,
                'scale': scale.scale if scale else 20,
                'weight': weights.get(result.subject_id, Decimal(1)),
            })
        if grades:
            marks = [(g['score'], g['weight']) for g in grades if g['weight'] > 0]
            behaviour = conduct.get((student.pk, number)) if marks else None
            if behaviour is not None:
                marks.append((behaviour, 1))
            average = _average(marks)
            if average is not None:
                averages.append((average, year_weights[number - 1] if number in (1, 2, 3) else 1))
            terms.append({'number': number, 'grades': grades, 'average': average, 'conduct': behaviour})
    context = {
        'study_terms': terms,
        'study_average': _average(averages),
        'study_grade_count': sum(len(term['grades']) for term in terms),
    }
    if details:
        context['study_reports'] = AnnualAcademicResult.objects.filter(
            Q(department=None) | Q(department__institute=school),
            institute=school, student=student, academic_session_id=student.ac_session_id,
            validation_status__in=(AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED),
        ).select_related('academic_session').order_by('-academic_session__year')
        from .primaire import PRIMARY, published_for
        context['study_compositions'] = published_for(school, student)
        for report in context['study_reports']:
            # Le bilan commun est tenu sur 20, le primaire s'affiche sur 10.
            report.on_ten = report.mga / 2 if report.level_code in PRIMARY and report.mga is not None else None
    return context


def _class_records(model, school, department_id):
    if not department_id:
        return model.objects.none()
    return model.objects.filter(
        Q(teacher=None) | Q(teacher__institute=school), department_id=department_id,
        department__institute=school, subject__in=school_subjects(school),
    ).select_related('subject', 'teacher')


def _homework(school, department_id, today, params):
    homework = _class_records(DevoirMaison, school, department_id).filter(notify_parents=True)
    upcoming = homework.filter(due_date__gte=today).order_by('due_date', 'pk')
    context = {
        'study_next_homework': upcoming.first(),
        'study_homework_count': upcoming.count(),
    }
    if params.get('onglet') == 'devoirs':
        past = params.get('periode') == 'passes'
        selected = homework.filter(due_date__lt=today).order_by('-due_date', '-pk') if past else upcoming
        context.update(
            study_past=past, study_homework=Paginator(selected, 10).get_page(params.get('page')),
        )
    return context


def _attendance(school, student, today, params):
    calls = DailyAttendance.objects.filter(
        Q(department=None) | Q(department__institute=school),
        institute=school, student=student, day__lte=today,
    ).exclude(status=DailyAttendance.Status.PRESENT)
    counts = dict(calls.order_by().values_list('status').annotate(total=Count('pk')))
    # L'appel quotidien et le relevé mensuel sont deux sources indépendantes.
    monthly = list(StudentConductAbsence.objects.filter(
        student=student, student__admission_student__choosen_department__institute=school,
    ).order_by('-month_label', '-trimestre', '-pk'))
    context = {
        'study_absent_days': counts.get(DailyAttendance.Status.ABSENT, 0),
        'study_excused_days': counts.get(DailyAttendance.Status.EXCUSED, 0),
        'study_late_days': counts.get(DailyAttendance.Status.LATE, 0),
        'study_absence_hours': sum(entry.absence_hours for entry in monthly),
        'study_monthly': monthly,
    }
    if params.get('onglet') == 'absences':
        # Les références aux justificatifs et commentaires internes ne sont pas transmis.
        rows = calls.only('day', 'status').order_by('-day')
        context['study_calls'] = Paginator(rows, 15).get_page(params.get('page'))
    return context


def _planning(school, department_id, now, params):
    week = list(_class_records(TimetableSlot, school, department_id).order_by('day_of_week', 'start_time', 'pk'))
    today = now.isoweekday()
    lessons = [lesson for lesson in week if lesson.day_of_week == today]
    current = next((lesson for lesson in lessons if lesson.start_time <= now.time() < lesson.end_time), None)

    def next_date(lesson):
        days = (lesson.day_of_week - today) % 7
        if not days and lesson.start_time <= now.time():
            days = 7
        return now.date() + timedelta(days=days)

    upcoming = min(week, key=lambda lesson: (next_date(lesson), lesson.start_time), default=None)
    days = [
        (number, label, [lesson for lesson in week if lesson.day_of_week == number])
        for number, label in TimetableSlot.DAY_CHOICES
    ]
    chosen = params.get('jour')
    return {
        'study_today_lessons': lessons, 'study_current_lesson': current,
        'study_next_lesson': upcoming, 'study_next_date': next_date(upcoming) if upcoming else None,
        'study_days': days, 'study_weekday': today,
        'study_day': next((number for number, _, _ in days if str(number) == chosen), None),
    }


def study_context(space, student, params):
    """Revalider le lien actif et la classe avant chaque lecture, y compris en synthèse."""
    from .family_talk import active_links

    if space.role != 'parent' or not space.school or not space.school.active or not student:
        raise PermissionDenied
    # Le lien porte sur un élève actif. Relire sa classe et son année ensemble
    # pour éviter de montrer les cours actuels après un changement d’inscription.
    enrollment = active_links(space).filter(
        parent=space.user, student=student,
    ).values_list('student__admission_student__choosen_department_id', 'student__ac_session_id').first()
    if not enrollment:
        raise PermissionDenied
    return study_data(space, student, params, *enrollment)


def study_data(space, student, params, department_id, session_id):
    """Scolarité d'un élève dont l'accès a déjà été vérifié : portail des familles et espace de l'élève."""
    denied = set(space.denied)
    if 'notes' in denied:
        denied.update(('devoirs', 'absences'))
    if 'emploi_du_temps' in denied:
        denied.add('planning')
    tab = params.get('onglet', 'accueil')
    if tab in ('notes', 'devoirs', 'absences', 'planning') and tab in denied:
        raise PermissionDenied

    now = timezone.localtime()
    context = {'study_today': now.date()}
    if tab in ('accueil', 'notes') and 'notes' not in denied:
        context.update(_grades(space.school, student, department_id, tab == 'notes'))
    # Les devoirs et les créneaux ne sont pas historisés par session.
    if tab in ('accueil', 'devoirs', 'planning') and (
        not session_id or session_id != getattr(school_session(space.school), 'pk', None)
    ):
        department_id = None
    if tab in ('accueil', 'devoirs') and 'devoirs' not in denied:
        context.update(_homework(space.school, department_id, now.date(), params))
    if tab in ('accueil', 'absences') and 'absences' not in denied:
        context.update(_attendance(space.school, student, now.date(), params))
    if tab in ('accueil', 'planning') and 'planning' not in denied:
        context.update(_planning(space.school, department_id, now, params))
    return context
