"""Compositions du primaire, bilans du préscolaire et dossiers du CEPE."""
from django.conf import settings
from django.db import models
from model_utils.models import TimeStampedModel

PASSAGE = 0
PERIODS = [(9, 'Septembre'), (10, 'Octobre'), (11, 'Novembre'), (12, 'Décembre'), (1, 'Janvier'), (2, 'Février'),
           (3, 'Mars'), (4, 'Avril'), (5, 'Mai'), (6, 'Juin'), (7, 'Juillet'), (PASSAGE, 'Composition de passage')]


class PrimarySubject(TimeStampedModel):
    """Matière (ou domaine du préscolaire) suivie par l'école à un niveau. Barème vide : matière non notée."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    level = models.CharField(max_length=3)
    domain = models.CharField(max_length=60, blank=True)
    name = models.CharField(max_length=80)
    scale = models.PositiveSmallIntegerField(null=True, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['position', 'pk']
        constraints = [models.UniqueConstraint(fields=['institute', 'level', 'name'], name='unique_primary_subject')]


class Composition(TimeStampedModel):
    """Composition d'une classe : une par mois, plus la composition de passage. Bilan au préscolaire."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.CASCADE, related_name='+')
    department = models.ForeignKey('academics.Department', on_delete=models.CASCADE, related_name='compositions')
    class_index = models.CharField(max_length=10, blank=True, default='')
    level = models.CharField(max_length=3)
    period = models.PositiveSmallIntegerField(choices=PERIODS)
    held_on = models.DateField()
    published_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['held_on', 'pk']
        constraints = [models.UniqueConstraint(fields=['ac_session', 'department', 'class_index', 'period'],
                                               name='unique_class_composition')]

    @property
    def preschool(self):
        return self.level in ('PS', 'MS', 'GS')

    @property
    def title(self):
        if self.preschool:
            return f'Bilan · {self.get_period_display()}'
        return self.get_period_display() if self.period == PASSAGE else f'Composition · {self.get_period_display()}'


class CompositionSubject(models.Model):
    """Matière et barème figés à la création : un changement de réglage ne modifie pas les résultats passés."""
    composition = models.ForeignKey(Composition, on_delete=models.CASCADE, related_name='subjects')
    domain = models.CharField(max_length=60, blank=True)
    name = models.CharField(max_length=80)
    scale = models.PositiveSmallIntegerField(null=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['position', 'pk']


class CompositionMark(TimeStampedModel):
    """Note d'un élève. Note vide au primaire : élève dispensé. Au préscolaire : appréciation seule."""
    subject = models.ForeignKey(CompositionSubject, on_delete=models.CASCADE, related_name='marks')
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='composition_marks')
    score = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    comment = models.CharField(max_length=300, blank=True, default='')
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['subject', 'student'], name='unique_composition_mark'),
            models.CheckConstraint(check=models.Q(score=None) | models.Q(score__gte=0), name='composition_mark_positive'),
        ]


class CepeFile(TimeStampedModel):
    """Pièces papier reçues pour la candidature au CEPE. Le matricule reste sur la fiche de l'élève."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='cepe_files')
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.CASCADE, related_name='+')
    birth_certificate = models.BooleanField(default=False)
    photo = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True, default='')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['student', 'ac_session'], name='unique_cepe_file')]
