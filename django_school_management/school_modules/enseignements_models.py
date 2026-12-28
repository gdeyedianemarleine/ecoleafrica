"""Volumes horaires saisis par l'école : par niveau et matière, et service dû par professeur."""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from model_utils.models import TimeStampedModel


class WeeklyHours(TimeStampedModel):
    """Heures par semaine d'une matière à un niveau. Sans ligne, l'écart n'est pas calculé."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    level = models.CharField(max_length=40)
    subject = models.ForeignKey('academics.Subject', on_delete=models.CASCADE, related_name='+')
    hours = models.DecimalField(max_digits=4, decimal_places=2,
                                validators=[MinValueValidator(Decimal('0.25')), MaxValueValidator(40)])
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'level', 'subject'], name='unique_weekly_hours')]


class TeacherService(TimeStampedModel):
    """Heures par semaine prévues au contrat du professeur."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    teacher = models.OneToOneField('teachers.Teacher', on_delete=models.CASCADE, related_name='service_du')
    hours = models.DecimalField(max_digits=4, decimal_places=2,
                                validators=[MinValueValidator(Decimal('0.25')), MaxValueValidator(60)])
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
