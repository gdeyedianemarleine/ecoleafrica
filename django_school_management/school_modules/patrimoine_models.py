"""Bâtiments, salles, équipements et plages horaires propres à chaque école."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q

SCHOOL = dict(to='institute.InstituteProfile', on_delete=models.CASCADE, editable=False)


def room_key(room):
    """Forme comparable d'un nom de salle : c'est aussi le lien avec la salle saisie dans un cours."""
    return ' '.join(room.split()).casefold()


class Condition(models.TextChoices):
    NEW = 'neuf', 'Neuf'
    GOOD = 'bon', 'Bon'
    REPAIR = 'a_reparer', 'À réparer'
    OUT = 'hors_service', 'Hors service'


class NamedPlace(models.Model):
    name = models.CharField('Nom', max_length=50)
    key = models.CharField(max_length=50, editable=False)
    condition = models.CharField('État', max_length=12, choices=Condition.choices, default=Condition.GOOD)
    note = models.CharField('Observation', max_length=200, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.name

    def clean(self):
        self.name = ' '.join(self.name.split())
        self.key = room_key(self.name)[:50]
        if self.key and type(self).objects.filter(institute=self.institute, key=self.key).exclude(pk=self.pk).exists():
            raise ValidationError({'name': f'« {self.name} » existe déjà.'})

    def save(self, *args, **kwargs):
        self.key = room_key(self.name)[:50]
        super().save(*args, **kwargs)


class Building(NamedPlace):
    institute = models.ForeignKey(related_name='buildings', **SCHOOL)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['institute', 'key'], name='unique_school_building')]


class Room(NamedPlace):
    class Kind(models.TextChoices):
        CLASSROOM = 'classe', 'Salle de classe'
        LAB = 'laboratoire', 'Laboratoire'
        WORKSHOP = 'atelier', 'Atelier'
        COMPUTER = 'informatique', 'Salle informatique'
        SPORT = 'sport', 'Terrain ou salle de sport'
        HALL = 'polyvalente', 'Salle polyvalente'
        LIBRARY = 'bibliotheque', 'Bibliothèque ou CDI'
        STAFF = 'professeurs', 'Salle des professeurs'
        OFFICE = 'bureau', 'Bureau'
        STORE = 'magasin', 'Magasin ou réserve'
        OTHER = 'autre', 'Autre'

    # Locaux proposés d'office pour un cours. Les autres restent utilisables en saisie libre.
    TEACHING = (Kind.CLASSROOM, Kind.LAB, Kind.WORKSHOP, Kind.COMPUTER, Kind.SPORT, Kind.HALL, Kind.LIBRARY)

    institute = models.ForeignKey(related_name='rooms', **SCHOOL)
    building = models.ForeignKey(
        Building, verbose_name='Bâtiment', null=True, blank=True, on_delete=models.RESTRICT, related_name='rooms')
    kind = models.CharField('Type', max_length=14, choices=Kind.choices, default=Kind.CLASSROOM)
    capacity = models.PositiveSmallIntegerField(
        'Capacité (places)', null=True, blank=True, validators=[MinValueValidator(1)])

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['institute', 'key'], name='unique_school_room')]


class Asset(models.Model):
    """Ligne d'inventaire. Une réforme est datée et motivée, la ligne n'est jamais supprimée."""
    institute = models.ForeignKey(related_name='assets', **SCHOOL)
    name = models.CharField('Désignation', max_length=120)
    quantity = models.PositiveIntegerField('Quantité', default=1, validators=[MinValueValidator(1)])
    condition = models.CharField('État', max_length=12, choices=Condition.choices, default=Condition.GOOD)
    acquired_on = models.DateField('Date d’acquisition', null=True, blank=True)
    unit_value = models.PositiveBigIntegerField('Valeur unitaire (FCFA)', null=True, blank=True)
    room = models.ForeignKey(
        Room, verbose_name='Salle', null=True, blank=True, on_delete=models.RESTRICT, related_name='assets')
    note = models.CharField('Observation', max_length=200, blank=True)
    retired_on = models.DateField('Date de réforme', null=True, editable=False)
    retired_reason = models.CharField('Motif de réforme', max_length=200, blank=True, editable=False)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, editable=False, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['name', 'pk']
        indexes = [models.Index(fields=['institute', 'retired_on'], name='asset_school_retired')]

    def __str__(self):
        return self.name

    @property
    def total_value(self):
        return None if self.unit_value is None else self.unit_value * self.quantity


class TimetablePeriod(models.Model):
    """Plage horaire de l'école, valable du lundi au samedi."""
    class Kind(models.TextChoices):
        LESSON = 'cours', 'Cours'
        AFTERNOON = 'apres_midi', 'Cours de l’après-midi'
        BREAK = 'recreation', 'Récréation'
        NOON = 'pause', 'Pause de midi'

    institute = models.ForeignKey(related_name='timetable_periods', **SCHOOL)
    label = models.CharField('Nom', max_length=40)
    kind = models.CharField('Type', max_length=10, choices=Kind.choices, default=Kind.LESSON)
    start_time = models.TimeField('Début')
    end_time = models.TimeField('Fin')

    class Meta:
        ordering = ['start_time']
        constraints = [
            models.CheckConstraint(check=Q(start_time__lt=F('end_time')), name='timetable_period_window'),
        ]

    def __str__(self):
        return self.label

    @property
    def teaching(self):
        return self.kind in (self.Kind.LESSON, self.Kind.AFTERNOON)

    def clean(self):
        if not (self.start_time and self.end_time):
            return
        if self.start_time >= self.end_time:
            raise ValidationError('La fin de la plage doit suivre son début.')
        other = TimetablePeriod.objects.filter(
            institute=self.institute, start_time__lt=self.end_time, end_time__gt=self.start_time,
        ).exclude(pk=self.pk).first()
        if other:
            raise ValidationError(
                f'Cette plage chevauche « {other.label} » ({other.start_time:%H:%M} – {other.end_time:%H:%M}).')
