"""Règles partagées par les formulaires, l'API et les publications du planning."""
import re
import unicodedata

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from django_school_management.institute.models import InstituteProfile


class TeachingWrite:
    @transaction.atomic
    def save(self, *args, **kwargs):
        # Le même verrou que l'éditeur du planning, y compris pour les créations
        # concurrentes lorsqu'il n'existe encore aucune affectation à verrouiller.
        if getattr(self, 'department_id', None):
            school_id = self.department.institute_id
        elif self.teacher_id:
            school_id = self.teacher.institute_id
        else:
            school_id = None
        if school_id:
            InstituteProfile.objects.select_for_update().get(pk=school_id)
        self.full_clean()
        return super().save(*args, **kwargs)


def active_year(school):
    from .school_setup import school_session

    session = school_session(school) if school else None
    return session.pk if session else None


def current_principals(school):
    from .models import ProfesseurPrincipal

    return ProfesseurPrincipal.objects.filter(
        Q(ac_session_id=active_year(school)) | Q(ac_session__isnull=True),
        department__institute=school, teacher__institute=school,
    )


def _class_index(department):
    """Séparer la division de la série, y compris les noms suffixés pour une autre école."""
    from .school_setup import LEVELS

    name = ' '.join(department.name.split(' · ')[0].upper().split())
    level, _, suffix = name.rpartition(' ')
    if not re.fullmatch(r'[A-Z]|[1-9]|1[0-9]|2[0-6]', suffix):
        return ''
    if level in {name.upper() for name in LEVELS} or re.fullmatch(r'[3-6](?:E|EME|ÈME)', level):
        return suffix
    return ''


def has_class_index(department):
    return bool(_class_index(department))


def check_principal(pp):
    from .models import CLASS_INDICES, ProfesseurPrincipal

    if not pp.department_id or not pp.teacher_id:
        return
    if not pp.department.institute_id or pp.department.institute_id != pp.teacher.institute_id:
        raise ValidationError("Le professeur et la classe doivent appartenir au même établissement.")
    pp.classe_indice = pp.classe_indice.strip().upper()
    # Une division explicite ne peut pas être subdivisée une seconde fois.
    index = _class_index(pp.department)
    if index:
        if pp.classe_indice and pp.classe_indice != index:
            raise ValidationError("L’indice de cette classe est déjà défini dans son nom.")
        pp.classe_indice = ''
    if pp.classe_indice and pp.classe_indice not in CLASS_INDICES:
        raise ValidationError("Choisissez un indice de 1 à 20 ou de A à M.")
    current = active_year(pp.department.institute)
    if not pp.ac_session_id:
        pp.ac_session_id = current
    year = Q(ac_session_id=pp.ac_session_id)
    if pp.ac_session_id == current:
        year |= Q(ac_session__isnull=True)
    others = ProfesseurPrincipal.objects.exclude(pk=pp.pk).filter(year)
    same_class = others.filter(department_id=pp.department_id)
    # Une classe sans indice couvre tous les indices sur les bulletins.
    if pp.classe_indice:
        same_class = same_class.filter(Q(classe_indice='') | Q(classe_indice__iexact=pp.classe_indice))
    if same_class.exists():
        raise ValidationError(f"{pp.class_label} a déjà un professeur principal pour cette année. "
                              "Retirez la désignation existante avant de la remplacer.")
    if others.filter(teacher_id=pp.teacher_id).exists():
        raise ValidationError("Ce professeur est déjà professeur principal d’une autre classe cette année.")


def discipline_name(name):
    # « MATHEMATIQUES » et « Mathématiques » désignent la même discipline.
    flat = unicodedata.normalize('NFKD', name.casefold())
    return ' '.join(''.join(c for c in flat if not unicodedata.combining(c)).split())


def check_discipline(entry, department, *, slot=False):
    from .models import TeacherAssignment, TimetableSlot
    from .planning import school_subjects

    if not entry.subject_id:
        return
    school = department.institute if department else (entry.teacher.institute if entry.teacher_id else None)
    if not school or not school_subjects(school).filter(pk=entry.subject_id).exists():
        raise ValidationError("Cette matière n’est pas disponible dans cet établissement.")
    if not department:
        # Une spécialité sans classe est autorisée pour les remplaçants.
        if not slot and entry.teacher_id and TeacherAssignment.objects.filter(
            teacher_id=entry.teacher_id, subject_id=entry.subject_id,
            department=None, batch=None, semester_id=entry.semester_id,
        ).exclude(pk=entry.pk).exists():
            raise ValidationError("Cette spécialité est déjà enregistrée pour ce professeur.")
        return
    if not entry.teacher_id:
        return
    if not department.institute_id or department.institute_id != entry.teacher.institute_id:
        raise ValidationError("Le professeur et la classe doivent appartenir au même établissement.")
    assignments = TeacherAssignment.objects.filter(Q(department=department) | Q(batch__department=department))
    lessons = TimetableSlot.objects.filter(department=department, teacher__isnull=False)
    if slot:
        lessons = lessons.exclude(pk=entry.pk)
    else:
        assignments = assignments.exclude(pk=entry.pk)
    subject = entry.subject
    label = discipline_name(subject.name)
    for records in (assignments, lessons):
        fields = ['subject_id', 'subject__subject_template_id', 'subject__name', 'teacher_id']
        if not slot and records is assignments:
            fields += ['semester_id', 'batch_id']
        for pk, template, name, teacher, *scope in records.order_by().values_list(*fields).distinct():
            if not (pk == subject.pk or (template and template == subject.subject_template_id)
                    or discipline_name(name) == label):
                continue
            if teacher != entry.teacher_id:
                raise ValidationError(
                    f"{department.name} · {subject.name} est déjà attribuée à un autre professeur. "
                    "Vérifiez les affectations et les cours planifiés."
                )
            if scope:
                semester, batch = scope
                same_period = not semester or not entry.semester_id or semester == entry.semester_id
                same_group = not batch or not entry.batch_id or batch == entry.batch_id
                if same_period and same_group:
                    raise ValidationError("Cette affectation existe déjà pour ce professeur et cette classe.")


def check_lesson(slot):
    from .models import TeacherUnavailability, TimetableSlot
    from .planning import conflicts

    if not slot.department_id:
        return
    check_discipline(slot, slot.department, slot=True)
    if not (slot.start_time and slot.end_time and slot.day_of_week):
        return
    if slot.start_time >= slot.end_time:
        raise ValidationError("La fin du cours doit suivre l’heure de début.")
    overlap = dict(day_of_week=slot.day_of_week, start_time__lt=slot.end_time, end_time__gt=slot.start_time)
    if slot.teacher_id and TeacherUnavailability.objects.filter(teacher_id=slot.teacher_id, **overlap).exists():
        raise ValidationError("Le professeur est indisponible sur cette plage.")
    others = TimetableSlot.objects.exclude(pk=slot.pk).filter(
        department__institute_id=slot.department.institute_id, **overlap,
    )
    error = conflicts(others, slot.department_id, slot.teacher_id, slot.room, slot.start_time, slot.end_time)
    if error:
        raise ValidationError(error)


class TeachingQuerySet(models.QuerySet):
    def update(self, **kwargs):
        # Les mises à jour SQL directes ne passent pas par clean().
        keys = {'teacher', 'department', 'subject', 'batch', 'semester', 'ac_session', 'classe_indice',
                'day_of_week', 'start_time', 'end_time', 'room'}
        changed = {key.removesuffix('_id') for key in kwargs}
        clearing_teacher = changed == {'teacher'} and all(v is None for v in kwargs.values())
        if changed & keys and not clearing_teacher:
            raise ValidationError("Modifiez chaque désignation ou cours avec le formulaire de gestion.")
        return super().update(**kwargs)

    @transaction.atomic
    def bulk_create(self, objs, batch_size=None, **options):
        # Chaque validation voit les lignes précédentes du lot. Une erreur annule tout.
        if any(options.values()):
            raise ValueError("La fusion automatique des affectations est désactivée.")
        entries = list(objs)
        for entry in entries:
            entry.save(force_insert=True, using=self.db)
        return entries
