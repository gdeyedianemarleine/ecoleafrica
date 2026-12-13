import hashlib
import hmac
import uuid
from datetime import date, datetime
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from model_utils.models import TimeStampedModel

from .payroll_rules import (
    CNPS_EMPLOYEE_RATE,
    CNPS_BASE_PLAFONNED,
    CNPS_MAX_SALAIRE,
    CNPS_EMPLOYER_RATE_DEFAULT,
    compute_cnps_employee,
    compute_its_tax,
    compute_cmu_employee,
)


DOC_TYPE_RECEIPT = 'receipt'
DOC_TYPE_PAYSLIP = 'payslip'
DOC_TYPE_CHOICES = (
    (DOC_TYPE_RECEIPT, 'Reçu de paiement'),
    (DOC_TYPE_PAYSLIP, 'Bulletin de paie'),
)

PAPER_FORMAT_CHOICES = (
    ('A4_PORTRAIT', 'A4 Portrait (210 × 297 mm)'),
    ('A4_LANDSCAPE', 'A4 Paysage (297 × 210 mm)'),
    ('A5_PORTRAIT', 'A5 Portrait (148 × 210 mm)'),
    ('A5_LANDSCAPE', 'A5 Paysage (210 × 148 mm)'),
    ('A6_PORTRAIT', 'A6 Portrait (105 × 148 mm)'),
    ('THERMAL_80', 'Thermique 80 mm (Ticket de caisse)'),
    ('THERMAL_58', 'Thermique 58 mm (Ticket compact)'),
)

FONT_FAMILY_CHOICES = (
    ('Helvetica', 'Helvetica (Sans-serif moderne)'),
    ('Times-Roman', 'Times (Classique serif)'),
    ('Courier', 'Courier (Chasse fixe / Ticket)'),
)

BORDER_STYLE_CHOICES = (
    ('rounded', 'Arrondi moderne (Recommandé)'),
    ('square', 'Angulaire classique'),
    ('minimal', 'Minimaliste épuré'),
)

DEFAULT_RECEIPT_OPTIONAL_FIELDS = {
    'show_national_matricule': True,
    'show_payer_info': True,
    'show_next_due_date': True,
    'show_observations': True,
    'show_qr_code': True,
    'show_stamp': True,
    'show_amount_in_words': True,
    'show_cashier_name': True,
    'show_fee_breakdown': True,
    'show_payer_signature': True,
    'show_student_status': True,
}

DEFAULT_PAYSLIP_OPTIONAL_FIELDS = {
    'show_cnps_numbers': True,
    'show_tax_number': True,
    'show_employer_charges': True,
    'show_amount_in_words': True,
    'show_observations': True,
    'show_qr_code': True,
    'show_stamp': True,
    'show_employee_signature': True,
    'show_overtime': True,
    'show_benefits_in_kind': True,
    'show_professional_category': True,
}


class FinancialDocumentTemplate(TimeStampedModel):
    """
    Modèle de mise en page et d'identité visuelle par établissement.
    La personnalisation visuelle ne modifie jamais les données financières validées
    ni les mentions réglementaires obligatoires.
    """
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='financial_doc_templates',
    )
    doc_type = models.CharField(
        max_length=20,
        choices=DOC_TYPE_CHOICES,
        default=DOC_TYPE_RECEIPT,
    )
    name = models.CharField(max_length=120, default='Modèle officiel')
    is_default = models.BooleanField(default=True)

    # Format & orientation
    paper_format = models.CharField(
        max_length=20,
        choices=PAPER_FORMAT_CHOICES,
        default='A5_LANDSCAPE',
    )
    two_up_a5_on_a4 = models.BooleanField(
        default=False,
        help_text='Imprimer deux reçus A5 paysage sur une feuille A4 portrait.',
    )

    # Identité visuelle (Bleu nuit & Vert turquoise par défaut)
    logo = models.ImageField(
        upload_to='financial_docs/logos/',
        blank=True,
        null=True,
        help_text="Logo spécifique pour les documents financiers (fallback sur le logo de l'établissement).",
    )
    stamp_image = models.ImageField(
        upload_to='financial_docs/stamps/',
        blank=True,
        null=True,
        help_text="Cachet officiel de l'établissement.",
    )
    signature_image = models.ImageField(
        upload_to='financial_docs/signatures/',
        blank=True,
        null=True,
        help_text='Signature scannée du responsable / caissier (facultatif).',
    )
    primary_color = models.CharField(
        max_length=7,
        default='#163A50',
        help_text='Couleur principale en-tête (Bleu nuit par défaut).',
    )
    secondary_color = models.CharField(
        max_length=7,
        default='#008073',
        help_text='Couleur secondaire tableaux & accents (Vert turquoise par défaut).',
    )
    accent_bg_color = models.CharField(
        max_length=7,
        default='#EAF6F4',
        help_text='Couleur de fond des bandeaux de totaux.',
    )
    font_family = models.CharField(
        max_length=30,
        choices=FONT_FAMILY_CHOICES,
        default='Helvetica',
    )
    border_style = models.CharField(
        max_length=20,
        choices=BORDER_STYLE_CHOICES,
        default='rounded',
    )

    # En-tête & mentions établissement
    school_display_name = models.CharField(max_length=200, blank=True, default='')
    school_address = models.CharField(
        max_length=255,
        blank=True,
        default="Abidjan, Côte d'Ivoire",
    )
    school_phone = models.CharField(max_length=80, blank=True, default='')
    school_email = models.EmailField(blank=True, default='')
    cnps_employer_number = models.CharField(
        max_length=60,
        blank=True,
        default='',
        verbose_name='N° CNPS employeur',
    )
    tax_number = models.CharField(
        max_length=80,
        blank=True,
        default='',
        verbose_name='N° contribuable / activité',
    )
    header_subtitle = models.CharField(
        max_length=180,
        blank=True,
        default='',
        help_text='Sous-titre dans le bandeau principal.',
    )
    footer_legal_note = models.TextField(
        blank=True,
        default='',
        help_text='Mention légale ou consigne en pied de page.',
    )

    # Numérotation automatique
    number_prefix = models.CharField(max_length=16, default='REC')

    # Champs facultatifs configurables
    optional_fields = models.JSONField(default=dict, blank=True)

    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_financial_templates',
    )

    class Meta:
        ordering = ['institute', 'doc_type', '-is_default', 'name']
        verbose_name = 'Modèle de document financier'
        verbose_name_plural = 'Modèles de documents financiers'

    def __str__(self):
        return f"{self.institute.name} — {self.get_doc_type_display()} ({self.name})"

    def get_effective_optional_fields(self):
        base = (
            dict(DEFAULT_RECEIPT_OPTIONAL_FIELDS)
            if self.doc_type == DOC_TYPE_RECEIPT
            else dict(DEFAULT_PAYSLIP_OPTIONAL_FIELDS)
        )
        if isinstance(self.optional_fields, dict):
            base.update(self.optional_fields)
        return base

    def get_effective_school_name(self):
        return (self.school_display_name or self.institute.name or 'ÉCOLE PRO AFRICA').strip()

    def get_effective_subtitle(self):
        if self.header_subtitle:
            return self.header_subtitle
        if self.doc_type == DOC_TYPE_PAYSLIP:
            return 'Personnel scolaire | Confidentiel | Montants en F CFA'
        return 'Frais scolaires | ÉCOLE PRO AFRICA'

    def get_effective_footer(self):
        if self.footer_legal_note:
            return self.footer_legal_note
        if self.doc_type == DOC_TYPE_PAYSLIP:
            return (
                "Bulletin individuel délivré conformément à l'article 32.5 du Code du travail de Côte d'Ivoire. "
                "Document confidentiel à conserver sans limitation de durée."
            )
        return "Document officiel de paiement. À conserver comme justificatif de règlement."

    def get_logo_path(self):
        if self.logo and getattr(self.logo, 'path', None):
            return self.logo.path
        if self.institute and self.institute.logo and getattr(self.institute.logo, 'path', None):
            return self.institute.logo.path
        return None

    def get_stamp_path(self):
        if self.stamp_image and getattr(self.stamp_image, 'path', None):
            return self.stamp_image.path
        return None

    def get_signature_path(self):
        if self.signature_image and getattr(self.signature_image, 'path', None):
            return self.signature_image.path
        return None

    @classmethod
    def get_or_create_default(cls, institute, doc_type, *, persist=True):
        tpl = cls.objects.filter(
            institute=institute, doc_type=doc_type, is_default=True
        ).first()
        if tpl:
            return tpl
        if doc_type == DOC_TYPE_PAYSLIP:
            defaults = {
                'name': 'Bulletin de paie officiel',
                'paper_format': 'A4_PORTRAIT',
                'number_prefix': 'BP',
                'school_display_name': institute.name,
                'header_subtitle': 'Personnel scolaire | Confidentiel | Montants en F CFA',
                'optional_fields': dict(DEFAULT_PAYSLIP_OPTIONAL_FIELDS),
            }
        else:
            defaults = {
                'name': 'Reçu de paiement officiel',
                'paper_format': 'A5_LANDSCAPE',
                'number_prefix': 'REC',
                'school_display_name': institute.name,
                'header_subtitle': 'Frais scolaires | ÉCOLE PRO AFRICA',
                'optional_fields': dict(DEFAULT_RECEIPT_OPTIONAL_FIELDS),
            }
        if not persist:
            return cls(institute=institute, doc_type=doc_type, is_default=True, **defaults)
        tpl, _ = cls.objects.get_or_create(
            institute=institute,
            doc_type=doc_type,
            is_default=True,
            defaults=defaults,
        )
        return tpl


class DocumentSequence(models.Model):
    """Compteur séquentiel atomique pour la numérotation unique par établissement."""
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='document_sequences',
    )
    doc_type = models.CharField(max_length=20, choices=DOC_TYPE_CHOICES)
    year = models.PositiveIntegerField()
    month = models.PositiveSmallIntegerField(default=0)
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ('institute', 'doc_type', 'year', 'month')
        verbose_name = 'Séquence de numérotation'

    @classmethod
    def next_document_number(cls, institute, doc_type, prefix=None, ref_date=None):
        ref_date = ref_date or timezone.localdate()
        if isinstance(ref_date, datetime):
            ref_date = ref_date.date()
        elif isinstance(ref_date, str):
            try:
                ref_date = date.fromisoformat(ref_date.strip()[:10])
            except ValueError:
                ref_date = timezone.localdate()
        year = ref_date.year
        month = ref_date.month if doc_type == DOC_TYPE_PAYSLIP else 0
        default_prefix = 'BP' if doc_type == DOC_TYPE_PAYSLIP else 'REC'
        clean_prefix = (prefix or default_prefix).strip().upper()
        school_tag = (getattr(institute, 'school_code', None) or f"E{institute.pk}").strip().upper()

        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(
                institute=institute,
                doc_type=doc_type,
                year=year,
                month=month,
                defaults={'last_number': 0},
            )
            seq.last_number += 1
            seq.save(update_fields=['last_number'])
            num = seq.last_number

        if doc_type == DOC_TYPE_PAYSLIP:
            return f"{clean_prefix}-{school_tag}-{year}-{month:02d}-{num:04d}"
        return f"{clean_prefix}-{school_tag}-{year}-{num:06d}"


class PayrollEntry(TimeStampedModel):
    """
    Fiche de paie mensuelle d'un membre du personnel scolaire (enseignant ou administratif).
    Verrouillable après validation et intégrable automatiquement aux dépenses (comptabilité).
    """
    STATUS_DRAFT = 'draft'
    STATUS_VALIDATED = 'validated'
    STATUS_PAID = 'paid'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = (
        (STATUS_DRAFT, 'Brouillon'),
        (STATUS_VALIDATED, 'Validé & Verrouillé'),
        (STATUS_PAID, 'Payé'),
        (STATUS_CANCELLED, 'Annulé'),
    )

    PAYMENT_METHOD_CHOICES = (
        ('virement', 'Virement bancaire'),
        ('mobile_money', 'Mobile Money'),
        ('especes', 'Espèces'),
        ('cheque', 'Chèque'),
    )

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='payroll_entries',
    )
    employee_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payroll_entries',
    )
    teacher = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payroll_entries',
    )

    # Identification salarié
    employee_name = models.CharField(max_length=180)
    employee_matricule = models.CharField(max_length=60, blank=True, default='')
    employee_cnps = models.CharField(max_length=60, blank=True, default='', verbose_name='N° CNPS salarié')
    employee_address = models.CharField(max_length=200, blank=True, default='Abidjan')
    employee_email = models.EmailField(blank=True, default='')
    employee_phone = models.CharField(max_length=30, blank=True, default='')
    job_title = models.CharField(max_length=120, default='Enseignant(e)')
    professional_category = models.CharField(max_length=120, blank=True, default='À renseigner')

    # Période & règlement
    period_year = models.PositiveIntegerField(default=2026)
    period_month = models.PositiveSmallIntegerField(default=1)
    payment_date = models.DateField(default=timezone.localdate)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, default='virement')
    payment_reference = models.CharField(max_length=80, blank=True, default='')

    # A. Gains (Éléments de rémunération)
    base_qty_label = models.CharField(max_length=40, default='1 mois')
    base_salary = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    primes = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    indemnites = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    overtime_hours = models.CharField(max_length=20, blank=True, default='0 h')
    overtime_amount = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    benefits_in_kind = models.DecimalField(max_digits=12, decimal_places=0, default=0)

    # B. Retenues salariales
    cnps_employee = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    its_tax = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    cmu_employee = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    salary_advance = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    other_deductions = models.DecimalField(max_digits=12, decimal_places=0, default=0)

    # C. Charges patronales (à titre d'information — distinctes du net salarié)
    cnps_employer = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    other_employer_charges = models.DecimalField(max_digits=12, decimal_places=0, default=0)

    # Totaux calculés
    gross_salary = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    total_deductions = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    net_to_pay = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    total_employer_charges = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    employer_total_cost = models.DecimalField(max_digits=12, decimal_places=0, default=0)

    observations = models.TextField(blank=True, default='')

    # Workflow & Verrouillage
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    is_locked = models.BooleanField(default=False)
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='validated_payrolls',
    )
    validated_at = models.DateTimeField(null=True, blank=True)
    linked_expense = models.OneToOneField(
        'school_modules.SchoolExpense',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payroll_entry',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_payrolls',
    )

    class Meta:
        ordering = ['-period_year', '-period_month', 'employee_name']
        indexes = [
            models.Index(fields=['institute', 'period_year', 'period_month']),
            models.Index(fields=['institute', 'status']),
        ]
        verbose_name = 'Fiche de paie'
        verbose_name_plural = 'Fiches de paie'

    FRENCH_MONTHS = {
        1: 'Janvier', 2: 'Février', 3: 'Mars', 4: 'Avril',
        5: 'Mai', 6: 'Juin', 7: 'Juillet', 8: 'Août',
        9: 'Septembre', 10: 'Octobre', 11: 'Novembre', 12: 'Décembre',
    }

    @property
    def period_label(self):
        return f"{self.FRENCH_MONTHS.get(self.period_month, self.period_month)} {self.period_year}"

    def recompute_totals(self, auto_compute_retentions=True):
        """
        Recalcule tous les totaux financiers de la fiche de paie.

        Args:
            auto_compute_retentions: Si True (défaut), écrase et recalcule automatiquement
                                     CNPS salarié, ITS et CMU à chaque enregistrement
                                     (champs readonly dans l'interface). Si False,
                                     conserve les valeurs manuelles existantes.

        Les retenues automatiques respectent les taux ivoiriens 2026:
        - CNPS salarié: 6.3% sur le salaire de base seul, plafonné à 300 000 XOF
        - ITS: barème progressif 0% à 25% selon le salaire brut
        - CMU: forfait 1 000 F CFA/mois
        """
        # Calcul des gains (éléments de rémunération)
        self.gross_salary = (
            Decimal(self.base_salary or 0)
            + Decimal(self.primes or 0)
            + Decimal(self.indemnites or 0)
            + Decimal(self.overtime_amount or 0)
            + Decimal(self.benefits_in_kind or 0)
        )

        # Calcul des retenues salariales
        if auto_compute_retentions:
            # CNPS salarié: 6.3% sur le salaire de base seul (primes exclues, article 27)
            self.cnps_employee = compute_cnps_employee(
                Decimal(self.base_salary or 0),
                Decimal(self.primes or 0)
            )

            # ITS: barème progressif sur le salaire brut
            self.its_tax = compute_its_tax(self.gross_salary)

            # CMU: forfait mensuel fixe
            self.cmu_employee = compute_cmu_employee()
        else:
            # Conserver les valeurs manuelles existantes
            self.cnps_employee = Decimal(self.cnps_employee or 0)
            self.its_tax = Decimal(self.its_tax or 0)
            self.cmu_employee = Decimal(self.cmu_employee or 0)

        # Calcul du net à payer
        self.total_deductions = (
            Decimal(self.cnps_employee or 0)
            + Decimal(self.its_tax or 0)
            + Decimal(self.cmu_employee or 0)
            + Decimal(self.salary_advance or 0)
            + Decimal(self.other_deductions or 0)
        )
        self.net_to_pay = max(Decimal(0), self.gross_salary - self.total_deductions)

        # Charges patronales
        self.total_employer_charges = (
            Decimal(self.cnps_employer or 0) + Decimal(self.other_employer_charges or 0)
        )
        self.employer_total_cost = self.gross_salary + self.total_employer_charges

    def save(self, *args, **kwargs):
        if self.pk:
            existing = PayrollEntry.objects.filter(pk=self.pk).values('is_locked').first()
            update_fields = kwargs.get('update_fields')
            allowed_when_locked = {'status', 'linked_expense', 'modified'}
            if existing and existing['is_locked']:
                if not update_fields or not set(update_fields).issubset(allowed_when_locked):
                    raise ValidationError(
                        'Cette fiche de paie est verrouillée après validation et ne peut plus être modifiée.'
                    )
        self.recompute_totals()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Paie {self.employee_name} — {self.period_label} ({self.net_to_pay} F CFA)"


class IssuedFinancialDocument(TimeStampedModel):
    """
    Archive immuable et versionnée d'un document financier émis (reçu ou bulletin de paie).
    Conserve le snapshot complet des données validées, le fichier PDF, la signature
    cryptographique QR et le suivi Original / Duplicata.
    """
    STATUS_ISSUED = 'issued'
    STATUS_CANCELLED = 'cancelled'
    STATUS_SUPERSEDED = 'superseded'
    STATUS_CHOICES = (
        (STATUS_ISSUED, 'Émis & Valide'),
        (STATUS_CANCELLED, 'Annulé'),
        (STATUS_SUPERSEDED, 'Remplacé par une nouvelle version'),
    )

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='issued_financial_documents',
    )
    doc_type = models.CharField(max_length=20, choices=DOC_TYPE_CHOICES)
    document_number = models.CharField(max_length=64, unique=True, db_index=True)
    verification_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    verification_signature = models.CharField(max_length=64, blank=True, default='')

    template = models.ForeignKey(
        FinancialDocumentTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_documents',
    )
    tuition_payment = models.ForeignKey(
        'school_modules.TuitionPayment',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_financial_documents',
    )
    payment_allocation = models.ForeignKey(
        'school_modules.PaymentAllocation',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_financial_documents',
    )
    payroll_entry = models.ForeignKey(
        PayrollEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_documents',
    )

    version = models.PositiveIntegerField(default=1)
    is_original_printed = models.BooleanField(default=False)
    print_count = models.PositiveIntegerField(default=0)
    download_count = models.PositiveIntegerField(default=0)
    is_locked = models.BooleanField(default=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ISSUED)

    amount_total = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    recipient_name = models.CharField(max_length=200, blank=True, default='')
    recipient_email = models.EmailField(blank=True, default='')
    recipient_phone = models.CharField(max_length=30, blank=True, default='')

    # Données financières et réglementaires figées au moment de l'émission
    snapshot_data = models.JSONField(default=dict)
    pdf_file = models.FileField(upload_to='financial_docs/issued/', blank=True, null=True)

    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_financial_documents',
    )
    issued_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_channel = models.CharField(max_length=30, blank=True, default='')

    class Meta:
        ordering = ['-issued_at', '-pk']
        indexes = [
            models.Index(fields=['institute', 'doc_type', '-issued_at']),
            models.Index(fields=['institute', 'status']),
        ]
        verbose_name = 'Document financier émis'
        verbose_name_plural = 'Documents financiers émis'

    def compute_hmac_signature(self):
        payload = (
            f"{self.document_number}|{self.institute_id}|{self.doc_type}|"
            f"{int(self.amount_total or 0)}|{self.verification_token}"
        ).encode('utf-8')
        secret = (settings.SECRET_KEY or 'ecole-pro-africa').encode('utf-8')
        return hmac.new(secret, payload, hashlib.sha256).hexdigest()

    def verify_integrity(self):
        expected = self.compute_hmac_signature()
        return hmac.compare_digest(self.verification_signature or '', expected)

    def save(self, *args, **kwargs):
        if not self.verification_signature:
            self.verification_signature = self.compute_hmac_signature()
        super().save(*args, **kwargs)

    @property
    def copy_status_label(self):
        return 'DUPLICATA' if self.is_original_printed else 'ORIGINAL'

    def __str__(self):
        return f"{self.document_number} ({self.get_doc_type_display()} — {self.recipient_name})"


class FinancialDocumentAuditLog(TimeStampedModel):
    """Journal d'audit immuable des générations, téléchargements, impressions, envois et vérifications."""
    ACTION_CHOICES = (
        ('generate', 'Génération document'),
        ('preview', 'Prévisualisation'),
        ('download', 'Téléchargement PDF'),
        ('print_original', 'Impression ORIGINAL'),
        ('print_duplicate', 'Réimpression DUPLICATA'),
        ('bulk_generate', 'Génération collective PDF'),
        ('send_email', 'Envoi par email'),
        ('send_whatsapp', 'Partage WhatsApp'),
        ('lock', 'Verrouillage après validation'),
        ('cancel', 'Annulation document'),
        ('verify', 'Vérification QR Code'),
        ('template_update', 'Modification du modèle visuel'),
    )

    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.CASCADE,
        related_name='financial_document_audits',
    )
    document = models.ForeignKey(
        IssuedFinancialDocument,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='financial_doc_audit_logs',
    )
    paper_format = models.CharField(max_length=30, blank=True, default='')
    is_duplicate = models.BooleanField(default=False)
    details = models.TextField(blank=True, default='')
    ip_address = models.CharField(max_length=45, blank=True, default='')
    user_agent = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-created']
        indexes = [
            models.Index(fields=['institute', '-created']),
            models.Index(fields=['action', '-created']),
        ]
        verbose_name = "Journal d'audit document financier"
        verbose_name_plural = "Journaux d'audit documents financiers"

    def __str__(self):
        doc_ref = self.document.document_number if self.document else '-'
        return f"[{self.get_action_display()}] {doc_ref} ({self.created:%d/%m/%Y %H:%M})"
