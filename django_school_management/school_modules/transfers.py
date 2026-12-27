"""Passage d'un élève d'une école à l'autre.

L'école d'origine garde son dossier, ses notes et ses versements. L'école d'accueil ouvre le sien.
"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import AdmissionStudent, Student

from .models import CLASS_INDICES, StudentExtendedProfile, StudentTransferRequest as Transfer
from .school_setup import LEVELS, school_session

# État civil et contacts seulement : ni santé, ni situation sociale, ni résultats, ni versements.
IDENTITY = ('name', 'gender', 'date_of_birth', 'fathers_name', 'mothers_name', 'email', 'city', 'current_address',
            'permanent_address', 'mobile_number', 'guardian_mobile_number')
PROFILE = ('lieu_naissance', 'nationalite', 'commune', 'quartier', 'lv2', 'correspondant_type', 'contact_pere',
           'contact_mere', 'nom_tuteur', 'contact_tuteur', 'whatsapp_correspondant')


def departures():
    """Transferts acceptés dont l'élève n'est pas revenu depuis."""
    back = Transfer.objects.filter(
        new_student=OuterRef('student'), status=Transfer.STATUS_APPROVED, processed_at__gt=OuterRef('processed_at'))
    return Transfer.objects.filter(status=Transfer.STATUS_APPROVED).exclude(Exists(back))


def departed(students):
    """Élèves qui ont un dossier dans une autre école à la suite d'un transfert."""
    return students.filter(Exists(departures().filter(student=OuterRef('pk'), new_student__isnull=False)))


def to_process(school):
    """Demandes reçues à traiter, y compris celles acceptées avant que le dossier ne soit déplacé."""
    return Transfer.objects.filter(to_institute=school).filter(
        Q(status=Transfer.STATUS_PENDING) | Q(status=Transfer.STATUS_APPROVED, new_student=None))


def class_choices(school):
    """Niveaux et indices proposés, comme sur la fiche d'inscription."""
    from .views_stats_inscription import _class_options
    options = _class_options(school)
    return options, list(options) or LEVELS, max(options.values(), key=len, default=CLASS_INDICES)


def _former_record(student, school):
    """Dossier que l'école d'accueil avait déjà, si l'élève y revient."""
    seen = set()
    while student and student.pk not in seen:
        seen.add(student.pk)
        if student.admission_student.choosen_department.institute_id == school.pk:
            return student
        arrival = Transfer.objects.filter(new_student=student).order_by('-processed_at').first()
        student = arrival and Student._base_manager.select_related(
            'admission_student__choosen_department').get(pk=arrival.student_id)
    return None


def accept(space, transfer, level, index, status, user):
    """À appeler dans une transaction. Renvoie le dossier de l'école d'accueil."""
    from .finance_lists import carry_balance
    from .views_stats_inscription import _enrollment_batch

    school = space.school
    options, levels, _ = class_choices(school)
    if level not in levels or index not in (options[level] if options else ('', *CLASS_INDICES)):
        raise ValidationError('Choisissez une classe ouverte pour ce niveau.')
    if status not in dict(StudentExtendedProfile._meta.get_field('statut_affecte').choices):
        raise ValidationError('Choisissez le statut de l’élève.')
    InstituteProfile.objects.select_for_update().get(pk=school.pk)
    old = Student._base_manager.select_for_update(of=('self',)).select_related(
        'admission_student__choosen_department').get(pk=transfer.student_id)
    origin = old.admission_student.choosen_department
    if not origin or origin.institute_id != transfer.from_institute_id:
        raise ValidationError('Cet élève n’appartient plus à l’école d’origine. Refusez cette demande.')
    if departed(Student._base_manager.filter(pk=old.pk)).exists():
        raise ValidationError('Cet élève a déjà rejoint une autre école. Refusez cette demande.')

    year = school_session(school) or old.ac_session or AcademicSession.objects.order_by('-year').first()
    if not year:
        raise ValidationError('Choisissez d’abord l’année scolaire de l’établissement.')
    person = old.admission_student
    mine = Student._base_manager.filter(admission_student__choosen_department__institute=school)
    new = _former_record(old, school)
    if not new and person.date_of_birth:
        # Élève déjà inscrit à la main par l'école d'accueil : ne pas créer de double.
        same = list(mine.filter(ac_session=year, is_dropped=False, admission_student__name__iexact=person.name,
                                admission_student__date_of_birth=person.date_of_birth)[:2])
        if len(same) > 1:
            raise ValidationError('Deux dossiers de votre école portent ce nom et cette date de naissance. '
                                  'Corrigez-les avant d’accepter.')
        new = same[0] if same else None
    reused = bool(new)

    matricule = old.registration_number or ''
    if matricule:
        # Le matricule est unique : il suit l'élève. Le transfert en garde la trace.
        old.registration_number = None
    old.is_dropped = True
    old.save(update_fields=['registration_number', 'is_dropped'])

    present = bool(new and not new.is_dropped and new.ac_session_id == year.pk)
    if not present:
        batch = _enrollment_batch(space, user, year, level, index, new and new.pk)
        if new:
            carry_balance(school, new, year)
            admission = new.admission_student
        else:
            admission = AdmissionStudent(**{key: getattr(person, key) for key in IDENTITY}, admitted=True, paid=True)
            new = Student(admission_student=admission, admitted_by=user, guardian_mobile=old.guardian_mobile,
                          semester=old.semester or Semester.objects.order_by('number').first())
        admission.choosen_department = admission.department_choice = batch.department
        admission.save()
        new.admission_student, new.batch, new.ac_session = admission, batch, year
        new.is_dropped = new.is_alumni = False
    if matricule and not new.registration_number:
        new.registration_number = matricule
    new.save()

    profile, created = StudentExtendedProfile.objects.get_or_create(student=new)
    source = StudentExtendedProfile.objects.filter(student=old).first()
    if created and source:
        for key in PROFILE:
            setattr(profile, key, getattr(source, key))
    if not present:
        # Un élève déjà inscrit cette année garde la classe et le statut choisis par l'école.
        profile.niveau_label, profile.classe_indice, profile.statut_affecte = level, index, status
    profile.etablissement_anterieur = transfer.from_institute.name[:150]
    profile.classe_anterieure = origin.name[:40]
    profile.save()

    transfer.new_student, transfer.matricule = new, matricule
    transfer.status, transfer.processed_by, transfer.processed_at = Transfer.STATUS_APPROVED, user, timezone.now()
    transfer.save(update_fields=['new_student', 'matricule', 'status', 'processed_by', 'processed_at', 'modified'])
    return new, reused
