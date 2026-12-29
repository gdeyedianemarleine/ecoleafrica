"""Reconnaître un élève que l'école connaît déjà avant de l'inscrire comme « nouvel élève ».

Sans ce contrôle, un redoublant ou un élève exclu serait inscrit dans la classe supérieure sans dérogation.
"""
from django.core.exceptions import ValidationError

from django_school_management.students.models import Enrollment, Student

from .desps import token
from .models import ReenrollmentDerogation
from .transfers import departed


def identity(name):
    """« KOUAMÉ Awa » et « AWA KOUAME » désignent la même personne."""
    return tuple(sorted(token(part) for part in (name or '').replace('-', ' ').split()))


def known(school, births):
    """{(nom normalisé, date de naissance): dossiers de cette école}, élèves sortis compris."""
    found = {}
    for student in Student._base_manager.filter(
            admission_student__choosen_department__institute=school,
            admission_student__date_of_birth__in={day for day in births if day},
    ).select_related('admission_student', 'ac_session').order_by('pk'):
        person = student.admission_student
        found.setdefault((identity(person.name), person.date_of_birth), []).append(student)
    return found


def obstacle(students, year):
    """Motif qui interdit une nouvelle inscription, ou une chaîne vide."""
    if not students:
        return ''
    student = next((s for s in students if year and s.ac_session_id == year.pk and not s.is_dropped), students[-1])
    name = f'{student.admission_student.name}, né(e) le {student.admission_student.date_of_birth:%d/%m/%Y},'
    if year and student.ac_session_id == year.pk and not student.is_dropped:
        return f'{name} est déjà inscrit(e) cette année.'
    if departed(Student._base_manager.filter(pk=student.pk)).exists():
        return f'{name} a quitté votre école par transfert. Demandez un transfert de retour.'
    if year and student.ac_session_id == year.pk:
        return f'{name} a été retiré(e) de l’effectif cette année. Rétablissez son dossier dans « Modifier une inscription ».'
    return (f'{name} a déjà un dossier dans votre école ({student.ac_session}). '
            'Passez par « Réinscrire » : la décision de fin d’année s’applique.')


def check_new(school, year, name, born):
    """À appeler avant de créer un élève, l'école étant verrouillée."""
    if not born:
        return
    reason = obstacle(known(school, [born]).get((identity(name), born)), year)
    if reason:
        raise ValidationError(reason)


def check_level(space, student, level):
    """Après une réinscription, le niveau suit la décision de fin d'année ou une dérogation approuvée."""
    from .services_reinscription import normalize_level_and_serie

    renewed = Enrollment.objects.filter(
        institute=space.school, student=student, academic_session=student.ac_session, enrollment_type='re',
        status__in=('approved', 'completed')).exists()
    if not renewed:
        return
    current = normalize_level_and_serie(student.admission_student.choosen_department.name)
    wanted = normalize_level_and_serie(level)
    if wanted[0] != current[0] and not ReenrollmentDerogation.objects.filter(
            institute=space.school, student=student, to_session=student.ac_session, requested_level=wanted[0],
            status=ReenrollmentDerogation.STATUS_APPROVED).exists():
        raise ValidationError(
            f'Le niveau {current[0]} vient de la décision de fin d’année. Pour passer en {wanted[0]}, demandez une '
            'dérogation depuis la fiche « Réinscrire » de l’élève.')
    if wanted[0] == current[0] and wanted[1] != current[1] and current[1] and not space.management:
        raise ValidationError('La série vient de la décision de fin d’année. Seule la direction peut la changer.')
