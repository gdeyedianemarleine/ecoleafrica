"""
Modèles persistants du Super-Admin SaaS ECOLE PRO AFRICA (24 modules, 240 permissions).
Conçus pour s'intégrer de manière incrémentale avec InstituteProfile, SchoolAccessCode et User.
"""

import hashlib
import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from model_utils.models import TimeStampedModel


class PlatformPermission(TimeStampedModel):
    """Permission atomique du catalogue Super-Admin (SA-01-01 .. SA-24-10)."""
    SCOPE_CHOICES = (
        ('G', 'Global plateforme'),
        ('E', 'Établissement (tenant)'),
        ('A', 'Agrégat anonymisé'),
        ('S', 'Support temporaire borné'),
        ('X', 'Exception critique (double contrôle)'),
        ('N', 'Interdit par défaut (hors mandat)'),
    )
    sa_id = models.CharField(max_length=16, unique=True, db_index=True)
    module_code = models.CharField(max_length=10, db_index=True)
    key = models.CharField(max_length=100, unique=True, db_index=True)
    scope = models.CharField(max_length=2, choices=SCOPE_CHOICES, default='G')
    description = models.TextField(blank=True)

    class Meta:
        ordering = ['sa_id']

    def __str__(self):
        return f"{self.sa_id} | {self.key} [{self.scope}]"


class PlatformRole(TimeStampedModel):
    """Sous-rôle SaaS interne (Propriétaire plateforme, Facturation, Support L1/L2, Auditeur...)."""
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    permissions = models.ManyToManyField(PlatformPermission, blank=True, related_name='roles')
    is_system = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class OperatorRoleAssignment(TimeStampedModel):
    """Attribution explicite d'un sous-rôle SaaS à un opérateur plateforme."""
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='platform_role_assignments'
    )
    role = models.ForeignKey(PlatformRole, on_delete=models.CASCADE, related_name='assignments')
    is_active = models.BooleanField(default=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='assigned_platform_roles'
    )
    mfa_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('user', 'role')

    def __str__(self):
        return f"{self.user} -> {self.role.name}"


class SchoolGroup(TimeStampedModel):
    """Groupe scolaire multi-établissements."""
    internal_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=200, unique=True)
    owner_name = models.CharField(max_length=150, blank=True)
    contact_email = models.EmailField(blank=True)
    institutes = models.ManyToManyField('institute.InstituteProfile', blank=True, related_name='school_groups')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Campus(TimeStampedModel):
    """Campus / annexe administratif rattaché à un établissement."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='campuses'
    )
    name = models.CharField(max_length=150)
    address = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        unique_together = ('institute', 'name')
        ordering = ['institute__name', 'name']

    def __str__(self):
        return f"{self.institute.name} — {self.name}"


class SaaSPlan(TimeStampedModel):
    """Offre commerciale SaaS (ex: Starter, Pro, Groupe)."""
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class SaaSPlanVersion(TimeStampedModel):
    """Version tarifaire immuable d'un plan (préserve les prix historiques signés)."""
    BILLING_PERIOD_CHOICES = (
        ('monthly', 'Mensuel'),
        ('term', 'Trimestriel'),
        ('yearly', 'Annuel'),
    )
    plan = models.ForeignKey(SaaSPlan, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveIntegerField(default=1)
    price_xof = models.PositiveBigIntegerField(default=0, help_text="Montant entier en FCFA (XOF)")
    billing_period = models.CharField(max_length=20, choices=BILLING_PERIOD_CHOICES, default='yearly')
    trial_days = models.PositiveIntegerField(default=14)
    max_students = models.PositiveIntegerField(default=500)
    max_staff = models.PositiveIntegerField(default=50)
    max_storage_mb = models.PositiveIntegerField(default=2048)
    included_modules = models.JSONField(default=list, blank=True)
    is_published = models.BooleanField(default=False)

    class Meta:
        unique_together = ('plan', 'version_number')
        ordering = ['plan__name', '-version_number']

    def __str__(self):
        return f"{self.plan.name} v{self.version_number} ({self.price_xof} XOF)"


class SchoolSubscription(TimeStampedModel):
    """Abonnement SaaS d'un établissement (séparé de la scolarité des élèves)."""
    STATUS_TRIAL = 'trial'
    STATUS_ACTIVE = 'active'
    STATUS_GRACE = 'grace'
    STATUS_EXPIRED = 'expired'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = (
        (STATUS_TRIAL, 'Essai'),
        (STATUS_ACTIVE, 'Actif'),
        (STATUS_GRACE, 'Délai de grâce'),
        (STATUS_EXPIRED, 'Expiré'),
        (STATUS_CANCELLED, 'Résilié'),
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='saas_subscriptions'
    )
    plan_version = models.ForeignKey(SaaSPlanVersion, on_delete=models.PROTECT, related_name='subscriptions')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_TRIAL)
    starts_at = models.DateField(default=timezone.localdate)
    ends_at = models.DateField(null=True, blank=True)
    grace_until = models.DateField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=100, unique=True, null=True, blank=True)
    cancel_reason = models.TextField(blank=True)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{self.institute.name} — {self.plan_version} ({self.get_status_display()})"


class TenantFeatureEntitlement(TimeStampedModel):
    """Activation / désactivation d'un module fonctionnel pour un tenant."""
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='feature_entitlements'
    )
    module_key = models.CharField(max_length=60, db_index=True)
    is_enabled = models.BooleanField(default=True)
    reason = models.CharField(max_length=255, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        unique_together = ('institute', 'module_key')

    def __str__(self):
        return f"{self.institute.name} | {self.module_key}={'ON' if self.is_enabled else 'OFF'}"


class TenantQuota(TimeStampedModel):
    """Plafonds et consommation des quotas pour un établissement."""
    institute = models.OneToOneField(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='saas_quota'
    )
    max_students = models.PositiveIntegerField(default=500)
    max_staff = models.PositiveIntegerField(default=50)
    max_storage_mb = models.PositiveIntegerField(default=2048)
    current_storage_mb = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"Quotas {self.institute.name} (élèves<={self.max_students})"


class SaaSInvoice(TimeStampedModel):
    """Facture SaaS d'abonnement plateforme (immuable une fois validée/émise)."""
    STATUS_DRAFT = 'draft'
    STATUS_ISSUED = 'issued'
    STATUS_PAID = 'paid'
    STATUS_CREDITED = 'credited'
    STATUS_CHOICES = (
        (STATUS_DRAFT, 'Brouillon'),
        (STATUS_ISSUED, 'Émise (immuable)'),
        (STATUS_PAID, 'Payée'),
        (STATUS_CREDITED, 'Avoir émis'),
    )
    invoice_number = models.CharField(max_length=40, unique=True, db_index=True)
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.PROTECT, related_name='saas_invoices'
    )
    subscription = models.ForeignKey(
        SchoolSubscription, on_delete=models.SET_NULL, null=True, blank=True, related_name='invoices'
    )
    amount_xof = models.PositiveBigIntegerField(default=0)
    currency = models.CharField(max_length=10, default='XOF')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    issued_at = models.DateTimeField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def save(self, *args, **kwargs):
        if self.pk:
            old = SaaSInvoice.objects.filter(pk=self.pk).first()
            if old and old.status in (self.STATUS_ISSUED, self.STATUS_PAID, self.STATUS_CREDITED):
                if old.amount_xof != self.amount_xof or old.invoice_number != self.invoice_number:
                    raise ValidationError("Une facture SaaS validée est immuable ; émettez un avoir.")
        if not self.invoice_number:
            self.invoice_number = f"SAAS-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.invoice_number} — {self.institute.name} ({self.amount_xof} {self.currency})"


class SaaSPayment(TimeStampedModel):
    """Paiement d'abonnement SaaS (strictement séparé des frais de scolarité)."""
    STATUS_PENDING = 'pending'
    STATUS_CONFIRMED = 'confirmed'
    STATUS_REVERSED = 'reversed'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = (
        (STATUS_PENDING, 'En attente'),
        (STATUS_CONFIRMED, 'Confirmé'),
        (STATUS_REVERSED, 'Remboursé / Contre-écriture'),
        (STATUS_FAILED, 'Échoué'),
    )
    invoice = models.ForeignKey(SaaSInvoice, on_delete=models.PROTECT, related_name='payments')
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.PROTECT, related_name='saas_payments'
    )
    amount_xof = models.PositiveBigIntegerField()
    provider = models.CharField(max_length=40, default='mobile_money')
    provider_reference = models.CharField(max_length=120, unique=True)
    idempotency_key = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{self.provider_reference} ({self.amount_xof} XOF — {self.status})"


class SaaSCreditNote(TimeStampedModel):
    """Avoir référencé sur une facture SaaS validée."""
    credit_number = models.CharField(max_length=40, unique=True)
    invoice = models.ForeignKey(SaaSInvoice, on_delete=models.PROTECT, related_name='credit_notes')
    amount_xof = models.PositiveBigIntegerField()
    reason = models.TextField()
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.credit_number:
            self.credit_number = f"AV-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)


class SupportTicket(TimeStampedModel):
    """Ticket d'assistance technique."""
    STATUS_CHOICES = (
        ('open', 'Ouvert'),
        ('in_progress', 'En cours'),
        ('resolved', 'Résolu'),
        ('closed', 'Clôturé'),
    )
    PRIORITY_CHOICES = (
        ('low', 'Basse'),
        ('normal', 'Normale'),
        ('high', 'Haute'),
        ('critical', 'Critique'),
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='support_tickets'
    )
    subject = models.CharField(max_length=200)
    description = models.TextField()
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='normal')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='tickets_created'
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='tickets_assigned'
    )

    class Meta:
        ordering = ['-created']


class SupportAccessGrant(TimeStampedModel):
    """Autorisation temporaire et bornée d'accès support (Scope S — lecture seule par défaut)."""
    STATUS_REQUESTED = 'requested'
    STATUS_APPROVED = 'approved'
    STATUS_REVOKED = 'revoked'
    STATUS_EXPIRED = 'expired'
    STATUS_CHOICES = (
        (STATUS_REQUESTED, 'Demandé'),
        (STATUS_APPROVED, 'Approuvé'),
        (STATUS_REVOKED, 'Révoqué'),
        (STATUS_EXPIRED, 'Expiré'),
    )
    ticket = models.ForeignKey(SupportTicket, on_delete=models.SET_NULL, null=True, blank=True)
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.CASCADE, related_name='support_grants'
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='support_grants'
    )
    resource_type = models.CharField(max_length=60, default='student')
    resource_id = models.CharField(max_length=64, blank=True, help_text="ID précis de l'objet autorisé")
    read_only = models.BooleanField(default=True)
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='support_grants_approved'
    )
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=2)
        super().save(*args, **kwargs)

    @property
    def is_currently_valid(self):
        return (
            self.status == self.STATUS_APPROVED
            and self.revoked_at is None
            and self.expires_at >= timezone.now()
        )


class CriticalApprovalRequest(TimeStampedModel):
    """Demande d'approbation double contrôle pour actions critiques (Scope X — SA-RM-07)."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_EXECUTED = 'executed'
    STATUS_EXPIRED = 'expired'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = (
        (STATUS_PENDING, 'En attente'),
        (STATUS_APPROVED, 'Approuvée'),
        (STATUS_REJECTED, 'Refusée'),
        (STATUS_EXECUTED, 'Exécutée'),
        (STATUS_EXPIRED, 'Expirée'),
        (STATUS_CANCELLED, 'Annulée'),
    )
    permission_key = models.CharField(max_length=100)
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.SET_NULL, null=True, blank=True
    )
    target_type = models.CharField(max_length=60)
    target_id = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    payload_hash = models.CharField(max_length=64, editable=False)
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='approval_requests_created'
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approval_requests_decided'
    )
    expires_at = models.DateTimeField()
    executed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    @staticmethod
    def compute_payload_hash(payload):
        raw = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def save(self, *args, **kwargs):
        if not self.payload_hash:
            self.payload_hash = self.compute_payload_hash(self.payload)
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=24)
        super().save(*args, **kwargs)


class PlatformAuditEvent(TimeStampedModel):
    """Journal d'audit append-only de la plateforme (SA-RM-09)."""
    RESULT_CHOICES = (
        ('allowed', 'Autorisé'),
        ('denied', 'Refusé'),
        ('error', 'Erreur'),
    )
    request_id = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    institute = models.ForeignKey(
        'institute.InstituteProfile', on_delete=models.SET_NULL, null=True, blank=True
    )
    action = models.CharField(max_length=120, db_index=True)
    scope = models.CharField(max_length=2, default='G')
    result = models.CharField(max_length=15, choices=RESULT_CHOICES, default='allowed')
    reason = models.TextField(blank=True)
    grant_id = models.PositiveIntegerField(null=True, blank=True)
    approval_id = models.PositiveIntegerField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-created']

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Les journaux d'audit sont immuables (append-only).")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("La suppression manuelle d'un événement d'audit est interdite.")


class PlatformAnnouncement(TimeStampedModel):
    """Annonce globale plateforme SaaS."""
    STATUS_CHOICES = (
        ('draft', 'Brouillon'),
        ('published', 'Publiée'),
        ('withdrawn', 'Retirée'),
    )
    title = models.CharField(max_length=200)
    body = models.TextField()
    audience = models.CharField(max_length=60, default='all_admins')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    published_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-created']


class BackupRun(TimeStampedModel):
    """Historique des sauvegardes et tests de restauration."""
    SCOPE_CHOICES = (('platform', 'Plateforme'), ('tenant', 'Établissement'))
    STATUS_CHOICES = (('running', 'En cours'), ('verified', 'Vérifiée'), ('failed', 'Échouée'))
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default='platform')
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.SET_NULL, null=True, blank=True)
    checksum_sha256 = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='verified')
    triggered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-created']


class IntegrationConfig(TimeStampedModel):
    """Connecteur externe (paiement, SMS, email, stockage) — jamais de secret en clair."""
    CATEGORY_CHOICES = (
        ('payment', 'Paiement SaaS'),
        ('sms', 'Passerelle SMS'),
        ('email', 'Serveur Email'),
        ('storage', 'Stockage fichiers'),
    )
    name = models.CharField(max_length=100, unique=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    is_configured = models.BooleanField(default=False)
    environment = models.CharField(max_length=20, default='sandbox')
    endpoint_url = models.URLField(blank=True)
    last_health_status = models.CharField(max_length=40, default='not_configured')
    last_tested_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['category', 'name']


class PrivacyRequest(TimeStampedModel):
    """Demande de confidentialité / export / rétention / purge."""
    TYPE_CHOICES = (
        ('access', "Demande d'accès"),
        ('export', 'Export tenant'),
        ('correction', 'Rectification'),
        ('purge', 'Demande de purge'),
    )
    STATUS_CHOICES = (
        ('open', 'Ouverte'),
        ('verified', 'Vérifiée'),
        ('completed', 'Traitée'),
        ('rejected', 'Refusée'),
    )
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='privacy_requests')
    request_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    requester_email = models.EmailField()
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-created']
