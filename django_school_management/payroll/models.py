"""Paie automatisée : dossiers, configurations versionnées, traitements et comptabilité."""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from model_utils.models import TimeStampedModel

from . import crypto

ZERO = Decimal(0)
POSITIVE = [MinValueValidator(0)]
USER = settings.AUTH_USER_MODEL
SCHOOL = 'institute.InstituteProfile'


def money(label, **kwargs):
    kwargs.setdefault('default', 0)
    return models.DecimalField(label, max_digits=12, decimal_places=0, validators=POSITIVE, **kwargs)


def quantity(label, **kwargs):
    kwargs.setdefault('default', 0)
    return models.DecimalField(label, max_digits=8, decimal_places=2, validators=POSITIVE, **kwargs)


def author(related='+', **kwargs):
    return models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name=related, **kwargs)


class SchoolOwned(TimeStampedModel):
    institute = models.ForeignKey(SCHOOL, on_delete=models.CASCADE, related_name='+')

    class Meta:
        abstract = True


class PayrollSettings(TimeStampedModel):
    institute = models.OneToOneField(SCHOOL, on_delete=models.CASCADE, related_name='payroll_settings')
    dual_control = models.BooleanField(
        'Double contrôle', default=True,
        help_text="L’auteur d’une configuration, d’une paie ou d’un paiement ne peut pas l’approuver lui-même.")
    proration = models.CharField('Proratisation', max_length=10, default='calendar', choices=[
        ('calendar', 'Jours calendaires du mois'), ('thirtieth', 'Trentièmes')])
    max_deduction_percent = models.DecimalField(
        'Plafond des retenues non obligatoires (% du net avant retenues)', max_digits=5, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='À fixer avec le responsable de paie. Décret n° 2014-370 : 33 % pour une saisie, 35 à 57 % pour une cession '
                  'à l’employeur selon le salaire. Sans plafond, un avertissement est affiché.')
    require_cnps_number = models.BooleanField('N° CNPS obligatoire avant émission', default=True)
    accounts_validated_by = author(verbose_name='Plan de comptes validé par')
    accounts_validated_at = models.DateTimeField(null=True, blank=True)

    @classmethod
    def of(cls, institute):
        return cls.objects.get_or_create(institute=institute)[0]


class PayrollRight(SchoolOwned):
    """Habilitation individuelle, en plus ou à la place de celles du rôle."""
    CAPABILITIES = [
        ('staff', 'RH : dossiers, contrats, absences'),
        ('salary', 'Préparer les configurations salariales'),
        ('salary_approve', 'Approuver les configurations salariales'),
        ('hours', 'Valider les heures des enseignants'),
        ('compute', 'Rubriques, calcul et contrôle de la paie'),
        ('scales', 'Valider les barèmes réglementaires'),
        ('approve', 'Approuver la paie et émettre les bulletins'),
        ('pay_authorize', 'Autoriser les paiements'),
        ('pay_execute', 'Exécuter les paiements autorisés'),
        ('accounting', 'Comptabilité et déclarations'),
        ('reports', 'Synthèses de la masse salariale'),
        ('rights', 'Gérer ces habilitations'),
    ]
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='payroll_rights')
    capability = models.CharField('Habilitation', max_length=16, choices=CAPABILITIES)
    granted = models.BooleanField('Accordée', default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'user', 'capability'], name='payroll_right_once')]


class StaffFile(SchoolOwned):
    FUNCTIONS = [
        ('enseignant', 'Enseignant'), ('directeur', 'Directeur'), ('directeur_etudes', 'Directeur des études'),
        ('educateur', 'Éducateur'), ('secretaire', 'Secrétaire'), ('comptable', 'Comptable'),
        ('caissier', 'Caissier'), ('econome', 'Économe'), ('informaticien', 'Informaticien'),
        ('securite', 'Agent de sécurité'), ('entretien', 'Agent d’entretien'), ('chauffeur', 'Chauffeur'),
        ('autre', 'Autre personnel')]
    STATUSES = [('active', 'Actif'), ('suspended', 'Suspendu'), ('left', 'Sorti')]
    user = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name='staff_files',
                             verbose_name='Compte utilisateur')
    teacher = models.ForeignKey('teachers.Teacher', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='staff_files', verbose_name='Fiche enseignant')
    matricule = models.CharField('Matricule', max_length=50)
    civility = models.CharField('Civilité', max_length=12, blank=True, choices=[
        ('monsieur', 'Monsieur'), ('madame', 'Madame'), ('mademoiselle', 'Mademoiselle')])
    last_name = models.CharField('Nom', max_length=100)
    first_names = models.CharField('Prénoms', max_length=150, blank=True)
    sex = models.CharField('Sexe', max_length=1, blank=True, choices=[('M', 'Masculin'), ('F', 'Féminin')])
    birth_date = models.DateField('Date de naissance', null=True, blank=True)
    birth_place = models.CharField('Lieu de naissance', max_length=100, blank=True)
    nationality = models.CharField('Nationalité', max_length=80, blank=True)
    address = models.CharField('Adresse', max_length=200, blank=True)
    phone = models.CharField('Téléphone', max_length=30, blank=True)
    email = models.EmailField('Adresse électronique', blank=True)
    marital_status = models.CharField('Situation matrimoniale', max_length=12, blank=True, choices=[
        ('single', 'Célibataire'), ('married', 'Marié(e)'), ('divorced', 'Divorcé(e)'), ('widowed', 'Veuf(ve)')])
    children = models.PositiveSmallIntegerField('Enfants à charge', default=0)
    tax_parts = models.DecimalField(
        'Parts fiscales', max_digits=3, decimal_places=1, default=1,
        validators=[MinValueValidator(1), MaxValueValidator(5)])
    tax_parts_justified = models.BooleanField(
        'Charges de famille justifiées', default=False,
        help_text='Sans justificatif, l’impôt est calculé avec une seule part.')
    cmu_covered = models.PositiveSmallIntegerField(
        'Personnes couvertes par la CMU', default=1, help_text='Salarié compris.')
    id_type = models.CharField('Type de pièce', max_length=40, blank=True)
    id_number_secret = models.TextField(editable=False, blank=True)
    cnps_number = models.CharField('N° CNPS', max_length=40, blank=True)
    function = models.CharField('Fonction', max_length=20, choices=FUNCTIONS, default='autre')
    job_title = models.CharField('Intitulé du poste', max_length=120, blank=True)
    service = models.CharField('Service', max_length=80, blank=True)
    department = models.CharField('Département', max_length=80, blank=True)
    subject = models.CharField('Matière enseignée', max_length=100, blank=True)
    category = models.CharField('Catégorie professionnelle', max_length=60, blank=True)
    classification = models.CharField('Classification conventionnelle', max_length=60, blank=True)
    qualification = models.CharField('Qualification ou diplôme', max_length=100, blank=True)
    hire_date = models.DateField('Date d’embauche', null=True, blank=True)
    status = models.CharField('Statut', max_length=10, choices=STATUSES, default='active')
    exit_date = models.DateField('Date de sortie', null=True, blank=True)
    cost_center = models.CharField('Centre de coût', max_length=40, blank=True)

    class Meta:
        ordering = ['last_name', 'first_names', 'matricule']
        constraints = [
            models.UniqueConstraint(fields=['institute', 'matricule'], name='staff_matricule_once'),
            models.UniqueConstraint(fields=['institute', 'user'], name='staff_user_once'),
            models.UniqueConstraint(fields=['institute', 'teacher'], name='staff_teacher_once'),
        ]
        indexes = [models.Index(fields=['institute', 'status'], name='staff_school_status')]

    def __str__(self):
        return f'{self.name} ({self.matricule})'

    @property
    def name(self):
        return ' '.join(filter(None, (self.last_name, self.first_names)))

    @property
    def id_number(self):
        return crypto.decrypt(self.id_number_secret)

    @id_number.setter
    def id_number(self, value):
        self.id_number_secret = crypto.encrypt(value)

    @property
    def effective_parts(self):
        return self.tax_parts if self.tax_parts_justified else Decimal(1)

    def seniority_years(self, on):
        if not self.hire_date or self.hire_date > on:
            return 0
        return on.year - self.hire_date.year - ((on.month, on.day) < (self.hire_date.month, self.hire_date.day))

    def clean(self):
        if self.status == 'left' and not self.exit_date:
            raise ValidationError({'exit_date': 'Indiquez la date de sortie.'})
        if self.exit_date and self.hire_date and self.exit_date < self.hire_date:
            raise ValidationError({'exit_date': 'La sortie précède l’embauche.'})


class StaffDocument(SchoolOwned):
    """Pièces chiffrées en base : elles ne passent jamais par le dossier public des médias."""
    KINDS = [('photo', 'Photo'), ('identity', 'Pièce d’identité'), ('family', 'Justificatif de charges de famille'),
             ('contract', 'Document contractuel'), ('deduction', 'Justificatif de retenue'),
             ('expense', 'Justificatif de frais'), ('other', 'Autre')]
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='documents')
    kind = models.CharField('Nature', max_length=12, choices=KINDS)
    filename = models.CharField(max_length=150)
    content_type = models.CharField(max_length=60)
    content = models.BinaryField(editable=False)
    uploaded_by = author()

    class Meta:
        ordering = ['-created']


class StaffContract(SchoolOwned):
    TYPES = [('cdi', 'CDI'), ('cdd', 'CDD'), ('vacation', 'Vacation'), ('stage', 'Stage'),
             ('apprentissage', 'Apprentissage'), ('autre', 'Autre')]
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='contracts')
    kind = models.CharField('Type de contrat', max_length=14, choices=TYPES)
    start = models.DateField('Début')
    end = models.DateField('Fin', null=True, blank=True)
    weekly_hours = quantity('Durée hebdomadaire (heures)')
    monthly_hours = quantity('Volume horaire mensuel')
    renewal_note = models.CharField('Situation à l’échéance', max_length=200, blank=True)
    created_by = author()

    class Meta:
        ordering = ['-start', '-pk']

    def clean(self):
        if self.end and self.start and self.end < self.start:
            raise ValidationError({'end': 'La fin précède le début.'})
        if self.kind == 'cdd' and not self.end:
            raise ValidationError({'end': 'Un CDD doit avoir une date de fin.'})
        if self.staff_id and self.start:
            others = StaffContract.objects.filter(staff_id=self.staff_id).exclude(pk=self.pk).filter(
                Q(end=None) | Q(end__gte=self.start))
            if self.end:
                others = others.filter(start__lte=self.end)
            if others.exists():
                raise ValidationError('Ce contrat chevauche un contrat existant. Clôturez d’abord le précédent.')


class SalaryGrid(SchoolOwned):
    name = models.CharField('Nom', max_length=120)
    function = models.CharField('Fonction', max_length=20, choices=StaffFile.FUNCTIONS, blank=True)
    category = models.CharField('Catégorie professionnelle', max_length=60, blank=True)
    echelon = models.CharField('Échelon', max_length=30, blank=True)
    min_seniority = models.PositiveSmallIntegerField('Ancienneté minimale (années)', default=0)
    qualification = models.CharField('Qualification ou diplôme', max_length=100, blank=True)
    contract_type = models.CharField('Type de contrat', max_length=14, choices=StaffContract.TYPES, blank=True)
    responsibility = models.CharField('Niveau de responsabilité', max_length=60, blank=True)
    convention = models.CharField('Convention collective', max_length=150, blank=True)
    conventional_minimum = money('Minimum conventionnel (FCFA)', null=True, blank=True, default=None)
    base_salary = money('Salaire de base')
    hourly_rate = money('Taux horaire')
    contractual_hours = quantity('Heures contractuelles')
    effective_from = models.DateField('Applicable depuis', default=timezone.localdate)
    active = models.BooleanField('Active', default=True)
    created_by = author()

    class Meta:
        ordering = ['name', '-effective_from']

    def __str__(self):
        return self.name

    def clean(self):
        if self.conventional_minimum and self.base_salary and self.base_salary < self.conventional_minimum:
            raise ValidationError({'base_salary': 'Le salaire est inférieur au minimum conventionnel de la grille.'})


class SalaryProfile(SchoolOwned):
    """Une version de rémunération. Une version approuvée n’est jamais modifiée."""
    MODES = [('fixed', 'Fixe mensuelle'), ('hourly', 'Horaire ou variable'), ('daily', 'Journalière'),
             ('mixed', 'Mixte')]
    METHODS = [('virement', 'Virement bancaire'), ('mobile_money', 'Mobile Money'), ('especes', 'Espèces'),
               ('cheque', 'Chèque')]
    STATUSES = [('draft', 'À approuver'), ('approved', 'Approuvée'), ('rejected', 'Refusée')]
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='salaries')
    grid = models.ForeignKey(SalaryGrid, on_delete=models.PROTECT, null=True, blank=True, verbose_name='Grille')
    effective_from = models.DateField('Date d’effet')
    mode = models.CharField('Mode de rémunération', max_length=8, choices=MODES, default='fixed')
    frequency = models.CharField('Fréquence', max_length=10, default='monthly', choices=[('monthly', 'Mensuelle')])
    currency = models.CharField('Devise', max_length=3, default='XOF', choices=[('XOF', 'Franc CFA (XOF)')])
    base_salary = money('Salaire mensuel de base')
    hourly_rate = money('Salaire horaire')
    daily_rate = money('Salaire journalier')
    course_rate = money('Tarif par heure de cours')
    vacation_rate = money('Tarif par heure de vacation')
    replacement_rate = money('Tarif de remplacement')
    supervision_rate = money('Tarif de surveillance')
    contractual_hours = quantity('Heures contractuelles par mois')
    contractual_days = quantity('Jours contractuels par mois')
    payment_method = models.CharField('Mode de paiement', max_length=14, choices=METHODS, default='virement')
    bank_name = models.CharField('Banque', max_length=80, blank=True)
    bank_account_secret = models.TextField(blank=True, editable=False)
    momo_operator = models.CharField('Opérateur Mobile Money', max_length=20, blank=True, choices=[
        ('orange', 'Orange Money'), ('mtn', 'MTN MoMo'), ('moov', 'Moov Money'), ('wave', 'Wave')])
    momo_number_secret = models.TextField(blank=True, editable=False)
    account = models.CharField('Compte de rémunération', max_length=12, blank=True)
    reason = models.CharField('Motif', max_length=250)
    status = models.CharField('Statut', max_length=8, choices=STATUSES, default='draft')
    created_by = author()
    approved_by = author()
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-effective_from', '-pk']
        indexes = [models.Index(fields=['institute', 'status', 'effective_from'], name='salary_school_state')]

    @property
    def bank_account(self):
        return crypto.decrypt(self.bank_account_secret)

    @bank_account.setter
    def bank_account(self, value):
        self.bank_account_secret = crypto.encrypt(value)

    @property
    def momo_number(self):
        return crypto.decrypt(self.momo_number_secret)

    @momo_number.setter
    def momo_number(self, value):
        self.momo_number_secret = crypto.encrypt(value)

    def clean(self):
        rates = (self.hourly_rate, self.course_rate, self.vacation_rate, self.replacement_rate, self.supervision_rate)
        if self.mode in ('fixed', 'mixed') and not self.base_salary:
            raise ValidationError({'base_salary': 'Indiquez le salaire mensuel de base.'})
        if self.mode in ('hourly', 'mixed') and not any(rates):
            raise ValidationError({'hourly_rate': 'Indiquez au moins un tarif horaire.'})
        if self.mode == 'daily' and not self.daily_rate:
            raise ValidationError({'daily_rate': 'Indiquez le salaire journalier.'})

    def save(self, *args, **kwargs):
        if self.pk and SalaryProfile.objects.filter(pk=self.pk).exclude(status='draft').exists():
            raise ValidationError('Une configuration approuvée ou refusée ne se modifie pas. Créez une nouvelle version.')
        super().save(*args, **kwargs)


class Rubric(SchoolOwned):
    KINDS = [('bonus', 'Prime'), ('allowance', 'Indemnité'), ('benefit', 'Avantage en nature'),
             ('reimbursement', 'Remboursement de frais justifiés')]
    CALCS = [('fixed', 'Montant fixe'), ('percent', 'Pourcentage du salaire de base'),
             ('quantity', 'Quantité × montant unitaire'), ('seniority', 'Ancienneté (barème validé)')]
    TREATMENTS = [('full', 'Soumis en totalité'), ('exempt', 'Exonéré'), ('cap', 'Exonéré jusqu’au plafond')]
    code = models.CharField('Code', max_length=20)
    label = models.CharField('Libellé', max_length=100)
    kind = models.CharField('Nature', max_length=14, choices=KINDS)
    calc = models.CharField('Calcul', max_length=10, choices=CALCS, default='fixed')
    amount = money('Montant ou montant unitaire')
    percent = models.DecimalField('Pourcentage', max_digits=6, decimal_places=3, default=0, validators=POSITIVE)
    permanent = models.BooleanField('Permanente', default=True)
    month = models.PositiveSmallIntegerField(
        'Mois de versement', null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(12)],
        help_text='Pour une prime annuelle. Vide : chaque mois.')
    start = models.DateField('Début', null=True, blank=True)
    end = models.DateField('Fin', null=True, blank=True)
    conditions = models.CharField('Conditions d’attribution', max_length=250, blank=True)
    tax_treatment = models.CharField('Traitement fiscal', max_length=6, choices=TREATMENTS, default='full')
    tax_cap = money('Plafond d’exonération fiscale')
    social_treatment = models.CharField('Traitement social', max_length=6, choices=TREATMENTS, default='full')
    social_cap = money('Plafond d’exonération sociale')
    exemption_reference = models.CharField('Référence légale de l’exonération', max_length=200, blank=True)
    ceiling = money('Montant maximal', null=True, blank=True, default=None)
    prorate = models.BooleanField('Proratiser', default=False)
    replaces = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='Remplace la rubrique en espèces',
        help_text='Empêche de verser en espèces un avantage déjà fourni en nature.')
    account_key = models.CharField('Compte comptable', max_length=20, blank=True, help_text='Vide : compte de la nature.')
    active = models.BooleanField('Active', default=True)

    class Meta:
        ordering = ['kind', 'label']
        constraints = [models.UniqueConstraint(fields=['institute', 'code'], name='rubric_code_once')]

    def __str__(self):
        return self.label

    def clean(self):
        if self.kind != 'reimbursement' and not self.exemption_reference and 'full' != self.tax_treatment:
            raise ValidationError({'exemption_reference': 'Une exonération doit citer sa référence légale.'})
        if self.kind != 'reimbursement' and not self.exemption_reference and 'full' != self.social_treatment:
            raise ValidationError({'exemption_reference': 'Une exonération doit citer sa référence légale.'})


class StaffRubric(SchoolOwned):
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='rubrics')
    rubric = models.ForeignKey(Rubric, on_delete=models.PROTECT, related_name='assignments', verbose_name='Rubrique')
    amount = money('Montant', null=True, blank=True, default=None, help_text='Vide : montant du catalogue.')
    percent = models.DecimalField('Pourcentage', max_digits=6, decimal_places=3, null=True, blank=True, validators=POSITIVE)
    quantity = quantity('Quantité', default=1)
    start = models.DateField('Début')
    end = models.DateField('Fin', null=True, blank=True)
    reason = models.CharField('Motif ou justificatif', max_length=250, blank=True)
    status = models.CharField('Statut', max_length=8, choices=SalaryProfile.STATUSES, default='draft')
    created_by = author()
    approved_by = author()
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['rubric__kind', 'rubric__label', '-start']

    def clean(self):
        if self.end and self.start and self.end < self.start:
            raise ValidationError({'end': 'La fin précède le début.'})
        if self.rubric_id and self.rubric.kind == 'reimbursement' and not self.reason:
            raise ValidationError({'reason': 'Un remboursement exige la référence du justificatif.'})
        if self.rubric_id and not self.rubric.permanent and not self.end:
            raise ValidationError({'end': 'Une rubrique exceptionnelle doit avoir une date de fin.'})


class RegulatoryScale(SchoolOwned):
    """Barème légal versionné. Une version validée est immuable."""
    KINDS = [('its', 'Impôt sur les traitements et salaires'), ('contribution', 'Cotisation ou taxe'),
             ('smig', 'Salaire minimum'), ('seniority', 'Prime d’ancienneté')]
    STATUSES = [('proposed', 'À valider'), ('validated', 'Validé'), ('withdrawn', 'Retiré')]
    code = models.CharField('Code', max_length=20)
    label = models.CharField('Libellé', max_length=120)
    kind = models.CharField('Nature', max_length=12, choices=KINDS)
    version = models.PositiveSmallIntegerField(default=1)
    valid_from = models.DateField('Applicable depuis')
    valid_to = models.DateField('Applicable jusqu’au', null=True, blank=True)
    parameters = models.JSONField('Paramètres')
    beneficiary = models.CharField('Organisme bénéficiaire', max_length=80, blank=True)
    source = models.URLField('Source', max_length=500)
    legal_reference = models.CharField('Référence juridique', max_length=250)
    note = models.TextField('Points à vérifier', blank=True)
    status = models.CharField('Statut', max_length=10, choices=STATUSES, default='proposed')
    created_by = author()
    validated_by = author()
    validated_at = models.DateTimeField(null=True, blank=True)
    validator_name = models.CharField('Professionnel ayant validé', max_length=150, blank=True)
    validator_reference = models.CharField('Qualité et référence de l’avis', max_length=200, blank=True)

    class Meta:
        ordering = ['kind', 'code', '-valid_from', '-version']
        constraints = [models.UniqueConstraint(fields=['institute', 'code', 'version'], name='scale_version_once')]

    def __str__(self):
        return f'{self.label} v{self.version}'

    def clean(self):
        from .engine import check_parameters
        if self.valid_to and self.valid_from and self.valid_to < self.valid_from:
            raise ValidationError({'valid_to': 'La fin précède le début.'})
        try:
            check_parameters(self.kind, self.parameters)
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            raise ValidationError({'parameters': f'Paramètres incorrects : {error}'}) from None

    def save(self, *args, **kwargs):
        if self.pk:
            old = RegulatoryScale.objects.filter(pk=self.pk).exclude(status='proposed').first()
            if old and any(getattr(old, f) != getattr(self, f) for f in (
                    'code', 'kind', 'version', 'valid_from', 'parameters', 'source', 'legal_reference')):
                raise ValidationError('Un barème validé ne se modifie pas. Créez une nouvelle version.')
        super().save(*args, **kwargs)


class StaffDeduction(SchoolOwned):
    KINDS = [('advance', 'Avance sur salaire'), ('acompte', 'Acompte'), ('loan', 'Prêt au personnel'),
             ('garnishment', 'Saisie sur rémunération'), ('voluntary', 'Cotisation facultative'),
             ('adjustment', 'Régularisation'), ('other', 'Autre retenue légalement justifiée')]
    STATUSES = [('draft', 'À autoriser'), ('approved', 'Autorisée'), ('rejected', 'Refusée'),
                ('stopped', 'Arrêtée'), ('settled', 'Soldée')]
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='deductions', verbose_name='Salarié')
    kind = models.CharField('Nature', max_length=12, choices=KINDS)
    total = money('Montant initial', default=None)
    monthly = money('Montant mensuel', default=None)
    installments = models.PositiveSmallIntegerField('Nombre d’échéances', default=1, validators=[MinValueValidator(1)])
    start = models.DateField('Début')
    end = models.DateField('Fin', null=True, blank=True)
    reason = models.CharField('Justification', max_length=250)
    legal_basis = models.CharField(
        'Base légale ou accord', max_length=200, blank=True,
        help_text='Obligatoire pour une saisie, une cotisation, une régularisation ou une autre retenue.')
    document = models.ForeignKey(StaffDocument, on_delete=models.PROTECT, null=True, blank=True,
                                 verbose_name='Pièce justificative')
    paid_out = models.BooleanField('Somme déjà versée au salarié', default=False)
    status = models.CharField('Statut', max_length=8, choices=STATUSES, default='draft')
    created_by = author()
    approved_by = author()
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['staff', 'start', 'pk']

    @property
    def repaid(self):
        return sum((r.amount for r in self.repayments.all()), ZERO)

    @property
    def balance(self):
        return max(ZERO, self.total - self.repaid)

    def clean(self):
        if self.total is not None and self.monthly is not None:
            if self.total <= 0 or self.monthly <= 0:
                raise ValidationError('Les montants doivent être positifs.')
            if self.monthly > self.total:
                raise ValidationError({'monthly': 'La mensualité dépasse le montant initial.'})
            if self.installments and self.monthly * self.installments < self.total:
                raise ValidationError({'installments': 'Les échéances ne couvrent pas le montant initial.'})
        if self.kind in ('garnishment', 'voluntary', 'adjustment', 'other') and not self.legal_basis:
            raise ValidationError({'legal_basis': 'Indiquez la base légale ou l’accord écrit.'})
        if any(word in (self.reason or '').casefold() for word in ('sanction', 'amende', 'punition')):
            raise ValidationError({'reason': 'Les sanctions pécuniaires sont interdites sur la paie.'})


class MonthlyVariable(SchoolOwned):
    KINDS = [
        ('course', 'Heures de cours'), ('vacation', 'Heures de vacation'), ('overtime', 'Heures supplémentaires'),
        ('replacement', 'Heures de remplacement'), ('supervision', 'Heures de surveillance'),
        ('days', 'Jours travaillés'), ('absence', 'Absence non rémunérée (jours)'),
        ('unpaid_leave', 'Congé sans solde (jours)'), ('paid_leave', 'Congé payé (jours)'),
        ('late', 'Retards (minutes, information)'), ('arrears', 'Rappel de salaire (FCFA)')]
    HOURS = ('course', 'vacation', 'overtime', 'replacement', 'supervision')
    PRESENCE = ('days', 'absence', 'unpaid_leave', 'paid_leave', 'late')
    STATUSES = [('draft', 'À valider'), ('validated', 'Validé'), ('rejected', 'Refusé')]
    staff = models.ForeignKey(StaffFile, on_delete=models.CASCADE, related_name='variables', verbose_name='Salarié')
    period = models.DateField('Mois')
    kind = models.CharField('Élément', max_length=14, choices=KINDS)
    value = models.DecimalField('Quantité ou montant', max_digits=12, decimal_places=2, validators=POSITIVE)
    rate = money('Tarif unitaire', null=True, blank=True, default=None,
                 help_text='Vide : tarif de la configuration. Obligatoire pour les heures supplémentaires.')
    source = models.CharField(max_length=12, default='manual', choices=[
        ('manual', 'Saisie'), ('timetable', 'Emploi du temps'), ('attendance', 'Présences'), ('import', 'Import')])
    note = models.CharField('Motif', max_length=200, blank=True)
    status = models.CharField('Statut', max_length=9, choices=STATUSES, default='draft')
    created_by = author()
    validated_by = author()
    validated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['staff', 'kind']
        constraints = [models.UniqueConstraint(fields=['staff', 'period', 'kind'], name='variable_once')]
        indexes = [models.Index(fields=['institute', 'period', 'status'], name='variable_school_month')]

    @property
    def capability(self):
        return 'hours' if self.kind in self.HOURS else 'staff' if self.kind in self.PRESENCE else 'compute'

    def clean(self):
        if self.kind == 'overtime' and not self.rate:
            raise ValidationError({'rate': 'Indiquez le tarif majoré applicable. Il n’est pas déduit automatiquement.'})
        if self.kind in ('absence', 'arrears') and not self.note:
            raise ValidationError({'note': 'Indiquez le motif et la règle appliquée.'})


class PayrollRun(SchoolOwned):
    STATUSES = [('draft', 'En préparation'), ('computing', 'Calcul en cours'), ('computed', 'Calculée'),
                ('controlled', 'Contrôlée'), ('approved', 'Approuvée'), ('issuing', 'Émission en cours'),
                ('issued', 'Bulletins émis'), ('cancelled', 'Annulée')]
    period = models.DateField('Mois')
    kind = models.CharField(max_length=10, default='ordinary', choices=[
        ('ordinary', 'Paie mensuelle'), ('correction', 'Correction')])
    status = models.CharField(max_length=10, choices=STATUSES, default='draft')
    payment_date = models.DateField('Date de paiement prévue')
    reason = models.CharField('Motif', max_length=250, blank=True)
    created_by = author()
    controlled_by = author()
    controlled_at = models.DateTimeField(null=True, blank=True)
    approved_by = author()
    approved_at = models.DateTimeField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-period', '-pk']
        constraints = [models.UniqueConstraint(
            fields=['institute', 'period'], condition=Q(kind='ordinary') & ~Q(status='cancelled'),
            name='one_ordinary_run_per_month')]

    def __str__(self):
        return f'Paie {self.period:%m/%Y}'


class PayrollLine(SchoolOwned):
    STATUSES = [('pending', 'À calculer'), ('ok', 'Calculé'), ('blocked', 'Bloqué'), ('issued', 'Bulletin émis'),
                ('error', 'Erreur'), ('replaced', 'Remplacé')]
    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name='lines')
    staff = models.ForeignKey(StaffFile, on_delete=models.PROTECT, related_name='payroll_lines')
    status = models.CharField(max_length=8, choices=STATUSES, default='pending')
    result = models.JSONField(default=dict)
    gross = money('Brut')
    bonuses = money('Primes et indemnités')
    benefits = money('Avantages en nature')
    social = money('Cotisations salariales')
    tax = money('ITS')
    advances = money('Avances et retenues')
    deductions = money('Total des retenues')
    employer = money('Charges patronales')
    cost = money('Coût employeur')
    net = models.DecimalField('Net à payer', max_digits=12, decimal_places=0, default=0)
    paid = money('Payé')
    entry = models.OneToOneField('financial_documents.PayrollEntry', on_delete=models.PROTECT, null=True, blank=True,
                                 related_name='payroll_line')
    replaces = models.OneToOneField('self', on_delete=models.PROTECT, null=True, blank=True, related_name='replacement')
    computed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['staff__last_name', 'staff__first_names', 'pk']
        constraints = [models.UniqueConstraint(fields=['run', 'staff'], name='line_once_per_run')]
        indexes = [models.Index(fields=['run', 'status'], name='line_run_status')]

    @property
    def due(self):
        return self.net - self.paid


class PayrollAnomaly(models.Model):
    SEVERITIES = [('blocking', 'Bloquante'), ('warning', 'Avertissement'), ('info', 'Information')]
    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name='anomalies')
    line = models.ForeignKey(PayrollLine, on_delete=models.CASCADE, null=True, related_name='anomalies')
    severity = models.CharField(max_length=8, choices=SEVERITIES)
    code = models.CharField(max_length=30)
    message = models.CharField(max_length=300)

    class Meta:
        ordering = ['severity', 'pk']


class DeductionRepayment(TimeStampedModel):
    deduction = models.ForeignKey(StaffDeduction, on_delete=models.PROTECT, related_name='repayments')
    line = models.ForeignKey(PayrollLine, on_delete=models.CASCADE, related_name='repayments')
    amount = money('Montant')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['deduction', 'line'], name='repayment_once_per_line')]


class PaymentBatch(SchoolOwned):
    STATUSES = [('prepared', 'À autoriser'), ('authorized', 'Autorisé'), ('closed', 'Clôturé'), ('cancelled', 'Annulé')]
    run = models.ForeignKey(PayrollRun, on_delete=models.PROTECT, related_name='batches')
    method = models.CharField(max_length=14, choices=SalaryProfile.METHODS)
    status = models.CharField(max_length=10, choices=STATUSES, default='prepared')
    prepared_by = author()
    authorized_by = author()
    authorized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']


class SalaryPayment(SchoolOwned):
    STATUSES = [('prepared', 'Préparé'), ('confirmed', 'Payé'), ('failed', 'Échoué'), ('cancelled', 'Annulé')]
    batch = models.ForeignKey(PaymentBatch, on_delete=models.PROTECT, related_name='payments')
    line = models.ForeignKey(PayrollLine, on_delete=models.PROTECT, related_name='payments')
    amount = money('Montant')
    status = models.CharField(max_length=9, choices=STATUSES, default='prepared')
    reference = models.CharField('Référence de transaction', max_length=80, blank=True)
    failure = models.CharField('Motif d’échec', max_length=200, blank=True)
    confirmed_by = author()
    paid_on = models.DateField(null=True, blank=True)
    reconciled_on = models.DateField('Rapproché le', null=True, blank=True)
    expense = models.OneToOneField('school_modules.SchoolExpense', on_delete=models.PROTECT, null=True, blank=True,
                                   related_name='salary_payment')

    class Meta:
        ordering = ['line__staff__last_name', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['line'], condition=Q(status='prepared'), name='one_pending_payment_per_line'),
            models.UniqueConstraint(fields=['batch', 'line'], name='payment_once_per_batch'),
        ]


class AccountMapping(SchoolOwned):
    key = models.CharField(max_length=20)
    label = models.CharField('Opération', max_length=120)
    account = models.CharField('Compte', max_length=12)

    class Meta:
        ordering = ['account']
        constraints = [models.UniqueConstraint(fields=['institute', 'key'], name='account_key_once')]


class JournalEntry(SchoolOwned):
    """Écriture comptable. Équilibrée à la création, puis jamais modifiée : on l’extourne."""
    date = models.DateField()
    journal = models.CharField(max_length=6, choices=[('PAIE', 'Paie'), ('TRES', 'Trésorerie'), ('OD', 'Opérations diverses')])
    key = models.CharField(max_length=80)
    label = models.CharField(max_length=200)
    run = models.ForeignKey(PayrollRun, on_delete=models.PROTECT, null=True, related_name='entries')
    reversal_of = models.OneToOneField('self', on_delete=models.PROTECT, null=True, related_name='reversal')
    created_by = author()

    class Meta:
        ordering = ['date', 'pk']
        constraints = [models.UniqueConstraint(fields=['institute', 'key'], name='journal_key_once')]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('Une écriture ne se modifie pas. Passez une écriture d’extourne.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Une écriture ne se supprime pas. Passez une écriture d’extourne.')


class JournalItem(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name='items')
    account = models.CharField(max_length=12, db_index=True)
    label = models.CharField(max_length=150)
    debit = money('Débit')
    credit = money('Crédit')
    cost_center = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ['pk']
        constraints = [models.CheckConstraint(
            check=Q(debit=0, credit__gt=0) | Q(credit=0, debit__gt=0), name='journal_item_one_side')]


class Declaration(SchoolOwned):
    STATUSES = [('prepared', 'Préparée'), ('filed', 'Déposée'), ('paid', 'Déposée et réglée')]
    period = models.DateField('Mois')
    code = models.CharField(max_length=20)
    label = models.CharField(max_length=120)
    beneficiary = models.CharField(max_length=80, blank=True)
    base = money('Assiette')
    employee_amount = money('Part salariale')
    employer_amount = money('Part patronale')
    status = models.CharField(max_length=8, choices=STATUSES, default='prepared')
    due_date = models.DateField('Échéance', null=True, blank=True)
    filed_on = models.DateField('Déposée le', null=True, blank=True)
    filing_reference = models.CharField('Référence du dépôt', max_length=100, blank=True)
    payment_reference = models.CharField('Référence du règlement', max_length=100, blank=True)
    updated_by = author()

    class Meta:
        ordering = ['-period', 'label']
        constraints = [models.UniqueConstraint(fields=['institute', 'period', 'code'], name='declaration_once')]

    @property
    def total(self):
        return self.employee_amount + self.employer_amount


class PayslipNotice(SchoolOwned):
    line = models.ForeignKey(PayrollLine, on_delete=models.CASCADE, related_name='notices')
    channel = models.CharField(max_length=8, choices=[('internal', 'Espace personnel'), ('email', 'E-mail'), ('sms', 'SMS')])
    status = models.CharField(max_length=9, default='pending', choices=[
        ('pending', 'En attente'), ('sent', 'Transmis'), ('failed', 'Échec'), ('uncertain', 'À vérifier'),
        ('missing', 'Coordonnée absente')])
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['line', 'channel'], name='notice_once_per_channel')]


class PayrollBudget(SchoolOwned):
    month = models.DateField('Mois')
    amount = money('Budget')

    class Meta:
        ordering = ['month']
        constraints = [models.UniqueConstraint(fields=['institute', 'month'], name='budget_once_per_month')]


class PayrollImport(SchoolOwned):
    filename = models.CharField(max_length=150)
    payload_secret = models.TextField()
    summary = models.JSONField(default=dict)
    errors = models.JSONField(default=list)
    applied_at = models.DateTimeField(null=True, blank=True)
    created_by = author()


class PayrollAudit(models.Model):
    institute = models.ForeignKey(SCHOOL, on_delete=models.CASCADE, related_name='+')
    created = models.DateTimeField(default=timezone.now, db_index=True)
    user = author()
    action = models.CharField(max_length=40)
    target = models.CharField(max_length=60)
    target_id = models.PositiveBigIntegerField(null=True)
    staff = models.ForeignKey(StaffFile, on_delete=models.SET_NULL, null=True, related_name='audits')
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    reason = models.CharField(max_length=250, blank=True)
    ip = models.CharField(max_length=45, blank=True)

    class Meta:
        ordering = ['-created', '-pk']

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('Le journal d’audit ne se modifie pas.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Le journal d’audit ne se supprime pas.')
