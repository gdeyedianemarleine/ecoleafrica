"""Registre des autorisations et agréments. Les pièces sont chiffrées en base, comme celles de la paie."""
from django.conf import settings
from django.db import models
from model_utils.models import TimeStampedModel

AUTHOR = dict(to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name='+')


class OfficialAuthorization(TimeStampedModel):
    SCHOOL_KINDS = [('creation', 'Autorisation de création'), ('ouverture', 'Autorisation d’ouverture'),
                    ('extension', 'Autorisation d’extension'), ('agrement', 'Agrément'), ('autre', 'Autre')]
    PERSON_KINDS = [('enseigner', 'Autorisation d’enseigner'), ('diriger', 'Autorisation de diriger'),
                    ('personne', 'Autre')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, editable=False)
    person = models.BooleanField(default=False, editable=False)
    teacher = models.ForeignKey('teachers.Teacher', on_delete=models.SET_NULL, null=True, blank=True, editable=False,
                                related_name='+')
    staff_file = models.ForeignKey('payroll.StaffFile', on_delete=models.SET_NULL, null=True, blank=True,
                                   editable=False, related_name='+')
    holder = models.CharField('Titulaire', max_length=255, blank=True, editable=False)
    kind = models.CharField('Nature', max_length=10, choices=SCHOOL_KINDS + PERSON_KINDS)
    title = models.CharField('Précision', max_length=150, blank=True, help_text='Cycle, niveau, matière ou intitulé.')
    number = models.CharField('Numéro', max_length=100)
    authority = models.CharField('Autorité qui l’a délivrée', max_length=150)
    issued_on = models.DateField('Date de délivrance')
    expires_on = models.DateField('Date d’expiration', null=True, blank=True)
    remind_days = models.PositiveSmallIntegerField(
        'Prévenir combien de jours avant', default=60, help_text='Réglage de rappel, pas un délai officiel.')
    note = models.CharField('Observation', max_length=250, blank=True)
    archived_on = models.DateField(null=True, editable=False)
    archive_reason = models.CharField(max_length=200, blank=True, editable=False)
    updated_by = models.ForeignKey(**AUTHOR)

    class Meta:
        ordering = ['holder', 'kind', '-issued_on', '-pk']

    def __str__(self):
        return ' · '.join(filter(None, (self.label, self.holder)))

    @property
    def label(self):
        return self.title if self.kind in ('autre', 'personne') else self.get_kind_display()


class AuthorizationDocument(TimeStampedModel):
    authorization = models.ForeignKey(OfficialAuthorization, on_delete=models.CASCADE, related_name='documents')
    filename = models.CharField(max_length=150)
    content_type = models.CharField(max_length=60)
    content = models.BinaryField(editable=False)
    uploaded_by = models.ForeignKey(**AUTHOR)

    class Meta:
        ordering = ['-created', '-pk']
