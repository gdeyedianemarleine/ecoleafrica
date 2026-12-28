"""Cartes d'accès, pointeuses et passages des élèves et du personnel, propres à chaque école."""
import secrets

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q
from model_utils.models import TimeStampedModel

HOLDERS = ('student', 'user', 'teacher', 'staff_file')


def one_holder(required=True):
    """Un titulaire au plus, exactement un si `required`."""
    options = [Q(**{f'{name}__isnull': name != chosen for name in HOLDERS}) for chosen in HOLDERS]
    if not required:
        options.append(Q(**{f'{name}__isnull': True for name in HOLDERS}))
    result = options[0]
    for option in options[1:]:
        result |= option
    return result


class Holder(models.Model):
    """Titulaire : un élève, un compte de l'école, une fiche enseignant ou une fiche du personnel."""
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    teacher = models.ForeignKey('teachers.Teacher', on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    staff_file = models.ForeignKey('payroll.StaffFile', on_delete=models.CASCADE, null=True, blank=True, related_name='+')

    class Meta:
        abstract = True

    @property
    def holder(self):
        return self.student or self.user or self.teacher or self.staff_file


def card_token():
    return secrets.token_urlsafe(24)


class AccessCard(Holder, TimeStampedModel):
    """Carte remise à une personne. Une carte perdue ou remplacée reste dans l'historique et n'ouvre plus rien."""
    STATUSES = [('active', 'Active'), ('lost', 'Perdue'), ('revoked', 'Annulée')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    number = models.CharField('Numéro de carte', max_length=30)
    pin = models.CharField('Code sur la pointeuse', max_length=9, validators=[
        RegexValidator(r'^[1-9]\d{0,8}$', 'De 1 à 9 chiffres, sans zéro initial.')])
    token = models.CharField(max_length=64, unique=True, default=card_token, editable=False)
    rfid = models.CharField('Numéro de puce', max_length=32, blank=True)
    status = models.CharField('État', max_length=8, choices=STATUSES, default='active')
    valid_from = models.DateField('Valable du', null=True, blank=True)
    valid_until = models.DateField('Valable jusqu’au', null=True, blank=True)
    printed_at = models.DateTimeField(null=True, blank=True, editable=False)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+',
                                  editable=False)
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    closed_reason = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        ordering = ['-created']
        constraints = [
            models.UniqueConstraint(fields=['institute', 'number'], name='access_card_number'),
            models.UniqueConstraint(fields=['institute', 'pin'], condition=Q(status='active'), name='access_card_pin'),
            models.UniqueConstraint(fields=['institute', 'rfid'], condition=Q(status='active') & ~Q(rfid=''),
                                    name='access_card_rfid'),
            models.CheckConstraint(check=one_holder(), name='access_card_holder'),
            *(models.UniqueConstraint(fields=['institute', name], condition=Q(status='active'),
                                      name=f'access_card_{name}') for name in HOLDERS),
        ]


class ClockDevice(TimeStampedModel):
    """Pointeuse autorisée par l'école. Aucune empreinte ni aucun visage n'est reçu ni conservé."""
    MODES = [('push', 'Envoi direct par la pointeuse (ADMS)'), ('bridge', 'Relais installé sur un ordinateur de l’école')]
    DIRECTIONS = [('auto', 'Entrée puis sortie, automatiquement'), ('in', 'Entrées seulement'), ('out', 'Sorties seulement')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    name = models.CharField('Nom', max_length=80)
    serial = models.CharField('Numéro de série', max_length=40, unique=True)
    mode = models.CharField('Connexion', max_length=8, choices=MODES, default='push')
    direction = models.CharField('Sens', max_length=4, choices=DIRECTIONS, default='auto')
    location = models.CharField('Emplacement', max_length=80, blank=True)
    key_hash = models.CharField(max_length=128, blank=True, editable=False)
    enabled = models.BooleanField('Autorisée', default=True)
    last_seen = models.DateTimeField(null=True, blank=True, editable=False)
    last_stamp = models.CharField(max_length=40, blank=True, editable=False)
    details = models.JSONField(default=dict, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+',
                                   editable=False)

    class Meta:
        ordering = ['name', 'pk']


class Passage(Holder):
    """Passage tel que reçu. Un code inconnu est gardé sans titulaire, à rattacher par l'école."""
    METHODS = [('finger', 'Empreinte'), ('face', 'Visage'), ('card', 'Carte'), ('qr', 'Code QR'), ('pin', 'Code'),
               ('manual', 'Saisie manuelle'), ('other', 'Autre')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    device = models.ForeignKey(ClockDevice, on_delete=models.SET_NULL, null=True, blank=True, related_name='passages')
    card = models.ForeignKey(AccessCard, on_delete=models.SET_NULL, null=True, blank=True, related_name='passages')
    pin = models.CharField(max_length=32, blank=True)
    at = models.DateTimeField(db_index=True)
    direction = models.CharField(max_length=3, choices=[('in', 'Entrée'), ('out', 'Sortie')], blank=True)
    method = models.CharField(max_length=6, choices=METHODS, default='other')
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    received_at = models.DateTimeField(auto_now_add=True)
    # Motif : carte fermée ou expirée, personne sortie. Le passage est gardé, à vérifier, sans compter comme présence.
    refused = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['-at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['device', 'pin', 'at'], name='clock_passage_once'),
            models.CheckConstraint(check=one_holder(required=False), name='clock_passage_holder'),
        ]
        indexes = [models.Index(fields=['institute', 'at'], name='clock_passage_day')]


WEEKDAYS = [(1, 'Lundi'), (2, 'Mardi'), (3, 'Mercredi'), (4, 'Jeudi'), (5, 'Vendredi'), (6, 'Samedi'), (7, 'Dimanche')]


def school_week():
    return [1, 2, 3, 4, 5]


class PresenceSettings(TimeStampedModel):
    """Horaires de l'école. Sans heure saisie, aucun retard n'est calculé."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE)
    student_start = models.TimeField('Arrivée des élèves', null=True, blank=True)
    student_end = models.TimeField('Départ des élèves', null=True, blank=True)
    student_days = models.JSONField('Jours de cours', default=school_week, blank=True)
    staff_start = models.TimeField('Arrivée du personnel', null=True, blank=True)
    staff_end = models.TimeField('Départ du personnel', null=True, blank=True)
    tolerance = models.PositiveSmallIntegerField('Tolérance (minutes)', default=0)
    repeat_minutes = models.PositiveSmallIntegerField('Ignorer un second passage avant (minutes)', default=2)
    mark_students = models.BooleanField('Remplir l’appel des élèves avec les passages', default=False)
    notify_parents = models.BooleanField('Préparer un message aux parents en cas de retard ou d’absence', default=False)


class ClassHours(models.Model):
    """Horaire propre à une classe, un jour de la semaine. Dès qu'une classe en a un, elle n'a cours que ces jours-là."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    department = models.ForeignKey('academics.Department', on_delete=models.CASCADE, related_name='clock_hours')
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start = models.TimeField()
    end = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ['department', 'weekday']
        constraints = [models.UniqueConstraint(fields=['department', 'weekday'], name='class_hours_once')]


class PresenceDay(models.Model):
    """Journée clôturée par l'école. C'est le seul moment où l'absence d'un élève est déduite des passages."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    day = models.DateField()
    departments = models.JSONField(default=list)
    absents = models.PositiveIntegerField(default=0)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    closed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'day'], name='presence_day_once')]
