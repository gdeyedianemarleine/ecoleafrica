"""Demandes de préinscription déposées en ligne par les familles, propres à chaque école."""
import secrets

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone
from model_utils.models import TimeStampedModel

# Sans 0/O, 1/I/L : le numéro se dicte au téléphone.
ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'


def link_token():
    return secrets.token_urlsafe(12)


def tracking_number():
    return 'PF-' + '-'.join(''.join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(2))


class FamilyRequestSettings(TimeStampedModel):
    """Page publique de l'école. Fermée tant que la direction ne l'a pas activée."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    token = models.CharField(max_length=32, unique=True, default=link_token, editable=False)
    enabled = models.BooleanField('Ouvrir la page aux familles', default=False)
    opens_on = models.DateField('Ouverture le', null=True, blank=True)
    closes_on = models.DateField('Fermeture le (inclus)', null=True, blank=True)
    year = models.PositiveSmallIntegerField('Année scolaire demandée (année de la rentrée)', null=True, blank=True)
    levels = models.JSONField('Niveaux proposés', default=list, blank=True)
    allow_files = models.BooleanField('Accepter des pièces jointes', default=False)
    message = models.CharField('Message aux familles', max_length=400, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+',
                                   editable=False)

    class Meta:
        constraints = [models.CheckConstraint(name='family_request_dates', check=Q(enabled=False) | Q(
            opens_on__isnull=False, closes_on__isnull=False, closes_on__gte=F('opens_on'), year__isnull=False))]

    @property
    def is_open(self):
        return self.enabled and self.opens_on <= timezone.localdate() <= self.closes_on

    @property
    def year_label(self):
        return f'{self.year} - {self.year + 1}' if self.year else ''


class FamilyRequest(TimeStampedModel):
    """Demande d'une famille. Elle ne crée ni élève ni classe : seule l'inscription par l'école le fait."""
    STATUSES = [('received', 'À examiner'), ('more', 'Complément demandé'), ('accepted', 'Acceptée, à inscrire'),
                ('refused', 'Refusée'), ('enrolled', 'Élève inscrit'), ('erased', 'Données effacées')]
    RELATIONS = [('MERE', 'Mère'), ('PERE', 'Père'), ('TUTEUR', 'Tuteur ou responsable légal')]
    CLOSED = ('refused', 'erased')
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    number = models.CharField('Numéro de suivi', max_length=20, unique=True, default=tracking_number, editable=False)
    status = models.CharField('État', max_length=8, choices=STATUSES, default='received')
    year = models.PositiveSmallIntegerField('Année demandée')
    level = models.CharField('Niveau demandé', max_length=60)
    last_name = models.CharField('Nom de l’élève', max_length=50, blank=True)
    first_names = models.CharField('Prénoms de l’élève', max_length=49, blank=True)
    birth_date = models.DateField('Date de naissance', null=True)
    gender = models.CharField('Sexe', max_length=1, choices=[('F', 'Féminin'), ('M', 'Masculin')], blank=True)
    previous_school = models.CharField('École actuelle ou précédente', max_length=150, blank=True)
    guardian_name = models.CharField('Nom et prénoms du responsable', max_length=100, blank=True)
    relation = models.CharField('Lien avec l’élève', max_length=6, choices=RELATIONS, blank=True)
    phone = models.CharField('Téléphone du responsable', max_length=10, blank=True)
    consent = models.TextField(editable=False, blank=True)
    consent_at = models.DateTimeField(editable=False)
    # Empreintes : l'une repère un doublon exact, l'autre un second envoi du même formulaire.
    fingerprint = models.CharField(max_length=64, editable=False)
    form_key = models.CharField(max_length=64, unique=True, editable=False)
    school_message = models.CharField('Message à la famille', max_length=400, blank=True)
    family_reply = models.CharField(max_length=500, blank=True, editable=False)
    student = models.ForeignKey('students.Student', on_delete=models.SET_NULL, null=True, related_name='+')
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True)
    history = models.JSONField(default=list)

    class Meta:
        ordering = ['-created', '-pk']
        constraints = [models.UniqueConstraint(fields=['institute', 'year', 'fingerprint'], name='family_request_once',
                                               condition=~Q(status__in=('refused', 'erased')))]
        indexes = [models.Index(fields=['institute', 'status', 'created'], name='family_request_state')]

    @property
    def name(self):
        return f'{self.last_name} {self.first_names}'.strip() or 'Données effacées'


class FamilyRequestFile(models.Model):
    """Pièce chiffrée en base, jamais déposée dans le dossier public des médias."""
    request = models.ForeignKey(FamilyRequest, on_delete=models.CASCADE, related_name='files')
    label = models.CharField(max_length=40)
    content_type = models.CharField(max_length=20)
    content = models.BinaryField(editable=False)
    size = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['pk']
