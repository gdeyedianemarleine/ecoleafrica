"""Informations demandées par les fichiers École Média et absentes des autres fiches."""
from django.db import models
from model_utils.models import TimeStampedModel


class ExchangeSettings(TimeStampedModel):
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE,
                                     related_name='exchange_settings')
    drenet_code = models.CharField('Code de la DRENET', max_length=20, blank=True)
    # Le guide École Média compte 1 pour une interrogation et 2 pour un devoir. L'école garde ses parts égales
    # tant qu'elle n'a pas choisi cette règle.
    homework_weight = models.PositiveSmallIntegerField('Coefficient du devoir', default=1, choices=[
        (1, '1 · toutes les évaluations comptent à parts égales'),
        (2, '2 · un devoir compte comme deux interrogations'),
    ])

    @classmethod
    def for_school(cls, school):
        return cls.objects.filter(institute=school).first() or cls(institute=school)


class StaffPost(TimeStampedModel):
    staff = models.OneToOneField('payroll.StaffFile', on_delete=models.CASCADE, related_name='post')
    cycle = models.CharField('Professeur de lycée ou collège', max_length=1, blank=True,
                             choices=[('L', 'Lycée'), ('C', 'Collège')])
    arrived_on = models.DateField('Date d’arrivée au poste', null=True, blank=True)
