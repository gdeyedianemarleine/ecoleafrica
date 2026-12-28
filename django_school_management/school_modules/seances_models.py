"""Séances prévues, non faites et rattrapées : ce que l'école saisit ou décide. Le reste est calculé à la lecture."""
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.signals import pre_delete, pre_save
from django.dispatch import receiver
from django.utils import timezone
from model_utils.models import TimeStampedModel

from .models import TimetableSlot


def journal(item, user, text):
    """Garder qui a fait quoi. La ligne n'est jamais réécrite."""
    item.history = [*(item.history or []), {
        'le': timezone.localtime().strftime('%d/%m/%Y %H:%M'),
        'par': (user.get_full_name() or user.username) if user else 'La famille', 'quoi': text[:400]}]


class SchoolClosure(TimeStampedModel):
    """Jours sans cours saisis par l'école. Aucune date officielle n'est préremplie."""
    KINDS = [('ferie', 'Jour férié'), ('conge', 'Congés scolaires'), ('autre', 'Autre fermeture')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    kind = models.CharField('Nature', max_length=6, choices=KINDS, default='ferie')
    label = models.CharField('Nom', max_length=100)
    start = models.DateField('Premier jour sans cours')
    end = models.DateField('Dernier jour sans cours')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+',
                                   editable=False)

    class Meta:
        ordering = ['start', 'pk']
        constraints = [models.CheckConstraint(check=Q(end__gte=F('start')), name='school_closure_dates')]


class LessonSettings(models.Model):
    """Sans date saisie, un cours compte à partir du jour où il a été ajouté à l'emploi du temps."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    valid_from = models.DateField('Emploi du temps actuel valable depuis le', null=True, blank=True)
    saved_on = models.DateField(default=timezone.localdate, editable=False)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+',
                                   editable=False)


class PastLesson(models.Model):
    """Ancien horaire d'un cours modifié ou retiré, pour ne pas réécrire les semaines passées."""
    slot_id = models.PositiveBigIntegerField(db_index=True)
    department = models.ForeignKey('academics.Department', on_delete=models.CASCADE, related_name='+')
    subject = models.ForeignKey('academics.Subject', on_delete=models.CASCADE, related_name='+')
    teacher = models.ForeignKey('teachers.Teacher', on_delete=models.SET_NULL, null=True, related_name='+')
    day_of_week = models.PositiveSmallIntegerField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    since = models.DateField()
    until = models.DateField()

    class Meta:
        indexes = [models.Index(fields=['department', 'until'], name='past_lesson_class_until')]


class LessonFollowUp(TimeStampedModel):
    """Décisions prises sur une séance non faite : motif, dispense, rattrapage. Aucune conséquence sur le salaire."""
    REASON = [('', 'Aucun motif'), ('pending', 'Motif à examiner'), ('accepted', 'Justifiée'), ('refused', 'Motif refusé')]
    MAKEUP = [('', 'Aucun rattrapage'), ('pending', 'Rattrapage à valider'), ('validated', 'Rattrapage validé'),
              ('refused', 'Rattrapage refusé')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    department = models.ForeignKey('academics.Department', on_delete=models.CASCADE, related_name='+')
    subject = models.ForeignKey('academics.Subject', on_delete=models.CASCADE, related_name='+')
    teacher = models.ForeignKey('teachers.Teacher', on_delete=models.SET_NULL, null=True, related_name='+')
    day = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    reason = models.CharField('Motif', max_length=250, blank=True)
    reason_status = models.CharField(max_length=8, choices=REASON, blank=True, default='')
    dispensed = models.BooleanField('Sans rattrapage', default=False)
    makeup_date = models.DateField('Date du rattrapage', null=True, blank=True)
    makeup_start = models.TimeField('Début', null=True, blank=True)
    makeup_end = models.TimeField('Fin', null=True, blank=True)
    makeup_status = models.CharField(max_length=9, choices=MAKEUP, blank=True, default='')
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True)
    history = models.JSONField(default=list)

    class Meta:
        ordering = ['-day', 'start_time']
        constraints = [
            models.UniqueConstraint(fields=['department', 'subject', 'day', 'start_time'], name='lesson_followup_once'),
            models.CheckConstraint(name='lesson_followup_makeup', check=Q(makeup_status__in=('', 'refused')) | Q(
                makeup_date__isnull=False, makeup_start__isnull=False, makeup_end__isnull=False, makeup_end__gt=F('makeup_start'))),
        ]
        indexes = [models.Index(fields=['institute', 'day'], name='lesson_followup_school_day'),
                   models.Index(fields=['institute', 'makeup_date'], name='lesson_followup_makeup_day')]

    def clean(self):
        if self.makeup_date and self.makeup_start and self.makeup_end:
            if self.makeup_end <= self.makeup_start:
                raise ValidationError('La fin du rattrapage doit suivre son début.')
            if (self.makeup_date, self.makeup_start) < (self.day, self.end_time):
                raise ValidationError('Le rattrapage doit avoir lieu après la séance manquée.')


PLACE = ('department_id', 'subject_id', 'teacher_id', 'day_of_week', 'start_time', 'end_time')


def in_force_since(slot, valid=None):
    """Premier jour où ce cours compte."""
    created = timezone.localdate(slot.created)
    return min(created, valid.valid_from) if valid and valid.valid_from and created <= valid.saved_on else created


def keep_past(old):
    last = PastLesson.objects.filter(slot_id=old.pk).order_by('-until').values_list('until', flat=True).first()
    until = timezone.localdate() - timedelta(days=1)
    since = last + timedelta(days=1) if last else in_force_since(
        old, LessonSettings.objects.filter(institute=old.department.institute_id).first())
    if since <= until:
        PastLesson.objects.create(slot_id=old.pk, since=since, until=until, **{name: getattr(old, name) for name in PLACE})


@receiver(pre_save, sender=TimetableSlot, dispatch_uid='lesson_history_save')
def _slot_changed(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        return
    old = TimetableSlot.objects.select_related('department').filter(pk=instance.pk).first()
    if old and any(getattr(old, name) != getattr(instance, name) for name in PLACE):
        keep_past(old)


@receiver(pre_delete, sender=TimetableSlot, dispatch_uid='lesson_history_delete')
def _slot_removed(sender, instance, origin=None, **kwargs):
    # Une classe ou une matière supprimée emporte ses cours : rien à garder dans ce cas.
    if not isinstance(origin, TimetableSlot) and getattr(origin, 'model', None) is not TimetableSlot:
        return
    old = TimetableSlot.objects.select_related('department').filter(pk=instance.pk).first()
    if old:
        keep_past(old)
