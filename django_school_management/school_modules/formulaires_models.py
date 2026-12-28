"""Suivi local des démarches officielles d'un élève. Rien n'est transmis à la DESPS."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class DemarcheOfficielle(models.Model):
    class Type(models.TextChoices):
        IMMATRICULATION = 'immatriculation', 'Demande d’immatriculation'
        RENONCEMENT = 'renoncement', 'Renoncement au statut affecté (RAF)'
        SECONDE = 'seconde', 'Inscription en 2nde non orienté (2NO)'
        TRANSFERT = 'transfert', 'Transfert'

    class Statut(models.TextChoices):
        CONSTITUE = 'constitue', 'Dossier constitué'
        DEPOSE = 'depose', 'Déposé'
        VALIDE = 'valide', 'Validé'
        REJETE = 'rejete', 'Rejeté'

    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='demarches')
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='demarches')
    type = models.CharField('Démarche', max_length=20, choices=Type.choices)
    date = models.DateField('Date', default=timezone.localdate)
    numero = models.CharField('Numéro de demande AGFNE', max_length=30, blank=True)
    statut = models.CharField('Statut', max_length=12, choices=Statut.choices, default=Statut.CONSTITUE)
    matricule = models.CharField('Matricule obtenu', max_length=20, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', '-pk']
