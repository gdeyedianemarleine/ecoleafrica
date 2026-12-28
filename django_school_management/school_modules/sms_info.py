"""Messages préparés depuis les données de l'école : absences, notes de devoir, moyennes."""
from collections import defaultdict
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from django_school_management.result.models import Result

from . import evaluations
from .bulletins import cards_for, class_label, pupils
from .family_alerts import ready
from .models import DailyAttendance, EvaluationMark, SMSMessage, StudentConductAbsence, TRIMESTRE_CHOICES
from .planning import school_subjects
from .services import calculate_sms_segments
from .sms_delivery import phone_of, plain, prepare
from .classes_ecole import cle_classe
from .workspace import workspace

KINDS = {
    'absence': ('Absences du mois', 'Heures d’absence d’un mois, par classe.'),
    'devoir': ('Notes d’un devoir', 'Note obtenue à une évaluation datée.'),
    'moyenne': ('Moyennes trimestrielles', 'Moyenne et rang, identiques au bulletin.'),
}


def _classes(students):
    rows = sorted(students.order_by().values_list(
        'admission_student__choosen_department_id', 'admission_student__choosen_department__name', 'section').distinct(),
        key=lambda row: (cle_classe(*row[1:]), row[0], row[2]))
    return {f'{pk}:{section}': class_label(name, section) for pk, name, section in rows}


def _absences(space, students, params):
    try:
        start = forms.DateField(input_formats=['%Y-%m']).clean(params.get('mois'))
    except ValidationError:
        raise ValidationError('Choisissez un mois.') from None
    if start > timezone.localdate():
        raise ValidationError('Choisissez un mois passé ou en cours.')
    end = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    hours, days = defaultdict(int), defaultdict(int)
    for item in StudentConductAbsence.objects.filter(student__in=students, month_label=start.strftime('%Y-%m')):
        hours[item.student_id] += item.absence_hours
    for item in DailyAttendance.objects.filter(institute=space.school, student__in=students, day__gte=start, day__lt=end,
                                               status__in=('absent', 'excused')):
        days[item.student_id] += 1
    for student in students:
        # Les deux relevés décrivent les mêmes absences : ne jamais les additionner.
        if hours[student.pk]:
            count = f'{hours[student.pk]} h'
        elif days[student.pk]:
            count = f"{days[student.pk]} jour{'s' if days[student.pk] > 1 else ''}"
        else:
            continue
        yield student, f'{student.admission_student.name} : {count} d’absence en {start:%m/%Y}.'


def _marks(space, students, params):
    subject = school_subjects(space.school).filter(
        pk=params.get('matiere') if str(params.get('matiere', '')).isdecimal() else None).first()
    if not subject:
        raise ValidationError('Choisissez une matière.')
    try:
        day = forms.DateField().clean(params.get('date'))
    except ValidationError:
        raise ValidationError('Indiquez la date du devoir.') from None
    marks = EvaluationMark.objects.filter(
        result__in=Result.objects.filter(student__in=students, subject=subject), evaluated_on=day,
    ).select_related('result').order_by('scale') if evaluations.available() else []
    found = defaultdict(list)
    for mark in marks:
        found[mark.result.student_id].append(f'{mark.score.normalize():f}/{mark.scale}')
    for student in students:
        if found[student.pk]:
            yield student, (f'{student.admission_student.name} a obtenu {" et ".join(found[student.pk])} '
                            f'en {subject.name} le {day:%d/%m/%Y}.')


def _averages(space, students, params):
    term = params.get('trimestre')
    if term not in ('1', '2', '3'):
        raise ValidationError('Choisissez un trimestre.')
    for card in cards_for(space, list(students), int(term)):
        # Un élève sans note n'a pas zéro : il est simplement absent de l'envoi.
        if card['average'] is not None:
            rank = f", rang {card['rank']} sur {card['ranked']}" if params.get('rang') else ''
            yield card['student'], (f"{card['student'].admission_student.name} : moyenne du trimestre {term} "
                                    f"{card['average']}/20{rank}.")


SOURCES = {'absence': _absences, 'devoir': _marks, 'moyenne': _averages}


def build(space, params):
    kind = params.get('type')
    if kind not in KINDS:
        raise ValidationError('Choisissez un type de message.')
    students = pupils(space).filter(ac_session=space.session) if space.session else pupils(space).none()
    key = params.get('classe')
    if key not in _classes(students):
        raise ValidationError('Choisissez une classe de l’année en cours.')
    department, section = key.split(':', 1)
    students = students.filter(admission_student__choosen_department_id=department, section=section).select_related(
        'extended_profile').order_by('admission_student__name', 'pk')
    prefix = plain(space.school.name)[:40]
    rows = []
    for student, text in SOURCES[kind](space, students, params):
        body = plain(f'{prefix} - {text}')
        rows.append(dict(student=student, phone=phone_of(student), body=body,
                         segments=calculate_sms_segments(body)['segments']))
    return kind, rows


@login_required
@never_cache
def sms_from_data(request):
    space = workspace(request)
    # Notes et absences ne relèvent pas des agents de caisse, même s'ils envoient des relances.
    if not space.management or 'notes' in space.denied:
        raise PermissionDenied
    params = request.POST if request.method == 'POST' else request.GET
    kind, rows, error = params.get('type'), None, ''
    if kind:
        try:
            kind, rows = build(space, params)
        except ValidationError as exc:
            error = exc.messages[0]
    if request.method == 'POST':
        if error or rows is None:
            messages.error(request, error or 'Préparez d’abord un aperçu.')
            return redirect('school_modules:sms_from_data')
        chosen = set(request.POST.getlist('eleve'))
        entries = [(r['student'], r['body'], r['phone']) for r in rows if r['phone'] and str(r['student'].pk) in chosen]
        # Même message, même numéro, même jour : ne pas préparer deux fois.
        known = set(SMSMessage.objects.filter(
            Q(status__in=('pending', 'sending', 'sent', 'unknown')), institute=space.school, category=kind,
            created__date=timezone.localdate()).values_list('recipient_phone', 'body'))
        fresh = [entry for entry in entries if (entry[2], entry[1]) not in known]
        prepare(space.school, kind, fresh, request.user)
        skipped = len(entries) - len(fresh)
        messages.success(request, f'{len(fresh)} message(s) préparé(s). Vérifiez puis lancez l’envoi.'
                         + (f' {skipped} déjà préparé(s) aujourd’hui.' if skipped else ''))
        return redirect('school_modules:sms_hub')
    students = pupils(space).filter(ac_session=space.session) if space.session else pupils(space).none()
    return render(request, 'school_modules/sms_from_data.html', dict(
        kinds=KINDS, kind=kind, rows=rows, error=error, classes=_classes(students).items(), params=params,
        subjects=school_subjects(space.school).order_by('name'), terms=TRIMESTRE_CHOICES, provider=ready(),
        month=timezone.localdate().strftime('%Y-%m'), today=timezone.localdate().isoformat(),
        reachable=sum(bool(r['phone']) for r in rows or []),
        segments=sum(r['segments'] for r in rows or [] if r['phone']),
    ))
