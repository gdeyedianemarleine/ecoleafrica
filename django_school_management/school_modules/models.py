from datetime import date

from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum
from django.utils import timezone
from model_utils.models import TimeStampedModel

from django_school_management.academics.models import (
    AcademicSession,
    Batch,
    Department,
    Semester,
    Subject,
)
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher
from .teaching_rules import TeachingQuerySet, TeachingWrite, check_discipline, check_lesson, check_principal


CYCLE_CHOICES = (
    ('PRIMAIRE', 'Primaire'),
    ('SECONDAIRE GENERAL', 'Secondaire Général'),
    ('1ER CYCLE', '1er Cycle'),
    ('2ND CYCLE', '2nd Cycle'),
    ('EXAMEN', "Classes d'Examen"),
)

STATUT_ELEVE_CHOICES = (
    ('Affecté', 'Affecté'),
    ('Non Affecté', 'Non Affecté'),
)

TRIMESTRE_CHOICES = (
    (1, '1er Trimestre'),
    (2, '2e Trimestre'),
    (3, '3e Trimestre'),
)

CLASS_INDICES_NUMERIC = [str(i) for i in range(1, 21)]
CLASS_INDICES_ALPHA = list('ABCDEFGHIJKLM')
CLASS_INDICES = CLASS_INDICES_NUMERIC + CLASS_INDICES_ALPHA

GRADE_SCALE_CHOICES = (
    (10, '/10'),
    (20, '/20'),
    (40, '/40'),
)

EXAM_TYPE_CHOICES = (
    ('BEPC', 'BEPC'),
    ('TESTOR', 'TESTOR'),
    ('BAC', 'BACCALAURÉAT'),
)

SERIE_EXAM_CHOICES = (
    ('', '— Sans série (BEPC / TESTOR) —'),
    ('A1', 'Série A1'),
    ('A2', 'Série A2'),
    ('B', 'Série B'),
    ('C', 'Série C'),
    ('D', 'Série D'),
    ('F2', 'Série F2'),
    ('G1', 'Série G1'),
    ('G2', 'Série G2'),
)


class SchoolModuleSettings(TimeStampedModel):
    """Paramètres des modules métier. La fiche sans école sert de valeur par défaut commune."""
    SAISIE_MODE_CHOICES = (
        ('mixte', 'Notes de devoirs et moyennes'),
        ('notes', 'Saisie de notes de devoirs'),
        ('moyennes', 'Saisie directe des moyennes'),
    )
    CYCLE_BULLETIN_CHOICES = (
        ('all', 'Tous les cycles (Réinitialiser)'),
        ('1', '1er Cycle'),
        ('2', '2nd Cycle'),
        ('9', "Classes d'Examen"),
        ('pro', 'Formation professionnelle'),
    )
    institute = models.OneToOneField(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True, related_name='module_settings')
    saisie_mode = models.CharField(
        max_length=20, choices=SAISIE_MODE_CHOICES, default='moyennes'
    )
    bulletin_cycle = models.CharField(
        max_length=10, choices=CYCLE_BULLETIN_CHOICES, default='all'
    )
    include_conduite_in_average = models.BooleanField(
        default=False,
        help_text="Inclure la note de conduite dans le calcul de la moyenne générale",
    )
    active_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        verbose_name = 'Paramétrage global des modules'

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def for_school(cls, school):
        """Réglages de l'école, ou une fiche non enregistrée reprenant les valeurs communes."""
        own = cls.objects.filter(institute=school).first() if school else None
        if own:
            return own
        shared = cls.objects.filter(institute=None).order_by('pk').first() or cls()
        # Le mode commun n'a jamais limité la saisie : aucune restriction tant que l'école n'a pas choisi.
        return cls(institute=school, saisie_mode='mixte', bulletin_cycle=shared.bulletin_cycle,
                   include_conduite_in_average=shared.include_conduite_in_average)


class FeeConfig(TimeStampedModel):
    """Paramétrage des droits d'inscription et scolarité par cycle et statut."""
    cycle = models.CharField(max_length=40, choices=CYCLE_CHOICES, default='SECONDAIRE GENERAL')
    statut = models.CharField(max_length=30, choices=STATUT_ELEVE_CHOICES, default='Affecté')
    department = models.ForeignKey(Department, on_delete=models.CASCADE, null=True, blank=True)
    niveau_label = models.CharField(max_length=60, blank=True, default='')
    droit_inscription = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    scolarite_annuelle = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    autres_frais = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    ac_session = models.ForeignKey(AcademicSession, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['cycle', 'statut', 'niveau_label']

    def __str__(self):
        return f"{self.cycle} - {self.statut} ({self.niveau_label or self.department})"

    @property
    def total_du(self):
        return self.droit_inscription + self.scolarite_annuelle + self.autres_frais


class TuitionPayment(TimeStampedModel):
    """Versement de frais d'inscription ou de scolarité."""
    PAYMENT_TYPE_CHOICES = (
        ('inscription', "Droit d'inscription"),
        ('scolarite', 'Scolarité'),
        ('autres', 'Autres frais'),
    )
    PAYMENT_METHOD_CHOICES = (
        ('especes', 'Espèces'),
        ('mobile_money', 'Mobile Money'),
        ('virement', 'Virement bancaire'),
        ('cheque', 'Chèque'),
    )
    receipt_number = models.CharField(max_length=40, unique=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='tuition_payments')
    payment_type = models.CharField(max_length=20, choices=PAYMENT_TYPE_CHOICES, default='scolarite')
    amount = models.DecimalField(max_digits=10, decimal_places=0)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, default='especes')
    payment_date = models.DateField(default=timezone.now)
    ac_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
        help_text="Année réglée. Vide : année en cours de l'élève.")
    note = models.CharField(max_length=255, blank=True, default='')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='recorded_tuition_payments'
    )
    is_deleted = models.BooleanField(default=False)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='deleted_tuition_payments'
    )
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-payment_date', '-created']

    def __str__(self):
        return f"{self.receipt_number} - {self.student} ({self.amount} FCFA)"


class FeeReduction(TimeStampedModel):
    """Réduction sur droit d'inscription ou scolarité."""
    REDUCTION_TYPE_CHOICES = (
        ('inscription', "Droit d'inscription"),
        ('scolarite', 'Scolarité'),
    )
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='fee_reductions')
    reduction_type = models.CharField(max_length=20, choices=REDUCTION_TYPE_CHOICES, default='scolarite')
    amount = models.DecimalField(max_digits=10, decimal_places=0)
    reason = models.CharField(max_length=255, blank=True, default='')
    ac_session = models.ForeignKey(AcademicSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    is_active = models.BooleanField(default=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"Réduction {self.get_reduction_type_display()} - {self.student} ({self.amount} FCFA)"


class PreviousYearBalance(TimeStampedModel):
    """Montant dû au titre d'une année quittée, figé au moment de la réinscription."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='previous_balances')
    ac_session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE, related_name='+')
    classroom = models.CharField(max_length=120, blank=True, default='')
    due = models.DecimalField(max_digits=12, decimal_places=0)
    reduction = models.DecimalField(max_digits=12, decimal_places=0, default=0)

    class Meta:
        ordering = ['-ac_session__year', 'pk']
        constraints = [models.UniqueConstraint(
            fields=['institute', 'student', 'ac_session'], name='unique_previous_balance')]


class SchoolExpense(TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', null=True, on_delete=models.CASCADE)
    """Dépenses ordinaires et paiements de salaires."""
    CATEGORY_CHOICES = (
        ('ordinaire', 'Dépense ordinaire'),
        ('salaire', 'Paiement salaire'),
        ('fournitures', 'Fournitures & entretien'),
        ('autre', 'Autre'),
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='ordinaire')
    label = models.CharField(max_length=200)
    beneficiary = models.CharField(max_length=150, blank=True, default='')
    amount = models.DecimalField(max_digits=10, decimal_places=0)
    expense_date = models.DateField(default=timezone.now)
    note = models.TextField(blank=True, default='')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-expense_date', '-created']

    def __str__(self):
        return f"{self.label} ({self.amount} FCFA)"


class InKindFee(TimeStampedModel):
    """Point des frais en nature (rames de papier, marqueurs, etc.)."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='in_kind_fees')
    item_name = models.CharField(max_length=150)
    quantity = models.PositiveIntegerField(default=1)
    delivered = models.BooleanField(default=True)
    delivery_date = models.DateField(default=timezone.now)
    note = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-delivery_date']


class GradeDeadline(TimeStampedModel):
    """Découpage des trimestres et dates d'expiration de saisie des moyennes."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True, related_name='grade_deadlines')
    trimestre = models.PositiveSmallIntegerField(choices=TRIMESTRE_CHOICES)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    entry_deadline = models.DateField(null=True, blank=True)
    is_locked = models.BooleanField(default=False)

    class Meta:
        ordering = ['trimestre']
        constraints = [
            models.UniqueConstraint(fields=['institute', 'trimestre'], name='unique_school_term'),
            models.UniqueConstraint(fields=['trimestre'], condition=models.Q(institute=None), name='unique_shared_term'),
        ]

    def __str__(self):
        return f"{self.get_trimestre_display()} (limite: {self.entry_deadline})"

    @classmethod
    def calendar(cls, school):
        """Calendrier applicable : celui de l'école, complété par le calendrier commun."""
        rows = cls.objects.filter(models.Q(institute=None) | models.Q(institute=school)) if school else (
            cls.objects.filter(institute=None))
        calendar = {row.trimestre: row for row in sorted(rows, key=lambda row: row.institute_id is not None)}
        if getattr(school, 'current_session_id', None):  # un simple identifiant suffit pour lire les verrous
            start = date(school.current_session.year, 8, 1)
            for row in calendar.values():
                mark = row.end_date or row.start_date or row.entry_deadline
                if mark and mark < start:
                    # Dates d'une année passée : sans effet sur l'année en cours, à fixer de nouveau.
                    row.start_date = row.end_date = row.entry_deadline = None
        return calendar

    @classmethod
    def change_year(cls, school):
        """Nouvelle année : trimestres rouverts. Retour à une année dont les résultats sont arrêtés : trimestres fermés."""
        closed = AnnualAcademicResult.objects.filter(
            institute=school, academic_session=school.current_session_id).exists()
        rows = cls.objects.filter(institute=school)
        rows.update(is_locked=closed)
        if closed:
            for term in {1, 2, 3}.difference(rows.values_list('trimestre', flat=True)):
                cls.objects.create(institute=school, trimestre=term, is_locked=True)
        return closed

    @classmethod
    def own(cls, school, term):
        """Fiche modifiable par l'école, initialisée depuis le calendrier commun."""
        row = cls.calendar(school).get(term)
        if row and row.institute_id:
            return row
        values = {key: getattr(row, key) for key in ('start_date', 'end_date', 'entry_deadline', 'is_locked')} if row else {}
        return cls(institute=school, trimestre=term, **values)


DEFAULT_TRIMESTRE_DATES = {
    1: {
        'start_date': date(2026, 9, 14),
        'end_date': date(2026, 12, 4),
        'entry_deadline': date(2026, 12, 4),
    },
    2: {
        'start_date': date(2026, 12, 7),
        'end_date': date(2027, 3, 12),
        'entry_deadline': date(2027, 3, 12),
    },
    3: {
        'start_date': date(2027, 3, 15),
        'end_date': date(2027, 6, 11),
        'entry_deadline': date(2027, 6, 11),
    },
}

TRIMESTRE_CALENDAR_INFO = [
    'Congés de Noël / Nouvel An : jusqu\'au 3 janvier 2027.',
    'Vacances de février : du 5 au 14 février 2027.',
    'Pâques : du 19 mars au 4 avril 2027.',
    'Examens et délibérations : du 14 juin au 30 juillet 2027.',
    'Grandes vacances : du 30 juillet au 12 septembre 2027.',
    'Rentrée scolaire 2027-2028 fixée au 13 septembre 2027.',
]


def ensure_default_trimestres():
    """Crée automatiquement les trois trimestres (avec les dates par défaut)."""
    for num in (1, 2, 3):
        GradeDeadline.objects.get_or_create(
            institute=None, trimestre=num,
            defaults=dict(DEFAULT_TRIMESTRE_DATES[num], is_locked=False),
        )


def apply_default_trimestres(school=None):
    """Force les trois trimestres sur les dates par défaut, pour une école ou pour le calendrier commun."""
    for num in (1, 2, 3):
        obj, _ = GradeDeadline.objects.get_or_create(
            institute=school, trimestre=num,
            defaults=dict(DEFAULT_TRIMESTRE_DATES[num], is_locked=False),
        )
        for field, value in DEFAULT_TRIMESTRE_DATES[num].items():
            setattr(obj, field, value)
        obj.is_locked = False
        obj.save()


class LevelCoefficient(TimeStampedModel):
    """Barème de l’école pour toutes les divisions d’un niveau, série comprise."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    level = models.CharField(max_length=255)
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE)
    coefficient = models.DecimalField(max_digits=4, decimal_places=1)

    class Meta:
        ordering = ['level', 'subject_id']
        constraints = [
            models.UniqueConstraint(fields=['institute', 'level', 'subject'], name='unique_school_level_weight'),
            models.CheckConstraint(check=models.Q(coefficient__gte=0), name='nonnegative_level_weight'),
        ]


class SubjectCoefficient(TimeStampedModel):
    """Coefficient affecté à une matière pour un département/niveau."""
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='subject_coefficients')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='department_coefficients')
    coefficient = models.DecimalField(max_digits=4, decimal_places=1, default=1.0)

    class Meta:
        unique_together = ('department', 'subject')
        ordering = ['department', 'subject']

    def __str__(self):
        return f"{self.department} - {self.subject}: coeff {self.coefficient}"


class StudentConductAbsence(TimeStampedModel):
    """Moyenne de conduite et heures d'absence par élève et par trimestre."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='conduct_absences')
    trimestre = models.PositiveSmallIntegerField(choices=TRIMESTRE_CHOICES, default=1)
    month_label = models.CharField(max_length=30, blank=True, default='')
    absence_hours = models.PositiveIntegerField(default=0)
    conduct_score = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    appreciation = models.CharField(max_length=120, blank=True, default='')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{self.student} - T{self.trimestre} ({self.absence_hours}h)"


class DeletedGradeLog(TimeStampedModel):
    """Historique des moyennes/notes supprimées."""
    student_name = models.CharField(max_length=150)
    subject_name = models.CharField(max_length=100)
    semester_label = models.CharField(max_length=50)
    previous_marks = models.CharField(max_length=30)
    reason = models.CharField(max_length=255, blank=True, default='')
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']


# =====================================================================
# ECOLE PRO AFRICA - MODULE DE GESTION DES FRAIS SCOLAIRES
# Module complet avec 210 exigences fonctionnelles
# =====================================================================

class FeeSchedule(TimeStampedModel):
    """
    RM-PAY-02: Calendrier tarifaire versionné par niveau, classe et statut d'affectation.
    Permet de gérer différentes grilles tarifaires selon le niveau d'étude, la classe
    et le statut d'affectation de l'élève.
    """
    LEVEL_CHOICES = [
        ('PS', 'Petite Section'),
        ('MS', 'Moyenne Section'),
        ('GS', 'Grande Section'),
        ('CP', 'CP'),
        ('CE1', 'CE1'),
        ('CE2', 'CE2'),
        ('CM1', 'CM1'),
        ('CM2', 'CM2'),
        ('6eme', '6ème'),
        ('5eme', '5ème'),
        ('4eme', '4ème'),
        ('3eme', '3ème'),
        ('2nde', '2nde'),
        ('1ere', '1ère'),
        ('Tle', 'Terminale'),
        ('2ndeA', '2nde A'), ('2ndeC', '2nde C'),
        ('1ereA', '1ère A'), ('1ereC', '1ère C'), ('1ereD', '1ère D'),
        ('TleA', 'Tle A'), ('TleC', 'Tle C'), ('TleD', 'Tle D'),
        ('Bac', 'BAC'),
    ]

    ASSIGNMENT_STATUS_CHOICES = [
        ('assigned', 'Affecté'),
        ('unassigned', 'Non affecté'),
    ]

    STATUS_CHOICES = [
        ('active', 'Actif'),
        ('inactive', 'Inactif'),
        ('archived', 'Archivé'),
    ]

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='fee_schedules',
        help_text="Référence à l'établissement pour l'isolation multi-campus (RM-PAY-01)"
    )
    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        related_name='fee_schedules',
        help_text="Session académique associée"
    )
    level = models.CharField(max_length=40, choices=LEVEL_CHOICES, help_text="Niveau d'étude")
    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='fee_schedules',
        help_text="Classe/Batch pour ce tarif"
    )
    assignment_status = models.CharField(
        max_length=15,
        choices=ASSIGNMENT_STATUS_CHOICES,
        default='assigned',
        help_text="Statut d'affectation de l'élève (RM-PAY-02)"
    )
    annex_fee = models.DecimalField('Frais annexes', max_digits=12, decimal_places=2, default=0)
    bepc_fee = models.DecimalField('Droit BEPC', max_digits=12, decimal_places=2, default=0)
    bac_fee = models.DecimalField('Droit BAC', max_digits=12, decimal_places=2, default=0)
    registration_fee = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Droit d'inscription"
    )
    tuition_fee = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Frais de scolarité"
    )
    canteen_fee = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Frais de cantine"
    )
    transport_fee = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Frais de transport"
    )
    uniform_fee = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Frais de tenue uniforme"
    )
    other_fees = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Autres frais"
    )
    # Metadata
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='active')
    valid_from = models.DateField(help_text="Date d'entrée en vigueur")
    valid_to = models.DateField(null=True, blank=True, help_text="Date de fin de validité")
    version = models.PositiveIntegerField(default=1, help_text="Numéro de version")
    effective_reason = models.CharField(
        max_length=255, blank=True,
        help_text="Motif de la modification (nouvelle année, changement tarifaire, etc.)"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_fee_schedules'
    )

    class Meta:
        ordering = ['-created', 'level', 'assignment_status']
        unique_together = ['level', 'batch', 'assignment_status', 'academic_session', 'valid_from']

    def clean_fields(self, exclude=None):
        # Les niveaux techniques et professionnels viennent des filières de l’école.
        from .fee_rules import fee_levels
        if self.institute_id and self.level in dict(fee_levels(self.institute)):
            exclude = {*(exclude or ()), 'level'}
        super().clean_fields(exclude=exclude)

    @property
    def total_fees(self):
        """Calcule le total de tous les frais."""
        return (self.registration_fee + self.tuition_fee + self.canteen_fee +
                self.annex_fee + self.bepc_fee + self.bac_fee +
                self.transport_fee + self.uniform_fee + self.other_fees)

    @property
    def is_current(self):
        """Vérifie si ce tarif est valide aujourd'hui."""
        today = timezone.now().date()
        if self.valid_to:
            return self.status == 'active' and self.valid_from <= today <= self.valid_to
        return self.status == 'active' and self.valid_from <= today

    def __str__(self):
        batch_label = str(self.batch) if self.batch else 'Toutes les classes'
        return f"{self.get_level_display()} - {batch_label} ({self.get_assignment_status_display()}) - {self.academic_session}"


class FeeInvoice(TimeStampedModel):
    """
    RM-PAY-03: Facture avec échéancier structuré.
    Génération automatique de factures liées aux calendriers de paiement.
    """
    INVOICE_STATUS_CHOICES = [
        ('draft', 'Brouillon'),
        ('issued', 'Émise'),
        ('partially_paid', 'Partiellement payée'),
        ('paid', 'Payée'),
        ('cancelled', 'Annulée'),
        ('refunded', 'Remboursée'),
    ]

    INVOICE_TYPE_CHOICES = [
        ('registration', "Droit d'inscription"),
        ('tuition', 'Scolarité'),
        ('canteen', 'Cantine'),
        ('transport', 'Transport'),
        ('uniform', 'Tenue'),
        ('other', 'Autre'),
        ('annex', 'Frais annexes'),
        ('bepc', 'Droit BEPC'),
        ('bac', 'Droit BAC'),
        ('cepe', 'Droit CEPE'),
        ('cap', 'Droit CAP'),
        ('bep', 'Droit BEP'),
        ('bt', 'Droit BT'),
        ('bp', 'Droit BP'),
        ('total', 'Total cumulé'),
    ]

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='fee_invoices'
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='fee_invoices'
    )
    enrollment = models.ForeignKey(
        'students.Enrollment',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='fee_invoices'
    )
    invoice_number = models.CharField(max_length=50, unique=True)
    invoice_type = models.CharField(max_length=20, choices=INVOICE_TYPE_CHOICES)
    issue_date = models.DateField()
    due_date = models.DateField()
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=15, choices=INVOICE_STATUS_CHOICES, default='draft')
    fee_schedule = models.ForeignKey(
        FeeSchedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices'
    )
    # Année facturée. Vide sur les anciennes factures : celle du tarif, du dossier puis de l'élève.
    ac_session = models.ForeignKey(AcademicSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    notes = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_fee_invoices'
    )

    class Meta:
        ordering = ['-issue_date', 'student__admission_student__name']
        indexes = [
            models.Index(fields=['invoice_number']),
            models.Index(fields=['student', 'status']),
            models.Index(fields=['issue_date', 'status']),
        ]

    @property
    def year(self):
        return self.ac_session or (self.fee_schedule.academic_session if self.fee_schedule else None)

    @property
    def paid_amount(self):
        if hasattr(self, '_allocated'):
            return self._allocated
        from .billing import reconciled_allocations
        amounts, _, _ = reconciled_allocations([self])
        return amounts[str(self.pk)]

    @property
    def remaining_balance(self):
        return max(0, self.total_amount - self.paid_amount)

    @property
    def is_paid_in_full(self):
        """Vérifie si la facture est entièrement payée."""
        return self.remaining_balance <= 0 and self.status != 'cancelled'

    def __str__(self):
        return f"Facture {self.invoice_number} - {self.student.admission_student.name} ({self.total_amount} FCFA)"


class FeeInstallment(TimeStampedModel):
    """
    RM-PAY-03: Échéance d'une facture avec statut multidimensional.
    Chaque échéance peut avoir un statut distinct associé à la facture parent.
    """
    INSTALLMENT_STATUS_CHOICES = [
        ('pending', 'En attente'),
        ('paid', 'Payée'),
        ('overdue', 'En retard'),
        ('cancelled', 'Annulée'),
    ]

    invoice = models.ForeignKey(
        FeeInvoice,
        on_delete=models.CASCADE,
        related_name='installments'
    )
    installment_number = models.PositiveIntegerField(help_text="Numéro de l'échéance dans la série")
    due_date = models.DateField(help_text="Date d'échéance")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=15, choices=INSTALLMENT_STATUS_CHOICES, default='pending')
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid_date = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_installments'
    )
    payment_reference = models.CharField(max_length=50, blank=True, help_text="Référence du paiement lié")

    class Meta:
        ordering = ['due_date']
        unique_together = ['invoice', 'installment_number']

    @property
    def is_overdue(self):
        """Vérifie si l'échéance est en retard."""
        if self.status != 'pending':
            return False
        from django.utils import timezone
        return timezone.now().date() > self.due_date

    def __str__(self):
        return f"Échéance {self.installment_number} - {self.amount} FCFA ({self.get_status_display()})"


class PaymentAllocation(TimeStampedModel):
    """
    RM-PAY-04: Allocation de paiement vers les factures.
    Garantit l'atomicité et l'itérogénéité par l'utilisation de transaction.atomic
    et d'un identifiant unique pour chaque paiement.
    """
    PAYMENT_METHOD_CHOICES = [
        ('especes', 'Espèces'),
        ('mobile_money', 'Mobile Money'),
        ('virement', 'Virement bancaire'),
        ('cheque', 'Chèque'),
        ('carte', 'Carte bancaire'),
        ('autre', 'Autre'),
    ]

    TRANSACTION_STATUS_CHOICES = [
        ('pending', 'En attente'),
        ('completed', 'Complété'),
        ('failed', 'Échoué'),
        ('cancelled', 'Annulé'),
        ('refunded', 'Remboursé'),
    ]

    # Idempotency key for idempotency guarantee
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        help_text="Clé d'idempotence pour garantir les paiements uniques (RM-PAY-04)"
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='payment_allocations'
    )
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    transaction_reference = models.CharField(max_length=50, help_text="Référence unique de la transaction")
    transaction_status = models.CharField(
        max_length=15,
        choices=TRANSACTION_STATUS_CHOICES,
        default='pending'
    )
    payment_date = models.DateTimeField()
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='processed_payments'
    )
    receipt_number = models.CharField(max_length=50, unique=True)
    notes = models.TextField(blank=True, default='')
    # Link to allocations
    allocations_json = models.JSONField(
        default=list,
        blank=True,
        help_text="Liste des allocations vers factures: [{invoice_id, amount, installment_id}]"
    )
    # Audit trail
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-payment_date']
        indexes = [
            models.Index(fields=['transaction_reference']),
            models.Index(fields=['receipt_number']),
            models.Index(fields=['idempotency_key']),
            models.Index(fields=['student', '-payment_date']),
        ]

    @property
    def is_successful(self):
        """Vérifie si le paiement a été complété avec succès."""
        return self.transaction_status == 'completed'

    def get_total_allocated(self):
        """Calcule le total alloué aux factures."""
        if not self.allocations_json:
            return 0
        return sum(a.get('amount', 0) for a in self.allocations_json)

    def __str__(self):
        return f"{self.receipt_number} - {self.amount} FCFA ({self.get_transaction_status_display()})"


class PaymentAuditLog(TimeStampedModel):
    """
    PAY-20: Journal d'audit de toutes les mutations de paiement.
    Trace complet de chaque modification avec l'utilisateur, l'action et le timestamp.
    """
    ACTION_CHOICES = [
        ('create', 'Création'),
        ('update', 'Modification'),
        ('delete', 'Suppression'),
        ('allocate', 'Allocation'),
        ('cancel', 'Annulation'),
        ('refund', 'Remboursement'),
        ('status_change', 'Changement de statut'),
    ]

    payment = models.ForeignKey(PaymentAllocation, on_delete=models.SET_NULL, null=True, related_name='audit_logs')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    performed_at = models.DateTimeField(default=timezone.now)
    old_value = models.JSONField(blank=True, default=dict)
    new_value = models.JSONField(blank=True, default=dict)
    ip_address = models.CharField(max_length=45, blank=True, default='')
    user_agent = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-performed_at']
        indexes = [
            models.Index(fields=['payment', 'performed_at']),
            models.Index(fields=['performed_by', 'performed_at']),
        ]

    def __str__(self):
        return f"{self.get_action_display()} - {self.performed_by} à {self.performed_at}"


class CashRegisterSession(TimeStampedModel):
    """
    Module de caisse avec suivi des mouvements et comptages.
    Gestion des sessions de caisse avec ouverture, clôture et solde.
    """
    SESSION_STATUS_CHOICES = [
        ('open', 'Ouverte'),
        ('closed', 'Fermée'),
        ('cancelled', 'Annulée'),
    ]

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='cash_sessions'
    )
    session_date = models.DateField(default=timezone.now)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='opened_cash_sessions'
    )
    opened_at = models.DateTimeField(default=timezone.now)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='closed_cash_sessions'
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=15, choices=SESSION_STATUS_CHOICES, default='open')
    starting_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    ending_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notes = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-session_date', '-opened_at']
        indexes = [
            models.Index(fields=['institute', 'status']),
            models.Index(fields=['session_date']),
        ]

    @property
    def total_inflows(self):
        """Total des entrées dans cette session."""
        return self.movements.filter(movement_type='inflow').aggregate(s=Sum('amount'))['s'] or 0

    @property
    def total_outflows(self):
        """Total des sorties de cette session."""
        return self.movements.filter(movement_type='outflow').aggregate(s=Sum('amount'))['s'] or 0

    @property
    def current_balance(self):
        """Solde actuel sans fermeture."""
        return self.starting_balance + self.total_inflows - self.total_outflows

    def __str__(self):
        return f"Session {self.get_status_display()} - {self.session_date}"


class CashMovement(TimeStampedModel):
    """Mouvement de caisse (entrée/sortie) lié à une session."""
    MOVEMENT_TYPE_CHOICES = [
        ('inflow', 'Entrée'),
        ('outflow', 'Sortie'),
    ]

    session = models.ForeignKey(
        CashRegisterSession,
        on_delete=models.CASCADE,
        related_name='movements'
    )
    movement_type = models.CharField(max_length=15, choices=MOVEMENT_TYPE_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    description = models.CharField(max_length=255)
    related_payment = models.ForeignKey(
        PaymentAllocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cash_movements'
    )
    related_tuition = models.ForeignKey(  # versement direct, hors facture
        TuitionPayment, on_delete=models.SET_NULL, null=True, blank=True, related_name='cash_movements')
    related_expense = models.ForeignKey(
        'SchoolExpense',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cash_movements'
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_cash_movements'
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-recorded_at']
        indexes = [
            models.Index(fields=['session', 'movement_type']),
            models.Index(fields=['related_payment']),
        ]

    def __str__(self):
        return f"{self.get_movement_type_display()} {self.amount} FCFA - {self.description}"


class CashCount(TimeStampedModel):
    """Comptage physique de la caisse enregistreuse."""
    COUNT_TYPE_CHOICES = [
        ('opening', 'Ouverture'),
        ('closing', 'Fermeture'),
        ('adjustment', 'Ajustement'),
    ]

    session = models.ForeignKey(
        CashRegisterSession,
        on_delete=models.CASCADE,
        related_name='counts'
    )
    count_type = models.CharField(max_length=15, choices=COUNT_TYPE_CHOICES)
    counted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cash_counts'
    )
    counted_at = models.DateTimeField(default=timezone.now)
    expected_amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Montant théorique)")
    actual_amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Montant comptabilisé)")
    discrepancy = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Écart entre théorique et réel)")
    notes = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-counted_at']

    def save(self, *args, **kwargs):
        self.discrepancy = self.actual_amount - self.expected_amount
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Comptage {self.get_count_type_display()} - Écart: {self.discrepancy} FCFA"


class SMSTransactionNotification(TimeStampedModel):
    """
    RM-PAY-09: Notification SMS pour statuts de paiement.
    File d'attente de notifications SMS automatiques avec planification.
    """
    NOTIFICATION_TYPE_CHOICES = [
        ('payment_success', 'Paiement réussi'),
        ('payment_reminder', 'Rappel de paiement'),
        ('overdue', 'Paiement en retard'),
        ('payment_cancelled', 'Paiement annulé'),
        ('invoice_issued', 'Facture émise'),
    ]

    STATUS_CHOICES = [
        ('pending', 'En attente'),
        ('sending', "En cours d'envoi"),
        ('unknown', 'Envoi à vérifier'),
        ('sent', 'Envoyé'),
        ('failed', 'Échoué'),
        ('delivered', 'Livré'),
        ('cancelled', 'Annulé'),
    ]

    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='sms_notifications'
    )
    notification_type = models.CharField(max_length=20, choices=NOTIFICATION_TYPE_CHOICES)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='pending')
    recipient_phone = models.CharField(max_length=30)
    recipient_name = models.CharField(max_length=150, blank=True, default='')
    body = models.TextField()
    scheduled_at = models.DateTimeField(null=True, blank=True, help_text="Date/heure de planification")
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_sms_notifications'
    )
    delivery_receipt = models.TextField(blank=True, default='')
    sms_segments = models.PositiveSmallIntegerField(default=1)
    queued_at = models.DateTimeField(null=True, blank=True, help_text="Envoi demandé par un utilisateur")
    attempts = models.PositiveSmallIntegerField(null=True, blank=True)
    provider_id = models.CharField(max_length=64, null=True, blank=True)
    error = models.CharField(max_length=160, null=True, blank=True)

    class Meta:
        ordering = ['-created']
        indexes = [
            models.Index(fields=['status', 'scheduled_at']),
            models.Index(fields=['student', 'notification_type']),
        ]

    @property
    def is_ready_to_send(self):
        """Vérifie si la notification est prête à être envoyée."""
        if self.status != 'pending':
            return False
        if self.scheduled_at and timezone.now() < self.scheduled_at:
            return False
        return True

    def __str__(self):
        return f"[{self.get_notification_type_display()}] {self.student.admission_student.name}"


class AutoSMSReminderPolicy(TimeStampedModel):
    """
    RM-PAY-10: Politique de relance automatique par SMS.
    Configuration des relances automatiques avec fréquence, seuils et messages.
    """
    POLICY_NAME_CHOICES = [
        ('default', 'Par défaut'),
        ('3_days', '3 jours de retard'),
        ('7_days', '7 jours de retard'),
        ('30_days', '30 jours de retard'),
        ('monthly', 'Mensuel'),
        ('quarterly', 'Trimestriel'),
    ]

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='sms_reminder_policies'
    )
    policy_name = models.CharField(max_length=30, choices=POLICY_NAME_CHOICES)
    trigger_condition = models.CharField(max_length=50, help_text="Condition de déclenchement (e.g., 'overdue_3_days')")
    reminder_days = models.PositiveSmallIntegerField(default=3, help_text="Jours après échéance pour relancer")
    message_template = models.TextField(help_text="Message à envoyer avec placeholders {student_name}, {amount}, {due_date}")
    is_active = models.BooleanField(default=True)
    max_reminders = models.PositiveSmallIntegerField(default=3, help_text="Nombre maximum de relances")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_sms_policies'
    )

    class Meta:
        ordering = ['policy_name']
        unique_together = ['institute', 'policy_name']

    def __str__(self):
        return f"{self.get_policy_name_display()} - {self.institute.name}"


class FeeTransactionStatus(TimeStampedModel):
    """
    RM-PAY-06: Statut multidimensional des transactions de frais.
    Association des statut d'affectation, de règlement, de ponctualité,
    de transaction et de litige pour chaque paiement/facture.
    """
    SETTLEMENT_STATUS_CHOICES = [
        ('unsettled', 'Non réglé'),
        ('partially_settled', 'Partiellement réglé'),
        ('settled', 'Réglé'),
        ('cancelled', 'Annulé'),
    ]

    TIMELINESS_STATUS_CHOICES = [
        ('on_time', 'À temps'),
        ('late', 'En retard'),
        ('overdue', 'En retard depuis longtemps'),
        ('grace_period', 'Période de grâce'),
    ]

    DISPUTE_STATUS_CHOICES = [
        ('no_dispute', 'Pas de litige'),
        ('disputed', 'En litige'),
        ('under_investigation', 'En investigation'),
        ('dispute_resolved', 'Litige résolu'),
    ]

    CREDIT_STATUS_CHOICES = [
        ('no_credit', 'Pas de crédit'),
        ('credit_used', 'Crédit utilisé'),
        ('credit_refunded', 'Crédit remboursé'),
    ]

    invoice = models.OneToOneField(
        FeeInvoice,
        on_delete=models.CASCADE,
        related_name='transaction_status'
    )
    assignment_status = models.CharField(
        max_length=20,
        choices=FeeSchedule.ASSIGNMENT_STATUS_CHOICES,
        default='assigned'
    )
    settlement_status = models.CharField(
        max_length=20,
        choices=SETTLEMENT_STATUS_CHOICES,
        default='unsettled'
    )
    timeliness_status = models.CharField(
        max_length=20,
        choices=TIMELINESS_STATUS_CHOICES,
        default='on_time'
    )
    dispute_status = models.CharField(
        max_length=20,
        choices=DISPUTE_STATUS_CHOICES,
        default='no_dispute'
    )
    credit_status = models.CharField(
        max_length=20,
        choices=CREDIT_STATUS_CHOICES,
        default='no_credit'
    )
    last_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_transaction_statuses'
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def update_timeliness(self, due_date):
        """Met à jour le statut de ponctualité basé sur la date d'échéance."""
        from django.utils import timezone
        today = timezone.now().date()
        if self.settlement_status == 'settled':
            self.timeliness_status = 'on_time'
        elif today > due_date:
            days_late = (today - due_date).days
            if days_late > 30:
                self.timeliness_status = 'overdue'
            else:
                self.timeliness_status = 'late'
        else:
            self.timeliness_status = 'on_time'

    def __str__(self):
        return f"{self.invoice} - {self.get_settlement_status_display()}, {self.get_timeliness_status_display()}"


class PaymentRefund(TimeStampedModel):
    """Gestion des remboursements de paiements."""
    REFUND_REASON_CHOICES = [
        ('student_error', 'Erreur élève/famille'),
        ('duplicate_payment', 'Paiement dupliqué'),
        ('system_error', 'Erreur système'),
        ('administrative', 'Motif administratif'),
        ('fraud', 'Suspicion fraude'),
    ]

    payment = models.ForeignKey(
        PaymentAllocation,
        on_delete=models.CASCADE,
        related_name='refunds'
    )
    reason = models.CharField(max_length=20, choices=REFUND_REASON_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='processed_refunds'
    )
    processed_at = models.DateTimeField(default=timezone.now)
    reference = models.CharField(max_length=50, blank=True, default='')
    notes = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-processed_at']

    def __str__(self):
        return f"Remboursement {self.payment.receipt_number} - {self.amount} FCFA"


class TeacherAssignment(TeachingWrite, TimeStampedModel):
    """Attribution groupée de matières et de classes aux professeurs."""
    MAX_SUBJECTS = 3
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name='class_assignments')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='teacher_assignments')
    department = models.ForeignKey(Department, on_delete=models.CASCADE, null=True, blank=True)
    semester = models.ForeignKey(Semester, on_delete=models.CASCADE, null=True, blank=True)
    batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True)
    cycle = models.CharField(max_length=40, choices=CYCLE_CHOICES, default='SECONDAIRE GENERAL')

    objects = TeachingQuerySet.as_manager()

    class Meta:
        ordering = ['teacher', 'subject']
        constraints = [
            models.UniqueConstraint(
                fields=['teacher', 'subject', 'department', 'semester', 'batch'],
                name='unique_teacher_assignment',
            )
        ]

    def __str__(self):
        return f"{self.teacher} -> {self.subject} ({self.department or ''})"

    def clean(self):
        if not self.teacher_id or not self.subject_id:
            return
        department = self.department
        if self.batch_id:
            if department and department.pk != self.batch.department_id:
                raise ValidationError("Le groupe ne correspond pas à la classe choisie.")
            department = self.batch.department
        check_discipline(self, department)
        existing_subjects = set(
            TeacherAssignment.objects.filter(teacher=self.teacher)
            .exclude(pk=self.pk)
            .values_list('subject_id', flat=True)
        )
        if len(existing_subjects | {self.subject_id}) > self.MAX_SUBJECTS:
            raise ValidationError({
                'subject': f'Un enseignant ne peut être affecté à plus de {self.MAX_SUBJECTS} matières distinctes.'
            })


class StaffAttendance(TimeStampedModel):
    """Gestion des arrivées et sorties des personnels."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='staff_attendances')
    date = models.DateField(default=timezone.now)
    arrival_time = models.TimeField(null=True, blank=True)
    departure_time = models.TimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['-date', '-arrival_time']


class SMSMessage(TimeStampedModel):
    """Gestion complète des SMS (envoi, réception, absence, devoir, moyenne, relance)."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True)
    DIRECTION_CHOICES = (
        ('outbound', 'Sortant'),
        ('inbound', 'Reçu'),
    )
    CATEGORY_CHOICES = (
        ('info', 'SMS Info'),
        ('absence', 'Info Absence'),
        ('devoir', 'Info Note de devoir'),
        ('moyenne', 'Info Moyenne trimestrielle'),
        ('relance', 'Relance scolarité'),
        ('reception', 'Boîte de réception'),
    )
    STATUS_CHOICES = (
        ('sent', 'Envoyé'),
        ('pending', 'En attente'),
        ('sending', "En cours d'envoi"),
        ('unknown', 'Envoi à vérifier'),
        ('cancelled', 'Annulé'),
        ('failed', 'Non envoyé'),
        ('received', 'Reçu'),
    )
    direction = models.CharField(max_length=15, choices=DIRECTION_CHOICES, default='outbound')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='info')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='pending')
    recipient_phone = models.CharField(max_length=30)
    recipient_name = models.CharField(max_length=150, blank=True, default='')
    student = models.ForeignKey(Student, on_delete=models.SET_NULL, null=True, blank=True)
    body = models.TextField()
    sms_count = models.PositiveSmallIntegerField(default=1)
    queued_at = models.DateTimeField(null=True, blank=True, help_text="Envoi demandé par un utilisateur")
    sent_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(null=True, blank=True)
    provider_id = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    error = models.CharField(max_length=160, null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"[{self.get_category_display()}] {self.recipient_phone} ({self.get_status_display()})"


class AutoReminderSchedule(TimeStampedModel):
    """Programmation des relances automatiques mensuelles de scolarité."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True, related_name='sms_reminders',
        help_text="Vide : ancienne programmation, jamais exécutée tant que l'école ne la réactive pas.")
    last_run_on = models.DateField(null=True, blank=True)
    title = models.CharField(max_length=150)
    day_of_month = models.PositiveSmallIntegerField(default=25)
    message_template = models.TextField(
        default="Cher parent, nous vous rappelons le règlement de la scolarité mensuelle de {eleve}. Merci."
    )
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['day_of_month']


class ClassCapacity(TimeStampedModel):
    """Fixation des effectifs maximum par classe / département."""
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='class_capacities')
    ac_session = models.ForeignKey(AcademicSession, on_delete=models.SET_NULL, null=True, blank=True)
    max_students = models.PositiveIntegerField(default=50)
    note = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['department__name']

    def __str__(self):
        return f"{self.department} : max {self.max_students}"


class LoginAuditLog(TimeStampedModel):
    """Historique des connexions des utilisateurs."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='login_audit_logs')
    ip_address = models.CharField(max_length=64, blank=True, default='')
    user_agent = models.CharField(max_length=255, blank=True, default='')
    page_visited = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{self.user} ({self.created}) - {self.page_visited}"


class PageVisit(models.Model):
    """Pages consultées, regroupées par jour. Aucun paramètre ni contenu n'est conservé."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='page_visits')
    route = models.CharField(max_length=100)
    day = models.DateField()
    hits = models.PositiveIntegerField(default=1)
    last_at = models.DateTimeField()

    class Meta:
        ordering = ['-last_at']
        constraints = [models.UniqueConstraint(
            fields=['institute', 'user', 'route', 'day'], name='unique_daily_page_visit')]


class UserMenuPermission(TimeStampedModel):
    """Autorisation d'accès aux items de menu pour un utilisateur donné."""
    MENU_ITEMS = [
        ('payroll', 'Paie'),
        ('staff_time', 'Pointage et ZKTime'),
        ('controle_desps', 'Contrôles DESPS'),
        ('exports_excel', 'Exports Excel'),
        ('communication', 'Communication interne'),
        ('parametrage', 'Configuration'),
        ('fiches_examens', 'Examens'),
        ('recherche', 'Recherche'),
        ('student', 'Accès Étudiant'),
        ('teacher', 'Accès Enseignant'),
        ('admin', 'Accès Admin'),
        ('profs', 'Gestion des Professeurs'),
        ('inscription', 'Gestion des Inscriptions'),
        ('statistiques', 'Statistiques Élèves'),
        ('notes', 'Saisie des Notes'),
        ('impressions', 'Impressions'),
        ('comptabilite', 'Comptabilité'),
        ('autres_actions', 'Autres Actions'),
        ('personnel', 'Espace du Personnel'),
        ('photos', 'Gestion des Photos'),
        ('sms', 'Gestion des SMS'),
        ('archives', 'Archives'),
        ('emploi_du_temps', 'Emploi du Temps'),
        ('super_admin', 'Console Super-Admin'),
        ('caisse', 'Paramétrage Caisse'),
        ('trimestres', 'Trimestres & Dates limites'),
        ('dates_profs', 'Dates limites Profs'),
        ('coefficients', 'Coefficients Matières'),
        ('droits', 'Droits & Utilisateurs'),
        ('etablissement', 'Infos Établissement'),
        ('mots_passe', 'Activation Mot de Passe'),
        ('historique_connexions', 'Historique Connexions'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='menu_permissions'
    )
    menu_item = models.CharField(max_length=50, choices=MENU_ITEMS)
    granted = models.BooleanField(default=True)
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='menu_permissions'
    )

    class Meta:
        unique_together = ('user', 'menu_item', 'institute')
        ordering = ['user__username', 'menu_item']

    def __str__(self):
        scope = f"@{self.institute.name}" if self.institute else "global"
        status = "accès autorisé" if self.granted else "accès refusé"
        return f"{self.user} - {self.get_menu_item_display()} ({scope}, {status})"


class PermissionAuditLog(TimeStampedModel):
    """
    Journal d'audit des changements de permissions utilisateur.
    Trace complet de chaque modification avec l'utilisateur, l'action et le timestamp.
    """
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True)
    ACTION_CHOICES = [
        ('toggle', 'Changement simple'),
        ('bulk_grant', 'Attribution multiple'),
        ('bulk_revoke', 'Révocation multiple'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='permission_audit_logs'
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='permissions_granted_to',
        help_text="L'utilisateur qui reçoit/lose les permissions"
    )
    menu_item = models.CharField(max_length=50, choices=UserMenuPermission.MENU_ITEMS)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    granted = models.BooleanField()
    performed_at = models.DateTimeField(default=timezone.now)
    ip_address = models.CharField(max_length=45, blank=True, default='')
    user_agent = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-performed_at']
        indexes = [
            models.Index(fields=['target_user', 'performed_at']),
            models.Index(fields=['user', 'performed_at']),
            models.Index(fields=['menu_item', 'performed_at']),
        ]

    def __str__(self):
        action_fr = "activée" if self.granted else "désactivée"
        return f"{self.user} a {action_fr} {self.get_menu_item_display()} pour {self.target_user} à {self.performed_at}"


class TeacherGradeDeadline(TimeStampedModel):
    """Date et heure d'expiration de saisie de moyennes individuelle par professeur."""
    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name='grade_deadlines')
    trimestre = models.PositiveSmallIntegerField(choices=TRIMESTRE_CHOICES, default=1)
    deadline_date = models.DateField()
    deadline_time = models.TimeField(null=True, blank=True)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    observation = models.CharField(max_length=200, blank=True, default='')
    is_locked = models.BooleanField(default=False)

    class Meta:
        unique_together = ('teacher', 'trimestre')
        ordering = ['trimestre', 'teacher']


class Quartier(TimeStampedModel):
    """Quartiers et communes de résidence des élèves."""
    commune = models.CharField(max_length=100, default='ABOBO')
    nom = models.CharField(max_length=120, unique=True)

    class Meta:
        ordering = ['commune', 'nom']

    def __str__(self):
        return f"{self.nom} ({self.commune})"


class StudentExtendedProfile(TimeStampedModel):
    """Fiche complète d'inscription élève (état civil, scolarité, LV2, statut, parents/correspondant)."""
    LV2_CHOICES = (
        ('', 'Aucune'),
        ('Espagnol', 'Espagnol'),
        ('Allemand', 'Allemand'),
        ('Anglais', 'Anglais'),
        ('Latin', 'Latin'),
    )
    REGIME_CHOICES = (
        ('Non Boursier', 'Non Boursier'),
        ('Demi-Boursier', 'Demi-Boursier'),
        ('Boursier', 'Boursier'),
    )
    ORPHELIN_CHOICES = (
        ('NON', 'Non'),
        ('PERE', 'Oui, du père'),
        ('MERE', 'Oui, de la mère'),
        ('DEUX', 'Oui, des deux parents'),
    )
    CORRESPONDANT_CHOICES = (
        ('PERE', 'Père'),
        ('MERE', 'Mère'),
        ('TUTEUR', 'Tuteur'),
    )
    HANDICAP_CHOICES = (
        ('NON', 'Non'),
        ('HANDICAP PHYSIQUE', 'Handicap physique'),
        ('MALENTENDANT', 'Malentendant'),
        ('MALVOYANT', 'Malvoyant'),
    )

    student = models.OneToOneField(
        Student, on_delete=models.CASCADE, related_name='extended_profile'
    )
    lieu_naissance = models.CharField(max_length=100, blank=True, default='')
    nationalite = models.CharField(max_length=60, default='IVOIRIENNE')
    commune = models.CharField(max_length=80, blank=True, default='')
    quartier = models.CharField(max_length=120, blank=True, default='')
    maladie_chronique = models.CharField(max_length=120, blank=True, default='Néant')
    handicap = models.CharField(max_length=30, choices=HANDICAP_CHOICES, default='NON')

    etablissement_anterieur = models.CharField(max_length=150, blank=True, default='')
    classe_anterieure = models.CharField(max_length=40, blank=True, default='')
    moyenne_passee = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    statut_affecte = models.CharField(max_length=30, choices=STATUT_ELEVE_CHOICES, default='Non Affecté')
    niveau_label = models.CharField(max_length=40, blank=True, default='')
    classe_indice = models.CharField(max_length=10, blank=True, default='')
    lv2 = models.CharField(max_length=20, choices=LV2_CHOICES, blank=True, default='')
    regime_bourse = models.CharField(max_length=25, choices=REGIME_CHOICES, default='Non Boursier')
    est_redoublant = models.BooleanField(default=False)
    droit_examen_paye = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    transport = models.BooleanField(default=False)
    cantine = models.BooleanField(default=False)

    statut_orphelin = models.CharField(max_length=10, choices=ORPHELIN_CHOICES, default='NON')
    correspondant_type = models.CharField(max_length=10, choices=CORRESPONDANT_CHOICES, default='PERE')
    profession_pere = models.CharField(max_length=100, blank=True, default='')
    lieu_service_pere = models.CharField(max_length=100, blank=True, default='')
    contact_pere = models.CharField(max_length=20, blank=True, default='')
    profession_mere = models.CharField(max_length=100, blank=True, default='')
    lieu_service_mere = models.CharField(max_length=100, blank=True, default='')
    contact_mere = models.CharField(max_length=20, blank=True, default='')
    nom_tuteur = models.CharField(max_length=150, blank=True, default='')
    profession_tuteur = models.CharField(max_length=100, blank=True, default='')
    lieu_service_tuteur = models.CharField(max_length=100, blank=True, default='')
    contact_tuteur = models.CharField(max_length=20, blank=True, default='')
    whatsapp_correspondant = models.CharField(max_length=25, blank=True, default='')

    class Meta:
        verbose_name = 'Profil étendu élève'

    def __str__(self):
        return f"Profil {self.student.admission_student.name} ({self.statut_affecte})"


class TimetableSlot(TeachingWrite, TimeStampedModel):
    """Créneau d'emploi du temps hebdomadaire (jour, horaire, classe, matière, prof, salle)."""
    DAY_CHOICES = (
        (1, 'Lundi'),
        (2, 'Mardi'),
        (3, 'Mercredi'),
        (4, 'Jeudi'),
        (5, 'Vendredi'),
        (6, 'Samedi'),
    )
    day_of_week = models.PositiveSmallIntegerField(choices=DAY_CHOICES, default=1)
    start_time = models.TimeField()
    end_time = models.TimeField()
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='timetable_slots')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='timetable_slots')
    teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True, related_name='timetable_slots')
    room = models.CharField(max_length=50, blank=True, default='')

    def clean(self):
        check_lesson(self)

    objects = TeachingQuerySet.as_manager()

    class Meta:
        ordering = ['day_of_week', 'start_time']

    def __str__(self):
        return f"{self.get_day_of_week_display()} {self.start_time}-{self.end_time} | {self.department} | {self.subject}"


class SchoolAccessCode(TimeStampedModel):
    """Code d'accès unique à 4 chiffres (conservant les zéros initiaux) pour chaque établissement."""
    STATUS_ACTIVE = 'active'
    STATUS_SUSPENDED = 'suspended'
    STATUS_REVOKED = 'revoked'
    STATUS_CHOICES = (
        (STATUS_ACTIVE, 'Actif'),
        (STATUS_SUSPENDED, 'Suspendu'),
        (STATUS_REVOKED, 'Révoqué'),
    )
    internal_uuid = models.UUIDField(default=None, unique=True, editable=False, null=True, blank=True)
    institute = models.OneToOneField(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='access_code_entry',
    )
    access_code = models.CharField(max_length=12, unique=True, db_index=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='active')
    expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        verbose_name = "Code d'accès établissement"

    def save(self, *args, **kwargs):
        import uuid
        if not self.internal_uuid:
            self.internal_uuid = uuid.uuid4()
        if not self.access_code:
            self.access_code = self.generate_unique_code()
        super().save(*args, **kwargs)

    @classmethod
    def generate_unique_code(cls):
        import secrets
        for _ in range(200):
            candidate = f"{secrets.randbelow(10000):04d}"
            if not cls.objects.filter(access_code=candidate).exists():
                return candidate
        # Fallback identifiant alternatif plus long si la capacité 4 chiffres est saturée
        while True:
            candidate = f"EPA{secrets.randbelow(1000000):06d}"
            if not cls.objects.filter(access_code=candidate).exists():
                return candidate

    @property
    def is_expired(self):
        return bool(self.expires_at and self.expires_at < timezone.now())

    @property
    def is_usable(self):
        return self.status == 'active' and not self.is_expired and self.institute.active

    def regenerate_code(self):
        """Régénère un nouveau code d'accès 4 chiffres pour cet établissement."""
        new_code = self.generate_unique_code()
        self.access_code = new_code
        self.save(update_fields=['access_code', 'updated'])
        return new_code

    def __str__(self):
        return f"{self.institute.name} [{self.access_code}] ({self.status})"


class UserSchoolMembership(TimeStampedModel):
    """Appartenance vérifiée d'un utilisateur à un ou plusieurs établissements."""
    ROLE_CHOICES = (
        ('admin', 'Administrateur école'),
        ('director', "Chef d'établissement"),
        ('directeur_general', 'Directeur général'),
        ('fondateur', 'Fondateur'),
        ('academic_officer', 'Censeur'),
        ('directeur_etudes', 'Directeur des études'),
        ('secretaire', 'Secrétaire'),
        ('educateur', 'Éducateur'),
        ('teacher', 'Professeur'),
        ('comptable', 'Comptable'),
        ('econome', 'Économe'),
        ('caissiere', 'Caissière'),
        ('informaticien', 'Informaticien'),
        ('student', 'Élève'),
        ('parent', 'Parent / Tuteur'),
        # Anciens codes conservés pour les rattachements déjà enregistrés.
        ('accountant', 'Économe ou comptable'),
        ('educator', 'Éducateur'),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='school_memberships'
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='user_memberships'
    )
    role = models.CharField(max_length=30, choices=ROLE_CHOICES, default='teacher')
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ('user', 'institute')
        ordering = ['institute__name']

    def __str__(self):
        return f"{self.user} @ {self.institute} ({self.role})"


class SchoolInvitation(TimeStampedModel):
    """Invitation contrôlée pour l'activation d'un compte personnel ou parent/élève."""
    token = models.CharField(max_length=64, unique=True, db_index=True)
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='invitations'
    )
    email = models.EmailField()
    role = models.CharField(max_length=30, choices=UserSchoolMembership.ROLE_CHOICES, default='teacher')
    student = models.ForeignKey(Student, on_delete=models.SET_NULL, null=True, blank=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']

    def save(self, *args, **kwargs):
        import secrets
        from datetime import timedelta
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=72)
        super().save(*args, **kwargs)

    @property
    def is_valid(self):
        return self.accepted_at is None and self.expires_at >= timezone.now()


class CahierDeTexteEntry(TimeStampedModel):
    """Cahier de texte numérique par classe, matière et séance."""
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='cahier_entries')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='cahier_entries')
    teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)
    session_date = models.DateField(default=timezone.localdate)
    duration_hours = models.DecimalField(max_digits=4, decimal_places=1, default=1.0)
    title = models.CharField(max_length=200)
    lesson_content = models.TextField()
    homework_assigned = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-session_date', '-created']

    def __str__(self):
        return f"{self.department.name} - {self.subject.name} ({self.session_date})"


class DevoirMaison(TimeStampedModel):
    """Devoirs programmés / devoirs de maison avec notification parents/élèves."""
    TYPE_CHOICES = (
        ('devoir_surveille', 'Devoir surveillé'),
        ('devoir_maison', 'Devoir de maison'),
        ('interrogation', 'Interrogation écrite'),
        ('expose', 'Exposé / TP'),
    )
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='devoirs')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='devoirs')
    teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)
    devoir_type = models.CharField(max_length=25, choices=TYPE_CHOICES, default='devoir_maison')
    title = models.CharField(max_length=200)
    instructions = models.TextField()
    due_date = models.DateField()
    notify_parents = models.BooleanField(default=True)
    is_notified = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['due_date', '-created']

    def __str__(self):
        return f"{self.title} ({self.department.name} - {self.due_date})"


class StudentTransferRequest(TimeStampedModel):
    """Demande de transfert d'élève entre établissements (inter-écoles)."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = (
        (STATUS_PENDING, 'En attente'),
        (STATUS_APPROVED, 'Accepté'),
        (STATUS_REJECTED, 'Refusé'),
    )
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='transfer_requests')
    from_institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='outgoing_transfers',
    )
    to_institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='incoming_transfers',
    )
    reason = models.TextField(blank=True)
    # Dossier ouvert dans l'école d'accueil. Vide tant que l'élève n'a pas changé d'école.
    new_student = models.ForeignKey(
        Student, on_delete=models.SET_NULL, null=True, blank=True, related_name='arrivals')
    matricule = models.CharField(max_length=20, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transfers_requested',
    )
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transfers_processed',
    )
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"Transfert {self.student} : {self.from_institute} -> {self.to_institute} ({self.status})"


class GradeScaleRecord(TimeStampedModel):
    """Détail du barème de saisie d'une note (/10, /20 ou /40) et conversion sur /20."""
    result = models.OneToOneField(
        'result.Result',
        on_delete=models.CASCADE,
        related_name='scale_record',
    )
    raw_score = models.DecimalField(max_digits=5, decimal_places=2)
    scale = models.PositiveSmallIntegerField(choices=GRADE_SCALE_CHOICES, default=20)
    normalized_20 = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-modified']

    @staticmethod
    def compute_normalized_20(raw_score, scale):
        raw_dec = Decimal(str(raw_score))
        scale_dec = Decimal(str(scale or 20))
        if scale_dec <= 0:
            scale_dec = Decimal('20')
        return ((raw_dec / scale_dec) * Decimal('20')).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )

    def save(self, *args, **kwargs):
        self.normalized_20 = self.compute_normalized_20(self.raw_score, self.scale)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.result} : {self.raw_score}/{self.scale} ({self.normalized_20}/20)"


class ProfesseurPrincipal(TeachingWrite, TimeStampedModel):
    """Désignation du Professeur Principal (PP) d'une classe (Niveau + Indice + Année)."""
    department = models.ForeignKey(
        Department, on_delete=models.CASCADE, related_name='professeurs_principaux'
    )
    classe_indice = models.CharField(max_length=10, blank=True, default='')
    teacher = models.ForeignKey(
        Teacher, on_delete=models.CASCADE, related_name='classes_principales'
    )
    ac_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    def clean(self):
        check_principal(self)

    def validate_unique(self, exclude=None):
        """Déjà contrôlé par `check_principal`, avec un message lisible."""

    objects = TeachingQuerySet.as_manager()

    class Meta:
        unique_together = ('department', 'classe_indice', 'ac_session')
        ordering = ['department__name', 'classe_indice']

    @property
    def class_label(self):
        return f"{self.department.nom_classe} {self.classe_indice}".strip()

    def __str__(self):
        return f"PP {self.class_label} : {self.teacher}"


class ExamCenter(TimeStampedModel):
    """Centre de composition d'examen officiel (BEPC, TESTOR, BAC)."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True
    )
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=50, blank=True)
    exam_type = models.CharField(max_length=15, choices=EXAM_TYPE_CHOICES, default='BEPC')
    city = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['exam_type', 'name']

    def __str__(self):
        return f"{self.name} ({self.exam_type})"


class DecoExamCandidate(TimeStampedModel):
    """Candidat officiel BEPC / TESTOR / BAC (importé DECO ou synchronisé depuis 3ème/Tle)."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True
    )
    student = models.ForeignKey(
        Student, on_delete=models.SET_NULL, null=True, blank=True, related_name='exam_candidacies'
    )
    exam_type = models.CharField(max_length=15, choices=EXAM_TYPE_CHOICES, default='BEPC')
    center = models.ForeignKey(
        ExamCenter, on_delete=models.SET_NULL, null=True, blank=True, related_name='candidates'
    )
    center_name = models.CharField(max_length=200, blank=True)
    serie_exam = models.CharField(max_length=10, choices=SERIE_EXAM_CHOICES, blank=True)
    table_number = models.CharField(max_length=40, blank=True)
    matricule = models.CharField(max_length=40, db_index=True)
    full_name = models.CharField(max_length=200)
    birth_date = models.CharField(max_length=40, blank=True)
    birth_place = models.CharField(max_length=120, blank=True)
    gender = models.CharField(max_length=10, blank=True)
    nationality = models.CharField(max_length=80, blank=True)
    lv2 = models.CharField(max_length=30, blank=True)
    eps_apte = models.BooleanField(default=True)
    ac_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['exam_type', 'serie_exam', 'table_number', 'full_name']

    def __str__(self):
        return f"{self.exam_type} - {self.matricule} - {self.full_name}"


class DespsCrossCheckRun(TimeStampedModel):
    """Exécution d'un contrôle croisé Liste Élèves & Moyennes École vs DESPS/DECO."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, null=True, blank=True
    )
    CHECK_TYPE_CHOICES = (
        ('eleves', 'Contrôle Liste des Élèves'),
        ('moyennes', 'Contrôle des Moyennes'),
        ('complet', 'Contrôle Complet (Élèves & Moyennes)'),
    )
    check_type = models.CharField(max_length=20, choices=CHECK_TYPE_CHOICES, default='complet')
    source_label = models.CharField(max_length=120, default='DESPS / DECO')
    total_school = models.PositiveIntegerField(default=0)
    total_external = models.PositiveIntegerField(default=0)
    matched_count = models.PositiveIntegerField(default=0)
    missing_in_external = models.JSONField(default=list, blank=True)
    missing_in_school = models.JSONField(default=list, blank=True)
    discrepancies = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{self.get_check_type_display()} ({self.source_label}) - {self.matched_count} conformes"


MON_ECOLE_MODULES = (
    ('payroll', 'Paie'),
    ('staff_time', 'Pointage et ZKTime'),
    ('communication', 'Communication interne'),
    ('emploi_du_temps', 'Emploi du temps'),
    ('parametrage', 'Paramétrage'),
    ('inscription', 'Inscription & Réinscription'),
    ('profs', 'Gestion des Profs & PP'),
    ('statistiques', 'Statistiques Élèves'),
    ('notes', 'Saisie des Notes (/10, /20, /40)'),
    ('impressions', 'Impressions & Bulletins'),
    ('autres_actions', 'Autres Actions'),
    ('personnel', 'Espace du Personnel'),
    ('exports_excel', 'Génération en Excel'),
    ('sms', 'Gestion des Messages SMS'),
    ('photos', 'Prise de Vue (Photos)'),
    ('archives', 'Archives Scolaires'),
    ('controle_desps', 'Contrôle Liste & Moyennes DESPS'),
    ('recherche', 'Recherche Multicritères'),
    ('comptabilite', 'Comptabilité & Caisse'),
    ('fiches_examens', 'Fiches pour Examens (BEPC/BAC)'),
)


class UserModulePermission(TimeStampedModel):
    """Matrice granulaire des droits et privilèges par utilisateur (droit.php / voir_droits_privileges.php)."""
    USER_TYPE_CHOICES = (
        ('super_admin', 'Super Administrateur'),
        ('chef_etab', "Chef d'Établissement"),
        ('censeur', 'Censeur / Directeur des Études'),
        ('econome', 'Économe / Comptable'),
        ('secretaire', 'Secrétaire / Scolarité'),
        ('educateur', 'Éducateur / Vie Scolaire'),
        ('enseignant', 'Enseignant'),
        ('utilisateur', 'Utilisateur Standard'),
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='module_permission',
    )
    user_type = models.CharField(max_length=25, choices=USER_TYPE_CHOICES, default='utilisateur')
    allowed_modules = models.JSONField(default=list, blank=True)
    can_create = models.BooleanField(default=True)
    can_edit = models.BooleanField(default=True)
    can_delete = models.BooleanField(default=False)
    can_print = models.BooleanField(default=True)
    can_export = models.BooleanField(default=True)
    archive_sessions = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='permissions_updated',
    )

    class Meta:
        ordering = ['user__username']

    def __str__(self):
        return f"Droits {self.user.username} ({self.get_user_type_display()} - {len(self.allowed_modules)} modules)"


# =====================================================================
# RÉINSCRIPTION INTELLIGENTE BASÉE SUR LA MOYENNE GÉNÉRALE ANNUELLE (MGA)
# =====================================================================

CANONICAL_LEVEL_CHOICES = (
    ('CP1', 'CP1'),
    ('CP2', 'CP2'),
    ('CE1', 'CE1'),
    ('CE2', 'CE2'),
    ('CM1', 'CM1'),
    ('CM2', 'CM2'),
    ('6ème', '6ème'),
    ('5ème', '5ème'),
    ('4ème', '4ème'),
    ('3ème', '3ème'),
    ('2nde', '2nde'),
    ('1ère', '1ère'),
    ('Terminale', 'Terminale'),
)

LEVEL_PROGRESSION_MAP = {
    'CP1': 'CP2',
    'CP2': 'CE1',
    'CE1': 'CE2',
    'CE2': 'CM1',
    'CM1': 'CM2',
    'CM2': '6ème',       # Sous réserve d'admission en 6ème
    '6ème': '5ème',
    '5ème': '4ème',
    '4ème': '3ème',
    '3ème': '2nde',      # Sous réserve d'orientation officielle
    '2nde': '1ère',
    '1ère': 'Terminale',
    'Terminale': None,   # Fin de cycle
}

EXAM_ORIENTATION_LEVELS = {'CM2', '3ème'}
TERMINAL_CYCLE_LEVELS = {'Terminale'}


class PromotionRuleConfig(TimeStampedModel):
    """Règles configurables de passage et de réinscription par établissement."""
    institute = models.OneToOneField(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='promotion_config',
    )
    passing_threshold = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal('10.00'),
        help_text='Seuil minimal de Moyenne Générale Annuelle (/20) pour être admis en classe supérieure.',
    )
    allow_derogations = models.BooleanField(
        default=False,
        help_text='Circuit de dérogation officielle (désactivé par défaut).',
    )
    allow_terminale_repeat = models.BooleanField(
        default=True,
        help_text='Autoriser le redoublement en Terminale si MGA < seuil.',
    )
    require_orientation_for_exam_classes = models.BooleanField(
        default=True,
        help_text="Exiger une validation d'admission/orientation pour CM2 -> 6ème et 3ème -> 2nde.",
    )
    max_repeats_per_level = models.PositiveSmallIntegerField(default=2)
    # Secondaire général, circulaire n° 3027 : MGA = (T1 + 2 × T2 + 2 × T3) / 5.
    annual_weighting = models.CharField(
        max_length=3, default='122', choices=[('122', 'T1 × 1, T2 × 2, T3 × 2'), ('111', 'Trois trimestres à poids égal')])
    # Vides : valeurs de la circulaire si le seuil d'admission est resté à 10, sinon aucune zone supplémentaire.
    council_threshold = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    exclusion_threshold = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        verbose_name = 'Configuration des règles de passage'
        verbose_name_plural = 'Configurations des règles de passage'

    @classmethod
    def for_institute(cls, institute):
        obj, _ = cls.objects.get_or_create(institute=institute)
        return obj

    def __str__(self):
        return f"Règles passage {self.institute.name} (seuil {self.passing_threshold}/20)"


class AnnualAcademicResult(TimeStampedModel):
    """Résultat scolaire annuel officiel et versionné d'un élève pour une année scolaire."""
    DECISION_ADMIS = 'admis'
    DECISION_REDOUBLANT = 'redoublant'
    DECISION_EN_ATTENTE = 'en_attente'
    DECISION_ORIENTE = 'oriente'
    DECISION_EXCLU = 'exclu'
    DECISION_FIN_CYCLE = 'fin_cycle'
    DECISION_ABSENT = 'absent_eval'
    DECISION_INTERRUPTION = 'interruption'
    COUNCIL_DECISION_CHOICES = (
        (DECISION_ADMIS, 'Admis en classe supérieure'),
        (DECISION_REDOUBLANT, 'Redoublant'),
        (DECISION_EN_ATTENTE, 'En attente'),
        (DECISION_ORIENTE, 'Orienté (Admission / Série validée)'),
        (DECISION_EXCLU, 'Exclu définitivement'),
        (DECISION_FIN_CYCLE, 'Fin de cycle'),
        (DECISION_ABSENT, 'Absent aux évaluations'),
        (DECISION_INTERRUPTION, 'Interruption de scolarité'),
    )

    STATUS_DRAFT = 'draft'
    STATUS_INCOMPLETE = 'incomplete'
    STATUS_VALIDATED = 'validated'
    STATUS_CORRECTED = 'corrected'
    VALIDATION_STATUS_CHOICES = (
        (STATUS_DRAFT, 'Provisoire (non validé)'),
        (STATUS_INCOMPLETE, 'Incomplet'),
        (STATUS_VALIDATED, 'Validé et publié'),
        (STATUS_CORRECTED, 'Corrigé officiellement après publication'),
    )

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='annual_results',
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='annual_results',
    )
    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        related_name='annual_results',
    )
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True
    )
    level_code = models.CharField(max_length=20, choices=CANONICAL_LEVEL_CHOICES)
    classe_label = models.CharField(max_length=60, blank=True, default='')
    serie = models.CharField(max_length=20, blank=True, default='')
    avg_t1 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    avg_t2 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    avg_t3 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    mga = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    annual_rank = models.PositiveIntegerField(null=True, blank=True)
    class_size = models.PositiveIntegerField(null=True, blank=True)
    council_decision = models.CharField(
        max_length=30, choices=COUNCIL_DECISION_CHOICES, default=DECISION_EN_ATTENTE
    )
    council_closed = models.BooleanField(default=False)
    validation_status = models.CharField(
        max_length=20, choices=VALIDATION_STATUS_CHOICES, default=STATUS_DRAFT
    )
    version = models.PositiveIntegerField(default=1)
    orientation_approved = models.BooleanField(default=False)
    oriented_level = models.CharField(max_length=20, blank=True, default='')
    oriented_serie = models.CharField(max_length=20, blank=True, default='')
    repeat_count = models.PositiveSmallIntegerField(default=0)
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='validated_annual_results',
    )
    validated_at = models.DateTimeField(null=True, blank=True)
    correction_reason = models.TextField(blank=True, default='')
    # Secondaire général : proposition calculée, puis décision motivée du conseil.
    MENTIONS = (
        ('redouble', 'Élève autorisé(e) à redoubler en cas d’échec'),
        ('exclu', 'Élève exclu(e) de l’établissement en cas d’échec'),
        ('report', 'Élève bénéficiant d’un report de scolarité'),
    )
    proposed_decision = models.CharField(max_length=30, blank=True, default='')
    proposal_note = models.CharField(max_length=255, blank=True, default='')
    exam_mention = models.CharField(max_length=10, choices=MENTIONS, blank=True, default='')
    council_reason = models.TextField(blank=True, default='')

    class Meta:
        unique_together = ('institute', 'student', 'academic_session')
        ordering = ['-academic_session__year', 'level_code', 'annual_rank']

    @property
    def is_published(self):
        return self.validation_status in (self.STATUS_VALIDATED, self.STATUS_CORRECTED)

    @property
    def decision_text(self):
        """Décision imprimée, avec la mention exigée en 3ème et Terminale une fois le conseil clôturé."""
        label = self.get_council_decision_display()
        if not self.council_closed or not self.exam_mention:
            return label
        mention = self.get_exam_mention_display()
        return mention if self.council_decision == self.DECISION_EN_ATTENTE else f'{label} · {mention}'

    def __str__(self):
        return f"{self.student.admission_student.name} ({self.academic_session}) - {self.level_code} MGA={self.mga}"


class ReenrollmentDerogation(TimeStampedModel):
    """Circuit d'approbation formel de dérogation (désactivé par défaut ; ne modifie jamais la MGA)."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = (
        (STATUS_PENDING, 'En attente de validation'),
        (STATUS_APPROVED, 'Approuvée'),
        (STATUS_REJECTED, 'Refusée'),
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='reenrollment_derogations',
    )
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name='reenrollment_derogations'
    )
    from_session = models.ForeignKey(
        AcademicSession, on_delete=models.CASCADE, related_name='derogations_from'
    )
    to_session = models.ForeignKey(
        AcademicSession, on_delete=models.CASCADE, related_name='derogations_to'
    )
    annual_result = models.ForeignKey(
        AnnualAcademicResult, on_delete=models.SET_NULL, null=True, blank=True
    )
    from_level = models.CharField(max_length=20)
    requested_level = models.CharField(max_length=20)
    requested_serie = models.CharField(max_length=20, blank=True, default='')
    reason = models.TextField()
    official_reference = models.CharField(max_length=120)
    supporting_document = models.FileField(
        upload_to='reinscriptions/derogations/', null=True, blank=True
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='derogations_requested',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='derogations_approved',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"Dérogation {self.student} ({self.from_level} -> {self.requested_level}) [{self.status}]"


class ReenrollmentAuditLog(TimeStampedModel):
    """Journalisation immuable de toutes les réinscriptions (validées, refusées ou bloquées)."""
    OUTCOME_APPROVED = 'approved'
    OUTCOME_REFUSED = 'refused'
    OUTCOME_BLOCKED = 'blocked'
    OUTCOME_CHOICES = (
        (OUTCOME_APPROVED, 'Réinscription validée'),
        (OUTCOME_REFUSED, 'Tentative refusée'),
        (OUTCOME_BLOCKED, 'Réinscription bloquée'),
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='reenrollment_audits',
    )
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name='reenrollment_audits'
    )
    previous_enrollment = models.ForeignKey(
        'students.Enrollment',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_as_previous',
    )
    new_enrollment = models.ForeignKey(
        'students.Enrollment',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_as_new',
    )
    from_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    to_session = models.ForeignKey(
        AcademicSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    previous_level = models.CharField(max_length=20, blank=True, default='')
    requested_level = models.CharField(max_length=20, blank=True, default='')
    authorized_level = models.CharField(max_length=20, blank=True, default='')
    mga_used = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    result_version = models.PositiveIntegerField(default=1)
    automatic_decision = models.CharField(max_length=30, blank=True, default='')
    rule_applied = models.CharField(max_length=160, blank=True, default='')
    outcome = models.CharField(max_length=20, choices=OUTCOME_CHOICES)
    refusal_reason = models.TextField(blank=True, default='')
    derogation = models.ForeignKey(
        ReenrollmentDerogation, on_delete=models.SET_NULL, null=True, blank=True
    )
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    is_collective = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"[{self.outcome.upper()}] {self.student} : {self.previous_level} -> {self.requested_level}"


class SchoolPolicy(models.Model):
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE)
    sector = models.CharField("Statut administratif", max_length=20, choices=[
        ('public', 'Public'), ('prive', 'Privé'), ('confessionnel', 'Confessionnel'), ('autre', 'Autre')])
    official_code = models.CharField("Code établissement DESPS", max_length=32, blank=True)
    region = models.CharField("DRENA", max_length=120, blank=True)
    finance_mode = models.CharField("Situation financière", max_length=12,
        choices=[('open','Exercice ouvert'), ('closed','Exercice clôturé')], default='open')
    contact = models.EmailField("Contact administratif", blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)


from .personnel_models import StaffDay, ZKTimeConfig, ClockBadge, Payslip
from .vie_models import DailyAttendance, SchoolAnnouncement, AnnouncementReceipt
from .planning_models import TeacherUnavailability
from .patrimoine_models import Asset, Building, Room, TimetablePeriod
from .family_models import FamilyAlert, FamilyLink, FamilyMeeting, FamilyMessage, StudentSanction
from .school_profile import SchoolConfiguration
from .formulaires_models import DemarcheOfficielle
from .conseil_models import ClassCouncil, CouncilEvent, CouncilSettings
from .exchange_models import ExchangeSettings, StaffPost
from .technique_models import Filiere, MatiereFiliere, Stage
from .assistant_models import AssistantSettings
from .presence_models import AccessCard, ClassHours, ClockDevice, Passage, PresenceDay, PresenceSettings
from .cartes_models import CardPhoto
from .paiement_models import ExamFee, OnlinePayment, OnlinePaymentSettings
from .presence_models import AccessCard, ClockDevice, Passage, PresenceSettings
from .seances_models import LessonFollowUp, LessonSettings, PastLesson, SchoolClosure
from .preinscription_famille_models import FamilyRequest, FamilyRequestFile, FamilyRequestSettings
from .enseignements_models import TeacherService, WeeklyHours


class EvaluationMark(TimeStampedModel):
    """Détail des évaluations qui alimentent une moyenne trimestrielle."""
    result = models.ForeignKey('result.Result', on_delete=models.DO_NOTHING, related_name='evaluations')
    # Une date vide est réservée à la reprise d'une moyenne antérieure.
    evaluated_on = models.DateField(null=True, blank=True)
    scale = models.PositiveSmallIntegerField(choices=GRADE_SCALE_CHOICES)
    score = models.DecimalField(max_digits=4, decimal_places=2)
    recorded_by_id = models.PositiveBigIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['result', 'evaluated_on', 'scale'], name='unique_evaluation_date_scale'),
            models.UniqueConstraint(fields=['result'], condition=models.Q(evaluated_on=None), name='unique_legacy_mark'),
            models.CheckConstraint(check=models.Q(scale__in=(10, 20, 40), score__gte=0, score__lte=models.F('scale')),
                                   name='valid_evaluation_score'),
        ]


from .primaire_models import CepeFile, Composition, CompositionMark, CompositionSubject, PrimarySubject
from .subventions_models import SubsidyLine, SubsidyMovement, SubsidyRate, SubsidyStatement
from .autorisations_models import AuthorizationDocument, OfficialAuthorization
from .echeances_models import OfficialDeadline
from .inscriptions_examens_models import ExamRegistration, ExamStateFee
from .droits_models import AccessRight, AccessRightLog, StaffAccess
