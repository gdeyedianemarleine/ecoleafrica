"""Seuils de l'assistant « À traiter ». Sans fiche enregistrée, les valeurs ci-dessous s'appliquent."""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class AssistantSettings(models.Model):
    """Réglages de l'application, sans valeur officielle, sauf les deux délais repris du guide École Média 2018."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    moyenne = models.DecimalField(
        'Suivre un élève dont la moyenne est inférieure à (sur 20)', max_digits=4, decimal_places=2, default=10,
        validators=[MinValueValidator(0), MaxValueValidator(20)])
    baisse = models.DecimalField(
        'ou dont la moyenne a baissé d’au moins (points)', max_digits=4, decimal_places=2, default=2,
        validators=[MinValueValidator(Decimal('0.01')), MaxValueValidator(20)])
    # Primaire : 5 sur 10 est la moyenne de passage de la circulaire n°3027/MENAET/DPFC du 11/09/2026.
    moyenne_primaire = models.DecimalField(
        'Au primaire, suivre un élève dont la moyenne est inférieure à (sur 10)', max_digits=4, decimal_places=2,
        default=5, validators=[MinValueValidator(0), MaxValueValidator(10)])
    baisse_primaire = models.DecimalField(
        'ou dont la moyenne a baissé d’une composition à l’autre d’au moins (points)', max_digits=4, decimal_places=2,
        default=1, validators=[MinValueValidator(Decimal('0.01')), MaxValueValidator(10)])
    heures_absence = models.PositiveSmallIntegerField(
        'ou dont les relevés mensuels du trimestre atteignent (heures d’absence)', default=10,
        validators=[MinValueValidator(1), MaxValueValidator(744)])
    jours_absence = models.PositiveSmallIntegerField(
        'ou absent à l’appel sans justification pendant (jours du trimestre)', default=5,
        validators=[MinValueValidator(1), MaxValueValidator(100)])
    preavis_notes = models.PositiveSmallIntegerField(
        'Signaler les moyennes manquantes avant la date limite (jours)', default=14,
        validators=[MaxValueValidator(100)])
    # Guide École Média, étape 8 : alerte quinze jours après un devoir sans note.
    delai_notes = models.PositiveSmallIntegerField(
        'Signaler un devoir sans note après (jours)', default=15,
        validators=[MinValueValidator(1), MaxValueValidator(100)])
    # Guide École Média, étape 9 : trente jours. Ici un simple rappel, jamais une clôture automatique.
    rappel_cloture = models.PositiveSmallIntegerField(
        'Rappeler la clôture d’un trimestre terminé depuis (jours)', default=30,
        validators=[MinValueValidator(1), MaxValueValidator(100)])
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False,
                                   related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def for_school(cls, school):
        return cls.objects.filter(institute=school).first() or cls(institute=school)
