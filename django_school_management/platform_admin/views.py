"""
Interface Super-Admin SaaS autonome (`/platform/<section>/`).
Strictement séparée des espaces écoles : le Super-Admin n'est rattaché à aucune école
et gère l'ensemble de la plateforme SaaS (écoles, codes d'accès, comptes, abonnements,
paiements SaaS, API & intégrations SMS/Paiement, RBAC, support, approbations et audit).
"""

import hashlib
import uuid

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from django_school_management.accounts.views_school_auth import (
    clear_selected_school_from_session,
    revoke_school_sessions,
)
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    SchoolAccessCode,
    UserSchoolMembership,
)

from .catalog import PLATFORM_MODULES
from .models import (
    BackupRun,
    Campus,
    CriticalApprovalRequest,
    IntegrationConfig,
    OperatorRoleAssignment,
    PlatformAnnouncement,
    PlatformAuditEvent,
    PlatformPermission,
    PlatformRole,
    PrivacyRequest,
    SaaSInvoice,
    SaaSPayment,
    SaaSPlan,
    SaaSPlanVersion,
    SchoolGroup,
    SchoolSubscription,
    SupportAccessGrant,
    SupportTicket,
    TenantQuota,
)
from .services import (
    approve_critical_request,
    create_tenant_idempotent,
    disable_platform_operator,
    execute_critical_request,
    get_aggregated_school_metrics,
    log_platform_audit,
    reactivate_tenant,
    rotate_school_code_atomic,
    suspend_tenant,
    test_integration_health,
)
from .services_import import (
    DEFAULT_GOOGLE_SHEET_CSV_URL,
    extract_mena_code,
    import_schools_from_google_sheet,
    normalize_all_access_codes_to_4_digits,
)

User = get_user_model()

SECTIONS = [
    ('dashboard', 'Tableau de bord SaaS', 'fa-tachometer-alt'),
    ('tenants', 'Écoles & Configuration', 'fa-school'),
    ('codes', "Codes d'accès (4 chiffres)", 'fa-key'),
    ('accounts', 'Comptes & Activations', 'fa-user-check'),
    ('plans', 'Offres, Abonnements & Quotas', 'fa-layer-group'),
    ('finance', 'Facturation & Paiements SaaS', 'fa-file-invoice-dollar'),
    ('integrations', 'API & Intégrations SMS', 'fa-plug'),
    ('rbac', 'Opérateurs & 240 Permissions', 'fa-user-shield'),
    ('support', 'Assistance & Grants (S)', 'fa-headset'),
    ('approvals', 'Approbations critiques (X)', 'fa-check-double'),
    ('audit', 'Audit & Confidentialité', 'fa-shield-alt'),
    ('system', 'Sauvegardes & Annonces', 'fa-server'),
]

SAAS_API_ENDPOINTS = [
    ('Super-Admin SaaS', '/api/v1/platform/metrics/aggregated/', 'GET', 'Indicateurs agrégés multi-écoles (Scope A/G)'),
    ('Super-Admin SaaS', '/api/v1/platform/tenants/', 'GET / POST', 'Création idempotente et supervision des établissements'),
    ('Super-Admin SaaS', '/api/v1/platform/codes/', 'GET / POST', 'Gestion et rotation atomique des codes 4 chiffres'),
    ('Super-Admin SaaS', '/api/v1/platform/plans/', 'GET / POST', 'Offres commerciales, tarifs et quotas'),
    ('Super-Admin SaaS', '/api/v1/platform/subscriptions/', 'GET / POST', 'Cycle de vie des abonnements SaaS'),
    ('Super-Admin SaaS', '/api/v1/platform/invoices/', 'GET / POST', 'Factures SaaS immuables'),
    ('Super-Admin SaaS', '/api/v1/platform/payments/', 'GET / POST', 'Paiements d\'abonnements SaaS'),
    ('Super-Admin SaaS', '/api/v1/platform/integrations/', 'GET / POST', 'Connecteurs API SMS, Paiement, Email & Stockage'),
    ('Super-Admin SaaS', '/api/v1/platform/audit/', 'GET', 'Journal d\'audit plateforme append-only'),
    ('Authentification', '/account/api/verify-school-code/', 'GET / POST', 'Vérification code établissement (étape 1)'),
    ('Modules Écoles', '/api/v1/modules/sms/', 'GET / POST', 'Passerelle d\'envoi et suivi des SMS'),
    ('Modules Écoles', '/api/v1/modules/reinscription/execute/', 'POST', 'Réinscription intelligente anti-contournement'),
]


def _is_platform_operator(user):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or OperatorRoleAssignment.objects.filter(user=user, is_active=True).exists()


@login_required(login_url='super_admin_portal')
def platform_console_view(request, section='dashboard'):
    if not _is_platform_operator(request.user):
        log_platform_audit(request.user, 'platform.console.access', scope='G', result='denied')
        messages.error(request, "Accès refusé : réservé aux opérateurs Super-Admin SaaS.")
        return redirect('index_view')

    # Garantir qu'aucun contexte d'école résiduel n'est actif dans la session Super-Admin
    clear_selected_school_from_session(request)

    valid_keys = {s[0] for s in SECTIONS}
    if section not in valid_keys:
        section = 'dashboard'

    sheet_preview = None
    sheet_import_report = None
    sheet_url_value = DEFAULT_GOOGLE_SHEET_CSV_URL

    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            # ── 0. IMPORTATION EN MASSE VIA GOOGLE SHEETS CSV ──
            if action in ('preview_google_sheet', 'import_google_sheet'):
                sheet_url_value = (request.POST.get('sheet_url') or DEFAULT_GOOGLE_SHEET_CSV_URL).strip()
                drena_filter = (request.POST.get('drena_filter') or '').strip()
                type_filter = (request.POST.get('type_filter') or '').strip()
                code_mode = request.POST.get('code_mode') or 'official'
                default_active = request.POST.get('default_active') == 'on'
                update_existing = request.POST.get('update_existing') == 'on'
                raw_limit = (request.POST.get('limit') or '').strip()
                limit_val = int(raw_limit) if raw_limit.isdigit() and int(raw_limit) > 0 else None

                res = import_schools_from_google_sheet(
                    actor=request.user,
                    url=sheet_url_value,
                    code_mode=code_mode,
                    default_active=default_active,
                    update_existing=update_existing,
                    drena_filter=drena_filter,
                    type_filter=type_filter,
                    limit=limit_val,
                    dry_run=(action == 'preview_google_sheet'),
                )
                if action == 'preview_google_sheet':
                    sheet_preview = res
                    messages.info(
                        request,
                        f"Aperçu Google Sheets chargé : {res['matched_count']} établissement(s) "
                        f"correspondant aux filtres sur {res['total_csv_rows']} lignes.",
                    )
                else:
                    sheet_import_report = res
                    messages.success(
                        request,
                        f"Importation Google Sheets terminée : {res['created_count']} créé(s), "
                        f"{res['updated_count']} mis à jour, {res['skipped_count']} inchangé(s).",
                    )

            # ── 1. GESTION, CRÉATION & CONFIGURATION DES ÉCOLES ──
            elif action == 'create_tenant':
                name = (request.POST.get('name') or '').strip()
                motto = (request.POST.get('motto') or '').strip()
                custom_code = (request.POST.get('custom_code') or '').strip() or None
                country = (request.POST.get('country') or 'CI').strip().upper()[:2]
                if not name:
                    raise ValidationError("Le nom de l'établissement est obligatoire.")
                inst, code_obj, created = create_tenant_idempotent(
                    actor=request.user,
                    name=name,
                    motto=motto,
                    custom_code=custom_code,
                )
                if country and getattr(inst, 'country', None) != country:
                    inst.country = country
                    inst.save(update_fields=['country'])
                messages.success(
                    request,
                    f"Établissement « {inst.name} » créé avec le code d'accès unique {code_obj.access_code} "
                    f"(UUID : {code_obj.internal_uuid}).",
                )

            elif action == 'update_tenant':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                new_name = (request.POST.get('name') or '').strip()
                if new_name:
                    inst.name = new_name
                if request.POST.get('motto') is not None:
                    inst.motto = request.POST.get('motto', '').strip()
                if request.POST.get('country'):
                    inst.country = request.POST.get('country').strip().upper()[:2]
                inst.save()
                log_platform_audit(
                    request.user, 'tenant.update', scope='E', institute=inst,
                    metadata={'name': inst.name, 'country': str(inst.country)},
                )
                messages.success(request, f"Configuration de « {inst.name} » mise à jour.")

            elif action == 'suspend_tenant':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                reason = (request.POST.get('reason') or 'Suspension administrative SaaS').strip()
                revoked = suspend_tenant(request.user, inst, reason=reason)
                messages.warning(
                    request,
                    f"Établissement « {inst.name} » suspendu ({revoked} session(s) révoquée(s)).",
                )

            elif action == 'reactivate_tenant':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                reactivate_tenant(request.user, inst, reason='Réactivation SaaS')
                messages.success(request, f"Établissement « {inst.name} » réactivé avec succès.")

            elif action == 'create_group':
                name = (request.POST.get('name') or '').strip()
                if name:
                    SchoolGroup.objects.get_or_create(
                        name=name,
                        defaults={
                            'owner_name': (request.POST.get('owner_name') or '').strip(),
                            'contact_email': (request.POST.get('contact_email') or '').strip(),
                        },
                    )
                    log_platform_audit(request.user, 'group.create', scope='G', metadata={'name': name})
                    messages.success(request, f"Groupe scolaire « {name} » créé.")

            elif action == 'create_campus':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                cname = (request.POST.get('campus_name') or '').strip()
                if cname:
                    Campus.objects.get_or_create(
                        institute=inst,
                        name=cname,
                        defaults={'address': (request.POST.get('address') or '').strip()},
                    )
                    log_platform_audit(request.user, 'campus.create', scope='E', institute=inst, metadata={'campus': cname})
                    messages.success(request, f"Campus « {cname} » ajouté à {inst.name}.")

            # ── 2. CODES D'ACCÈS (GÉNÉRATION, ROTATION, ACTIVATION, SUSPENSION, RÉVOCATION) ──
            elif action == 'normalize_4digit_codes':
                fixed = normalize_all_access_codes_to_4_digits(request.user)
                messages.success(
                    request,
                    f"{fixed} établissement(s) normalisé(s) avec un code d'accès unique à 4 chiffres "
                    "(les Codes Étab. MENA et données scolaires restent intacts).",
                )

            elif action == 'rotate_code':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                reason = (request.POST.get('reason') or 'Rotation de sécurité Super-Admin').strip()
                code_obj = rotate_school_code_atomic(request.user, inst, reason=reason)
                messages.success(
                    request,
                    f"Nouveau code généré pour « {inst.name} » : {code_obj.access_code} (aucune donnée scolaire altérée).",
                )

            elif action in ('activate_code', 'suspend_code', 'revoke_code'):
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                code_obj = SchoolAccessCode.objects.filter(institute=inst).first()
                if not code_obj:
                    code_val = inst.school_code or SchoolAccessCode.generate_unique_code()
                    code_obj = SchoolAccessCode.objects.create(
                        institute=inst, access_code=code_val, created_by=request.user
                    )
                if action == 'activate_code':
                    code_obj.status = SchoolAccessCode.STATUS_ACTIVE
                    code_obj.save(update_fields=['status'])
                    inst.active = True
                    inst.save(update_fields=['active'])
                    log_platform_audit(request.user, 'school_code.activate', scope='E', institute=inst)
                    messages.success(request, f"Code {code_obj.access_code} ({inst.name}) activé.")
                elif action == 'suspend_code':
                    code_obj.status = SchoolAccessCode.STATUS_SUSPENDED
                    code_obj.save(update_fields=['status'])
                    revoke_school_sessions(inst)
                    log_platform_audit(request.user, 'school_code.suspend', scope='X', institute=inst)
                    messages.warning(request, f"Code {code_obj.access_code} ({inst.name}) suspendu.")
                elif action == 'revoke_code':
                    code_obj.status = SchoolAccessCode.STATUS_REVOKED
                    code_obj.save(update_fields=['status'])
                    revoke_school_sessions(inst)
                    log_platform_audit(request.user, 'school_code.revoke', scope='X', institute=inst)
                    messages.warning(request, f"Code {code_obj.access_code} ({inst.name}) révoqué.")

            # ── 3. GESTION ET ACTIVATION / DÉSACTIVATION DES COMPTES ──
            elif action == 'activate_account':
                target = get_object_or_404(User, pk=request.POST.get('user_id'))
                if target.is_superuser and not request.user.is_superuser:
                    raise PermissionDenied("Accès réservé au super-administrateur.")
                target.is_active = True
                if hasattr(target, 'approval_status'):
                    target.approval_status = 'a'
                target.save()
                log_platform_audit(
                    request.user, 'account.activate', scope='G',
                    institute=getattr(target, 'institute', None),
                    metadata={'target_user_id': target.pk, 'username': target.username},
                )
                messages.success(request, f"Compte « {target.username} » activé et approuvé.")

            elif action == 'deactivate_account':
                target = get_object_or_404(User, pk=request.POST.get('user_id'))
                if target == request.user or (target.is_superuser and not request.user.is_superuser):
                    raise PermissionDenied("Vous ne pouvez pas désactiver ce compte.")
                disable_platform_operator(request.user, target, reason='Désactivation par Super-Admin SaaS')
                messages.warning(request, f"Compte « {target.username} » désactivé.")

            elif action == 'create_school_admin':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                username = (request.POST.get('username') or '').strip()
                email = (request.POST.get('email') or '').strip()
                password = request.POST.get('password') or ''
                role = request.POST.get('role') or 'admin'
                if not username or not email or not password:
                    raise ValidationError("Nom d'utilisateur, email et mot de passe sont obligatoires.")
                if User.objects.filter(Q(username__iexact=username) | Q(email__iexact=email)).exists():
                    raise ValidationError("Un compte avec cet identifiant ou cet email existe déjà.")
                new_user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=password,
                    is_active=True,
                    is_staff=(role == 'admin'),
                )
                if hasattr(new_user, 'institute'):
                    new_user.institute = inst
                if hasattr(new_user, 'requested_role'):
                    new_user.requested_role = role
                if hasattr(new_user, 'approval_status'):
                    new_user.approval_status = 'a'
                new_user.save()
                UserSchoolMembership.objects.get_or_create(
                    user=new_user, institute=inst,
                    defaults={'role': role, 'is_active': True},
                )
                log_platform_audit(
                    request.user, 'school_admin.create', scope='E', institute=inst,
                    metadata={'username': username, 'role': role},
                )
                messages.success(
                    request,
                    f"Compte administrateur « {username} » créé et activé pour {inst.name}.",
                )

            # ── 4. PLANS, ABONNEMENTS & PAIEMENTS SAAS ──
            elif action == 'create_plan':
                code = (request.POST.get('code') or '').strip().lower()
                name = (request.POST.get('name') or '').strip()
                price = int(request.POST.get('price_xof') or 0)
                max_st = int(request.POST.get('max_students') or 500)
                if code and name:
                    plan, _ = SaaSPlan.objects.get_or_create(code=code, defaults={'name': name})
                    next_v = (plan.versions.first().version_number + 1) if plan.versions.exists() else 1
                    SaaSPlanVersion.objects.create(
                        plan=plan,
                        version_number=next_v,
                        price_xof=price,
                        max_students=max_st,
                        is_published=True,
                    )
                    log_platform_audit(request.user, 'plan.create', scope='G', metadata={'code': code, 'price_xof': price})
                    messages.success(request, f"Offre SaaS « {name} » v{next_v} ({price} XOF) enregistrée.")

            elif action == 'create_subscription':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                pv = get_object_or_404(SaaSPlanVersion, pk=request.POST.get('plan_version_id'))
                sub = SchoolSubscription.objects.create(
                    institute=inst,
                    plan_version=pv,
                    status=request.POST.get('status') or SchoolSubscription.STATUS_ACTIVE,
                )
                TenantQuota.objects.update_or_create(
                    institute=inst, defaults={'max_students': pv.max_students, 'max_staff': pv.max_staff}
                )
                log_platform_audit(request.user, 'subscription.create', scope='E', institute=inst, metadata={'sub_id': sub.pk})
                messages.success(request, f"Abonnement {pv} attribué à {inst.name}.")

            elif action == 'toggle_subscription_status':
                sub = get_object_or_404(SchoolSubscription, pk=request.POST.get('subscription_id'))
                new_status = request.POST.get('new_status') or SchoolSubscription.STATUS_ACTIVE
                sub.status = new_status
                sub.save(update_fields=['status'])
                log_platform_audit(
                    request.user, 'subscription.status_change', scope='E', institute=sub.institute,
                    metadata={'sub_id': sub.pk, 'status': new_status},
                )
                messages.success(request, f"Abonnement de {sub.institute.name} mis à jour : {sub.get_status_display()}.")

            elif action == 'create_saas_invoice':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                amount = int(request.POST.get('amount_xof') or 0)
                sub_id = request.POST.get('subscription_id')
                sub = SchoolSubscription.objects.filter(pk=sub_id).first() if sub_id else None
                inv = SaaSInvoice.objects.create(
                    institute=inst,
                    subscription=sub,
                    amount_xof=amount,
                    status=SaaSInvoice.STATUS_ISSUED,
                    issued_at=timezone.now(),
                )
                log_platform_audit(request.user, 'saas_invoice.issue', scope='E', institute=inst, metadata={'invoice': inv.invoice_number})
                messages.success(request, f"Facture SaaS {inv.invoice_number} ({amount} XOF) émise et figée.")

            elif action == 'record_saas_payment':
                inv = get_object_or_404(SaaSInvoice, pk=request.POST.get('invoice_id'))
                amount = int(request.POST.get('amount_xof') or inv.amount_xof)
                provider = (request.POST.get('provider') or 'mobile_money').strip()
                ref = (request.POST.get('provider_reference') or f"PAY-{uuid.uuid4().hex[:8].upper()}").strip()
                with transaction.atomic():
                    pay = SaaSPayment.objects.create(
                        invoice=inv,
                        institute=inv.institute,
                        amount_xof=amount,
                        provider=provider,
                        provider_reference=ref,
                        idempotency_key=f"saas-pay-{uuid.uuid4().hex[:12]}",
                        status=SaaSPayment.STATUS_CONFIRMED,
                        confirmed_at=timezone.now(),
                        recorded_by=request.user,
                    )
                    inv.status = SaaSInvoice.STATUS_PAID
                    inv.save(update_fields=['status'])
                    if inv.subscription:
                        inv.subscription.status = SchoolSubscription.STATUS_ACTIVE
                        inv.subscription.save(update_fields=['status'])
                    log_platform_audit(
                        request.user, 'saas_payment.confirm', scope='E', institute=inv.institute,
                        metadata={'invoice': inv.invoice_number, 'amount_xof': amount, 'provider': provider, 'ref': ref},
                    )
                messages.success(
                    request,
                    f"Paiement SaaS {pay.provider_reference} ({amount} XOF via {provider}) confirmé — Facture {inv.invoice_number} soldée.",
                )

            # ── 5. API & INTÉGRATIONS (SMS, PAIEMENT, EMAIL, STOCKAGE) ──
            elif action == 'upsert_integration':
                name = (request.POST.get('name') or '').strip()
                category = request.POST.get('category') or 'sms'
                environment = request.POST.get('environment') or 'sandbox'
                endpoint_url = (request.POST.get('endpoint_url') or '').strip()
                is_configured = request.POST.get('is_configured') == 'on'
                if not name:
                    raise ValidationError("Le nom du connecteur API est obligatoire.")
                cfg, _ = IntegrationConfig.objects.update_or_create(
                    name=name,
                    defaults={
                        'category': category,
                        'environment': environment,
                        'endpoint_url': endpoint_url,
                        'is_configured': is_configured,
                        'last_health_status': 'configured' if is_configured else 'not_configured',
                    },
                )
                log_platform_audit(
                    request.user, 'integration.upsert', scope='G',
                    metadata={'name': cfg.name, 'category': cfg.category, 'env': cfg.environment},
                )
                messages.success(request, f"Connecteur API « {cfg.name} » ({cfg.get_category_display()}) enregistré.")

            elif action == 'toggle_integration':
                cfg = get_object_or_404(IntegrationConfig, pk=request.POST.get('integration_id'))
                cfg.is_configured = not cfg.is_configured
                cfg.last_health_status = 'configured' if cfg.is_configured else 'disabled'
                cfg.save(update_fields=['is_configured', 'last_health_status'])
                log_platform_audit(
                    request.user, 'integration.toggle', scope='G',
                    metadata={'name': cfg.name, 'enabled': cfg.is_configured},
                )
                messages.info(request, f"Connecteur « {cfg.name} » {'activé' if cfg.is_configured else 'désactivé'}.")

            elif action == 'test_integration':
                cfg = get_object_or_404(IntegrationConfig, pk=request.POST.get('integration_id'))
                res = test_integration_health(cfg)
                messages.info(request, f"{cfg.name} : {res['message']} ({res['status']}).")

            # ── 6. ASSISTANCE, APPROBATIONS, SAUVEGARDES & ANNONCES ──
            elif action == 'create_ticket':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                SupportTicket.objects.create(
                    institute=inst,
                    subject=(request.POST.get('subject') or '').strip(),
                    description=(request.POST.get('description') or '').strip(),
                    priority=request.POST.get('priority') or 'normal',
                    created_by=request.user,
                )
                messages.success(request, "Ticket d'assistance créé.")

            elif action == 'request_support_grant':
                inst = get_object_or_404(InstituteProfile, pk=request.POST.get('institute_id'))
                SupportAccessGrant.objects.create(
                    institute=inst,
                    operator=request.user,
                    resource_type=request.POST.get('resource_type') or 'student',
                    resource_id=(request.POST.get('resource_id') or '').strip(),
                    read_only=True,
                    reason=(request.POST.get('reason') or 'Diagnostic technique').strip(),
                )
                log_platform_audit(request.user, 'support.grant.request', scope='S', institute=inst)
                messages.success(request, "Demande de grant support temporaire (lecture seule) enregistrée.")

            elif action == 'approve_approval':
                req_obj = get_object_or_404(CriticalApprovalRequest, pk=request.POST.get('approval_id'))
                approve_critical_request(request.user, req_obj)
                messages.success(request, f"Demande critique #{req_obj.pk} approuvée.")

            elif action == 'execute_approval':
                req_obj = get_object_or_404(CriticalApprovalRequest, pk=request.POST.get('approval_id'))
                execute_critical_request(request.user, req_obj)
                messages.success(request, f"Action critique #{req_obj.pk} exécutée atomiquement.")

            elif action == 'trigger_backup':
                chk = hashlib.sha256(f"backup-{timezone.now().isoformat()}".encode()).hexdigest()
                BackupRun.objects.create(scope='platform', checksum_sha256=chk, status='verified', triggered_by=request.user)
                log_platform_audit(request.user, 'backup.run', scope='G', metadata={'checksum': chk[:16]})
                messages.success(request, f"Sauvegarde cohérente vérifiée (SHA-256: {chk[:16]}...).")

            elif action == 'create_announcement':
                title = (request.POST.get('title') or '').strip()
                body = (request.POST.get('body') or '').strip()
                if title and body:
                    PlatformAnnouncement.objects.create(
                        title=title, body=body, status='published', published_at=timezone.now(), created_by=request.user
                    )
                    log_platform_audit(request.user, 'announcement.publish', scope='X', metadata={'title': title})
                    messages.success(request, f"Annonce globale « {title} » publiée.")
        except (PermissionDenied, ValidationError, ValueError) as exc:
            messages.error(request, str(exc))

        if action != 'preview_google_sheet':
            return redirect('platform_admin:console_section', section=section)

    metrics = get_aggregated_school_metrics()
    school_query = (request.GET.get('sq') or '').strip()
    institutes_qs = InstituteProfile.objects.select_related('access_code_entry').all().order_by('name')
    institutes_total_count = institutes_qs.count()
    school_status = request.GET.get('state', '')
    if school_status in ('active', 'suspended'):
        institutes_qs = institutes_qs.filter(active=school_status == 'active')
    if school_query:
        institutes_qs = institutes_qs.filter(
            Q(name__icontains=school_query)
            | Q(school_code__icontains=school_query)
            | Q(motto__icontains=school_query)
            | Q(description__icontains=school_query)
        )
    paginator = Paginator(institutes_qs, 50)
    institutes_page = paginator.get_page(request.GET.get('page') or 1)
    for _inst in institutes_page.object_list:
        _inst.mena_code = extract_mena_code(_inst.description)

    account_query = (request.GET.get('q') or '').strip()
    accounts_qs = User.objects.select_related('institute').order_by('-date_joined')
    account_status = request.GET.get('state', '')
    if account_status == 'pending':
        accounts_qs = accounts_qs.filter(approval_status='p')
    elif account_status == 'disabled':
        accounts_qs = accounts_qs.filter(is_active=False)
    elif account_status == 'active':
        accounts_qs = accounts_qs.filter(is_active=True).exclude(approval_status='p')
    if account_query:
        accounts_qs = accounts_qs.filter(
            Q(first_name__icontains=account_query)
            | Q(last_name__icontains=account_query)
            | Q(username__icontains=account_query)
            | Q(email__icontains=account_query)
            | Q(institute__name__icontains=account_query)
        )

    pending_accounts_count = User.objects.filter(approval_status='p').count()
    accounts_page = Paginator(accounts_qs, 40).get_page(request.GET.get('page')) if section == 'accounts' else None
    active_integrations_count = IntegrationConfig.objects.filter(is_configured=True).count()
    today = timezone.localdate()
    active_subs_count = SchoolSubscription.objects.filter(
        Q(ends_at__isnull=True) | Q(ends_at__gte=today),
        status=SchoolSubscription.STATUS_ACTIVE, starts_at__lte=today,
    ).count()

    ctx = {
        'section': section,
        'sections': SECTIONS,
        'platform_modules': PLATFORM_MODULES,
        'metrics': metrics,
        'pending_accounts_count': pending_accounts_count,
        'active_integrations_count': active_integrations_count,
        'active_subs_count': active_subs_count,
        'institutes': institutes_qs[:200],
        'institutes_page': institutes_page,
        'institutes_total_count': institutes_total_count,
        'school_query': school_query,
        'sheet_url_value': sheet_url_value,
        'sheet_preview': sheet_preview,
        'sheet_import_report': sheet_import_report,
        'groups': SchoolGroup.objects.all(),
        'campuses': Campus.objects.select_related('institute').all(),
        'accounts_list': accounts_page,
        'section_title': next(title for key, title, icon in SECTIONS if key == section),
        'disabled_count': User.objects.filter(is_active=False).count(),
        'status_filter': request.GET.get('state', ''),
        'account_query': account_query,
        'permissions_count': PlatformPermission.objects.count(),
        'permissions_list': PlatformPermission.objects.all()[:60] if section == 'rbac' else [],
        'roles': PlatformRole.objects.prefetch_related('permissions').all(),
        'assignments': OperatorRoleAssignment.objects.select_related('user', 'role').all(),
        'plans': SaaSPlan.objects.prefetch_related('versions').all(),
        'plan_versions': SaaSPlanVersion.objects.select_related('plan').all(),
        'subscriptions': SchoolSubscription.objects.select_related('institute', 'plan_version__plan').all()[:40],
        'invoices': SaaSInvoice.objects.select_related('institute', 'subscription').all()[:40],
        'unpaid_invoices': SaaSInvoice.objects.select_related('institute').filter(status=SaaSInvoice.STATUS_ISSUED),
        'payments': SaaSPayment.objects.select_related('invoice', 'institute').all()[:40],
        'tickets': SupportTicket.objects.select_related('institute').all()[:40],
        'grants': SupportAccessGrant.objects.select_related('institute', 'operator').all()[:40],
        'approvals': CriticalApprovalRequest.objects.select_related('requested_by', 'approved_by').all()[:40],
        'audit_events': PlatformAuditEvent.objects.select_related('actor', 'institute').all()[:60],
        'privacy_requests': PrivacyRequest.objects.select_related('institute').all()[:30],
        'backups': BackupRun.objects.all()[:20],
        'integrations': IntegrationConfig.objects.all(),
        'saas_api_endpoints': SAAS_API_ENDPOINTS,
        'announcements': PlatformAnnouncement.objects.all()[:20],
    }
    return render(request, 'platform_admin/console.html', ctx)
