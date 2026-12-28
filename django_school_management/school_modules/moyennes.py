"""Une seule règle de moyenne pour les résultats annuels, les exports et les contrôles : celle du bulletin."""
import re
from collections import defaultdict
from decimal import Decimal

from django_school_management.result.models import Result
from .models import SchoolModuleSettings, StudentConductAbsence
from .planning import school_subjects


def _during(month_label, session, current):
    """Le relevé mensuel appartient-il à cette année scolaire ? Un libellé ancien vaut pour l'année en cours."""
    if not session or not re.fullmatch(r'\d{4}-\d{2}', month_label or ''):
        return current
    return f'{session.year}-08' <= month_label < f'{session.year + 1}-08'


def term_averages(school, students, session=None, weights=None):
    """Moyennes `{élève: {trimestre: Decimal}}` : notes sur 20, coefficients de la classe, conduite si l'école l'inclut.

    `session` lit une autre année que celle en cours de chaque élève.
    """
    from .coefficients import weights_for
    from .family_study import _average

    students = {s.pk: s for s in students}
    weights = weights_for(school) if weights is None else weights
    results = Result.every_year.filter(student__in=students, subject__in=school_subjects(school))
    marks = defaultdict(list)
    for result in results.select_related('scale_record', 'semester'):
        student = students[result.student_id]
        year = session.pk if session else student.ac_session_id
        if result.ac_session_id != year and (result.ac_session_id or year != student.ac_session_id):
            continue
        scale = getattr(result, 'scale_record', None)
        mark = scale.normalized_20 if scale else result.total_marks
        weight = Decimal(str(weights.get(
            (student.admission_student.choosen_department_id, result.subject_id), 1)))
        if mark is not None and weight > 0:
            marks[result.student_id, result.semester.number].append((Decimal(mark), weight))
    if marks and SchoolModuleSettings.for_school(school).include_conduite_in_average:
        # Le relevé saisi en dernier l'emporte, comme sur le bulletin.
        scores = {}
        for row in StudentConductAbsence.objects.filter(
                student__in=students, conduct_score__isnull=False).order_by('created', 'pk'):
            student = students[row.student_id]
            if _during(row.month_label, session or student.ac_session,
                       not session or session.pk == student.ac_session_id):
                scores[row.student_id, row.trimestre] = row.conduct_score
        for key in marks.keys() & scores.keys():
            marks[key].append((scores[key], Decimal(1)))
    averages = defaultdict(dict)
    for (student, term), values in marks.items():
        averages[student][term] = _average(values)
    return averages


def yearly(terms, weights=(1, 1, 1)):
    """Moyenne annuelle selon la pondération de la classe (`Rules.weights`). None si un trimestre manque."""
    from .secondaire import provisional

    values = [terms.get(n) for n in (1, 2, 3)]
    return None if None in values else provisional(values, weights)
