"""Contraintes hebdomadaires pour la planification des cours."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .models import TimetableSlot
from .teaching_rules import TeachingQuerySet, TeachingWrite


class TeacherUnavailability(TeachingWrite, models.Model):
    objects = TeachingQuerySet.as_manager()

    teacher = models.ForeignKey(
        'teachers.Teacher', on_delete=models.CASCADE, related_name='unavailabilities',
    )
    day_of_week = models.PositiveSmallIntegerField(choices=TimetableSlot.DAY_CHOICES)
    start_time = models.TimeField()
    end_time = models.TimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, editable=False, on_delete=models.SET_NULL,
    )

    class Meta:
        ordering = ['day_of_week', 'start_time', 'pk']
        constraints = [
            models.CheckConstraint(
                check=models.Q(day_of_week__range=(1, 6), start_time__lt=models.F('end_time')),
                name='teacher_unavailability_valid_window',
            ),
        ]
        indexes = [models.Index(fields=['teacher', 'day_of_week'], name='teacher_unavailable_day')]

    def clean(self):
        super().clean()
        if not (self.teacher_id and self.day_of_week and self.start_time and self.end_time):
            return
        if self.start_time >= self.end_time:
            raise ValidationError("La fin de l’indisponibilité doit suivre l’heure de début.")
        overlap = {
            'teacher_id': self.teacher_id, 'day_of_week': self.day_of_week,
            'start_time__lt': self.end_time, 'end_time__gt': self.start_time,
        }
        if TeacherUnavailability.objects.filter(**overlap).exclude(pk=self.pk).exists():
            raise ValidationError("Une indisponibilité existe déjà sur cette plage.")
        if TimetableSlot.objects.filter(**overlap, department__institute=self.teacher.institute).exists():
            raise ValidationError("Un cours est déjà prévu sur cette plage. Déplacez-le avant de bloquer l’horaire.")
