"""
Services métier et règles de sécurité Super-Admin SaaS (SA-RM-01 à SA-RM-10).
Chaque contrôle est appliqué côté serveur et journalisé dans PlatformAuditEvent.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.utils import timezone

from django_school_management.accounts.views_school_auth import revoke_school_sessions
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher

from .models import (
    CriticalApprovalRequest,
    IntegrationConfig,
    OperatorRoleAssignment,
    PlatformAuditEvent,
    PlatformPermission,
    SaaSCreditNote,
    SaaSInvoice,
    SaaSPayment,
    SchoolSubscription,
    SupportAccessGrant,
    TenantFeatureEntitlement,
    TenantQuota,
)

User = get_user_model()


def log_platform_audit(
    actor,
    action,
    scope='G',
    result='allowed',
    institute=None,
    reason='',
    grant_id=None,
    approval_id=None,
    metadata=None,
):
    return PlatformAuditEvent.objects.create(
        actor=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
        institute=institute,
        action=action,
        scope=scope,
        result=result,
        reason=reason or '',
        grant_id=grant_id,
        approval_id=approval_id,
        metadata=metadata or {},
    )


def user_has_platform_permission(user, perm_key):
    """Vérifie une permission atomique côté serveur (refus implicite par défaut)."""
    if not user or not getattr(user, 'is_authenticated', False) or not user.is_active:
        return False
    if user.is_superuser:
        return True
    return OperatorRoleAssignment.objects.filter(
        user=user,
        is_active=True,
        role__permissions__key=perm_key,
    ).exists()


@transaction.atomic
def create_tenant_idempotent(actor, name, motto='', custom_code=None, idempotency_key=None):
    """
    SA-RM-01 : Création transactionnelle d'établissement avec UUID, code unique 4 chiffres
    et idempotence (rejouer avec la même clé renvoie le même établissement sans duplication).
    """
    if idempotency_key:
        existing_sub = SchoolSubscription.objects.filter(idempotency_key=idempotency_key).select_related('institute').first()
        if existing_sub:
            return existing_sub.institute, existing_sub.institute.access_code_entry, False
        existing_audit = PlatformAuditEvent.objects.filter(
            action='tenant.create', metadata__idempotency_key=idempotency_key
        ).select_related('institute').first()
        if existing_audit and existing_audit.institute:
            inst = existing_audit.institute
            if inst.name != name:
                raise ValidationError("Conflit d'idempotence : un établissement différent existe déjà pour cette clé.")
            return inst, getattr(inst, 'access_code_entry', None), False

    code = (custom_code or '').strip()
    if code:
        if SchoolAccessCode.objects.filter(access_code=code).exists():
            raise ValidationError(f"Le code {code} est déjà utilisé.")
    else:
        code = SchoolAccessCode.generate_unique_code()

    inst = InstituteProfile.objects.create(
        name=name.strip(),
        school_code=code,
        motto=motto.strip(),
        active=True,
        created_by=actor if getattr(actor, 'is_authenticated', False) else None,
    )
    code_obj = SchoolAccessCode.objects.create(
        institute=inst,
        access_code=code,
        status=SchoolAccessCode.STATUS_ACTIVE,
        created_by=actor if getattr(actor, 'is_authenticated', False) else None,
    )
    TenantQuota.objects.get_or_create(institute=inst)
    log_platform_audit(
        actor=actor,
        action='tenant.create',
        scope='G',
        result='allowed',
        institute=inst,
        metadata={'idempotency_key': idempotency_key or '', 'code': code},
    )
    return inst, code_obj, True


@transaction.atomic
def rotate_school_code_atomic(actor, institute, reason=''):
    """
    SA-RM-02 : Rotation atomique du code d'accès sans modifier l'UUID ni les données scolaires.
    """
    code_obj = SchoolAccessCode.objects.select_for_update().filter(institute=institute).first()
    old_code = code_obj.access_code if code_obj else institute.school_code
    new_code = SchoolAccessCode.generate_unique_code()
    if code_obj:
        code_obj.access_code = new_code
        code_obj.status = SchoolAccessCode.STATUS_ACTIVE
        code_obj.save(update_fields=['access_code', 'status'])
    else:
        code_obj = SchoolAccessCode.objects.create(
            institute=institute,
            access_code=new_code,
            status=SchoolAccessCode.STATUS_ACTIVE,
            created_by=actor,
        )
    institute.school_code = new_code
    institute._allow_school_code_change = True
    institute.save(update_fields=['school_code'])
    log_platform_audit(
        actor=actor,
        action='school_code.rotate',
        scope='X',
        result='allowed',
        institute=institute,
        reason=reason,
        metadata={'old_code': old_code, 'new_code': new_code, 'uuid': str(code_obj.internal_uuid)},
    )
    return code_obj


def suspend_tenant(actor, institute, reason=''):
    """SA-RM-03 : Suspension d'établissement + révocation immédiate des sessions."""
    institute.active = False
    institute.save(update_fields=['active'])
    SchoolAccessCode.objects.filter(institute=institute).update(status=SchoolAccessCode.STATUS_SUSPENDED)
    revoked = revoke_school_sessions(institute)
    log_platform_audit(
        actor=actor,
        action='tenant.suspend',
        scope='X',
        result='allowed',
        institute=institute,
        reason=reason,
        metadata={'revoked_sessions': revoked},
    )
    return revoked


def reactivate_tenant(actor, institute, reason=''):
    """SA-RM-03 : Réactivation sans perte de données historiques."""
    institute.active = True
    institute.save(update_fields=['active'])
    SchoolAccessCode.objects.filter(institute=institute).update(status=SchoolAccessCode.STATUS_ACTIVE)
    log_platform_audit(
        actor=actor,
        action='tenant.reactivate',
        scope='X',
        result='allowed',
        institute=institute,
        reason=reason,
    )
    return institute


def disable_platform_operator(actor, target_user, reason=''):
    """
    SA-RM-05 / SA-T09 : Interdit la désactivation du dernier Super-admin actif sans successeur.
    """
    if target_user.is_superuser:
        other_active_superusers = User.objects.filter(
            is_superuser=True, is_active=True
        ).exclude(pk=target_user.pk).count()
        if other_active_superusers == 0:
            log_platform_audit(
                actor=actor,
                action='platform_user.disable',
                scope='X',
                result='denied',
                reason="Tentative de désactivation du dernier Super-admin actif",
                metadata={'target_user_id': target_user.pk},
            )
            raise PermissionDenied("Impossible de désactiver le dernier Super-administrateur actif sans successeur.")

    target_user.is_active = False
    target_user.save(update_fields=['is_active'])
    OperatorRoleAssignment.objects.filter(user=target_user).update(is_active=False)
    log_platform_audit(
        actor=actor,
        action='platform_user.disable',
        scope='X',
        result='allowed',
        reason=reason,
        metadata={'target_user_id': target_user.pk},
    )
    return target_user


def verify_support_grant(operator, institute, resource_type, resource_id=None, require_write=False):
    """
    SA-RM-06 / SA-T10..SA-T13 : Vérifie l'existence d'un SupportAccessGrant approuvé,
    non expiré, non révoqué, correspondant strictement au tenant et à la ressource cible.
    """
    grants = SupportAccessGrant.objects.filter(
        operator=operator,
        institute=institute,
        resource_type=resource_type,
        status=SupportAccessGrant.STATUS_APPROVED,
        revoked_at__isnull=True,
    )
    matched = None
    for g in grants:
        if not g.is_currently_valid:
            continue
        if g.resource_id and str(g.resource_id) != str(resource_id or ''):
            continue
        matched = g
        break

    if matched is None:
        log_platform_audit(
            actor=operator,
            action='support.grant.use',
            scope='S',
            result='denied',
            institute=institute,
            reason="Aucun grant support valide pour ce tenant/objet ou grant expiré",
            metadata={'resource_type': resource_type, 'resource_id': str(resource_id or '')},
        )
        raise PermissionDenied("Accès support refusé : aucun grant temporaire valide pour cette ressource.")

    if require_write and matched.read_only:
        log_platform_audit(
            actor=operator,
            action='support.grant.write_attempt',
            scope='S',
            result='denied',
            institute=institute,
            grant_id=matched.pk,
            reason="Tentative d'écriture sur une session support en lecture seule",
            metadata={'resource_type': resource_type, 'resource_id': str(resource_id or '')},
        )
        raise PermissionDenied("Accès support en lecture seule : toute modification est interdite.")

    log_platform_audit(
        actor=operator,
        action='support.grant.use',
        scope='S',
        result='allowed',
        institute=institute,
        grant_id=matched.pk,
        metadata={'resource_type': resource_type, 'resource_id': str(resource_id or ''), 'write': require_write},
    )
    return matched


def approve_critical_request(approver, approval_req):
    """SA-RM-07 / SA-T14 : Interdit strictement l'auto-approbation."""
    if approver.pk == approval_req.requested_by_id:
        log_platform_audit(
            actor=approver,
            action='approval.accept',
            scope='X',
            result='denied',
            approval_id=approval_req.pk,
            reason="Auto-approbation interdite (séparation des tâches)",
        )
        raise PermissionDenied("Le demandeur ne peut pas approuver sa propre demande critique.")

    if approval_req.status != CriticalApprovalRequest.STATUS_PENDING:
        raise ValidationError("Cette demande n'est plus en attente.")

    if approval_req.expires_at < timezone.now():
        approval_req.status = CriticalApprovalRequest.STATUS_EXPIRED
        approval_req.save(update_fields=['status'])
        raise ValidationError("Cette demande d'approbation a expiré.")

    approval_req.status = CriticalApprovalRequest.STATUS_APPROVED
    approval_req.approved_by = approver
    approval_req.save(update_fields=['status', 'approved_by'])
    log_platform_audit(
        actor=approver,
        action='approval.accept',
        scope='X',
        result='allowed',
        institute=approval_req.institute,
        approval_id=approval_req.pk,
    )
    return approval_req


@transaction.atomic
def execute_critical_request(executor, approval_req):
    """
    SA-RM-07 / SA-T15..SA-T16 : Revalide approbation, non-expiration, intégrité du payload
    (hash SHA-256), et exécute exactement une seule fois.
    """
    req = CriticalApprovalRequest.objects.select_for_update().get(pk=approval_req.pk)

    if req.status == CriticalApprovalRequest.STATUS_EXECUTED:
        raise ValidationError("Cette demande critique a déjà été exécutée (rejeu interdit).")
    if req.status != CriticalApprovalRequest.STATUS_APPROVED:
        raise PermissionDenied("Cette demande n'est pas approuvée.")
    if req.expires_at < timezone.now():
        req.status = CriticalApprovalRequest.STATUS_EXPIRED
        req.save(update_fields=['status'])
        raise ValidationError("Cette demande d'approbation a expiré.")

    current_hash = CriticalApprovalRequest.compute_payload_hash(req.payload)
    if current_hash != req.payload_hash:
        req.status = CriticalApprovalRequest.STATUS_CANCELLED
        req.save(update_fields=['status'])
        log_platform_audit(
            actor=executor,
            action='approval.execute',
            scope='X',
            result='denied',
            approval_id=req.pk,
            reason="Payload modifié après approbation — demande invalidée",
        )
        raise ValidationError("Intégrité rompue : le payload a été modifié après approbation.")

    req.status = CriticalApprovalRequest.STATUS_EXECUTED
    req.executed_at = timezone.now()
    req.save(update_fields=['status', 'executed_at'])
    log_platform_audit(
        actor=executor,
        action='approval.execute',
        scope='X',
        result='allowed',
        institute=req.institute,
        approval_id=req.pk,
        metadata={'permission_key': req.permission_key, 'target_id': req.target_id},
    )
    return req


@transaction.atomic
def process_saas_payment_webhook(
    invoice,
    amount_xof,
    provider_reference,
    idempotency_key,
    provider='mobile_money',
    signature_valid=True,
    actor=None,
):
    """
    SA-RM-08 / SA-T21..SA-T22 : Traitement idempotent de webhook de paiement SaaS.
    Refuse toute signature invalide ou montant incohérent.
    """
    if not signature_valid:
        log_platform_audit(
            actor=actor,
            action='saas_payment.webhook',
            scope='G',
            result='denied',
            institute=invoice.institute,
            reason="Signature webhook invalide",
            metadata={'provider_reference': provider_reference},
        )
        raise PermissionDenied("Signature webhook invalide.")

    if int(amount_xof) != int(invoice.amount_xof):
        log_platform_audit(
            actor=actor,
            action='saas_payment.webhook',
            scope='G',
            result='denied',
            institute=invoice.institute,
            reason="Montant webhook incohérent avec la facture",
            metadata={'expected': invoice.amount_xof, 'received': amount_xof},
        )
        raise ValidationError("Montant webhook incohérent avec la facture SaaS.")

    existing = SaaSPayment.objects.filter(idempotency_key=idempotency_key).first()
    if existing:
        return existing, False

    payment = SaaSPayment.objects.create(
        invoice=invoice,
        institute=invoice.institute,
        amount_xof=amount_xof,
        provider=provider,
        provider_reference=provider_reference,
        idempotency_key=idempotency_key,
        status=SaaSPayment.STATUS_CONFIRMED,
        confirmed_at=timezone.now(),
        recorded_by=actor,
    )
    invoice.status = SaaSInvoice.STATUS_PAID
    invoice.save(update_fields=['status'])
    log_platform_audit(
        actor=actor,
        action='saas_payment.confirm',
        scope='E',
        result='allowed',
        institute=invoice.institute,
        metadata={'invoice': invoice.invoice_number, 'amount_xof': amount_xof},
    )
    return payment, True


def get_confirmed_saas_revenue():
    """SA-RM-08 / SA-T20 : Revenus SaaS nets confirmés uniquement (hors pending/failed)."""
    confirmed = (
        SaaSPayment.objects.filter(status=SaaSPayment.STATUS_CONFIRMED).aggregate(s=Sum('amount_xof'))['s'] or 0
    )
    reversed_amt = (
        SaaSPayment.objects.filter(status=SaaSPayment.STATUS_REVERSED).aggregate(s=Sum('amount_xof'))['s'] or 0
    )
    return max(0, confirmed - reversed_amt)


def check_tenant_quota(institute, resource='students', current_count=0, delta=1):
    """SA-RM-04 / SA-T18 : Refuse les créations excédentaires côté serveur sans supprimer l'existant."""
    quota, _ = TenantQuota.objects.get_or_create(institute=institute)
    limit = quota.max_students if resource == 'students' else quota.max_staff
    if current_count + delta > limit:
        raise ValidationError(f"Quota {resource} dépassé ({current_count}/{limit}) pour {institute.name}.")
    return True


def is_tenant_module_enabled(institute, module_key):
    """SA-T19 : Vérifie si un module est activé pour un tenant (actif par défaut si non restreint)."""
    ent = TenantFeatureEntitlement.objects.filter(institute=institute, module_key=module_key).first()
    return True if ent is None else ent.is_enabled


def test_integration_health(integration):
    """SA-T29 : Retourne un statut réel explicite (jamais de faux succès si non configuré)."""
    integration.last_tested_at = timezone.now()
    if not integration.is_configured or not integration.endpoint_url:
        integration.last_health_status = 'not_configured'
        integration.save(update_fields=['last_health_status', 'last_tested_at'])
        return {'status': 'not_configured', 'healthy': False, 'message': 'Connecteur non configuré.'}
    integration.last_health_status = 'configured_ready'
    integration.save(update_fields=['last_health_status', 'last_tested_at'])
    return {'status': 'configured_ready', 'healthy': True, 'message': 'Connecteur configuré.'}


def get_aggregated_school_metrics():
    """
    SA-14 / SA-T25 : Statistiques strictement agrégées et anonymisées.
    N'expose JAMAIS de noms d'élèves, notes individuelles ni mots de passe.
    """
    total_tenants = InstituteProfile.objects.count()
    active_tenants = InstituteProfile.objects.filter(active=True).count()
    total_students = Student.objects.count()
    total_teachers = Teacher.objects.count()
    # Un code suspendu ou révoqué reste réservé par la contrainte d’unicité.
    reserved_codes = SchoolAccessCode.objects.filter(access_code__regex=r'^[0-9]{4}$').count()
    return {
        'tenants': {
            'total': total_tenants,
            'active': active_tenants,
            'suspended': max(0, total_tenants - active_tenants),
        },
        'population_aggregate': {
            'students_count': total_students,
            'teachers_count': total_teachers,
        },
        'codes_capacity': {
            'used': reserved_codes,
            'max_short_codes': 10000,
            'occupancy_percent': round((reserved_codes / 10000) * 100, 2),
        },
        'saas_finance': {
            'confirmed_revenue_xof': get_confirmed_saas_revenue(),
            'pending_invoices': SaaSInvoice.objects.filter(status=SaaSInvoice.STATUS_ISSUED).count(),
        },
    }
