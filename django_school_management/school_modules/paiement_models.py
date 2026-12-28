"""Droits d'examen fixés par l'école et paiements en ligne."""
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from model_utils.models import TimeStampedModel

EXAMS = [('cepe', 'CEPE'), ('bepc', 'BEPC'), ('bac', 'BAC'), ('cap', 'CAP'), ('bep', 'BEP'), ('bt', 'BT'), ('bp', 'BP')]


class ExamFee(TimeStampedModel):
    """Droit d'examen de l'année, saisi par l'école. Aucun montant n'est proposé."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    ac_session = models.ForeignKey('academics.AcademicSession', on_delete=models.CASCADE, related_name='+')
    exam = models.CharField(max_length=10, choices=EXAMS)
    amount = models.PositiveIntegerField('Montant (FCFA)', validators=[MinValueValidator(1)])
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'ac_session', 'exam'], name='unique_exam_fee')]


class OnlinePaymentSettings(TimeStampedModel):
    """Compte marchand CinetPay de l'école. Les deux clés sont chiffrées et jamais réaffichées."""
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE, related_name='online_payment')
    active = models.BooleanField(default=False)
    site_id = models.CharField(max_length=40, blank=True, default='')
    api_key_secret = models.TextField(blank=True, default='')
    secret_key_secret = models.TextField(blank=True, default='')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')


class OnlinePayment(TimeStampedModel):
    """Tentative de paiement. Seul un état confirmé par CinetPay crée un versement et un reçu."""
    PENDING, DONE, FAILED, REVIEW = 'en_attente', 'reussi', 'echoue', 'a_verifier'
    STATUSES = [(PENDING, 'En attente'), (DONE, 'Réussi'), (FAILED, 'Échoué'), (REVIEW, 'À vérifier')]

    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.PROTECT, related_name='+')
    student = models.ForeignKey('students.Student', on_delete=models.PROTECT, related_name='online_payments')
    parent = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    reference = models.CharField(max_length=40, unique=True)
    token = models.CharField(max_length=32)
    amount = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    lines = models.JSONField(default=dict)  # {numéro interne de facture: montant}
    status = models.CharField(max_length=12, choices=STATUSES, default=PENDING)
    payment_url = models.URLField(max_length=500, blank=True, default='')
    operator = models.CharField(max_length=40, blank=True, default='')
    operator_reference = models.CharField(max_length=80, blank=True, default='')
    detail = models.CharField(max_length=255, blank=True, default='')
    checked_at = models.DateTimeField(null=True, blank=True)
    allocation = models.OneToOneField('school_modules.PaymentAllocation', null=True, blank=True,
                                      on_delete=models.PROTECT, related_name='online_payment')
    # Frais retenus par CinetPay, relevés par la comptabilité et portés en dépense.
    fee = models.PositiveIntegerField(null=True, blank=True)
    fee_expense = models.OneToOneField('school_modules.SchoolExpense', null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-created', '-pk']
        constraints = [models.UniqueConstraint(fields=['institute', 'parent', 'token'], name='unique_online_attempt')]
        indexes = [models.Index(fields=['institute', 'status'], name='online_school_status')]
