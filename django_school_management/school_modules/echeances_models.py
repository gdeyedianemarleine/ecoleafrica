"""Échéances officielles saisies par l'école d'après les circulaires qu'elle a reçues. Aucune date préremplie."""
from django.conf import settings
from django.db import models
from model_utils.models import TimeStampedModel

AUTHOR = dict(to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name='+')


class OfficialDeadline(TimeStampedModel):
    KINDS = [('moyennes', 'Remontée des moyennes'), ('examens', 'Inscriptions aux examens'),
             ('rentree', 'Fiche de rentrée et statistiques'), ('subvention', 'Subvention des affectés'),
             ('autre', 'Autre démarche')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, editable=False)
    title = models.CharField('Intitulé', max_length=150)
    kind = models.CharField('Démarche', max_length=10, choices=KINDS)
    due_on = models.DateField('Date limite')
    reference = models.CharField('Référence de la circulaire', max_length=200, blank=True,
                                 help_text='Numéro et date du texte reçu.')
    remind_days = models.PositiveSmallIntegerField('Prévenir combien de jours avant', default=7)
    note = models.CharField('Observation', max_length=250, blank=True)
    done_on = models.DateField(null=True, editable=False)
    done_by = models.ForeignKey(**AUTHOR)
    created_by = models.ForeignKey(**AUTHOR)

    class Meta:
        ordering = ['due_on', 'pk']
        indexes = [models.Index(fields=['institute', 'due_on'], name='deadline_school_due')]

    def __str__(self):
        return self.title
