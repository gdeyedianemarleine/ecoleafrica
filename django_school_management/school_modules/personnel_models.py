from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from model_utils.models import TimeStampedModel


class StaffDay(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    date = models.DateField()
    status = models.CharField(max_length=10, choices=[
        ('present', 'Présent'), ('absent', 'Absent'), ('leave', 'Congé'),
    ], default='present')
    arrival_time = models.TimeField(null=True, blank=True)
    departure_time = models.TimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    source = models.CharField(max_length=10, default='Manuel')
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')

    class Meta:
        unique_together = ('institute', 'date', 'user')

    @property
    def duration(self):
        if self.arrival_time and self.departure_time:
            start, end = self.arrival_time, self.departure_time
            hours, minutes = divmod((end.hour - start.hour) * 60 + end.minute - start.minute, 60)
            return f'{hours} h {minutes:02}'
        return '—'


class ZKTimeConfig(TimeStampedModel):
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE)
    name = models.CharField('Nom de la pointeuse', max_length=80)
    delimiter = models.CharField('Séparateur', max_length=5, choices=[
        ('semi', 'Point-virgule'), ('comma', 'Virgule'), ('tab', 'Tabulation'),
    ], default='semi')
    date_format = models.CharField('Format de date', max_length=12, choices=[
        ('%Y-%m-%d', 'AAAA-MM-JJ'), ('%d/%m/%Y', 'JJ/MM/AAAA'),
    ], default='%Y-%m-%d')
    badge_column = models.CharField('Colonne matricule', max_length=50, default='PIN')
    time_column = models.CharField('Colonne horodatage', max_length=50, default='DateTime')
    enabled = models.BooleanField('Autoriser les imports', default=True)


class ClockBadge(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    badge = models.CharField('Matricule ZKTime', max_length=32, validators=[
        RegexValidator(r'^[a-zA-Z0-9_-]+$', 'Lettres, chiffres, tirets ou tirets bas uniquement.'),
    ])

    class Meta:
        unique_together = [('institute', 'badge'), ('institute', 'user')]


class Payslip(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    employee_name = models.CharField(max_length=310)
    month = models.DateField()
    base = models.DecimalField('Salaire de base', max_digits=10, decimal_places=0, validators=[MinValueValidator(1)])
    bonus = models.DecimalField('Primes', max_digits=10, decimal_places=0, default=0, validators=[MinValueValidator(0)])
    deductions = models.DecimalField('Retenues', max_digits=10, decimal_places=0, default=0, validators=[MinValueValidator(0)])
    note = models.CharField('Détail des ajustements', max_length=250, blank=True)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    approved_at = models.DateTimeField(null=True)
    expense = models.OneToOneField('school_modules.SchoolExpense', on_delete=models.PROTECT, null=True)
    reference = models.CharField(max_length=80, blank=True)

    class Meta:
        unique_together = ('institute', 'month', 'user')

    @property
    def gross(self):
        return self.base + self.bonus

    @property
    def net(self):
        return self.gross - self.deductions

    @property
    def status(self):
        if self.expense_id:
            return 'Payé'
        return 'Validé' if self.approved_at else 'Brouillon'
