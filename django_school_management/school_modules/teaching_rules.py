"""Règles partagées par les formulaires, l'API et les publications du planning."""
import unicodedata

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from django_school_management.academics.models import AcademicSession
from django_school_management.institute.models import InstituteProfile


class TeachingWrite:
    @transaction.atomic
    def save(self, *args, **kwargs):
        # Le même verrou que l'éditeur du planning, y compris pour les créations
        # concurrentes lorsqu'il n'existe encore aucune affectation à verrouiller.
        school_id = self.department.institute_id if self.department_id else self.teacher.institute_id
        if school_id:
            InstituteProfile.objects.select_for_update().get(pk=school_id)
        self.full_clean()
        return super().save(*args, **kwargs)


def active_year(school):
    return (school and school.current_session_id) or (
        AcademicSession.objects.order_by('-year').values_list('pk', flat=True).first()
    )


def current_principals(school):
    from .models import ProfesseurPrincipal

    return ProfesseurPrincipal.objects.filter(
        Q(ac_session_id=active_year(school)) | Q(ac_session__isnull=True),
        department__institute=school, teacher__institute=school,
    )


def check_principal(pp):
    from .models import CLASS_INDICES, ProfesseurPrincipal

    if not pp.department_id or not pp.teacher_id:
        return
    if pp.department.institute_id != pp.teacher.institute_id:
        raise ValidationError("Le professeur et la classe doivent appartenir au même établissement.")
    pp.classe_indice = pp.classe_indice.strip().upper()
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
    return ' '.join(unicodedata.normalize('NFKC', name).casefold().split())


def check_discipline(entry, department, *, slot=False):
    from .models import TeacherAssignment, TimetableSlot

    if not department or not entry.teacher_id or not entry.subject_id:
        return
    if department.institute_id != entry.teacher.institute_id:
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
        disciplines = records.exclude(teacher_id=entry.teacher_id).order_by().values_list(
            'subject_id', 'subject__subject_template_id', 'subject__name').distinct()
        for pk, template, name in disciplines:
            if (pk == subject.pk or (template and template == subject.subject_template_id)
                    or discipline_name(name) == label):
                raise ValidationError(
                    f"{department.name} · {subject.name} est déjà attribuée à un autre professeur. "
                    "Vérifiez les affectations et les cours planifiés."
                )


def check_lesson(slot):
    from .models import TimetableSlot

    if not slot.department_id:
        return
    check_discipline(slot, slot.department, slot=True)
    if not (slot.start_time and slot.end_time and slot.day_of_week):
        return
    if slot.start_time >= slot.end_time:
        raise ValidationError("La fin du cours doit suivre l’heure de début.")
    if slot.teacher_id and TimetableSlot.objects.exclude(pk=slot.pk).filter(
        teacher_id=slot.teacher_id, day_of_week=slot.day_of_week,
        start_time__lt=slot.end_time, end_time__gt=slot.start_time,
    ).exists():
        raise ValidationError("Ce professeur a déjà un cours sur cette plage horaire.")


class TeachingQuerySet(models.QuerySet):
    def update(self, **kwargs):
        # Les mises à jour SQL directes ne passent pas par clean().
        keys = {'teacher', 'department', 'subject', 'batch', 'ac_session', 'classe_indice',
                'day_of_week', 'start_time', 'end_time'}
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
