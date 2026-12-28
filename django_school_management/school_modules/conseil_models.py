"""Conseils de classe : seuils de l'école, procès-verbal et journal des signatures."""
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

SCORE = dict(max_digits=4, decimal_places=2, null=True, blank=True,
             validators=[MinValueValidator(0), MaxValueValidator(20)])


class CouncilSettings(models.Model):
    """Aucun seuil national de moyenne n'a été trouvé : vide tant que l'école ne l'a pas fixé."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE)
    tableau_honneur = models.DecimalField('Tableau d’honneur à partir de', **SCORE)
    encouragements = models.DecimalField('Encouragements à partir de', **SCORE)
    felicitations = models.DecimalField('Félicitations à partir de', **SCORE)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False)
    updated_at = models.DateTimeField(auto_now=True)


class ClassCouncil(models.Model):
    """Un procès-verbal par classe et par trimestre. Une fois signé, seule sa copie figée fait foi."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.PROTECT)
    department = models.ForeignKey('academics.Department', on_delete=models.PROTECT)
    section = models.CharField(max_length=10, blank=True, default='')
    term = models.PositiveSmallIntegerField(choices=[(1, '1er trimestre'), (2, '2e trimestre'), (3, '3e trimestre')])
    held_on = models.DateField('Date du conseil', null=True, blank=True)
    president = models.CharField('Président du conseil', max_length=150, blank=True)
    secretary = models.CharField('Secrétaire de séance', max_length=150, blank=True)
    present = models.TextField('Personnes présentes', max_length=3000, blank=True)
    absent = models.TextField('Personnes absentes ou excusées', max_length=2000, blank=True)
    observations = models.TextField('Observations sur la classe', max_length=5000, blank=True)
    decisions = models.TextField('Décisions du conseil', max_length=5000, blank=True)
    pupils = models.JSONField(default=dict, editable=False)  # {élève: {distinction, note}}
    minutes = models.JSONField(null=True, editable=False)  # copie figée à la signature
    signed_at = models.DateTimeField(null=True, editable=False)
    signed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False,
                                  related_name='signed_councils')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False,
                                   related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['department__name', 'section', 'term']
        constraints = [models.UniqueConstraint(
            fields=['institute', 'ac_session', 'department', 'section', 'term'], name='one_council_per_class_term')]


class CouncilEvent(models.Model):
    """Trace conservée même si le compte du signataire est supprimé."""
    council = models.ForeignKey(ClassCouncil, on_delete=models.CASCADE, related_name='events')
    action = models.CharField(max_length=10, choices=[('signed', 'Signé et verrouillé'), ('reopened', 'Rouvert')])
    author = models.CharField(max_length=200)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    reason = models.CharField(max_length=300, blank=True)
    minutes = models.JSONField(null=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['pk']
