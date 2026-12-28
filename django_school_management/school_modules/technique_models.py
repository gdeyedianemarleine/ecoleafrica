"""Filières techniques et professionnelles et stages en entreprise, propres à chaque école."""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from model_utils.models import TimeStampedModel

from .niveaux import BAC, DIPLOMAS, GRADES, MAX_YEARS


class Filiere(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='filieres')
    nom = models.CharField('Nom de la filière', max_length=100)
    diplome = models.CharField('Diplôme préparé', max_length=5, choices=DIPLOMAS)
    sigle = models.CharField('Série ou nom court', max_length=20,
                             help_text='Repris dans le nom des classes : F2, Couture, Froid.')
    serie_2nde = models.CharField('Série de seconde qui y conduit', max_length=5, blank=True,
                                  help_text='Seulement si elle diffère : AB, T1, T2 ou T3.')
    annees = models.PositiveSmallIntegerField(
        'Nombre d’années', validators=[MinValueValidator(1), MaxValueValidator(MAX_YEARS)])
    seuil = models.DecimalField(
        'Moyenne de passage sur 20', max_digits=4, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal(0)), MaxValueValidator(Decimal(20))],
        help_text='Laissez vide si le conseil décide au cas par cas.')
    # Aucun texte lu ne fixe les stages : vide tant que l'école ne les a pas choisis.
    stages_attendus = models.JSONField('Années avec un stage en entreprise', default=list, blank=True)
    active = models.BooleanField('Proposée à l’inscription', default=True)

    class Meta:
        ordering = ['diplome', 'sigle']
        constraints = [models.UniqueConstraint(fields=['institute', 'diplome', 'sigle', 'serie_2nde'],
                                               name='unique_school_track')]

    @property
    def levels(self):
        if self.diplome == BAC:
            return [f'{grade} {self.serie_2nde or self.sigle}' if n == 0 else f'{grade} {self.sigle}'
                    for n, grade in enumerate(GRADES)]
        return [f'{self.diplome} {year} {self.sigle}' for year in range(1, self.annees + 1)]

    def __str__(self):
        return f'{self.get_diplome_display()} · {self.nom}'


class MatiereFiliere(models.Model):
    TYPES = [('generale', 'Générale'), ('professionnelle', 'Professionnelle'), ('atelier', 'Atelier ou pratique')]

    filiere = models.ForeignKey(Filiere, on_delete=models.CASCADE, related_name='matieres')
    subject = models.ForeignKey('academics.Subject', on_delete=models.CASCADE, related_name='+')
    type = models.CharField('Type', max_length=15, choices=TYPES)

    class Meta:
        ordering = ['type', 'subject__name']
        constraints = [models.UniqueConstraint(fields=['filiere', 'subject'], name='unique_track_subject')]


class Stage(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='stages')
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='stages')
    # Classe et année figées : elles restent exactes après un passage.
    classe = models.CharField(max_length=80, editable=False)
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.PROTECT, related_name='+')
    entreprise = models.CharField('Entreprise', max_length=150)
    adresse = models.CharField('Adresse de l’entreprise', max_length=200, blank=True)
    tuteur = models.CharField('Tuteur en entreprise', max_length=120)
    contact = models.CharField('Contact du tuteur', max_length=30, blank=True)
    debut = models.DateField('Début')
    fin = models.DateField('Fin')
    convention = models.CharField('Référence de la convention', max_length=80, blank=True)
    convention_date = models.DateField('Convention signée le', null=True, blank=True)
    note = models.DecimalField('Note sur 20', max_digits=4, decimal_places=2, null=True, blank=True,
                               validators=[MinValueValidator(Decimal(0)), MaxValueValidator(Decimal(20))])
    appreciation = models.TextField('Appréciation', max_length=600, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-debut', 'pk']
        constraints = [models.CheckConstraint(check=models.Q(fin__gte=models.F('debut')), name='internship_dates')]
