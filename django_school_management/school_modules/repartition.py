"""Répartition équilibrée des élèves d'un niveau entre ses classes déjà ouvertes."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache

from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.students.models import Enrollment

from .classes_ecole import decouper, etat_classes, libelle, lot_annuel
from .models import StudentExtendedProfile
from .workspace import workspace


def classes_du_niveau(space, level):
    """[(indice, état)] des classes du niveau qui ont des élèves cette année."""
    return [(index, row) for (name, index), row in etat_classes(space.school, space.session).items()
            if name == level and index and row['count']]


def eleves_du_niveau(space, level):
    ids = [d.pk for d in space.departments if decouper(d.name)[0] == level]
    return space.current_students.filter(admission_student__choosen_department__in=ids)


def _attribuer(students, classes, places):
    """Distribuer un par un les filles puis les garçons : effectifs et mixité restent équilibrés."""
    chosen, turn = [], 0
    for student in students:
        while places[classes[turn % len(classes)][1]['department'].pk] == 0:
            turn += 1
        slot = turn % len(classes)
        pk = classes[slot][1]['department'].pk
        if places[pk] is not None:
            places[pk] -= 1
        chosen.append((student, slot))
        turn += 1
    return chosen


@transaction.atomic
def repartir(space, level):
    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
    classes = classes_du_niveau(space, level)
    if len(classes) < 2:
        raise ValidationError('Il faut au moins deux classes ouvertes dans ce niveau. '
                              'Une classe s’ouvre à l’inscription d’un élève.')
    students = list(eleves_du_niveau(space, level).select_related('admission_student', 'batch').order_by(
        'admission_student__gender', 'admission_student__name', 'pk'))
    if Result.objects.filter(student__in=students).exists():
        raise ValidationError('Des notes sont déjà saisies pour ce niveau. '
                              'Changez les élèves un par un avec « Modifier une inscription ».')
    # Un ancien niveau partagé n'a qu'un plafond pour tous ses indices.
    places = {row['department'].pk: row['limit'] for _, row in classes}
    if None not in places.values() and sum(places.values()) < len(students):
        raise ValidationError(f'Ces classes offrent {sum(places.values())} places pour {len(students)} élèves. '
                              'Augmentez un plafond ou inscrivez dans une nouvelle classe.')
    batches = [lot_annuel(row['department'], space.session) for _, row in classes]
    moved = 0
    for student, slot in _attribuer(students, classes, places):
        index, row = classes[slot]
        admission, department = student.admission_student, row['department']
        profile, _ = StudentExtendedProfile.objects.get_or_create(student=student)
        moved += admission.choosen_department_id != department.pk or profile.classe_indice != index
        if admission.choosen_department_id != department.pk:
            admission.choosen_department = admission.department_choice = department
            admission.save(update_fields=['choosen_department', 'department_choice'])
        if student.batch_id != batches[slot].pk:
            student.batch = batches[slot]
            student.save(update_fields=['batch'])
        profile.niveau_label, profile.classe_indice = level, index
        profile.save(update_fields=['niveau_label', 'classe_indice'])
        Enrollment.objects.filter(
            institute=space.school, student=student, academic_session=space.session,
            status__in=('approved', 'completed'),
        ).update(department=department, batch=batches[slot])
    return len(students), moved


@login_required
@never_cache
def repartition_auto_view(request):
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    classes = {}
    if space.session:
        for (level, index), row in etat_classes(space.school, space.session).items():
            if index and row['count']:
                classes.setdefault(level, []).append(index)
    levels = [level for level, found in classes.items() if len(found) > 1]
    params = request.POST if request.method == 'POST' else request.GET
    level = params.get('niveau', '')
    # Ancienne adresse : une classe désigne son niveau.
    old = params.get('department', '')
    if not level and old.isdecimal() and len(old) < 19:
        department = space.departments.filter(pk=old).first()
        level = decouper(department.name)[0] if department else ''
    if level not in levels:
        level = levels[0] if len(levels) == 1 and not params.get('niveau') and not old else ''

    if request.method == 'POST':
        if space.permissions and not space.permissions.can_edit:
            raise PermissionDenied
        try:
            if not level:
                raise ValidationError('Choisissez un niveau qui compte au moins deux classes ouvertes.')
            total, moved = repartir(space, level)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, f'{level} : {total} élève(s) répartis, {moved} changement(s) de classe.')
        return redirect(request.path + ('?' + urlencode({'niveau': level}) if level else ''))

    summary = []
    if level:
        rows = {}
        for name, section, sex in eleves_du_niveau(space, level).values_list(
                'admission_student__choosen_department__name', 'extended_profile__classe_indice',
                'admission_student__gender'):
            row = rows.setdefault(libelle(name, section or ''), dict(boys=0, girls=0, total=0))
            row['total'] += 1
            if (sex or '').upper() in ('M', 'F'):
                row['girls' if sex.upper() == 'F' else 'boys'] += 1
        limits = {f'{level} {index}': row['limit'] for index, row in classes_du_niveau(space, level)}
        summary = [dict(row, name=name, limit=limits.get(name)) for name, row in sorted(
            rows.items(), key=lambda item: (len(item[0]), item[0]))]
    return render(request, 'school_modules/repartition_auto.html', {
        'levels': levels, 'level': level, 'summary': summary,
        'can_edit': not space.permissions or space.permissions.can_edit,
    })
