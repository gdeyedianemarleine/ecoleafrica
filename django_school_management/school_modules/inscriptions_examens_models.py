"""Inscription d'un élève à un examen national et droit versé à l'État, distinct des frais encaissés par l'école."""
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from model_utils.models import TimeStampedModel

EXAMS = [('CEPE', 'CEPE'), ('BEPC', 'BEPC'), ('BAC', 'BAC'), ('CAP', 'CAP'), ('BEP', 'BEP'), ('BT', 'BT'), ('BP', 'BP')]
AUTHOR = dict(to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name='+')
FCFA = dict(max_digits=10, decimal_places=0, validators=[MinValueValidator(1)])


class ExamStateFee(TimeStampedModel):
    """Droit officiel saisi par l'école pour une session. Jamais prérempli."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, editable=False)
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.PROTECT, editable=False, related_name='+')
    exam = models.CharField('Examen', max_length=4, choices=EXAMS, editable=False)
    amount = models.DecimalField('Droit par candidat (FCFA)', **FCFA)
    reference = models.CharField('Référence officielle', max_length=200)
    updated_by = models.ForeignKey(**AUTHOR)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'ac_session', 'exam'], name='unique_exam_state_fee')]


class ExamRegistration(TimeStampedModel):
    STATUSES = [('todo', 'À faire'), ('online', 'Inscrit en ligne'), ('paid', 'Droit payé, reçu à vérifier'),
                ('checked', 'Reçu vérifié'), ('validated', 'Validé'), ('absent', 'Ne se présente pas')]
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, editable=False)
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, editable=False,
                                related_name='exam_registrations')
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.PROTECT, editable=False, related_name='+')
    exam = models.CharField(max_length=4, choices=EXAMS, editable=False)
    status = models.CharField(max_length=9, choices=STATUSES, default='todo', editable=False)
    online_on = models.DateField('Inscrit en ligne le', null=True, blank=True)
    online_number = models.CharField('Numéro d’inscription', max_length=60, blank=True)
    paid_on = models.DateField('Droit payé au Trésor le', null=True, blank=True)
    paid_amount = models.DecimalField('Montant payé à l’État (FCFA)', null=True, blank=True, **FCFA)
    receipt = models.CharField('Référence du reçu du Trésor', max_length=80, blank=True)
    checked_at = models.DateTimeField(null=True, editable=False)
    checked_by = models.ForeignKey(**AUTHOR)
    validated_on = models.DateField('Inscription validée le', null=True, blank=True)
    absent = models.BooleanField('Cet élève ne se présente pas à l’examen', default=False)
    note = models.CharField('Observation', max_length=250, blank=True)
    updated_by = models.ForeignKey(**AUTHOR)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['student', 'ac_session', 'exam'], name='unique_exam_registration')]
        indexes = [models.Index(fields=['institute', 'ac_session', 'exam', 'status'], name='exam_reg_school_status')]

    def save(self, *args, **kwargs):
        """L'état se déduit des preuves saisies : il ne se choisit pas."""
        self.status = ('absent' if self.absent else 'validated' if self.validated_on else 'checked' if self.checked_at
                       else 'paid' if self.receipt else 'online' if self.online_on else 'todo')
        super().save(*args, **kwargs)
