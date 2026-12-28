"""Subvention de l'État pour les élèves affectés. Aucun lien avec les factures ni les versements des familles."""
from decimal import Decimal
from fractions import Fraction

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from model_utils.models import TimeStampedModel

SCHOOL = dict(to='institute.InstituteProfile', on_delete=models.CASCADE, editable=False)
AUTHOR = dict(to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name='+')
YEAR = dict(to='academics.AcademicSession', on_delete=models.PROTECT, related_name='+', verbose_name='Année scolaire')
FCFA = dict(max_digits=12, decimal_places=0, validators=[MinValueValidator(1)])


class SubsidyRate(TimeStampedModel):
    """Montant annuel par élève saisi par l'école, avec le texte qui le fixe. Jamais prérempli."""
    institute = models.ForeignKey(**SCHOOL)
    ac_session = models.ForeignKey(**YEAR)
    level = models.CharField('Niveau', max_length=60)
    amount = models.DecimalField('Montant annuel par élève (FCFA)', **FCFA)
    reference = models.CharField('Référence officielle', max_length=200)
    updated_by = models.ForeignKey(**AUTHOR)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'ac_session', 'level'], name='unique_subsidy_rate')]


class SubsidyStatement(TimeStampedModel):
    """État d'une période : nominatif, ou report global d'une année antérieure."""
    SHARES = [('1/1', 'Année entière'), ('1/2', 'Une moitié'), ('1/3', 'Un tiers'), ('2/3', 'Deux tiers'),
              ('1/4', 'Un quart'), ('3/4', 'Trois quarts')]
    STATUSES = [('draft', 'En préparation'), ('closed', 'Arrêté'), ('cancelled', 'Annulé')]
    institute = models.ForeignKey(**SCHOOL)
    ac_session = models.ForeignKey(**YEAR)
    label = models.CharField('Période', max_length=80, help_text='Par exemple : 1er versement.')
    reference_date = models.DateField('Élèves présents au')
    share = models.CharField('Part du montant annuel', max_length=3, choices=SHARES, blank=True)
    carried = models.DecimalField('Montant attendu (FCFA)', null=True, blank=True, **FCFA)
    note = models.CharField('Observation ou motif de l’écart', max_length=250, blank=True)
    status = models.CharField('État', max_length=9, choices=STATUSES, default='draft', editable=False)
    created_by = models.ForeignKey(**AUTHOR)
    closed_by = models.ForeignKey(**AUTHOR)
    closed_at = models.DateTimeField(null=True, editable=False)
    cancelled_by = models.ForeignKey(**AUTHOR)
    cancelled_at = models.DateTimeField(null=True, editable=False)
    cancel_reason = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        ordering = ['-ac_session__year', '-reference_date', '-pk']
        constraints = [models.UniqueConstraint(
            fields=['institute', 'ac_session', 'label'], condition=~Q(status='cancelled'), name='unique_subsidy_period')]

    def __str__(self):
        return f'{self.label} · {self.ac_session}'

    @property
    def nominative(self):
        return self.carried is None

    @property
    def fraction(self):
        return Fraction(self.share)

    def due(self, yearly):
        """Montant de la période pour un élève, arrondi au franc."""
        part = self.fraction
        return (Decimal(yearly) * part.numerator / part.denominator).quantize(Decimal(1), rounding='ROUND_HALF_UP')


class SubsidyLine(models.Model):
    """Élève d'un état. Identité et classe restent celles du jour où l'état a été préparé."""
    statement = models.ForeignKey(SubsidyStatement, on_delete=models.CASCADE, related_name='lines')
    student = models.ForeignKey('students.Student', on_delete=models.SET_NULL, null=True, related_name='+')
    matricule = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=200)
    birth_date = models.DateField(null=True)
    classroom = models.CharField(max_length=120)
    level = models.CharField(max_length=60)
    amount = models.DecimalField(max_digits=12, decimal_places=0, null=True)  # fixé quand l'état est arrêté
    flag = models.CharField(max_length=250, blank=True)
    excluded = models.BooleanField(default=False)
    reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['classroom', 'name', 'pk']
        constraints = [models.UniqueConstraint(fields=['statement', 'student'], name='unique_subsidy_student')]


class SubsidyMovement(TimeStampedModel):
    """Mandat émis par l'État ou versement reçu. Une erreur s'annule avec un motif, sans disparaître."""
    KINDS = [('mandate', 'Mandat émis'), ('payment', 'Versement reçu')]
    statement = models.ForeignKey(SubsidyStatement, on_delete=models.PROTECT, related_name='movements', editable=False)
    kind = models.CharField('Opération', max_length=8, choices=KINDS)
    date = models.DateField('Date')
    amount = models.DecimalField('Montant (FCFA)', **FCFA)
    reference = models.CharField('Référence', max_length=100, help_text='Numéro du mandat ou de l’avis de crédit.')
    account = models.CharField('Compte crédité', max_length=100, blank=True)
    recorded_by = models.ForeignKey(**AUTHOR)
    cancelled_by = models.ForeignKey(**AUTHOR)
    cancelled_at = models.DateTimeField(null=True, editable=False)
    cancel_reason = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        ordering = ['-date', '-pk']
        constraints = [models.UniqueConstraint(
            fields=['statement', 'kind', 'reference'], condition=Q(cancelled_at=None), name='unique_subsidy_movement')]
